"""Shared application context and the connect / credential flow."""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QWidget

from . import security
from .database import Database
from .models import AUTH_PASSWORD, Credentials, Server
from .session_manager import SessionManager
from .ssh_client import NeedPassphrase, SSHSession
from .workers import TaskManager, error_text, run_async

ConnectCb = Callable[[bool, str], None]


class AppContext(QObject):
    active_changed = Signal(object)  # Optional[int]
    navigate = Signal(str)           # page key, e.g. "logs"
    terminal_command = Signal(str)   # arahan untuk dijalankan dalam halaman Terminal
    settings_changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.db = Database()
        self.sessions = SessionManager()
        self.tasks = TaskManager(self.db)
        self._active: int | None = None
        self.sessions.changed.connect(self._on_state)

    # ------------------------------------------------------------- active --
    @property
    def active_id(self) -> int | None:
        return self._active

    def set_active(self, server_id: int | None) -> None:
        if server_id != self._active:
            self._active = server_id
            self.active_changed.emit(server_id)

    def active_server(self) -> Server | None:
        return self.db.get_server(self._active)

    def active_session(self) -> SSHSession | None:
        return self.sessions.get(self._active)

    def session_for(self, server_id: int | None) -> SSHSession | None:
        return self.sessions.get(server_id)

    def _on_state(self, server_id: int) -> None:
        connected = self.sessions.connected_ids()
        if self._active is None or self.sessions.state(self._active) != "connected":
            self.set_active(connected[0] if connected else self._active)
        elif server_id == self._active:
            self.active_changed.emit(self._active)

    # -------------------------------------------------------- credentials --
    def load_credentials(self, server: Server) -> Credentials:
        sid = server.id
        assert sid is not None
        return Credentials(
            password=security.get_secret(sid, security.KIND_PASSWORD) or "",
            passphrase=security.get_secret(sid, security.KIND_PASSPHRASE) or "",
            sudo_password=security.get_secret(sid, security.KIND_SUDO) or "",
        )

    def store_credentials(self, server: Server, creds: Credentials) -> None:
        assert server.id is not None
        security.save_secret(server.id, security.KIND_PASSWORD, creds.password)
        security.save_secret(server.id, security.KIND_PASSPHRASE, creds.passphrase)
        security.save_secret(server.id, security.KIND_SUDO, creds.sudo_password)

    # ------------------------------------------------------------ connect --
    def connect_server(self, server: Server, parent: QWidget | None = None,
                       on_done: ConnectCb | None = None) -> None:
        from .ui.dialogs import CredentialPrompt  # local import: avoids a cycle

        assert server.id is not None
        if self.sessions.state(server.id) != "disconnected":
            if on_done:
                on_done(self.sessions.state(server.id) == "connected", "")
            return
        creds = self.load_credentials(server)
        remember = server.remember
        if server.auth_method == AUTH_PASSWORD and not creds.password:
            answer = CredentialPrompt.ask(parent, server, need_password=True)
            if answer is None:
                if on_done:
                    on_done(False, "Cancelled")
                return
            creds, remember = answer
        self._attempt(server, creds, remember, parent, on_done)

    def _attempt(self, server: Server, creds: Credentials, remember: bool,
                 parent: QWidget | None, on_done: ConnectCb | None) -> None:
        from .ui.dialogs import CredentialPrompt

        sid = server.id
        assert sid is not None
        session = SSHSession(server, creds)
        self.sessions.set_connecting(sid, True)

        def ok(_r: object) -> None:
            if remember:
                try:
                    self.store_credentials(server, creds)
                except RuntimeError:
                    pass
            self.sessions.add(sid, session)
            self.set_active(sid)
            if on_done:
                on_done(True, "")

        def fail(exc: Exception) -> None:
            self.sessions.set_connecting(sid, False)
            if isinstance(exc, NeedPassphrase):
                answer = CredentialPrompt.ask(parent, server, need_password=False)
                if answer is not None:
                    new_creds, rem = answer
                    new_creds.sudo_password = new_creds.sudo_password or creds.sudo_password
                    self._attempt(server, new_creds, rem, parent, on_done)
                    return
                if on_done:
                    on_done(False, "Cancelled")
                return
            if on_done:
                on_done(False, error_text(exc))

        run_async(lambda: session.connect(), ok, fail)

    def disconnect_server(self, server_id: int) -> None:
        self.sessions.remove(server_id)

    def test_connection(self, server: Server, creds: Credentials, on_done: ConnectCb) -> None:
        """Connect with the supplied credentials, report, then close."""

        def work() -> str:
            s = SSHSession(server, creds)
            s.connect()
            try:
                res = s.run("lsb_release -ds 2>/dev/null || . /etc/os-release && echo $PRETTY_NAME", timeout=15)
                return res.stdout.strip().splitlines()[0] if res.stdout.strip() else "connected"
            finally:
                s.close()

        run_async(work, lambda r: on_done(True, str(r)), lambda e: on_done(False, error_text(e)))

    def shutdown(self) -> None:
        self.sessions.close_all()
