"""The batch runner, the result cache and the sanity checks (milestone 4).

A fake slicer stands in for bambu-studio.exe: it writes result.json and
plate_N.gcode like Bambu Studio does, so these tests run anywhere.
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest
from synthetic_3mf import MODEL_SETTINGS_XML, RULE_SETTINGS, SETTINGS, make_project, model_settings_with

from hangtime import cli
from hangtime.core import bambu_cli, batch
from hangtime.core.bambu_cli import ProcessOutcome, SlicedObject, SliceResult, build_slice_command, evaluate_run
from hangtime.core.batch import BatchItem, BatchRunner, apply_checks, check_against_baseline, write_report
from hangtime.core.cache import CacheError, ResultCache, cache_key
from hangtime.core.jobs import start_job
from hangtime.core.threemf import MODEL_SETTINGS, PROJECT_SETTINGS
from hangtime.core.variants import LineChange

FEATURES = {"Outer wall": 4788.0, "Overhang wall": 650.0, "Support": 2556.0, "Support interface": 374.0}
OBJECTS = (("Modelo 2", 910212),)


def result_json(
    total: float = 21137.0,
    weight: float = 119.2,
    features: dict[str, float] | None = None,
    objects: tuple[tuple[str, int], ...] = OBJECTS,
    return_code: int = 0,
) -> dict:
    """A result.json shaped like Bambu Studio 02.09.02.62's (section 2)."""
    if return_code:
        return {"return_code": return_code, "error_string": "Slicing failed.", "plate_index": 1, "sliced_plates": []}
    return {
        "return_code": 0,
        "error_string": "Success.",
        "plate_index": 1,
        "sliced_plates": [
            {
                "id": 1,
                "total_predication": total,
                "main_predication": total - 300,
                "warning_message": "",
                "feature_type_times": dict(FEATURES if features is None else features),
                "filaments": [{"id": 4, "filament_id": "GFA00", "total_used_g": weight, "main_used_g": weight}],
                "objects": [{"id": 5, "name": name, "triangle_count": count} for name, count in objects],
            }
        ],
    }


class FakeSlicer:
    """Stands in for bambu_cli.slice_plate. Results are picked by the copy's file name (V0, V1, ...)."""

    def __init__(self, results: dict[str, dict] | None = None, delay_s: float = 0.0, block: bool = False):
        self.results = results or {}
        self.delay_s = delay_s
        self.block = block  # wait until the batch is cancelled
        self.calls: list[str] = []
        self.running = 0
        self.most_at_once = 0
        self._lock = threading.Lock()

    def __call__(self, exe, project, plate, run_dir, *, timeout_s, allow_newer_file=False, cancel=None, **_):
        name = Path(project).stem
        run_dir = Path(run_dir).absolute()
        run_dir.mkdir(parents=True, exist_ok=False)  # like slice_plate: always a new folder
        with self._lock:
            self.calls.append(name)
            self.running += 1
            self.most_at_once = max(self.most_at_once, self.running)
        started = datetime.now()
        try:
            cancelled = cancel.wait(10) if self.block else False
            if self.delay_s:
                time.sleep(self.delay_s)
        finally:
            with self._lock:
                self.running -= 1
        command = build_slice_command(exe, Path(project), plate, run_dir)
        if cancelled:
            outcome = ProcessOutcome(1, started, datetime.now(), cancelled=True)
            return evaluate_run(command, run_dir, plate, outcome, timeout_s)
        data = self.results.get(name, result_json())
        (run_dir / "result.json").write_text(json.dumps(data), encoding="utf-8")
        code = data["return_code"]
        if code == 0:
            (run_dir / f"plate_{plate}.gcode").write_text("; fake G-code\n", encoding="utf-8")
        outcome = ProcessOutcome(code + 2**32 if code < 0 else code, started, datetime.now())
        return evaluate_run(command, run_dir, plate, outcome, timeout_s)


