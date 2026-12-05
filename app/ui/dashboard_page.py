from __future__ import annotations

import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QGridLayout, QHBoxLayout, QListWidget, QScrollArea, QVBoxLayout, QWidget)

from ..context import AppContext
from ..services import server_tasks, system_info
from ..workers import run_async
from .common import require_session, run_task
from .widgets import Badge, Card, Gauge, LineChart, PageHeader, StatCard, button, confirm, label


class DashboardPage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self._busy = False
        self._ip: str = "-"
        self._ip_at = 0.0
        self._server_id: int | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        outer.addWidget(scroll)
        host = QWidget()
        host.setObjectName("Page")
        scroll.setWidget(host)
        lay = QVBoxLayout(host)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(14)

        head = QHBoxLayout()
        head.addWidget(PageHeader("Dashboard", "Live overview of the active VPS"), 1)
        self.state = Badge("Not connected", "idle")
        head.addWidget(self.state)
        self.refresh_btn = button("⟳ Refresh", handler=self.poll)
        head.addWidget(self.refresh_btn)
        lay.addLayout(head)

        # --- info cards
        grid = QGridLayout()
        grid.setSpacing(12)
        self.c_os = StatCard("Ubuntu version")
        self.c_host = StatCard("Hostname")
        self.c_up = StatCard("Uptime")
        self.c_ip = StatCard("Public IP")
        self.c_ssh = StatCard("SSH connection")
        for i, c in enumerate((self.c_os, self.c_host, self.c_up, self.c_ip, self.c_ssh)):
            grid.addWidget(c, 0, i)
            grid.setColumnStretch(i, 1)
        lay.addLayout(grid)

        # --- usage
        row = QHBoxLayout()
        row.setSpacing(12)
        gauges = Card("Resource usage")
        gl = QHBoxLayout()
        self.g_cpu, self.g_ram, self.g_disk = Gauge("CPU"), Gauge("RAM"), Gauge("Disk")
        for g in (self.g_cpu, self.g_ram, self.g_disk):
            gl.addWidget(g)
        gauges.body.addLayout(gl)
        self.load_lbl = label("Load average: -", "Muted")
        gauges.body.addWidget(self.load_lbl)
        row.addWidget(gauges, 3)
        chart_card = Card("CPU & memory history")
        self.chart = LineChart({"CPU": "#4c8dff", "RAM": "#2ecc71"})
        chart_card.body.addWidget(self.chart)
        row.addWidget(chart_card, 4)
        lay.addLayout(row)

        # --- services + management
        row2 = QHBoxLayout()
        row2.setSpacing(12)
        svc = Card("Active services")
        self.svc_count = label("", "Muted")
        svc.body.addWidget(self.svc_count)
        self.svc_list = QListWidget()
        self.svc_list.setMinimumHeight(230)
        svc.body.addWidget(self.svc_list)
        row2.addWidget(svc, 2)

        mgmt = Card("Server management")
        mgmt.body.addWidget(label("One-click administration – no terminal needed. Output appears in Execution Logs.", "Muted", True))
        mg = QGridLayout()
        mg.setSpacing(8)
        for i, op in enumerate(server_tasks.OPERATIONS):
            kind = "danger" if op.key in ("shutdown", "reboot", "restart") else "secondary"
            b = button(op.label, kind, lambda o=op: self.run_operation(o), op.description)
            mg.addWidget(b, i // 3, i % 3)
        mgmt.body.addLayout(mg)
        mgmt.body.addStretch()
        row2.addWidget(mgmt, 3)
        lay.addLayout(row2)
        lay.addStretch()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        ctx.active_changed.connect(self._on_active)
        ctx.sessions.changed.connect(lambda _i: self._update_state())
        self.apply_interval()
        self._update_state()

    # ----------------------------------------------------------- polling --
    def apply_interval(self) -> None:
        sec = max(2, int(self.ctx.db.get_setting("refresh_seconds", "5") or 5))
        self.timer.start(sec * 1000)

    def _on_active(self, _sid) -> None:
        if self.ctx.active_id != self._server_id:
            self._server_id = self.ctx.active_id
            self._ip, self._ip_at = "-", 0.0
            self.chart.clear()
            self._reset_values()
        self._update_state()
        self.poll()

    def _reset_values(self) -> None:
        for c in (self.c_os, self.c_host, self.c_up, self.c_ip):
            c.set("-")
        for g in (self.g_cpu, self.g_ram, self.g_disk):
            g.set(0, "")
        self.svc_list.clear()
        self.svc_count.setText("")
        self.load_lbl.setText("Load average: -")

    def _update_state(self) -> None:
        s = self.ctx.active_server()
        sess = self.ctx.active_session()
        if s and sess:
            self.state.set(f"● {s.name}", "ok")
            since = time.strftime("%H:%M:%S", time.localtime(sess.connected_at or time.time()))
            self.c_ssh.set("Connected", f"{s.username}@{s.host}:{s.port}\nsince {since}")
        else:
            self.state.set("Not connected", "idle")
            self.c_ssh.set("Disconnected", "Connect from VPS Manager" if not s else f"{s.name} is offline")
            if sess is None:
                self._reset_values()

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        self.poll()

    def poll(self) -> None:
        sess = self.ctx.active_session()
        if not sess or self._busy or not self.isVisible():
            return
        self._busy = True
        need_ip = time.time() - self._ip_at > 600

        def work():
            info = system_info.collect(sess)
            ip = system_info.public_ip(sess) if need_ip else None
            return info, ip

        def ok(result) -> None:
            self._busy = False
            if self.ctx.active_session() is not sess:
                return
            info, ip = result
            if ip:
                self._ip, self._ip_at = ip, time.time()
            self._render(info)

        def fail(_exc) -> None:
            self._busy = False

        run_async(work, ok, fail)

    def _render(self, i: system_info.SystemInfo) -> None:
        self.c_os.set(i.os_name, f"Kernel {i.kernel}")
        self.c_host.set(i.hostname, f"{i.cores} CPU core(s)")
        self.c_up.set(system_info.human_uptime(i.uptime_seconds), f"Load {i.load}")
        self.c_ip.set(self._ip, "as seen from the internet")
        self.g_cpu.set(i.cpu_percent, f"{i.cores} cores")
        self.g_ram.set(i.mem_percent, f"{system_info.human_bytes(i.mem_used)} / {system_info.human_bytes(i.mem_total)}")
        self.g_disk.set(i.disk_percent, f"{system_info.human_bytes(i.disk_used)} / {system_info.human_bytes(i.disk_total)}")
        self.load_lbl.setText(f"Load average (1/5/15 min): {i.load}   •   Swap: "
                              f"{system_info.human_bytes(i.swap_used)} / {system_info.human_bytes(i.swap_total)}")
        self.chart.push(CPU=i.cpu_percent, RAM=i.mem_percent)
        self.svc_count.setText(f"{len(i.services)} running")
        self.svc_list.clear()
        self.svc_list.addItems(sorted(i.services))

    # -------------------------------------------------------- operations --
    def run_operation(self, op: server_tasks.Operation) -> None:
        sess = require_session(self.ctx, self)
        if not sess:
            return
        if op.critical and not confirm(self, op.label, op.confirm or f"Run '{op.label}' on {sess.server.name}?"):
            return
        sid = sess.server.id

        def done(task) -> None:
            if op.disconnects and task.status == "Success" and sid is not None:
                self.ctx.disconnect_server(sid)

        run_task(self.ctx, self, f"{op.label} – {sess.server.name}", list(op.steps), sess, done)
