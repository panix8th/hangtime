r"""The batch runner (section 5, steps 5 to 7): slice test copies through a queue.

Up to `parallel` copies are sliced at once (section 2: default 2, 1 to 4).
Every copy gets its own new run folder under the job; the cache is asked
first, and plate_N.gcode is deleted afterwards unless debug files are kept.
Status changes come through callbacks from the worker threads (the window in
milestone 5 turns them into Qt signals). Once every copy is finished, the
sanity checks of section 5 add their warnings.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .. import __version__
from . import bambu_cli
from .bambu_cli import ProcessOutcome, SliceResult, SliceRun
from .cache import CacheError, ResultCache, cache_key
from .jobs import Job
from .variants import LineChange

MIN_PARALLEL, MAX_PARALLEL = 1, 4  # section 2

# Item states (section 5, step 5); "cached" is a flag on a done item.
QUEUED = "queued"
SLICING = "slicing"
DONE = "done"
FAILED = "failed"
CANCELLED = "cancelled"
FINAL_STATES = (DONE, FAILED, CANCELLED)

# Sanity checks (section 5, step 7).
OVERHANG_SPEED_KEYS = frozenset(
    {"overhang_1_4_speed", "overhang_2_4_speed", "overhang_3_4_speed", "overhang_4_4_speed", "overhang_totally_speed"}
)
SUPPORT_FEATURES = ("Support", "Support interface", "Support transition")
WEIGHT_WARNING_SHARE = 0.20
# Smaller changes count as "no effect": repeat slices of one file differ by a
# second or two in total (measured in milestone 1).
NO_EFFECT_S = 1.0


@dataclass
class BatchItem:
    """One test copy in the queue."""

    name: str  # V0, V1 ... Vall, reference; also the name of its run folder
    description: str
    path: Path  # the copy to slice
    changes: tuple[LineChange, ...] | None = ()  # its edited lines; None when unknown (a reference file)
    status: str = QUEUED
    cached: bool = False
    run: SliceRun | None = None
    error: str = ""  # a problem outside Bambu Studio, such as an unreadable copy or a full disk
    warnings: list[str] = field(default_factory=list)
    started: float | None = None  # time.monotonic() when slicing began
    finished: float | None = None

    @property
    def result(self) -> SliceResult | None:
        """The numbers of a done slice, None otherwise."""
        return self.run.result if self.status == DONE and self.run is not None else None

    @property
    def elapsed_s(self) -> float | None:
        """Slicing time so far (or in all, once finished); None while queued or when cached."""
        if self.started is None:
            return None
        return (self.finished if self.finished is not None else time.monotonic()) - self.started

    @property
    def keys(self) -> set[str]:
        return {change.key for change in self.changes or ()}

    def error_text(self) -> str:
        if self.error:
            return self.error
        if self.status == CANCELLED:
            return "Cancelled."
        return self.run.error_text() if self.run is not None else ""


class BatchRunner:
    """Slices a list of BatchItems, `parallel` at a time, in background threads.

    start() returns at once; wait() blocks until every item is done, failed or
    cancelled; cancel() kills the running slicer process trees and skips the
    queued items. A runner runs once.
    """

    def __init__(
        self,
        exe: Path,
        job: Job,
        plate: int,
        *,
        parallel: int = 2,
        timeout_s: float = bambu_cli.DEFAULT_TIMEOUT_S,
        allow_newer_file: bool = False,
        keep_files: bool = False,
        cache: ResultCache | None = None,
        baseline: str = "V0",
        on_change: Callable[[BatchItem], None] | None = None,
        on_finished: Callable[[list[BatchItem]], None] | None = None,
        slice_fn: Callable[..., SliceRun] | None = None,
    ) -> None:
        self.exe = Path(exe)
        self.job = job
        self.plate = plate
        self.parallel = min(MAX_PARALLEL, max(MIN_PARALLEL, int(parallel)))
        self.timeout_s = timeout_s
        self.allow_newer_file = allow_newer_file
        self.keep_files = keep_files
        self.cache = cache
        self.baseline = baseline
        self.on_change = on_change
        self.on_finished = on_finished
        self.slice_fn = slice_fn or bambu_cli.slice_plate
        self.items: list[BatchItem] = []
        self._cancel = threading.Event()
        self._finished = threading.Event()
        self._lock = threading.Lock()
        self._remaining = 0
        self._started = False

    # --- control ---------------------------------------------------------

    def start(self, items: Sequence[BatchItem], submit: Callable[[Callable[[], None]], object] | None = None) -> None:
        """Queue every item. submit(job) runs a job on a pool of `parallel` threads; without it a
        ThreadPoolExecutor of that size is used. The window passes a QThreadPool's start (section 6)."""
        if self._started:
            raise RuntimeError("a BatchRunner runs only once")
        names = [item.name for item in items]
        if len(set(names)) != len(names):
            raise ValueError(f"variant names must be unique: {', '.join(names)}")
        self._started = True
        self.items = list(items)
        self._remaining = len(self.items)
        cache = f"cache {self.cache.root}" if self.cache is not None else "no cache"
        self.job.log(f"queue: {len(self.items)} copies of plate {self.plate}, {self.parallel} at a time, {cache}")
        if not self.items:
            self._finish()
            return
        if submit is not None:
            for item in self.items:
                submit(lambda item=item: self._work(item))
            return
        pool = ThreadPoolExecutor(max_workers=self.parallel, thread_name_prefix="hangtime-slice")
        for item in self.items:
            pool.submit(self._work, item)
        pool.shutdown(wait=False)  # the threads work through the queue, then end

    def wait(self, timeout: float | None = None) -> bool:
        """True once every item is finished. Use short timeouts to keep Ctrl+C working on Windows."""
        return self._finished.wait(timeout)

    def run(self, items: Sequence[BatchItem]) -> list[BatchItem]:
        """start() and wait() in one call."""
        self.start(items)
        while not self.wait(0.5):
            pass
        return self.items

    def cancel(self) -> None:
        if not self._cancel.is_set():
            self._cancel.set()
            self.job.log("cancel: stopping running slices, skipping the queued copies")

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    @property
    def finished(self) -> bool:
        return self._finished.is_set()

    # --- one item, in a worker thread --------------------------------------

    def _work(self, item: BatchItem) -> None:
        try:
            self._slice(item)
        except Exception as exc:  # a full disk or a bug: this item fails, the queue goes on
            item.error = f"{type(exc).__name__}: {exc}"
            self.job.log(f"{item.name}: error: {item.error}")
            self._set(item, FAILED)
        finally:
            with self._lock:
                self._remaining -= 1
                last = self._remaining == 0
            if last:
                self._finish()

    def _slice(self, item: BatchItem) -> None:
        if self._cancel.is_set():
            self._set(item, CANCELLED)
            return
        run_dir = self.job.run_dir(item.name)
        key = self._cache_key(item)
        if key is not None and self._from_cache(item, key, run_dir):
            return

        item.started = time.monotonic()
        self._set(item, SLICING)
        run = self.slice_fn(
            self.exe,
            item.path,
            self.plate,
            run_dir,
            timeout_s=self.timeout_s,
            allow_newer_file=self.allow_newer_file,
            cancel=self._cancel,
        )
        item.run = run
        self.job.log(f"{item.name}:", *run.log_lines())  # section 5: every slice in log.txt
        if run.ok:
            if not self.keep_files:
                run.gcode_path.unlink(missing_ok=True)  # section 5, step 6
            if key is not None:
                self._store(item, key)
            self._set(item, DONE)
        else:
            self._set(item, CANCELLED if run.status == "cancelled" else FAILED)

    def _cache_key(self, item: BatchItem) -> str | None:
        if self.cache is None:
            return None
        try:
            return cache_key(item.path, self.plate, self.exe)
        except CacheError as exc:
            self.job.log(f"{item.name}: no cache key ({exc}), slicing without the cache")
            return None

    def _from_cache(self, item: BatchItem, key: str, run_dir: Path) -> bool:
        assert self.cache is not None
        if not self.cache.fetch(key, run_dir):
            return False
        now = datetime.now()
        command = bambu_cli.build_slice_command(
            self.exe, item.path.absolute(), self.plate, run_dir.absolute(), allow_newer_file=self.allow_newer_file
        )
        run = bambu_cli.evaluate_run(command, run_dir, self.plate, ProcessOutcome(0, now, now), self.timeout_s)
        if not run.ok:  # a damaged entry: forget it and slice instead
            self.job.log(f"{item.name}: cached result {key} unusable ({run.error_text()}), slicing again")
            self.cache.forget(key)
            shutil.rmtree(run_dir, ignore_errors=True)
            return False
        item.run, item.cached = run, True
        self.job.log(f"{item.name}: not sliced, result.json reused from {self.cache.entry(key)}")
        self._set(item, DONE)
        return True

    def _store(self, item: BatchItem, key: str) -> None:
        assert self.cache is not None and item.run is not None
        details = {"variant": item.name, "plate": self.plate, "copy": str(item.path), "bambu_studio": str(self.exe)}
        try:
            if self.cache.store(key, item.run, details):
                self.job.log(f"{item.name}: result cached as {key}")
        except OSError as exc:
            self.job.log(f"{item.name}: result not cached: {exc}")

    def _set(self, item: BatchItem, status: str) -> None:
        item.status = status
        if status in FINAL_STATES and item.started is not None and item.finished is None:
            item.finished = time.monotonic()
        if self.on_change is not None:
            try:
                self.on_change(item)
            except Exception as exc:  # a broken display must not stop the queue
                self.job.log(f"status display failed: {exc!r}")

    def _finish(self) -> None:
        try:
            apply_checks(self.items, self.baseline)
        except Exception as exc:
            self.job.log(f"sanity checks failed: {exc!r}")
        summary = ", ".join(f"{item.name} {item.status}" + (" (cached)" if item.cached else "") for item in self.items)
        self.job.log(f"queue finished: {summary or 'nothing to slice'}")
        if self.on_finished is not None:
            try:
                self.on_finished(self.items)
            except Exception as exc:
                self.job.log(f"finish display failed: {exc!r}")
        self._finished.set()


