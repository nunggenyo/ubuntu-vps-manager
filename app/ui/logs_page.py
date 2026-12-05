from __future__ import annotations

import os
import shlex
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QTextCharFormat
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QGroupBox, QHBoxLayout, QLineEdit, QListWidget,
                               QMessageBox, QPlainTextEdit, QProgressBar, QSplitter, QVBoxLayout, QWidget)

from ..context import AppContext
from ..security import redact
from ..workers import (STATUS_CANCELLED, STATUS_FAILED, STATUS_OK, STATUS_QUEUED, STATUS_RUNNING, Step, Task)
from . import theme
from .common import require_session
from .widgets import Badge, Card, PageHeader, button, confirm, label

_KIND = {STATUS_OK: "ok", STATUS_FAILED: "bad", STATUS_RUNNING: "info", STATUS_QUEUED: "idle", STATUS_CANCELLED: "warn"}
_ICON = {STATUS_OK: "✔", STATUS_FAILED: "✖", STATUS_RUNNING: "⏵", STATUS_QUEUED: "…", STATUS_CANCELLED: "⊘"}


# Arahan yang hampir pasti memerlukan input/skrin penuh dan akan gagal tanpa terminal (PTY).
_INTERACTIVE = {"nano", "vim", "vi", "less", "more", "top", "htop", "passwd", "su", "visudo", "tmux", "screen",
                "mysql", "psql", "ssh", "python", "python3", "node"}
_APT_CHANGING = {"install", "upgrade", "dist-upgrade", "full-upgrade", "remove", "purge"}


def _needs_tty(cmd: str) -> bool:
    """Heuristik ringkas: adakah arahan ini akan bertanya sesuatu / perlukan skrin penuh?"""
    try:
        parts = shlex.split(cmd)
    except ValueError:
        parts = cmd.split()
    while parts and parts[0] in ("sudo", "exec", "time"):
        wrapper = parts.pop(0)
        while wrapper == "sudo" and parts and parts[0].startswith("-"):  # langkau pilihan sudo (-n, -u user, ...)
            flag = parts.pop(0)
            if flag in ("-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-U") and parts:
                parts.pop(0)
    if not parts:
        return False
    first, rest = os.path.basename(parts[0]), parts[1:]
    if first == "ssh-keygen":  # tanpa -f dan -N ia akan bertanya lokasi fail dan frasa laluan
        return not ("-f" in rest and "-N" in rest)
    if first in ("apt", "apt-get"):
        has_y = "--yes" in rest or "--assume-yes" in rest or any(
            a.startswith("-") and not a.startswith("--") and ("y" in a or "qq" in a) for a in rest)
        return any(a in _APT_CHANGING for a in rest) and not has_y
    return first in _INTERACTIVE


def _console() -> QPlainTextEdit:
    c = QPlainTextEdit()
    c.setObjectName("Console")
    c.setReadOnly(True)
    c.setMaximumBlockCount(30000)
    c.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
    return c