@pytest.fixture
def exe(tmp_path) -> Path:
    path = tmp_path / "Bambu Studio" / "bambu-studio.exe"
    path.parent.mkdir()
    path.write_bytes(b"MZ not really Bambu Studio")
    return path


@pytest.fixture
def source(tmp_path) -> Path:
    return make_project(tmp_path / "Café Müller project.3mf")


def new_job(source: Path, tmp_path: Path):
    return start_job(source, jobs_root=tmp_path / "jobs")


def copies(job, names, changes=None) -> list[BatchItem]:
    """One test copy per name; the copies differ in model_settings.config, as variants do."""
    items = []
    for name in names:
        path = make_project(job.variant_path(name), {MODEL_SETTINGS: MODEL_SETTINGS_XML + f"<!-- {name} -->\n"})
        items.append(BatchItem(name, f"copy {name}", path, (changes or {}).get(name, ())))
    return items


def change(key: str, value: str = "30") -> LineChange:
    return LineChange(2, key, None, f'<metadata key="{key}" value="{value}"/>', value)


def wait_until(condition, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


# ---------------------------------------------------------------------------
# The queue


def test_every_copy_is_sliced_reported_and_logged(source, tmp_path, exe):
    job = new_job(source, tmp_path)
    fake = FakeSlicer({"V1": result_json(total=18000.0), "V2": result_json(total=20000.0)})
    seen: list[tuple[str, str]] = []
    finished: list[list[BatchItem]] = []
    runner = BatchRunner(
        exe, job, 1, parallel=2, slice_fn=fake,
        on_change=lambda item: seen.append((item.name, item.status)), on_finished=finished.append,
    )
    items = runner.run(copies(job, ["V0", "V1", "V2"]))

    assert [item.status for item in items] == ["done", "done", "done"]
    assert [item.result.total_s for item in items] == [21137.0, 18000.0, 20000.0]
    assert sorted(fake.calls) == ["V0", "V1", "V2"]
    for name in ("V0", "V1", "V2"):
        assert [status for item, status in seen if item == name] == ["slicing", "done"]
        assert (job.run_dir(name) / "result.json").is_file()
        assert not (job.run_dir(name) / "plate_1.gcode").exists()  # section 5, step 6
    assert len(finished) == 1 and runner.finished and not runner.cancelled
    assert all(item.elapsed_s is not None and item.elapsed_s >= 0 for item in items)

    log = job.log_path.read_text(encoding="utf-8")
    assert "queue: 3 copies of plate 1, 2 at a time, no cache" in log
    assert log.count("  command:   ") == 3 and "raw 0, converted 0" in log
    assert "queue finished: V0 done, V1 done, V2 done" in log


def test_keep_files_keeps_the_gcode(source, tmp_path, exe):
    job = new_job(source, tmp_path)
    BatchRunner(exe, job, 1, keep_files=True, slice_fn=FakeSlicer()).run(copies(job, ["V0"]))
    assert (job.run_dir("V0") / "plate_1.gcode").is_file()


@pytest.mark.parametrize("parallel", [1, 2, 3])
def test_no_more_slices_at_once_than_allowed(source, tmp_path, exe, parallel):
    job = new_job(source, tmp_path)
    fake = FakeSlicer(delay_s=0.15)
    BatchRunner(exe, job, 1, parallel=parallel, slice_fn=fake).run(copies(job, ["V0", "V1", "V2", "V3", "V4"]))
    assert fake.most_at_once == parallel


def test_parallel_slices_stay_between_1_and_4(source, tmp_path, exe):
    job = new_job(source, tmp_path)
    assert BatchRunner(exe, job, 1, parallel=9).parallel == 4
    assert BatchRunner(exe, job, 1, parallel=0).parallel == 1


def test_cancel_stops_running_slices_and_skips_the_queue(source, tmp_path, exe):
    job = new_job(source, tmp_path)
    fake = FakeSlicer(block=True)
    runner = BatchRunner(exe, job, 1, parallel=2, slice_fn=fake)
    runner.start(copies(job, ["V0", "V1", "V2", "V3"]))
    wait_until(lambda: fake.running == 2)
    assert [item.status for item in runner.items].count("slicing") == 2
    runner.cancel()
    assert runner.wait(10)
    assert [item.status for item in runner.items] == ["cancelled"] * 4
    assert sorted(fake.calls) == ["V0", "V1"]  # the queued copies never started
    assert "cancel: stopping running slices" in job.log_path.read_text(encoding="utf-8")


def test_a_failed_slice_doesnt_stop_the_queue(source, tmp_path, exe):
    job = new_job(source, tmp_path)
    fake = FakeSlicer({"V1": result_json(return_code=-100)})
    items = BatchRunner(exe, job, 1, slice_fn=fake).run(copies(job, ["V0", "V1", "V2"]))
    assert [item.status for item in items] == ["done", "failed", "done"]
    assert items[1].result is None
    assert "Slicing error (code -100)" in items[1].error_text() and '"Slicing failed."' in items[1].error_text()


def test_an_error_outside_bambu_studio_fails_only_its_copy(source, tmp_path, exe):
    job = new_job(source, tmp_path)
    fake = FakeSlicer()

    def slice_fn(exe, project, *args, **kwargs):
        if Path(project).stem == "V1":
            raise OSError("disk full")
        return fake(exe, project, *args, **kwargs)

    items = BatchRunner(exe, job, 1, slice_fn=slice_fn).run(copies(job, ["V0", "V1"]))
    assert [item.status for item in items] == ["done", "failed"]
    assert items[1].error_text() == "OSError: disk full"
    assert "V1: error: OSError: disk full" in job.log_path.read_text(encoding="utf-8")


def test_a_runner_runs_once_and_needs_unique_names(source, tmp_path, exe):
    job = new_job(source, tmp_path)
    items = copies(job, ["V0"])
    with pytest.raises(ValueError):
        BatchRunner(exe, job, 1, slice_fn=FakeSlicer()).start(items + items)
    runner = BatchRunner(exe, job, 1, slice_fn=FakeSlicer())
    runner.run(items)
    with pytest.raises(RuntimeError):
        runner.start(items)


def test_an_empty_queue_finishes_at_once(source, tmp_path, exe):
    runner = BatchRunner(exe, new_job(source, tmp_path), 1, slice_fn=FakeSlicer())
    assert runner.run([]) == [] and runner.finished


# ---------------------------------------------------------------------------
# The cache (section 5)


def test_a_second_measurement_reuses_the_cached_results(source, tmp_path, exe):
    cache = ResultCache(tmp_path / "cache")
    first_job = new_job(source, tmp_path)
    first = FakeSlicer({"V1": result_json(total=18000.0)})
    BatchRunner(exe, first_job, 1, cache=cache, slice_fn=first).run(copies(first_job, ["V0", "V1"]))
    assert sorted(first.calls) == ["V0", "V1"] and cache.count() == 2

    second_job = new_job(source, tmp_path)
    second = FakeSlicer()
    items = BatchRunner(exe, second_job, 1, cache=cache, slice_fn=second).run(copies(second_job, ["V0", "V1"]))
    assert second.calls == []
    assert [(item.status, item.cached) for item in items] == [("done", True), ("done", True)]
    assert [item.result.total_s for item in items] == [21137.0, 18000.0]
    assert items[0].elapsed_s is None  # nothing was sliced
    assert (second_job.run_dir("V1") / "result.json").is_file()
    assert "not sliced, result.json reused from" in second_job.log_path.read_text(encoding="utf-8")


def test_failed_slices_are_not_cached(source, tmp_path, exe):
    cache = ResultCache(tmp_path / "cache")
    job = new_job(source, tmp_path)
    BatchRunner(exe, job, 1, cache=cache, slice_fn=FakeSlicer({"V0": result_json(return_code=-51)})).run(
        copies(job, ["V0"])
    )
    assert cache.count() == 0


def test_a_damaged_cache_entry_is_sliced_again(source, tmp_path, exe):
    cache = ResultCache(tmp_path / "cache")
    job = new_job(source, tmp_path)
    items = copies(job, ["V0"])
    BatchRunner(exe, job, 1, cache=cache, slice_fn=FakeSlicer()).run(items)
    key = cache_key(items[0].path, 1, exe)
    (cache.entry(key) / "result.json").write_text("{broken", encoding="utf-8")

    job = new_job(source, tmp_path)
    fake = FakeSlicer()
    items = BatchRunner(exe, job, 1, cache=cache, slice_fn=fake).run(copies(job, ["V0"]))
    assert fake.calls == ["V0"] and items[0].status == "done" and not items[0].cached
    assert json.loads((cache.entry(key) / "result.json").read_text(encoding="utf-8"))["return_code"] == 0


def test_a_copy_without_a_cache_key_is_still_sliced(source, tmp_path, exe):
    job = new_job(source, tmp_path)
    broken = job.variant_path("V0")
    broken.write_bytes(b"not a zip file")
    fake = FakeSlicer()
    items = BatchRunner(exe, job, 1, cache=ResultCache(tmp_path / "cache"), slice_fn=fake).run(
        [BatchItem("V0", "broken", broken)]
    )
    assert fake.calls == ["V0"] and items[0].status == "done"
    assert "V0: no cache key" in job.log_path.read_text(encoding="utf-8")


def test_the_cache_key_covers_settings_entries_plate_and_bambu_studio(tmp_path, exe):
    def key(changes=None, plate=1, name="p.3mf"):
        return cache_key(make_project(tmp_path / name, changes), plate, exe)

    base = key()
    assert key(name="same content, new file.3mf") == base  # ZIP dates don't count
    assert key({MODEL_SETTINGS: model_settings_with({"wall_loops": "4"})}) != base
    assert key({PROJECT_SETTINGS: json.dumps({**SETTINGS, "wall_loops": "3"})}) != base
    assert key({"Metadata/plate_1.png": b"\x89PNG other picture"}) != base
    assert key({"Metadata/extra.txt": b"x"}) != base
    assert key(plate=2) != base
    stat = exe.stat()
    os.utime(exe, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10**9))  # a Bambu Studio update
    assert key() != base