# ---------------------------------------------------------------------------
# Sanity checks (section 5, step 7)


def apply_checks(items: Sequence[BatchItem], baseline: str = "V0") -> None:
    """Give every done copy the warnings it earns against the baseline."""
    base = next((item for item in items if item.name == baseline), None)
    if base is None or base.result is None:
        return
    for item in items:
        if item is not base and item.result is not None:
            item.warnings = check_against_baseline(item, base.result)


def check_against_baseline(item: BatchItem, baseline: SliceResult) -> list[str]:
    result = item.result
    assert result is not None
    warnings: list[str] = []

    missing, extra = _object_difference(baseline, result)
    if missing or extra:
        parts = ([f"missing {', '.join(missing)}"] if missing else []) + ([f"extra {', '.join(extra)}"] if extra else [])
        warnings.append(f"The sliced objects differ from the baseline: {'; '.join(parts)}.")

    keys = item.keys
    before, after = baseline.feature_times, result.feature_times
    if before is not None and after is not None:
        if keys & OVERHANG_SPEED_KEYS:
            overhang_before = before.get("Overhang wall", 0.0)
            if overhang_before < NO_EFFECT_S:
                warnings.append('No effect: the baseline has no "Overhang wall" time.')
            elif not after.get("Overhang wall", 0.0) < overhang_before - NO_EFFECT_S:
                warnings.append('No effect on "Overhang wall" time: check the nozzle variant.')
        if any("support" in key for key in keys) and all(
            abs(after.get(feature, 0.0) - before.get(feature, 0.0)) < NO_EFFECT_S for feature in SUPPORT_FEATURES
        ):
            warnings.append("No effect on Support, Support interface or Support transition time.")

    if result.weight_g is not None and baseline.weight_g:
        share = (result.weight_g - baseline.weight_g) / baseline.weight_g
        if abs(share) > WEIGHT_WARNING_SHARE:
            warnings.append(f"Filament use changes by {share:+.0%} against the baseline.")
    return warnings