class LogsPage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self.entries: list[Task] = []
        self.current: Task | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)
        lay.addWidget(PageHeader("Execution Logs", "Background operations with live output – credentials are always masked"))

        # current operation
        card = Card()
        top = QHBoxLayout()
        self.op_label = label("No operation running", "SectionTitle")
        self.badge = Badge("Idle", "idle")
        self.cancel_btn = button("Cancel", "danger", self.cancel)
        self.cancel_btn.setEnabled(False)
        top.addWidget(self.op_label, 1)
        top.addWidget(self.badge)
        top.addWidget(self.cancel_btn)
        card.body.addLayout(top)
        self.step_label = label("", "Muted")
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        card.body.addWidget(self.step_label)
        card.body.addWidget(self.bar)
        lay.addWidget(card)

        split = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.addWidget(label("History", "SectionTitle"))
        self.hist = QListWidget()
        self.hist.currentRowChanged.connect(self._select_row)
        ll.addWidget(self.hist, 1)
        hb = QHBoxLayout()
        hb.addWidget(button("Clear history", handler=self.clear_history))
        hb.addStretch()
        ll.addLayout(hb)
        split.addWidget(left)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        head = QHBoxLayout()
        head.addWidget(label("Standard output", "SectionTitle"))
        head.addStretch()
        head.addWidget(button("Export…", handler=self.export))
        rl.addLayout(head)
        self.out = _console()
        rl.addWidget(self.out, 3)
        rl.addWidget(label("Error output", "SectionTitle"))
        self.err = _console()
        rl.addWidget(self.err, 2)
        split.addWidget(right)
        split.setSizes([260, 760])
        lay.addWidget(split, 1)

        # advanced command interface
        self.adv = QGroupBox("Advanced – custom command (optional)")
        al = QHBoxLayout(self.adv)
        self.cmd = QLineEdit()
        self.cmd.setPlaceholderText("e.g. df -h   (never type passwords here – use the stored credentials)")
        self.cmd.returnPressed.connect(self.run_custom)
        self.sudo = QCheckBox("sudo")
        al.addWidget(self.cmd, 1)
        al.addWidget(self.sudo)
        al.addWidget(button("Run", "primary", self.run_custom))
        al.addWidget(button("⌨ Terminal", handler=lambda: self.ctx.navigate.emit("terminal"),
                            tip="Untuk arahan yang bertanya (ssh-keygen, sudo, passwd) atau skrin penuh (nano, htop)"))
        lay.addWidget(self.adv)
        self.apply_settings()

        t = ctx.tasks
        t.task_added.connect(self._added)
        t.task_started.connect(self._update_row)
        t.task_output.connect(self._output)
        t.task_progress.connect(self._progress)
        t.task_finished.connect(self._finished)
        self._load_history()

    # -------------------------------------------------------------- history --
    def apply_settings(self) -> None:
        self.adv.setVisible(self.ctx.db.get_setting("advanced_commands", "1") == "1")

    def _load_history(self) -> None:
        for r in self.ctx.db.list_logs(50):
            t = Task(name=r["operation"], server_name=r["server_name"] or "", steps=[], status=r["status"])
            t.stdout = (r["stdout"] or "").splitlines()
            t.stderr = (r["stderr"] or "").splitlines()
            t.started = datetime.fromisoformat(r["started_at"]) if r["started_at"] else None
            t.progress = 100 if t.status == STATUS_OK else 0
            self.entries.append(t)
        self._rebuild_list()

    def _rebuild_list(self) -> None:
        self.hist.blockSignals(True)
        self.hist.clear()
        for t in self.entries:
            self.hist.addItem(self._row_text(t))
        self.hist.blockSignals(False)
        if self.current in self.entries:
            self.hist.setCurrentRow(self.entries.index(self.current))

    @staticmethod
    def _row_text(t: Task) -> str:
        when = t.started.strftime("%d %b %H:%M") if t.started else "queued"
        return f"{_ICON.get(t.status, '')} {t.name}\n    {t.server_name} · {when}"

    def _row_of(self, t: Task) -> int:
        return self.entries.index(t) if t in self.entries else -1

    def _update_row(self, t: Task) -> None:
        r = self._row_of(t)
        if r >= 0:
            self.hist.item(r).setText(self._row_text(t))
        if t is self.current:
            self._show_header(t)

    def _select_row(self, row: int) -> None:
        if 0 <= row < len(self.entries):
            self._show(self.entries[row])

    # --------------------------------------------------------------- display --
    def _show(self, t: Task) -> None:
        self.current = t
        self.out.setPlainText("\n".join(t.stdout))
        self.err.setPlainText("\n".join(t.stderr))
        self._show_header(t)

    def _show_header(self, t: Task) -> None:
        self.op_label.setText(t.name)
        self.badge.set(t.status, _KIND.get(t.status, "idle"))
        self.bar.setValue(t.progress)
        self.step_label.setText(t.current if not t.done else f"{t.status} · {t.server_name}")
        self.cancel_btn.setEnabled(not t.done and t in self.ctx.tasks.tasks)

    def _append(self, console: QPlainTextEdit, line: str, color: QColor | None = None) -> None:
        sb = console.verticalScrollBar()
        stick = sb.value() >= sb.maximum() - 4
        fmt = QTextCharFormat()
        if color:
            fmt.setForeground(color)
        cur = console.textCursor()
        cur.movePosition(cur.MoveOperation.End)
        cur.insertText(line + "\n", fmt)
        if stick:
            sb.setValue(sb.maximum())

    def _added(self, t: Task) -> None:
        self.entries.insert(0, t)
        self.current = t
        self._rebuild_list()
        self._show(t)

    def _output(self, t: Task, kind: str, line: str) -> None:
        if t is not self.current:
            return
        if kind == "out":
            self._append(self.out, line, theme.color("accent") if line.startswith("━━") else None)
        else:
            self._append(self.err, line, theme.color("bad"))

    def _progress(self, t: Task) -> None:
        if t is self.current:
            self.bar.setValue(t.progress)
            self.step_label.setText(t.current)

    def _finished(self, t: Task) -> None:
        self._update_row(t)
        if t is self.current:
            self.err.setPlainText("\n".join(t.stderr))

    # --------------------------------------------------------------- actions --
    def cancel(self) -> None:
        if self.current and not self.current.done:
            if confirm(self, "Cancel operation", f"Cancel '{self.current.name}'?", yes="Cancel operation"):
                self.ctx.tasks.cancel(self.current)

    def clear_history(self) -> None:
        if not confirm(self, "Clear history", "Remove all stored execution logs?", yes="Clear"):
            return
        self.ctx.db.clear_logs()
        self.entries = [t for t in self.entries if not t.done]
        if self.current not in self.entries:
            self.current = None
            self.out.clear()
            self.err.clear()
        self._rebuild_list()

    def export(self) -> None:
        if not self.current:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export log", f"{self.current.name}.log", "Log files (*.log *.txt)")
        if path:
            with open(path, "w", encoding="utf-8") as fh:  # output is already redacted
                fh.write(f"# {self.current.name} – {self.current.server_name} – {self.current.status}\n\n")
                fh.write("## STDOUT\n" + "\n".join(self.current.stdout) + "\n\n## STDERR\n" + "\n".join(self.current.stderr) + "\n")

    def run_custom(self) -> None:
        cmd = self.cmd.text().strip()
        if not cmd:
            return
        sess = require_session(self.ctx, self)
        if not sess:
            return
        if _needs_tty(cmd):
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Question)
            box.setWindowTitle("Perlu terminal interaktif")
            box.setText("Arahan ini kemungkinan besar bertanya sesuatu atau memerlukan skrin penuh. Di sini tiada "
                        "terminal, jadi ia akan gagal serta-merta.\n\nBuka dalam tab Terminal?")
            b_term = box.addButton("Buka dalam Terminal", QMessageBox.ButtonRole.AcceptRole)
            b_run = box.addButton("Jalankan juga", QMessageBox.ButtonRole.ActionRole)
            box.addButton("Batal", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(b_term)
            box.exec()
            chosen = box.clickedButton()
            if chosen is b_term:
                full = cmd if (not self.sudo.isChecked() or cmd.startswith("sudo ")) else "sudo " + cmd
                self.ctx.terminal_command.emit(full)
                self.ctx.navigate.emit("terminal")
                self.cmd.clear()
                return
            if chosen is not b_run:
                return
        self.ctx.tasks.submit(redact(f"Custom: {cmd[:60]}"), sess, [Step("Run command", cmd, sudo=self.sudo.isChecked())])
        self.cmd.clear()
