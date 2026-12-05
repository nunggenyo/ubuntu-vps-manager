from __future__ import annotations

import json

from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QHBoxLayout, QHeaderView, QLineEdit, QTabWidget,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ..context import AppContext
from ..services.system_info import human_bytes, human_uptime
from ..ssh_client import q
from ..workers import Step, error_text, run_async
from . import theme
from .common import require_session, run_task
from .dialogs import TextDialog
from .widgets import PageHeader, button, confirm, label, warn

_LIST_CMD = ("systemctl list-units --type=service --all --no-legend --plain --no-pager 2>/dev/null; "
             "echo '##FILES'; systemctl list-unit-files --type=service --no-legend --no-pager 2>/dev/null")
PROTECTED = {"ssh", "sshd", "networking", "systemd-networkd", "NetworkManager"}


def parse_systemd(out: str) -> list[dict]:
    units: dict[str, dict] = {}
    files: dict[str, str] = {}
    in_files = False
    for line in out.splitlines():
        if line.startswith("##FILES"):
            in_files = True
            continue
        parts = line.split(None, 4) if not in_files else line.split()
        if not parts:
            continue
        name = parts[0]
        if not name.endswith(".service") or "@" in name:
            continue
        short = name[:-8]
        if in_files:
            files[short] = parts[1] if len(parts) > 1 else ""
        elif len(parts) >= 4:
            units[short] = {"name": short, "load": parts[1], "active": parts[2], "sub": parts[3],
                            "desc": parts[4] if len(parts) > 4 else ""}
    for short, state in files.items():
        units.setdefault(short, {"name": short, "load": "loaded", "active": "inactive", "sub": "dead", "desc": ""})
    for short, u in units.items():
        u["enabled"] = files.get(short, "static")
    return sorted(units.values(), key=lambda u: (u["active"] != "active", u["name"]))


def parse_pm2(out: str) -> list[dict]:
    lines = out.splitlines()
    for i, ln in enumerate(lines):
        if ln.startswith("[{") or ln.strip() == "[]":
            try:
                data = json.loads("\n".join(lines[i:]))
            except json.JSONDecodeError:
                continue
            res = []
            for p in data:
                env = p.get("pm2_env", {})
                res.append({"name": p.get("name", "?"), "id": p.get("pm_id"), "status": env.get("status", "?"),
                            "cpu": (p.get("monit") or {}).get("cpu", 0), "mem": (p.get("monit") or {}).get("memory", 0),
                            "restarts": env.get("restart_time", 0), "uptime_ms": env.get("pm_uptime")})
            return res
    return []


def _table(headers: list[str]) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    t.verticalHeader().setVisible(False)
    t.setAlternatingRowColors(True)
    t.setShowGrid(False)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    return t