def test_cache_key_problems_raise_cache_error(tmp_path, exe):
    (tmp_path / "broken.3mf").write_bytes(b"not a zip")
    with pytest.raises(CacheError):
        cache_key(tmp_path / "broken.3mf", 1, exe)
    with pytest.raises(CacheError):
        cache_key(make_project(tmp_path / "p.3mf"), 1, tmp_path / "missing" / "bambu-studio.exe")


def test_only_results_with_a_result_json_time_are_cached(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "result.json").write_text("{}", encoding="utf-8")
    now = datetime.now()
    run = bambu_cli.SliceRun([], run_dir, 1, ProcessOutcome(0, now, now), "done", SliceResult(total_s=1.0))
    run.result.time_source = "G-code header"  # the G-code is gone after the slice: can't be replayed
    cache = ResultCache(tmp_path / "cache")
    assert not cache.store("0" * 64, run)
    run.result.time_source = "result.json"
    assert cache.store("0" * 64, run, {"variant": "V0"})
    assert not cache.store("0" * 64, run)  # already there
    meta = json.loads((cache.entry("0" * 64) / "meta.json").read_text(encoding="utf-8"))
    assert meta["variant"] == "V0" and meta["key_format"] == "hangtime-cache-1"


def test_clear_deletes_only_cache_entries(tmp_path):
    cache = ResultCache(tmp_path / "cache")
    for name in ("a" * 64, "b" * 64, f"{'c' * 64}.{'0' * 32}.tmp", "keep"):
        (cache.root / name).mkdir(parents=True)
        (cache.root / name / "result.json").write_text("{}", encoding="utf-8")
    (cache.root / "notes.txt").write_text("mine", encoding="utf-8")
    assert cache.count() == 2
    assert cache.clear() == 2
    assert sorted(path.name for path in cache.root.iterdir()) == ["keep", "notes.txt"]
    assert ResultCache(tmp_path / "missing").clear() == 0


