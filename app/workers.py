"""Background execution.

Nothing network-related ever runs on the GUI thread:

* ``run_async``   – one-off function on the global QThreadPool (QRunnable).
* ``TaskManager`` – multi-step remote operations with streamed stdout/stderr,
                    progress, cancellation and persisted history.

Results are marshalled back to the GUI thread through ``post`` – a tiny bridge
object that lives in the main thread.
"""
from __future__ import annotations

import itertools
import threading
import traceback
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot

from .database import Database
from .security import redact
from .ssh_client import Cancelled, SSHSession

# --------------------------------------------------------------------------- #
# GUI-thread bridge
# --------------------------------------------------------------------------- #


class _Bridge(QObject):
    call = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.call.connect(self._invoke)

    @Slot(object)
    def _invoke(self, fn) -> None:
        try:
            fn()
        except Exception:  # never let a UI callback kill the event loop
            traceback.print_exc()


_bridge: _Bridge | None = None


def init_bridge() -> None:
    """Must be called once from the main thread after QApplication exists."""
    global _bridge
    if _bridge is None:
        _bridge = _Bridge()


def post(fn: Callable[[], None]) -> None:
    """Run ``fn`` on the GUI thread."""
    assert _bridge is not None, "init_bridge() not called"
    _bridge.call.emit(fn)


# --------------------------------------------------------------------------- #
# One-off background function
# --------------------------------------------------------------------------- #


class _FnRunnable(QRunnable):
    def __init__(self, fn, on_result, on_error) -> None:
        super().__init__()
        self.fn, self.on_result, self.on_error = fn, on_result, on_error

    def run(self) -> None:
        try:
            result = self.fn()
        except Exception as exc:  # noqa: BLE001
            if self.on_error:
                post(lambda e=exc: self.on_error(e))
            return
        if self.on_result:
            post(lambda r=result: self.on_result(r))


def run_async(fn: Callable[[], object], on_result: Callable[[object], None] | None = None,
              on_error: Callable[[Exception], None] | None = None) -> None:
    QThreadPool.globalInstance().start(_FnRunnable(fn, on_result, on_error))


def error_text(exc: BaseException) -> str:
    return redact(str(exc) or exc.__class__.__name__)


# --------------------------------------------------------------------------- #
# Multi-step tasks
# --------------------------------------------------------------------------- #
class StepContext:
    """Handed to ``Step.func`` so custom steps can stream logs and progress."""

    def __init__(self, session: SSHSession, cancel: threading.Event,
                 out: Callable[[str], None], err: Callable[[str], None],
                 progress: Callable[[int, str], None]) -> None:
        self.session, self.cancel_event = session, cancel
        self.log, self.err, self.progress = out, err, progress

    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def check_cancel(self) -> None:
        if self.cancel_event.is_set():
            raise Cancelled()


@dataclass
class Step:
    title: str
    command: str | None = None
    sudo: bool = False
    func: Callable[[StepContext], None] | None = None
    ignore_error: bool = False
    show_command: bool = True


_ids = itertools.count(1)
STATUS_QUEUED, STATUS_RUNNING, STATUS_OK, STATUS_FAILED, STATUS_CANCELLED = (
    "Queued", "Running", "Success", "Failed", "Cancelled")


@dataclass
class Task:
    name: str
    server_name: str
    steps: list[Step]
    id: int = field(default_factory=lambda: next(_ids))
    status: str = STATUS_QUEUED
    progress: int = 0
    current: str = ""
    stdout: list[str] = field(default_factory=list)
    stderr: list[str] = field(default_factory=list)
    started: datetime | None = None
    finished: datetime | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    on_done: Callable[["Task"], None] | None = None

    @property
    def done(self) -> bool:
        return self.status in (STATUS_OK, STATUS_FAILED, STATUS_CANCELLED)


