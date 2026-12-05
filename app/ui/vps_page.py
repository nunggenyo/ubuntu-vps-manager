from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from .. import security
from ..context import AppContext
from ..models import AUTH_KEY, AUTH_PASSWORD, Server
from . import theme
from .dialogs import CredentialPrompt, ServerDialog
from .widgets import PageHeader, button, confirm, info, label, warn

STATE_TEXT = {"connected": "● Connected", "connecting": "● Connecting…", "disconnected": "○ Disconnected"}


class VPSPage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(14)
        lay.addWidget(PageHeader("VPS Manager", "Manage your Ubuntu servers and SSH connections"))

        bar = QHBoxLayout()
        self.add_btn = button("＋ Add VPS", "primary", self.add)
        self.edit_btn = button("Edit", handler=self.edit)
        self.del_btn = button("Delete", "danger", self.delete)
        self.test_btn = button("Test Connection", handler=self.test)
        self.conn_btn = button("Connect", "primary", self.connect_selected)
        self.disc_btn = button("Disconnect", handler=self.disconnect_selected)
        for b in (self.add_btn, self.edit_btn, self.del_btn):
            bar.addWidget(b)
        bar.addStretch()
        for b in (self.test_btn, self.disc_btn, self.conn_btn):
            bar.addWidget(b)
        lay.addLayout(bar)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["Status", "Name", "Host", "Port", "User", "Authentication", "Credentials"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.doubleClicked.connect(lambda _i: self.connect_selected())
        lay.addWidget(self.table, 1)

        self.status_text = label("", "Muted", wrap=True)
        lay.addWidget(self.status_text)

        ctx.sessions.changed.connect(lambda _id: self.refresh())
        ctx.sessions.connection_lost.connect(self._lost)
        self.refresh()

    # ------------------------------------------------------------ helpers --
    def selected(self) -> Server | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        sid = self.table.item(rows[0].row(), 1).data(Qt.ItemDataRole.UserRole)
        return self.ctx.db.get_server(sid)

    def refresh(self) -> None:
        sel = self.selected()
        sel_id = sel.id if sel else None
        servers = self.ctx.db.list_servers()
        self.table.setRowCount(len(servers))
        for r, s in enumerate(servers):
            state = self.ctx.sessions.state(s.id)
            saved = security.has_saved_credentials(s.id) if s.id else False
            cells = [STATE_TEXT[state], s.name, s.host, str(s.port), s.username,
                     "SSH key" if s.auth_method == AUTH_KEY else "Password",
                     "🔒 Saved in keyring" if saved else "Not saved"]
            for c, text in enumerate(cells):
                it = QTableWidgetItem(text)
                if c == 1:
                    it.setData(Qt.ItemDataRole.UserRole, s.id)
                if c == 0:
                    key = {"connected": "ok", "connecting": "warn"}.get(state, "muted")
                    it.setForeground(theme.color(key))
                self.table.setItem(r, c, it)
            if s.id == sel_id:
                self.table.selectRow(r)
        self._update_buttons()

    def _update_buttons(self) -> None:
        s = self.selected()
        state = self.ctx.sessions.state(s.id) if s else "disconnected"
        for b in (self.edit_btn, self.del_btn, self.test_btn):
            b.setEnabled(s is not None)
        self.conn_btn.setEnabled(s is not None and state == "disconnected")
        self.disc_btn.setEnabled(s is not None and state == "connected")

    def _lost(self, sid: int) -> None:
        s = self.ctx.db.get_server(sid)
        self.status_text.setText(f"⚠ Connection to {s.name if s else 'server'} was lost.")

    # ------------------------------------------------------------ actions --
    def add(self) -> None:
        dlg = ServerDialog(self.ctx, self)
        if dlg.exec():
            self._save(dlg)

    def edit(self) -> None:
        s = self.selected()
        if not s:
            return
        dlg = ServerDialog(self.ctx, self, s)
        if dlg.exec():
            was_connected = self.ctx.sessions.state(s.id) == "connected"
            self._save(dlg)
            if was_connected:
                self.ctx.disconnect_server(s.id)
                info(self, "Reconnect required", "Connection settings changed – the session was closed. Press Connect to reconnect.")

    def _save(self, dlg: ServerDialog) -> None:
        server = dlg.build_server()
        sid = self.ctx.db.save_server(server)
        server.id = sid
        try:
            if dlg.remove_saved or not server.remember:
                security.delete_all_secrets(sid)
            if server.remember:
                c = dlg.form_credentials()
                if server.auth_method == AUTH_PASSWORD:
                    c.passphrase = ""
                for kind, value in ((security.KIND_PASSWORD, c.password), (security.KIND_PASSPHRASE, c.passphrase),
                                    (security.KIND_SUDO, c.sudo_password)):
                    if value:
                        security.save_secret(sid, kind, value)
        except RuntimeError as exc:
            warn(self, "Keyring unavailable", str(exc))
        self.refresh()

    def delete(self) -> None:
        s = self.selected()
        if not s or not confirm(self, "Delete VPS", f"Delete '{s.name}' and its saved credentials?\n"
                                "Deployment profiles using this server will need a new target.", yes="Delete"):
            return
        self.ctx.disconnect_server(s.id)
        security.delete_all_secrets(s.id)
        self.ctx.db.delete_server(s.id)
        self.refresh()

    def test(self) -> None:
        s = self.selected()
        if not s:
            return
        creds = self.ctx.load_credentials(s)
        if s.auth_method == AUTH_PASSWORD and not creds.password:
            ans = CredentialPrompt.ask(self, s, True)
            if ans is None:
                return
            creds = ans[0]
        self.test_btn.setEnabled(False)
        self.status_text.setText(f"Testing connection to {s.host}…")

        def done(ok: bool, msg: str) -> None:
            self.test_btn.setEnabled(True)
            self.status_text.setText(f"✔ {s.name}: connection successful – {msg}" if ok else f"✖ {s.name}: {msg}")

        self.ctx.test_connection(s, creds, done)

    def connect_selected(self) -> None:
        s = self.selected()
        if not s or self.ctx.sessions.state(s.id) != "disconnected":
            return
        self.status_text.setText(f"Connecting to {s.host}…")

        def done(ok: bool, msg: str) -> None:
            self.status_text.setText(f"✔ Connected to {s.name}" if ok else f"✖ {s.name}: {msg}")
            if not ok and msg and msg != "Cancelled":
                warn(self, "Connection failed", msg)

        self.ctx.connect_server(s, self, done)

    def disconnect_selected(self) -> None:
        s = self.selected()
        if s:
            self.ctx.disconnect_server(s.id)
            self.status_text.setText(f"Disconnected from {s.name}")