def test_odd_keys_are_refused(tmp_path):
    with pytest.raises(ValueError):
        ResultCache(tmp_path).entry("..\\..\\Windows")


# ---------------------------------------------------------------------------
# Sanity checks (section 5, step 7)


def done_item(name: str, data: dict, changes=()) -> BatchItem:
    result = bambu_cli.parse_result_json(data, 1)
    now = datetime.now()
    run = bambu_cli.SliceRun([], Path(name), 1, ProcessOutcome(0, now, now), "done", result)
    return BatchItem(name, name, Path(f"{name}.3mf"), changes, status="done", run=run)


BASELINE = done_item("V0", result_json()).result


def test_plausible_results_get_no_warnings():
    faster_overhangs = done_item(
        "V1", result_json(features={**FEATURES, "Overhang wall": 131.0}), (change("overhang_2_4_speed"),)
    )
    wider_supports = done_item(
        "V2", result_json(features={**FEATURES, "Support": 2341.0}), (change("support_base_pattern_spacing", "1.5"),)
    )
    assert check_against_baseline(faster_overhangs, BASELINE) == []
    assert check_against_baseline(wider_supports, BASELINE) == []


def test_an_overhang_change_without_effect_is_flagged():
    item = done_item("V1", result_json(), (change("overhang_totally_speed", "10"),))
    assert check_against_baseline(item, BASELINE) == ['No effect on "Overhang wall" time: check the nozzle variant.']
    without_overhangs = done_item("V0", result_json(features={"Outer wall": 100.0})).result
    assert check_against_baseline(item, without_overhangs) == ['No effect: the baseline has no "Overhang wall" time.']


