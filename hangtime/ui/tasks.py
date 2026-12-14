"""Background work for the window (section 6: QThreadPool threads; the interface changes only
through Qt signals).

A Task runs one function in a pool thread. The Task object lives in the GUI
thread, so its signals, emitted from the pool thread, are queued and its
callbacks always run in the GUI thread.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QThreadPool, Signal, Slot

from ..core.threemf import ProjectError
from ..core.variants import VariantError


class Cancelled(Exception):
    """The task was cancelled before it finished."""


def error_text(exc: BaseException) -> str:
    """A message for the user: Hangtime's own errors explain themselves, others get their type."""
    if isinstance(exc, (ProjectError, VariantError, Cancelled)):
        return str(exc) or "Cancelled."
    if isinstance(exc, OSError) and exc.strerror:
        where = f": {exc.filename}" if exc.filename else ""
        return f"{exc.strerror}{where}"
    return f"{type(exc).__name__}: {exc}"


_RUNNING: set[Task] = set()  # keeps each Task alive until its result is delivered


class Task(QObject):
    """fn(task) runs in a pool thread; on_done(result), on_failed(message) and
    on_progress(text) run in the GUI thread. fn may call task.report(text) and
    should check task.cancelled now and then."""

    _done = Signal(object)
    _failed = Signal(str)
    _progress = Signal(str)

    def __init__(
        self,
        fn: Callable[[Task], Any],
        on_done: Callable[[Any], None] | None = None,
        on_failed: Callable[[str], None] | None = None,
        on_progress: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__()
        self._fn = fn
        self._on_done, self._on_failed, self._on_progress = on_done, on_failed, on_progress
        self._cancel = threading.Event()
        self._ended = threading.Event()
        self._done.connect(self._deliver_done)
        self._failed.connect(self._deliver_failed)
        self._progress.connect(self._deliver_progress)

    # --- GUI thread ---------------------------------------------------------

    def start(self, pool: QThreadPool | None = None) -> Task:
        _RUNNING.add(self)
        (pool or QThreadPool.globalInstance()).start(self._run)
        return self

    def cancel(self) -> None:
        self._cancel.set()

    def wait(self, timeout_s: float | None = None) -> bool:
        """Block until fn has returned (or raised). True when it has."""
        return self._ended.wait(timeout_s)

    @property
    def ended(self) -> bool:
        return self._ended.is_set()

    # --- pool thread ----------------------------------------------------------

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    @property
    def cancel_event(self) -> threading.Event:
        """For code that waits on an Event itself, such as bambu_cli.slice_plate."""
        return self._cancel

    def check_cancelled(self) -> None:
        if self._cancel.is_set():
            raise Cancelled("Cancelled.")

    def report(self, text: str) -> None:
        self._progress.emit(text)

    def _run(self) -> None:
        try:
            result = self._fn(self)
        except Exception as exc:  # handed to the GUI thread as a message
            self._ended.set()
            self._failed.emit(error_text(exc))
        else:
            self._ended.set()
            self._done.emit(result)

    # --- delivery, in the GUI thread ------------------------------------------

    @Slot(object)
    def _deliver_done(self, result: object) -> None:
        _RUNNING.discard(self)
        if self._on_done is not None:
            self._on_done(result)

    @Slot(str)
    def _deliver_failed(self, message: str) -> None:
        _RUNNING.discard(self)
        if self._on_failed is not None:
            self._on_failed(message)

    @Slot(str)
    def _deliver_progress(self, text: str) -> None:
        if self._on_progress is not None:
            self._on_progress(text)
