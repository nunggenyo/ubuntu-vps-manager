from __future__ import annotations

import os
import posixpath

from PySide6.QtCore import QDir, Qt
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QInputDialog,
                               QLineEdit, QProgressBar, QSplitter, QTreeView, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from .. import sftp_ops
try:  # QFileSystemModel moved between QtWidgets and QtGui across PySide6 releases
    from PySide6.QtGui import QFileSystemModel  # type: ignore[attr-defined]
except ImportError:  # pragma: no cover
    from PySide6.QtWidgets import QFileSystemModel  # type: ignore[attr-defined,no-redef]

from ..context import AppContext
from ..services.system_info import human_bytes
from ..workers import Step, StepContext, Task, error_text, run_async
from .common import require_session, run_task
from .dialogs import PermissionsDialog, TextDialog
from .widgets import Card, PageHeader, button, confirm, label, warn


class _Item(QTreeWidgetItem):
    """Tree item that sorts numerically on the size column and keeps folders first."""

    def __lt__(self, other: QTreeWidgetItem) -> bool:  # noqa: D105
        col = self.treeWidget().sortColumn() if self.treeWidget() else 0
        a: sftp_ops.RemoteEntry = self.data(0, Qt.ItemDataRole.UserRole)
        b: sftp_ops.RemoteEntry = other.data(0, Qt.ItemDataRole.UserRole)
        if col == 1:
            return a.size < b.size
        if col == 2:
            return a.mtime < b.mtime
        return (not a.is_dir, a.name.lower()) < (not b.is_dir, b.name.lower())