def test_a_support_change_without_effect_is_flagged():
    item = done_item("V3", result_json(features={**FEATURES, "Support": 2556.4}), (change("support_interface_top_layers", "3"),))
    assert check_against_baseline(item, BASELINE) == [
        "No effect on Support, Support interface or Support transition time."
    ]


def test_a_big_filament_change_is_flagged():
    item = done_item("V6", result_json(weight=150.0), (change("sparse_infill_density", "15%"),))
    assert check_against_baseline(item, BASELINE) == ["Filament use changes by +26% against the baseline."]
    item = done_item("V6", result_json(weight=100.0))
    assert check_against_baseline(item, BASELINE) == []  # -16 %


def test_the_object_list_must_match_the_baseline():
    item = done_item("V1", result_json(objects=(("Modelo 2", 900000), ("Brim ear", 12))))
    assert check_against_baseline(item, BASELINE) == [
        'The sliced objects differ from the baseline: missing "Modelo 2" (910,212 triangles); '
        'extra "Brim ear" (12 triangles), "Modelo 2" (900,000 triangles).'
    ]


def test_a_reference_file_gets_only_the_general_checks():
    reference = done_item("reference", result_json(), changes=None)
    assert check_against_baseline(reference, BASELINE) == []


def test_checks_run_only_with_a_sliced_baseline():
    item = done_item("V1", result_json(), (change("overhang_2_4_speed"),))
    failed_base = BatchItem("V0", "baseline", Path("V0.3mf"), status="failed")
    apply_checks([failed_base, item])
    assert item.warnings == []
    apply_checks([done_item("V0", result_json()), item])
    assert item.warnings == ['No effect on "Overhang wall" time: check the nozzle variant.']


def test_the_runner_adds_warnings_when_the_queue_is_finished(source, tmp_path, exe):
    job = new_job(source, tmp_path)
    items = copies(job, ["V0", "V1"], {"V1": (change("overhang_2_4_speed"),)})
    BatchRunner(exe, job, 1, slice_fn=FakeSlicer()).run(items)
    assert items[0].warnings == [] and items[1].warnings == [
        'No effect on "Overhang wall" time: check the nozzle variant.'
    ]