def _object_difference(baseline: SliceResult, result: SliceResult) -> tuple[list[str], list[str]]:
    """Objects matched by name and triangle count: result.json ids aren't the 3MF's object ids."""

    def label(obj: bambu_cli.SlicedObject) -> str:
        triangles = f" ({obj.triangle_count:,} triangles)" if obj.triangle_count is not None else ""
        return f'"{obj.name}"{triangles}'

    before = Counter(label(obj) for obj in baseline.objects)
    after = Counter(label(obj) for obj in result.objects)
    return sorted((before - after).elements()), sorted((after - before).elements())


# ---------------------------------------------------------------------------
# report.json (section 5, "Folders")


def write_report(path: Path, items: Sequence[BatchItem], **details: object) -> None:
    """Write report.json: what each copy changes and what its slice gave."""
    data = {
        "hangtime": __version__,
        "written": datetime.now().isoformat(timespec="seconds"),
        **details,
        "variants": [_item_report(item) for item in items],
    }
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _item_report(item: BatchItem) -> dict:
    entry: dict = {
        "name": item.name,
        "description": item.description,
        "file": str(item.path),
        "status": item.status,
        "cached": item.cached,
    }
    if item.changes is not None:
        entry["changes"] = [
            {"object_id": change.object_id, "key": change.key, "before": change.before, "after": change.after}
            for change in item.changes
        ]
    if item.run is not None:
        entry["run_folder"] = str(item.run.run_dir)
        entry["code"] = item.run.code
        if not item.cached:
            entry["slicing_s"] = round(item.run.outcome.elapsed_s, 1)
    result = item.result
    if result is not None:
        entry.update(
            total_s=result.total_s,
            model_s=result.model_s,
            weight_g=result.weight_g,
            feature_times=result.feature_times,
            warning_message=result.warning,
            time_source=result.time_source,
        )
    if item.warnings:
        entry["warnings"] = list(item.warnings)
    if item.status != DONE:
        entry["error"] = item.error_text()
    return entry
