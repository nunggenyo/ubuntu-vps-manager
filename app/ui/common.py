from __future__ import annotations

from typing import Callable

from PySide6.QtWidgets import QWidget

from ..context import AppContext
from ..ssh_client import SSHSession
from ..workers import Step, Task
from .widgets import warn


def require_session(ctx: AppContext, parent: QWidget | None) -> SSHSession | None:
    s = ctx.active_session()
    if s is None:
        warn(parent, "Not connected",
             "No active VPS connection.\n\nOpen VPS Manager, select a server and press Connect.")
    return s


def run_task(ctx: AppContext, parent: QWidget | None, name: str, steps: list[Step],
             session: SSHSession | None = None, on_done: Callable[[Task], None] | None = None,
             show_logs: bool = True) -> Task | None:
    session = session or require_session(ctx, parent)
    if session is None:
        return None
    task = ctx.tasks.submit(name, session, steps, on_done)
    if show_logs:
        ctx.navigate.emit("logs")
    return task