class FilesPage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self.remote_path = "/"
        self._loading = False
        self._xfer: Task | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)
        lay.addWidget(PageHeader("File Manager", "Browse local files and the remote VPS side by side (SFTP)"))

        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self._build_local())
        split.addWidget(self._build_remote())
        split.setSizes([500, 560])
        lay.addWidget(split, 1)

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        self.status = label("", "Muted", True)
        lay.addWidget(self.progress)
        lay.addWidget(self.status)

        ctx.active_changed.connect(lambda _s: self._on_active())
        ctx.tasks.task_progress.connect(self._xfer_progress)
        ctx.tasks.task_finished.connect(self._xfer_done)

    # --------------------------------------------------------------- local --
    def _build_local(self) -> QWidget:
        card = Card("💻  Local computer")
        row = QHBoxLayout()
        self.l_path = QLineEdit(QDir.homePath())
        self.l_path.returnPressed.connect(lambda: self.local_cd(self.l_path.text()))
        row.addWidget(button("↑", handler=lambda: self.local_cd(os.path.dirname(self.l_path.text().rstrip("/\\")) or self.l_path.text()), tip="Parent folder"))
        row.addWidget(button("⌂", handler=lambda: self.local_cd(QDir.homePath()), tip="Home"))
        row.addWidget(self.l_path, 1)
        card.body.addLayout(row)
        self.l_model = QFileSystemModel()
        self.l_model.setRootPath("")
        self.l_tree = QTreeView()
        self.l_tree.setModel(self.l_model)
        self.l_tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.l_tree.setSortingEnabled(True)
        self.l_tree.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.l_tree.setRootIsDecorated(False)
        self.l_tree.setAlternatingRowColors(True)
        self.l_tree.setColumnWidth(0, 230)
        self.l_tree.hideColumn(2)
        self.l_tree.doubleClicked.connect(self._local_open)
        card.body.addWidget(self.l_tree, 1)
        actions = QHBoxLayout()
        self.up_btn = button("Upload  ▶", "primary", self.upload, "Upload the selected local files/folders to the current remote folder")
        actions.addStretch()
        actions.addWidget(self.up_btn)
        card.body.addLayout(actions)
        self.local_cd(QDir.homePath())
        return card

    def local_cd(self, path: str) -> None:
        path = os.path.abspath(os.path.expanduser(path))
        if os.path.isdir(path):
            self.l_tree.setRootIndex(self.l_model.setRootPath(path))
            self.l_path.setText(path)

    def _local_open(self, index) -> None:
        if self.l_model.isDir(index):
            self.local_cd(self.l_model.filePath(index))

    def local_selection(self) -> list[str]:
        return [self.l_model.filePath(i) for i in self.l_tree.selectionModel().selectedRows(0)]

    # -------------------------------------------------------------- remote --
    def _build_remote(self) -> QWidget:
        card = Card("☁  Remote VPS")
        row = QHBoxLayout()
        self.r_path = QLineEdit("/")
        self.r_path.returnPressed.connect(lambda: self.load(self.r_path.text()))
        row.addWidget(button("↑", handler=lambda: self.load(posixpath.dirname(self.remote_path.rstrip("/")) or "/"), tip="Parent folder"))
        row.addWidget(button("⌂", handler=lambda: self.load("."), tip="Home directory"))
        row.addWidget(self.r_path, 1)
        row.addWidget(button("⟳", handler=lambda: self.load(self.remote_path), tip="Refresh"))
        card.body.addLayout(row)
        self.r_tree = QTreeWidget()
        self.r_tree.setHeaderLabels(["Name", "Size", "Modified", "Permissions"])
        self.r_tree.setRootIsDecorated(False)
        self.r_tree.setAlternatingRowColors(True)
        self.r_tree.setSortingEnabled(True)
        self.r_tree.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.r_tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.r_tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.r_tree.itemDoubleClicked.connect(self._remote_open)
        card.body.addWidget(self.r_tree, 1)
        r1, r2 = QHBoxLayout(), QHBoxLayout()
        self.down_btn = button("◀  Download", "primary", self.download, "Download selection to the local folder shown on the left")
        r1.addWidget(self.down_btn)
        for text, fn in (("New Folder", self.mkdir), ("Rename", self.rename), ("Edit", self.edit),
                         ("Permissions", self.permissions)):
            r1.addWidget(button(text, handler=fn))
        r1.addWidget(button("Delete", "danger", self.delete))
        card.body.addLayout(r1)
        card.body.addLayout(r2)
        return card

    def selected_entries(self) -> list[sftp_ops.RemoteEntry]:
        return [i.data(0, Qt.ItemDataRole.UserRole) for i in self.r_tree.selectedItems()]

    def _full(self, e: sftp_ops.RemoteEntry) -> str:
        return posixpath.join(self.remote_path, e.name)

    def _on_active(self) -> None:
        sess = self.ctx.active_session()
        if sess is None:
            self.r_tree.clear()
            self.status.setText("Not connected – connect to a VPS in VPS Manager.")
        elif self.isVisible():
            self.load(".")

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        if self.ctx.active_session() and self.r_tree.topLevelItemCount() == 0:
            self.load(self.remote_path if self.remote_path != "/" else ".")
        elif not self.ctx.active_session():
            self.status.setText("Not connected – connect to a VPS in VPS Manager.")

    def load(self, path: str) -> None:
        sess = self.ctx.active_session()
        if not sess or self._loading:
            return
        self._loading = True
        self.status.setText(f"Loading {path}…")

        def ok(result) -> None:
            self._loading = False
            p, entries = result
            self.remote_path = p
            self.r_path.setText(p)
            self.r_tree.setSortingEnabled(False)
            self.r_tree.clear()
            for e in entries:
                it = _Item([("📁 " if e.is_dir else "📄 ") + e.name + (" →" if e.is_link else ""),
                            "" if e.is_dir else human_bytes(e.size), e.modified, e.perms])
                it.setData(0, Qt.ItemDataRole.UserRole, e)
                self.r_tree.addTopLevelItem(it)
            self.r_tree.setSortingEnabled(True)
            self.status.setText(f"{len(entries)} item(s) in {p}")

        def fail(exc: Exception) -> None:
            self._loading = False
            self.status.setText(f"✖ {error_text(exc)}")

        run_async(lambda: sftp_ops.list_dir(sess, path), ok, fail)

    def _remote_open(self, item: QTreeWidgetItem) -> None:
        e: sftp_ops.RemoteEntry = item.data(0, Qt.ItemDataRole.UserRole)
        if e.is_dir:
            self.load(self._full(e))
        else:
            self.edit()

    def _op(self, label_text: str, fn, reload: bool = True) -> None:
        sess = self.ctx.active_session()
        if not sess:
            return
        self.status.setText(label_text + "…")

        def ok(_r) -> None:
            self.status.setText(f"✔ {label_text} – done")
            if reload:
                self.load(self.remote_path)

        run_async(lambda: fn(sess), ok, lambda e: (self.status.setText(f"✖ {error_text(e)}"), warn(self, "Operation failed", error_text(e))))

    # ----------------------------------------------------------- operations --
    def mkdir(self) -> None:
        if not require_session(self.ctx, self):
            return
        name, ok = QInputDialog.getText(self, "New folder", "Folder name:")
        name = name.strip()
        if ok and name:
            if "/" in name:
                warn(self, "Invalid name", "Folder name cannot contain '/'.")
                return
            path = posixpath.join(self.remote_path, name)
            self._op("Creating folder", lambda s: sftp_ops.make_dir(s, path))

    def rename(self) -> None:
        sel = self.selected_entries()
        if len(sel) != 1:
            warn(self, "Rename", "Select exactly one item to rename.")
            return
        e = sel[0]
        name, ok = QInputDialog.getText(self, "Rename", "New name:", QLineEdit.EchoMode.Normal, e.name)
        name = name.strip()
        if ok and name and name != e.name:
            if "/" in name:
                warn(self, "Invalid name", "Name cannot contain '/'.")
                return
            old, new = self._full(e), posixpath.join(self.remote_path, name)
            self._op("Renaming", lambda s: sftp_ops.rename(s, old, new))

    def delete(self) -> None:
        sel = self.selected_entries()
        if not sel:
            return
        names = "\n".join(f"• {e.name}{'/' if e.is_dir else ''}" for e in sel[:10])
        more = f"\n… and {len(sel) - 10} more" if len(sel) > 10 else ""
        if not confirm(self, "Delete from server", f"Permanently delete {len(sel)} item(s) from the VPS?\n\n{names}{more}\n\nThis cannot be undone.", yes="Delete"):
            return
        targets = [(self._full(e), e.is_dir) for e in sel]

        def work(s):
            for p, d in targets:
                sftp_ops.delete(s, p, d)

        self._op("Deleting", work)

    def permissions(self) -> None:
        sel = self.selected_entries()
        if len(sel) != 1:
            warn(self, "Permissions", "Select exactly one item.")
            return
        e = sel[0]
        dlg = PermissionsDialog(self, e.name, e.mode & 0o777, e.is_dir)
        if dlg.exec():
            mode, rec, path = dlg.result_mode(), dlg.recursive.isChecked(), self._full(e)
            self._op(f"Setting permissions to {mode:03o}", lambda s: sftp_ops.chmod(s, path, mode, rec))

    def edit(self) -> None:
        sel = self.selected_entries()
        if len(sel) != 1 or sel[0].is_dir:
            warn(self, "Edit", "Select a single file to edit.")
            return
        sess = require_session(self.ctx, self)
        if not sess:
            return
        path = self._full(sel[0])
        self.status.setText(f"Opening {path}…")

        def opened(text) -> None:
            self.status.setText("")

            def save(content: str, done) -> None:
                run_async(lambda: sess.write_text(path, content),
                          lambda _r: done(True, "Saved"), lambda e: done(False, error_text(e)))

            TextDialog(self, f"Edit – {path}", str(text), True, on_save=save).exec()

        run_async(lambda: sess.read_text(path), opened,
                  lambda e: (self.status.setText(f"✖ {error_text(e)}"), warn(self, "Cannot open file", error_text(e))))

    # ------------------------------------------------------------ transfers --
    def upload(self) -> None:
        sess = require_session(self.ctx, self)
        paths = self.local_selection()
        if not sess or not paths:
            if sess:
                warn(self, "Upload", "Select files or folders in the local pane first.")
            return
        dest = self.remote_path
        steps = []
        for p in paths:
            def run(ctx: StepContext, p=p) -> None:
                up, sk = sftp_ops.upload_path(ctx.session, p, dest, progress=ctx.progress, log=ctx.log,
                                              cancel=ctx.cancel_event, skip_unchanged=False)
                ctx.log(f"{os.path.basename(p)}: {up} file(s) uploaded")

            steps.append(Step(f"Upload {os.path.basename(p)} → {dest}", func=run))
        self._start_xfer(run_task(self.ctx, self, f"Upload to {dest}", steps, sess,
                                  lambda _t: self.load(self.remote_path), show_logs=False))

    def download(self) -> None:
        sess = require_session(self.ctx, self)
        sel = self.selected_entries()
        if not sess or not sel:
            if sess:
                warn(self, "Download", "Select files or folders in the remote pane first.")
            return
        dest = self.l_path.text()
        steps = []
        for e in sel:
            rp = self._full(e)

            def run(ctx: StepContext, rp=rp) -> None:
                n = sftp_ops.download_path(ctx.session, rp, dest, progress=ctx.progress, log=ctx.log,
                                           cancel=ctx.cancel_event)
                ctx.log(f"{posixpath.basename(rp)}: {n} file(s) downloaded")

            steps.append(Step(f"Download {e.name} → {dest}", func=run))
        self._start_xfer(run_task(self.ctx, self, f"Download to {dest}", steps, sess, None, show_logs=False))

    def _start_xfer(self, task: Task | None) -> None:
        self._xfer = task
        if task:
            self.progress.setValue(0)
            self.progress.setVisible(True)
            self.status.setText("Transfer started – details in Execution Logs.")

    def _xfer_progress(self, task: Task) -> None:
        if task is self._xfer:
            self.progress.setValue(task.progress)
            self.status.setText(task.current)

    def _xfer_done(self, task: Task) -> None:
        if task is self._xfer:
            self.progress.setVisible(False)
            self.status.setText(f"Transfer {task.status.lower()}.")
            self._xfer = None