class ServicesPage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self.units: list[dict] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)
        lay.addWidget(PageHeader("Service Manager", "Control systemd services and PM2 processes without a terminal"))
        self.status = label("", "Muted", True)
        tabs = QTabWidget()
        tabs.addTab(self._build_systemd(), "systemd services")
        tabs.addTab(self._build_pm2(), "PM2 processes")
        lay.addWidget(tabs, 1)
        lay.addWidget(self.status)
        ctx.active_changed.connect(lambda _s: self._reload_all())

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        if self.ctx.active_session() and not self.units:
            self._reload_all()

    def _reload_all(self) -> None:
        if not self.isVisible():
            self.units = []
            return
        self.load_systemd()
        self.load_pm2()

    # ------------------------------------------------------------ systemd --
    def _build_systemd(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search services…")
        self.search.textChanged.connect(self._fill_systemd)
        self.only_running = QCheckBox("Running only")
        self.only_running.setChecked(True)
        self.only_running.toggled.connect(self._fill_systemd)
        row.addWidget(self.search, 1)
        row.addWidget(self.only_running)
        row.addWidget(button("⟳ Refresh", handler=self.load_systemd))
        lay.addLayout(row)
        self.s_table = _table(["Service", "State", "Sub-state", "Boot", "Description"])
        self.s_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.s_table, 1)
        acts = QHBoxLayout()
        for text, act, kind in (("▶ Start", "start", "primary"), ("■ Stop", "stop", "danger"), ("↻ Restart", "restart", "secondary"),
                                ("Enable", "enable", "secondary"), ("Disable", "disable", "secondary")):
            acts.addWidget(button(text, kind, lambda a=act: self.systemd_action(a)))
        acts.addStretch()
        acts.addWidget(button("📜 View logs", handler=self.systemd_logs))
        lay.addLayout(acts)
        return w

    def _sel_unit(self) -> str | None:
        rows = self.s_table.selectionModel().selectedRows()
        return self.s_table.item(rows[0].row(), 0).text() if rows else None

    def load_systemd(self) -> None:
        sess = self.ctx.active_session()
        if not sess:
            self.s_table.setRowCount(0)
            self.status.setText("Not connected – connect to a VPS in VPS Manager.")
            return
        self.status.setText("Loading services…")

        def ok(res) -> None:
            self.units = parse_systemd(res.stdout)
            self.status.setText(f"{len(self.units)} services found")
            self._fill_systemd()

        run_async(lambda: sess.run(_LIST_CMD, timeout=40), ok, lambda e: self.status.setText(f"✖ {error_text(e)}"))

    def _fill_systemd(self, *_a) -> None:
        text = self.search.text().strip().lower()
        sel = self._sel_unit()
        rows = [u for u in self.units if (not self.only_running.isChecked() or u["active"] == "active")
                and (not text or text in u["name"].lower() or text in u["desc"].lower())]
        self.s_table.setRowCount(len(rows))
        for r, u in enumerate(rows):
            vals = [u["name"], u["active"], u["sub"], u["enabled"], u["desc"]]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c == 1:
                    it.setForeground(theme.color("ok") if v == "active" else theme.color("bad") if v == "failed" else theme.color("muted"))
                self.s_table.setItem(r, c, it)
            if u["name"] == sel:
                self.s_table.selectRow(r)

    def systemd_action(self, action: str) -> None:
        unit = self._sel_unit()
        if not unit:
            warn(self, "Service Manager", "Select a service first.")
            return
        if action in ("stop", "disable", "restart") and unit in PROTECTED:
            if not confirm(self, "Critical service", f"'{unit}' keeps you connected to the server. "
                           f"Using '{action}' may lock you out.\n\nContinue anyway?"):
                return
        elif action == "stop" and not confirm(self, "Stop service", f"Stop '{unit}'?", danger=False, yes="Stop"):
            return
        sess = require_session(self.ctx, self)
        if not sess:
            return
        steps = [Step(f"{action.capitalize()} {unit}", f"systemctl {action} {q(unit)}", sudo=True),
                 Step("Status", f"systemctl --no-pager --lines=5 status {q(unit)} || true", sudo=True, ignore_error=True)]
        run_task(self.ctx, self, f"systemctl {action} {unit}", steps, sess, lambda _t: self.load_systemd(), show_logs=False)
        self.status.setText(f"Running '{action}' on {unit}… (details in Execution Logs)")

    def systemd_logs(self) -> None:
        unit = self._sel_unit()
        sess = require_session(self.ctx, self)
        if not unit or not sess:
            if sess:
                warn(self, "Service Manager", "Select a service first.")
            return
        dlg: TextDialog

        def refresh(setter) -> None:
            run_async(lambda: sess.run(f"journalctl -u {q(unit)} -n 400 --no-pager", sudo=True, timeout=40),
                      lambda r: setter((r.stdout or "") + (("\n" + r.stderr) if r.stderr else "")),
                      lambda e: setter(f"Error: {error_text(e)}"))

        dlg = TextDialog(self, f"Logs – {unit}", "Loading…", False, on_refresh=refresh)
        dlg.refresh()
        dlg.exec()

    # ---------------------------------------------------------------- PM2 --
    def _build_pm2(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        row = QHBoxLayout()
        row.addWidget(label("Processes managed by PM2 for the connected user", "Muted"), 1)
        row.addWidget(button("⟳ Refresh", handler=self.load_pm2))
        lay.addLayout(row)
        self.p_table = _table(["Name", "ID", "Status", "CPU", "Memory", "Restarts", "Uptime"])
        lay.addWidget(self.p_table, 1)
        self.pm2_note = label("", "Muted", True)
        lay.addWidget(self.pm2_note)
        acts = QHBoxLayout()
        for text, act, kind in (("▶ Start", "start", "primary"), ("■ Stop", "stop", "danger"), ("↻ Restart", "restart", "secondary")):
            acts.addWidget(button(text, kind, lambda a=act: self.pm2_action(a)))
        acts.addWidget(button("Delete", "danger", lambda: self.pm2_action("delete")))
        acts.addWidget(button("Save list", handler=lambda: self.pm2_action("save")))
        acts.addStretch()
        acts.addWidget(button("📜 View logs", handler=self.pm2_logs))
        lay.addLayout(acts)
        return w

    def _sel_pm2(self) -> str | None:
        rows = self.p_table.selectionModel().selectedRows()
        return self.p_table.item(rows[0].row(), 0).text() if rows else None

    def load_pm2(self) -> None:
        sess = self.ctx.active_session()
        if not sess:
            self.p_table.setRowCount(0)
            return

        def ok(res) -> None:
            if res.code != 0 and "not found" in (res.stderr + res.stdout):
                self.pm2_note.setText("PM2 is not installed on this server. Use Dashboard → Install PM2.")
                self.p_table.setRowCount(0)
                return
            procs = parse_pm2(res.stdout)
            self.pm2_note.setText("" if procs else "No PM2 processes are running.")
            self.p_table.setRowCount(len(procs))
            import time
            for r, p in enumerate(procs):
                up = human_uptime(time.time() - p["uptime_ms"] / 1000) if p["uptime_ms"] and p["status"] == "online" else "-"
                vals = [p["name"], str(p["id"]), p["status"], f"{p['cpu']}%", human_bytes(p["mem"]), str(p["restarts"]), up]
                for c, v in enumerate(vals):
                    it = QTableWidgetItem(v)
                    if c == 2:
                        it.setForeground(theme.color("ok") if v == "online" else theme.color("bad") if v == "errored" else theme.color("muted"))
                    self.p_table.setItem(r, c, it)

        run_async(lambda: sess.run("pm2 jlist", timeout=40), ok, lambda e: self.pm2_note.setText(f"✖ {error_text(e)}"))

    def pm2_action(self, action: str) -> None:
        name = self._sel_pm2() if action != "save" else "-"
        if not name:
            warn(self, "Service Manager", "Select a PM2 process first.")
            return
        if action == "delete" and not confirm(self, "Delete PM2 process", f"Remove '{name}' from PM2?", yes="Delete"):
            return
        sess = require_session(self.ctx, self)
        if not sess:
            return
        cmd = "pm2 save" if action == "save" else f"pm2 {action} {q(name)}"
        run_task(self.ctx, self, f"{cmd}", [Step(f"pm2 {action}", cmd)], sess, lambda _t: self.load_pm2(), show_logs=False)
        self.pm2_note.setText(f"Running '{cmd}'… (details in Execution Logs)")

    def pm2_logs(self) -> None:
        name = self._sel_pm2()
        sess = require_session(self.ctx, self)
        if not name or not sess:
            if sess:
                warn(self, "Service Manager", "Select a PM2 process first.")
            return

        def refresh(setter) -> None:
            run_async(lambda: sess.run(f"pm2 logs {q(name)} --lines 300 --nostream", timeout=40),
                      lambda r: setter((r.stdout or "") + (("\n" + r.stderr) if r.stderr else "")),
                      lambda e: setter(f"Error: {error_text(e)}"))

        dlg = TextDialog(self, f"PM2 logs – {name}", "Loading…", False, on_refresh=refresh)
        dlg.refresh()
        dlg.exec()