class _TaskRunnable(QRunnable):
    MAX_LINES = 50_000

    def __init__(self, mgr: "TaskManager", task: Task, session: SSHSession) -> None:
        super().__init__()
        self.mgr, self.task, self.session = mgr, task, session

    # helpers (worker thread) -------------------------------------------------
    def _out(self, line: str) -> None:
        line = redact(line)
        post(lambda: self.mgr._output(self.task, "out", line))

    def _err(self, line: str) -> None:
        line = redact(line)
        post(lambda: self.mgr._output(self.task, "err", line))

    def _progress(self, pct: int, msg: str) -> None:
        post(lambda: self.mgr._progress(self.task, pct, msg))

    def run(self) -> None:
        t = self.task
        post(lambda: self.mgr._started(t))
        total = max(len(t.steps), 1)
        status = STATUS_OK
        for i, step in enumerate(t.steps):
            if t.cancel_event.is_set():
                status = STATUS_CANCELLED
                break
            base = int(i * 100 / total)
            self._progress(base, f"Step {i + 1}/{total}: {step.title}")
            self._out(f"━━ [{i + 1}/{total}] {step.title}")
            try:
                if step.command is not None:
                    if step.show_command and len(step.command) < 220 and "\n" not in step.command:
                        self._out(f"$ {'sudo ' if step.sudo else ''}{step.command}")
                    code = self.session.exec_stream(step.command, step.sudo, self._out, self._err,
                                                    cancel=t.cancel_event)
                    if code != 0:
                        self._err(f"Command exited with status {code}")
                        if not step.ignore_error:
                            status = STATUS_FAILED
                            break
                elif step.func is not None:
                    def prog(p: int, m: str, _b=base) -> None:
                        self._progress(_b + int(max(0, min(p, 100)) / total), f"{step.title} {m}".strip())

                    step.func(StepContext(self.session, t.cancel_event, self._out, self._err, prog))
            except Cancelled:
                status = STATUS_CANCELLED
                break
            except Exception as exc:  # noqa: BLE001
                self._err(f"{step.title} failed: {error_text(exc)}")
                if not step.ignore_error:
                    status = STATUS_FAILED
                    break
        if status == STATUS_OK:
            self._progress(100, "Completed")
        post(lambda: self.mgr._finished(t, status))


class TaskManager(QObject):
    task_added = Signal(object)
    task_started = Signal(object)
    task_output = Signal(object, str, str)   # task, "out"|"err", line
    task_progress = Signal(object)
    task_finished = Signal(object)

    def __init__(self, db: Database) -> None:
        super().__init__()
        self.db = db
        self.pool = QThreadPool()
        self.pool.setMaxThreadCount(4)
        self.tasks: list[Task] = []

    def submit(self, name: str, session: SSHSession, steps: list[Step],
               on_done: Callable[[Task], None] | None = None) -> Task:
        task = Task(name=name, server_name=session.server.name, steps=steps, on_done=on_done)
        self.tasks.append(task)
        self.task_added.emit(task)
        self.pool.start(_TaskRunnable(self, task, session))
        return task

    def cancel(self, task: Task) -> None:
        task.cancel_event.set()

    def running(self) -> list[Task]:
        return [t for t in self.tasks if not t.done]

    # GUI-thread slots --------------------------------------------------------
    def _started(self, t: Task) -> None:
        t.status = STATUS_RUNNING
        t.started = datetime.now()
        self.task_started.emit(t)

    def _output(self, t: Task, kind: str, line: str) -> None:
        buf = t.stdout if kind == "out" else t.stderr
        buf.append(line)
        if len(buf) > _TaskRunnable.MAX_LINES:
            del buf[: len(buf) - _TaskRunnable.MAX_LINES]
        self.task_output.emit(t, kind, line)

    def _progress(self, t: Task, pct: int, msg: str) -> None:
        t.progress, t.current = pct, msg or t.current
        self.task_progress.emit(t)

    def _finished(self, t: Task, status: str) -> None:
        t.status = status
        t.finished = datetime.now()
        if status == STATUS_OK:
            t.progress = 100
        elif status == STATUS_CANCELLED:
            t.stderr.append("Cancelled by user.")
        try:
            self.db.add_log(t.started.isoformat(" ", "seconds") if t.started else "",
                            t.finished.isoformat(" ", "seconds"), t.server_name, t.name, status,
                            redact("\n".join(t.stdout)), redact("\n".join(t.stderr)))
        except Exception:
            traceback.print_exc()
        self.task_finished.emit(t)
        if t.on_done:
            try:
                t.on_done(t)
            except Exception:
                traceback.print_exc()
