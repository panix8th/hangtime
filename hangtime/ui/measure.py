"""Measuring from the window (section 5, steps 4 to 7, started by section 6's Measure button).

1. A new job folder gets a copy of the opened file; the copy must have the
   SHA-256 the file had when it was opened, so the suggestions shown still fit.
2. The test copies are written from that copy and verified (variants.py).
3. The batch runner slices them on a QThreadPool of `parallel` threads; every
   status change reaches the window as a queued Qt signal.
4. report.json is written once the queue is finished.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QThreadPool, Signal, Slot

from ..core import batch
from ..core.batch import BatchItem, BatchRunner
from ..core.cache import ResultCache
from ..core.jobs import Job, file_sha256, start_job
from ..core.threemf import Project, ProjectError, read_project
from ..core.variants import VariantPlan, write_variant
from .tasks import Cancelled, Task

ALLOW_NEWER_FILE_CODE = -24  # section 2: "File version not supported"


@dataclass(frozen=True)
class MeasureRequest:
    source: Path  # the file the user opened; never modified
    sha256: str  # its SHA-256 when it was opened
    project: Project  # as read when opened: the suggestions were found in it
    plate: int
    plans: tuple[VariantPlan, ...]
    fit_safe: bool
    exe: Path
    exe_version: str | None
    parallel: int
    timeout_s: float
    keep_files: bool
    allow_newer_file: bool
    jobs_root: Path | None  # None: %LOCALAPPDATA%\Hangtime\jobs
    cache_root: Path | None  # None: no cache


def change_line(change) -> str:
    before = change.before.strip() if change.before is not None else "(new line)"
    after = change.after.strip() if change.after is not None else "(line deleted)"
    return f"  object {change.object_id}: {before}  ->  {after}"


class Measurement(QObject):
    stage = Signal(str)  # what's happening, for the status line
    items_ready = Signal(object)  # list[BatchItem]: the copies are written, slicing starts
    item_changed = Signal(object)  # a BatchItem; emitted by the slicing threads
    finished = Signal(object)  # list[BatchItem]; also after a cancel
    failed = Signal(str)  # the copies couldn't be prepared
    _queue_done = Signal(object)

    def __init__(
        self,
        request: MeasureRequest,
        *,
        slice_fn: Callable | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.request = request
        self.slice_fn = slice_fn  # tests pass a fake slicer
        self.job: Job | None = None
        self.items: list[BatchItem] = []
        self.runner: BatchRunner | None = None
        self.state = "idle"  # preparing, slicing, finished, cancelled, failed
        self._prepare: Task | None = None
        self._pool = QThreadPool(self)
        self._cancelled = False
        self._queue_done.connect(self._on_queue_done)

    @property
    def running(self) -> bool:
        """True while copies are being written or sliced. Turns False as soon as the worker
        threads are done, which can be a moment before the window hears of it."""
        if self.state == "slicing":
            return not (self.runner is not None and self.runner.finished)
        if self.state == "preparing":
            return not (self._cancelled and self._prepare is not None and self._prepare.ended)
        return False

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    def start(self) -> None:
        self.state = "preparing"
        self._prepare = Task(
            self._prepare_copies, on_done=self._copies_ready, on_failed=self._prepare_failed, on_progress=self.stage.emit
        ).start()

    def cancel(self) -> None:
        if not self.running:
            return
        self._cancelled = True
        self.stage.emit("Cancelling: stopping Bambu Studio...")
        if self._prepare is not None:
            self._prepare.cancel()
        if self.runner is not None:
            self.runner.cancel()  # each slicing thread kills its slicer process tree

    def wait_stopped(self, timeout_s: float = 60.0) -> bool:
        """Block until no copy is being written or sliced (used when quitting)."""
        deadline = time.monotonic() + timeout_s
        if self._prepare is not None:
            self._prepare.wait(max(0.0, deadline - time.monotonic()))
        if self.runner is not None:
            self.runner.wait(max(0.0, deadline - time.monotonic()))
        return self._pool.waitForDone(int(max(0.0, deadline - time.monotonic()) * 1000))

    def newer_file_failures(self) -> list[BatchItem]:
        """Copies Bambu Studio refused as saved by a newer version (code -24, section 2)."""
        if self.request.allow_newer_file:
            return []
        return [
            item
            for item in self.items
            if item.status == batch.FAILED and item.run is not None and item.run.code == ALLOW_NEWER_FILE_CODE
        ]

    # --- step 1 and 2, in a pool thread ---------------------------------------

    def _prepare_copies(self, task: Task) -> tuple[Job, list[BatchItem]]:
        request = self.request
        task.report("Copying the project into a new job folder...")
        job = start_job(request.source, jobs_root=request.jobs_root)
        self.job = job
        job.log(f"bambu-studio.exe {request.exe} (version {request.exe_version})")
        if file_sha256(job.input_copy) != request.sha256:
            job.log("stopped: the copy differs from the file as it was opened")
            raise ProjectError(f"{request.source.name} changed on disk after it was opened. Open it again, then measure.")
        project = read_project(job.input_copy)
        if project.model_settings != request.project.model_settings or project.settings != request.project.settings:
            raise ProjectError(f"{request.source.name} changed on disk after it was opened. Open it again, then measure.")
        items: list[BatchItem] = []
        for index, plan in enumerate(request.plans, 1):
            task.check_cancelled()
            task.report(f"Writing test copy {plan.name} ({index} of {len(request.plans)})...")
            written = write_variant(
                project, request.plate, plan.edits, job.variant_path(plan.name), fit_safe=request.fit_safe
            )
            job.log(f"{plan.name}: wrote {written.path} ({plan.description})", *map(change_line, written.changes))
            items.append(BatchItem(plan.name, plan.description, written.path, written.changes))
        return job, items

    # --- step 3, back in the GUI thread ---------------------------------------

    def _copies_ready(self, result: tuple[Job, list[BatchItem]]) -> None:
        if self.state != "preparing":
            return  # finished quietly when the window closed
        job, items = result
        self.job, self.items = job, items
        if self._cancelled:
            for item in items:
                item.status = batch.CANCELLED
            job.log("cancelled before slicing")
            self.state = "cancelled"
            self.finished.emit(items)
            return
        request = self.request
        self.runner = BatchRunner(
            request.exe,
            job,
            request.plate,
            parallel=request.parallel,
            timeout_s=request.timeout_s,
            allow_newer_file=request.allow_newer_file,
            keep_files=request.keep_files,
            cache=ResultCache(request.cache_root) if request.cache_root is not None else None,
            on_change=self.item_changed.emit,  # from the slicing threads: queued to the window
            on_finished=self._queue_done.emit,
            slice_fn=self.slice_fn,
        )
        self._pool.setMaxThreadCount(self.runner.parallel)
        self.state = "slicing"
        self.items_ready.emit(items)
        if request.allow_newer_file:
            job.log("slicing with --allow-newer-file, after Bambu Studio reported error -24")
        self.stage.emit(
            f"Slicing {len(items)} {'copy' if len(items) == 1 else 'copies'} of plate {request.plate}, "
            f"{self.runner.parallel} at a time..."
        )
        self.runner.start(items, submit=self._pool.start)

    def _prepare_failed(self, message: str) -> None:
        if self.state != "preparing":
            return  # finished quietly when the window closed
        if self.job is not None:
            self.job.log(f"stopped: {message}")
        if self._cancelled:
            self.state = "cancelled"
            self.finished.emit(self.items)
            return
        self.state = "failed"
        self.failed.emit(message)

    # --- step 4 ----------------------------------------------------------------

    @Slot(object)
    def _on_queue_done(self, items: list[BatchItem]) -> None:
        if self._complete(items):
            self.finished.emit(items)

    def finish_quietly(self) -> None:
        """When quitting, after cancel() and wait_stopped(): the queued signals that end a
        measurement won't be delivered any more. Finish the job folder now (report.json or the
        log's last line); the window hears nothing."""
        if self.state == "slicing" and self.runner is not None and self.runner.finished:
            self._complete(self.runner.items)
        elif self.state == "preparing" and self._cancelled and self._prepare is not None and self._prepare.ended:
            if self.job is not None:
                self.job.log("cancelled before slicing")
            self.state = "cancelled"

    def _complete(self, items: list[BatchItem]) -> bool:
        """Write report.json and set the final state, once. False when that was done already."""
        if self.state != "slicing":
            return False
        request, runner, job = self.request, self.runner, self.job
        assert runner is not None and job is not None
        try:
            batch.write_report(
                job.report_path,
                items,
                project=str(request.source),
                plate=request.plate,
                fit_safe=request.fit_safe,
                bambu_studio={"path": str(request.exe), "version": request.exe_version},
                parallel_slices=runner.parallel,
                cancelled=runner.cancelled,
            )
        except OSError as exc:
            job.log(f"report.json not written: {exc}")
        self.state = "cancelled" if runner.cancelled else "finished"
        return True


__all__ = ["Cancelled", "MeasureRequest", "Measurement", "change_line"]
