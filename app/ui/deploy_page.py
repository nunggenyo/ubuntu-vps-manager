from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QGridLayout, QHBoxLayout, QHeaderView, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from ..context import AppContext
from ..models import DeploymentProfile
from ..services import deploy
from ..workers import STATUS_OK, Task
from .dialogs import ProfileDialog
from .widgets import Card, PageHeader, button, confirm, label, warn


class DeployPage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(14)
        lay.addWidget(PageHeader("Deployment", "Save a deployment profile once – next time select it and click Deploy"))

        bar = QHBoxLayout()
        bar.addWidget(button("＋ New Profile", "primary", self.new))
        self.edit_btn = button("Edit", handler=self.edit)
        self.dup_btn = button("Duplicate", handler=self.duplicate)
        self.del_btn = button("Delete", "danger", self.delete)
        for b in (self.edit_btn, self.dup_btn, self.del_btn):
            bar.addWidget(b)
        bar.addStretch()
        self.deploy_btn = button("🚀  Deploy", "primary", self.deploy)
        self.deploy_btn.setMinimumWidth(140)
        bar.addWidget(self.deploy_btn)
        lay.addLayout(bar)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["Profile", "VPS", "Application", "Method", "Domain", "Remote directory", "Last deployed"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._selected_changed)
        self.table.doubleClicked.connect(lambda _i: self.deploy())
        lay.addWidget(self.table, 1)

        self.detail = Card("Profile details")
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(18)
        self.detail.body.addLayout(self.grid)
        lay.addWidget(self.detail)
        self.running: Task | None = None
        self.refresh()

    # ------------------------------------------------------------- helpers --
    def selected(self) -> DeploymentProfile | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        return self.ctx.db.get_profile(self.table.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole))

    def refresh(self) -> None:
        sel = self.selected()
        profiles = self.ctx.db.list_profiles()
        servers = {s.id: s.name for s in self.ctx.db.list_servers()}
        self.table.setRowCount(len(profiles))
        for r, p in enumerate(profiles):
            vals = [p.name, servers.get(p.server_id, "⚠ not set"), p.app_type, p.method, p.domain or "-",
                    p.remote_dir, self.ctx.db.last_deployed(p.id) or "never"]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c == 0:
                    it.setData(Qt.ItemDataRole.UserRole, p.id)
                self.table.setItem(r, c, it)
            if sel and p.id == sel.id:
                self.table.selectRow(r)
        self._selected_changed()

    def _selected_changed(self) -> None:
        p = self.selected()
        for b in (self.edit_btn, self.dup_btn, self.del_btn, self.deploy_btn):
            b.setEnabled(p is not None and (b is not self.deploy_btn or self.running is None))
        while self.grid.count():
            w = self.grid.takeAt(0).widget()
            if w:
                w.deleteLater()
        if not p:
            self.grid.addWidget(label("Select a profile to see its configuration.", "Muted"), 0, 0)
            return
        server = self.ctx.db.get_server(p.server_id)
        rows = [("Target VPS", server.label if server else "—"),
                ("Local directory" if p.method == "SFTP Upload" else "Git repository",
                 p.local_dir if p.method == "SFTP Upload" else f"{p.options.get('git_url', '')} ({p.options.get('git_branch', 'main')})"),
                ("Remote directory", p.remote_dir), ("Domain", p.domain or "—"),
                ("Application", p.app_type), ("Method", p.method)]
        if p.app_type in ("Node.js", "Python", "Django", "Flask"):
            rows.append(("Port", str(p.options.get("port", ""))))
        if p.options.get("ssl"):
            rows.append(("SSL", f"Let's Encrypt ({p.options.get('ssl_email')})"))
        for i, (k, v) in enumerate(rows):
            self.grid.addWidget(label(k, "Muted"), i, 0)
            lb = label(v, wrap=True)
            lb.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.grid.addWidget(lb, i, 1)
        self.grid.setColumnStretch(1, 1)

    # ------------------------------------------------------------- actions --
    def new(self) -> None:
        if not self.ctx.db.list_servers():
            warn(self, "No VPS configured", "Add a VPS in VPS Manager before creating a deployment profile.")
            return
        self._edit(None)

    def edit(self) -> None:
        p = self.selected()
        if p:
            self._edit(p)

    def _edit(self, p: DeploymentProfile | None) -> None:
        dlg = ProfileDialog(self.ctx, self, p)
        if dlg.exec():
            prof = dlg.result_profile()
            try:
                self.ctx.db.save_profile(prof)
            except Exception as exc:  # unique name violation etc.
                warn(self, "Could not save profile", f"A profile named '{prof.name}' may already exist.\n\n{exc}")
                return
            self.refresh()

    def duplicate(self) -> None:
        p = self.selected()
        if not p:
            return
        copy = DeploymentProfile(name=f"{p.name} (copy)", server_id=p.server_id, local_dir=p.local_dir,
                                 remote_dir=p.remote_dir, domain=p.domain, app_type=p.app_type,
                                 method=p.method, options=dict(p.options))
        self._edit(copy)

    def delete(self) -> None:
        p = self.selected()
        if p and confirm(self, "Delete profile", f"Delete deployment profile '{p.name}'?\n(The deployed site on the server is not touched.)", yes="Delete"):
            self.ctx.db.delete_profile(p.id)
            self.refresh()

    def deploy(self) -> None:
        p = self.selected()
        if not p or self.running:
            return
        problems = deploy.validate(p)
        if problems:
            warn(self, "Profile needs attention", "\n".join(f"• {x}" for x in problems))
            return
        server = self.ctx.db.get_server(p.server_id)
        if not server:
            warn(self, "No target VPS", "The target VPS of this profile no longer exists. Edit the profile and choose another.")
            return
        if not confirm(self, "Deploy", f"Deploy '{p.name}' ({p.app_type}) to {server.name}?\n\n"
                       f"Remote directory: {p.remote_dir}\nDomain: {p.domain or '—'}", danger=False, yes="Deploy"):
            return

        def connected(ok: bool, msg: str) -> None:
            if not ok:
                if msg != "Cancelled":
                    warn(self, "Connection failed", msg)
                return
            sess = self.ctx.session_for(server.id)
            if sess is None:
                return
            steps = deploy.build_steps(p, server)

            def done(task: Task) -> None:
                self.running = None
                if task.status == STATUS_OK:
                    self.ctx.db.mark_deployed(p.id)
                self.refresh()

            self.running = self.ctx.tasks.submit(f"Deploy {p.name} → {server.name}", sess, steps, done)
            self._selected_changed()
            self.ctx.navigate.emit("logs")

        self.ctx.connect_server(server, self, connected)
