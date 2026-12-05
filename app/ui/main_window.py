from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (QApplication, QButtonGroup, QComboBox, QFrame, QHBoxLayout, QMainWindow,
                               QPushButton, QStackedWidget, QVBoxLayout, QWidget)

from ..config import APP_NAME, APP_VERSION
from ..context import AppContext
from . import theme
from .dashboard_page import DashboardPage
from .deploy_page import DeployPage
from .files_page import FilesPage
from .logs_page import LogsPage
from .nginx_page import NginxPage
from .services_page import ServicesPage
from .settings_page import SettingsPage
from .terminal_page import TerminalPage
from .vps_page import VPSPage
from .widgets import Badge, StatusDot, confirm, label

NAV = [("dashboard", "▦   Dashboard"), ("vps", "🖥   VPS Manager"), ("files", "📁   File Manager"),
       ("deploy", "🚀   Deployment"), ("services", "⚙   Service Manager"), ("nginx", "🌐   Nginx Manager"),
       ("terminal", "⌨   Terminal"), ("logs", "📜   Execution Logs"), ("settings", "🛠   Settings")]


class MainWindow(QMainWindow):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.setWindowTitle(APP_NAME)
        self.resize(1360, 840)
        self.setMinimumSize(1050, 650)

        root = QWidget()
        self.setCentralWidget(root)
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)

        # sidebar --------------------------------------------------------------
        side = QFrame()
        side.setObjectName("Sidebar")
        side.setFixedWidth(220)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(12, 16, 12, 12)
        sl.setSpacing(4)
        sl.addWidget(label("☁  Ubuntu VPS\n    Manager", "Brand"))
        sl.addSpacing(14)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[str, QPushButton] = {}
        for key, text in NAV:
            b = QPushButton(text)
            b.setObjectName("NavButton")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, k=key: self.goto(k))
            self.group.addButton(b)
            self.buttons[key] = b
            sl.addWidget(b)
        sl.addStretch()
        sl.addWidget(label(f"v{APP_VERSION}", "Muted"))
        h.addWidget(side)

        # content --------------------------------------------------------------
        col = QVBoxLayout()
        col.setSpacing(0)
        top = QFrame()
        top.setObjectName("TopBar")
        tl = QHBoxLayout(top)
        tl.setContentsMargins(20, 8, 20, 8)
        tl.addWidget(label("Active VPS", "Muted"))
        self.dot = StatusDot()
        tl.addWidget(self.dot)
        self.active_combo = QComboBox()
        self.active_combo.setMinimumWidth(260)
        self.active_combo.activated.connect(self._combo_changed)
        tl.addWidget(self.active_combo)
        tl.addStretch()
        self.task_badge = Badge("No running tasks", "idle")
        tl.addWidget(self.task_badge)
        col.addWidget(top)

        self.stack = QStackedWidget()
        self.pages: dict[str, QWidget] = {
            "dashboard": DashboardPage(ctx), "vps": VPSPage(ctx), "files": FilesPage(ctx),
            "deploy": DeployPage(ctx), "services": ServicesPage(ctx), "nginx": NginxPage(ctx),
            "terminal": TerminalPage(ctx), "logs": LogsPage(ctx), "settings": SettingsPage(ctx),
        }
        for key, _ in NAV:
            self.stack.addWidget(self.pages[key])
        col.addWidget(self.stack, 1)
        h.addLayout(col, 1)

        ctx.navigate.connect(self.goto)
        ctx.terminal_command.connect(self.pages["terminal"].run_command)  # type: ignore[attr-defined]
        ctx.active_changed.connect(lambda _s: self._refresh_active())
        ctx.sessions.changed.connect(lambda _s: self._refresh_active())
        ctx.settings_changed.connect(self._settings_changed)
        for sig in (ctx.tasks.task_added, ctx.tasks.task_finished):
            sig.connect(lambda _t: self._update_tasks())
        self._refresh_active()
        self.goto("dashboard" if ctx.db.list_servers() else "vps")

    # ------------------------------------------------------------------ nav --
    def goto(self, key: str) -> None:
        if key in self.pages:
            self.stack.setCurrentWidget(self.pages[key])
            self.buttons[key].setChecked(True)

    def _refresh_active(self) -> None:
        self.active_combo.blockSignals(True)
        self.active_combo.clear()
        ids = self.ctx.sessions.connected_ids()
        for sid in ids:
            s = self.ctx.db.get_server(sid)
            if s:
                self.active_combo.addItem(f"{s.name}  ({s.username}@{s.host})", sid)
        if ids and self.ctx.active_id in ids:
            self.active_combo.setCurrentIndex(self.active_combo.findData(self.ctx.active_id))
            self.dot.set_state("connected")
        elif ids:
            self.dot.set_state("connected")
        else:
            self.active_combo.addItem("No active connection", None)
            self.dot.set_state("disconnected")
        busy = any(self.ctx.sessions.state(s.id) == "connecting" for s in self.ctx.db.list_servers())
        if busy:
            self.dot.set_state("connecting")
        self.active_combo.blockSignals(False)

    def _combo_changed(self, _i: int) -> None:
        sid = self.active_combo.currentData()
        if sid is not None:
            self.ctx.set_active(sid)

    def _update_tasks(self) -> None:
        n = len(self.ctx.tasks.running())
        self.task_badge.set(f"{n} task(s) running" if n else "No running tasks", "info" if n else "idle")

    def _settings_changed(self) -> None:
        theme.apply(QApplication.instance(), self.ctx.db.get_setting("theme", "dark"))
        self.pages["dashboard"].apply_interval()  # type: ignore[attr-defined]
        self.pages["logs"].apply_settings()  # type: ignore[attr-defined]
        for w in self.findChildren(QWidget):
            w.update()

    # ---------------------------------------------------------------- close --
    def closeEvent(self, e: QCloseEvent) -> None:  # noqa: N802
        running = self.ctx.tasks.running()
        if running and not confirm(self, "Operations running",
                                   f"{len(running)} operation(s) are still running on your servers.\n"
                                   "Closing now will abort them. Quit anyway?", yes="Quit"):
            e.ignore()
            return
        for t in running:
            self.ctx.tasks.cancel(t)
        self.ctx.shutdown()
        e.accept()