# ---------------------------------------------------------------------------
# report.json and the command line


def test_report_json(source, tmp_path, exe):
    job = new_job(source, tmp_path)
    items = copies(job, ["V0", "V1", "V2"], {"V1": (change("wall_loops", "4"),)})
    fake = FakeSlicer({"V1": result_json(total=20000.0), "V2": result_json(return_code=-51)})
    BatchRunner(exe, job, 1, slice_fn=fake).run(items)
    write_report(job.report_path, items, plate=1, fit_safe=True)
    report = json.loads(job.report_path.read_text(encoding="utf-8"))
    assert report["plate"] == 1 and report["fit_safe"] is True
    v0, v1, v2 = report["variants"]
    assert v0["status"] == "done" and v0["total_s"] == 21137.0 and v0["changes"] == [] and not v0["cached"]
    assert v1["total_s"] == 20000.0 and v1["changes"][0]["key"] == "wall_loops" and "slicing_s" in v1
    assert v1["feature_times"]["Overhang wall"] == 650.0 and v1["weight_g"] == 119.2
    assert v2["status"] == "failed" and "Validation error (code -51)" in v2["error"] and "total_s" not in v2


def test_measure_on_the_command_line(tmp_path, monkeypatch, capsys, exe):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))  # no config.json: the defaults
    fake = FakeSlicer({"V1": result_json(total=20000.0, weight=110.0, features={**FEATURES, "Inner wall": 10.0})})
    monkeypatch.setattr(bambu_cli, "slice_plate", fake)
    project = make_project(
        tmp_path / "Figura de prueba.3mf",
        {
            PROJECT_SETTINGS: json.dumps({**SETTINGS, **RULE_SETTINGS}),
            MODEL_SETTINGS: model_settings_with({"wall_loops": "6"}),
        },
    )
    arguments = [
        "measure", str(project), "--exe", str(exe),
        "--jobs-dir", str(tmp_path / "jobs"), "--cache-dir", str(tmp_path / "cache"),
    ]
    assert cli.main(arguments) == 0
    out = capsys.readouterr().out
    assert "Slicing 2 copies of plate 1, 2 at a time (cached results in" in out
    assert "  V1  5:33, took" in out  # 20000 s
    assert "V1       4A Wall loops: 4" in out and "-0:19" in out and "-9.2 g" in out
    assert sorted(fake.calls) == ["V0", "V1"]
    (report,) = (tmp_path / "jobs").glob("*/report.json")
    assert [entry["name"] for entry in json.loads(report.read_text(encoding="utf-8"))["variants"]] == ["V0", "V1"]

    assert cli.main([*arguments, "--parallel", "1"]) == 0
    out = capsys.readouterr().out
    assert "1 at a time" in out and "  V1  5:33, cached" in out
    assert sorted(fake.calls) == ["V0", "V1"]  # nothing new was sliced

    assert cli.main([*arguments, "--no-cache"]) == 0
    assert "without the cache" in capsys.readouterr().out and len(fake.calls) == 4

    assert cli.main(["clear-cache", "--cache-dir", str(tmp_path / "cache")]) == 0
    assert "Deleted 2 cached results from" in capsys.readouterr().out


def test_ctrl_c_cancels_the_queue(capsys):
    class Runner:
        items: list = []
        cancelled = False
        waits = 0

        def wait(self, timeout):
            self.waits += 1
            if self.waits == 1:
                raise KeyboardInterrupt
            return self.waits > 3

        def cancel(self):
            self.cancelled = True

    runner = Runner()
    cli._wait_for(runner, cli._StatusPrinter(width=4))
    assert runner.cancelled and runner.waits == 4
    assert "Cancelling: stopping Bambu Studio..." in capsys.readouterr().out
