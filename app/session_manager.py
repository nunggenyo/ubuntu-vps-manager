from __future__ import annotations

from PySide6.QtCore import QObject, QTimer, Signal

from .ssh_client import SSHSession

CONNECTED, CONNECTING, DISCONNECTED = "connected", "connecting", "disconnected"


class SessionManager(QObject):
    """Tracks live SSH sessions and detects dropped connections."""

    changed = Signal(int)          # server id whose state changed
    connection_lost = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self._sessions: dict[int, SSHSession] = {}
        self._connecting: set[int] = set()
        self._timer = QTimer(self)
        self._timer.setInterval(10_000)
        self._timer.timeout.connect(self._heartbeat)
        self._timer.start()

    def state(self, server_id: int | None) -> str:
        if server_id is None:
            return DISCONNECTED
        if server_id in self._connecting:
            return CONNECTING
        s = self._sessions.get(server_id)
        return CONNECTED if s and s.is_active() else DISCONNECTED

    def get(self, server_id: int | None) -> SSHSession | None:
        if server_id is not None and self.state(server_id) == CONNECTED:
            return self._sessions[server_id]
        return None

    def connected_ids(self) -> list[int]:
        return [i for i in list(self._sessions) if self.state(i) == CONNECTED]

    def set_connecting(self, server_id: int, value: bool) -> None:
        (self._connecting.add if value else self._connecting.discard)(server_id)
        self.changed.emit(server_id)

    def add(self, server_id: int, session: SSHSession) -> None:
        old = self._sessions.pop(server_id, None)
        if old:
            old.close()
        self._sessions[server_id] = session
        self._connecting.discard(server_id)
        self.changed.emit(server_id)

    def remove(self, server_id: int) -> None:
        s = self._sessions.pop(server_id, None)
        if s:
            s.close()
        self._connecting.discard(server_id)
        self.changed.emit(server_id)

    def close_all(self) -> None:
        for sid in list(self._sessions):
            self.remove(sid)

    def _heartbeat(self) -> None:
        for sid, s in list(self._sessions.items()):
            if not s.is_active():
                self._sessions.pop(sid, None)
                s.close()
                self.connection_lost.emit(sid)
                self.changed.emit(sid)
