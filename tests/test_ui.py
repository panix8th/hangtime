"""The window (milestone 5). Runs offscreen; a fake slicer stands in for Bambu Studio.

Every test uses its own config.json, job folder and cache under tmp_path, so
nothing touches %LOCALAPPDATA%\\Hangtime.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import hashlib  # noqa: E402
import json  # noqa: E402
import time  # noqa: E402
import zipfile  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from PySide6.QtCore import QMimeData, QUrl  # noqa: E402
from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox  # noqa: E402
from synthetic_3mf import RULE_SETTINGS, make_project, settings_with  # noqa: E402
from test_batch import FakeSlicer, result_json  # noqa: E402

from hangtime.core import batch, rules, threemf  # noqa: E402
from hangtime.core.bambu_cli import SliceResult  # noqa: E402
from hangtime.core.batch import BatchItem  # noqa: E402
from hangtime.core.config import Config, load_config, save_config  # noqa: E402
from hangtime.core.export import sliced_path  # noqa: E402
from hangtime.core.threemf import PROJECT_SETTINGS, read_project, read_thumbnails  # noqa: E402
from hangtime.ui import theme  # noqa: E402
from hangtime.ui.main_window import MainWindow  # noqa: E402
from hangtime.ui.results import ResultsTable, ordered  # noqa: E402
from hangtime.ui.settings_dialog import SettingsDialog  # noqa: E402
from hangtime.ui.suggestions import SuggestionsPanel, measure_summary  # noqa: E402
from hangtime.ui.time_chart import NOT_IN_BREAKDOWN, OTHER, breakdown, build_chart, tick_step_s  # noqa: E402


@pytest.fixture(scope="session")
def app() -> QApplication:
    instance = QApplication.instance() or QApplication([])
    theme.apply_theme(instance)
    return instance


def wait_until(app: QApplication, condition, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("timed out waiting")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def exe(tmp_path) -> Path:
    path = tmp_path / "Bambu Studio" / "bambu-studio.exe"
    path.parent.mkdir()
    path.write_bytes(b"MZ not really Bambu Studio")
    return path


@pytest.fixture
def project_file(tmp_path) -> Path:
    """Plate 1 holds the cube: rule 1 (overhang speeds 8..11) and rule 4 (6 wall loops) fire."""
    return make_project(tmp_path / "Test project.3mf", {PROJECT_SETTINGS: settings_with(**RULE_SETTINGS)})


def slice_results() -> dict[str, dict]:
    """Like Bambu Studio 02.09.02.62: "Undefined" repeats the travel time, so the features
    add up to the total plus "Undefined"."""

    def made(outer: float, overhang: float, inner: float, weight: float) -> dict:
        features = {"Outer wall": outer, "Inner wall": inner, "Overhang wall": overhang, "Travel": 2335.0, "Undefined": 2333.0}
        return result_json(total=outer + inner + overhang + 2335.0, weight=weight, features=features)

    return {
        "V0": made(4788, 650, 3588, 119.2),
        "V1": made(2200, 131, 3588, 119.2),
        "V2": made(4788, 650, 3000, 109.8),
        "Vall": made(2200, 131, 3000, 106.5),
    }


@pytest.fixture
def window_factory(app, tmp_path, exe):
    windows: list[MainWindow] = []

    def make(slicer=None) -> MainWindow:
        config = Config(bambu_studio_path=str(exe))
        window = MainWindow(
            config,
            jobs_root=tmp_path / "jobs",
            cache_root=tmp_path / "cache",
            slice_fn=slicer or FakeSlicer(slice_results()),
            config_path=tmp_path / "config.json",
        )
        windows.append(window)
        return window

    yield make
    for window in windows:
        if window.measurement is not None and window.measurement.running:
            window.measurement.cancel()
            window.measurement.wait_stopped(20)
        window.close()
        window.deleteLater()
    app.processEvents()


def open_and_wait(app: QApplication, window: MainWindow, path: Path) -> None:
    window.open_file(path)
    wait_until(app, lambda: window.analysis is not None)


def measure_and_wait(app: QApplication, window: MainWindow) -> None:
    """Until the window has shown the outcome (its state is set in the GUI thread)."""
    window.start_measure()
    wait_until(app, lambda: window.measurement is not None and window.measurement.state in ("finished", "cancelled", "failed"), 30)


# ---------------------------------------------------------------------------
# Remembered state (section 6) and plate pictures


def test_recent_files_keep_the_last_five_newest_first(tmp_path):
    config = Config()
    for number in range(7):
        config.remember_file(tmp_path / f"p{number}.3mf")
    config.remember_file(tmp_path / "P3.3MF")  # the same file in other case: moves to the front
    assert [Path(item).name for item in config.recent_files] == ["P3.3MF", "p6.3mf", "p5.3mf", "p4.3mf", "p2.3mf"]
    assert config.last_folder == str(tmp_path)
    config.window_geometry = "AdnQywADAAA="
    save_config(config, tmp_path / "config.json")
    loaded = load_config(tmp_path / "config.json")
    assert loaded.recent_files == config.recent_files
    assert loaded.last_folder == config.last_folder and loaded.window_geometry == config.window_geometry


def test_bad_remembered_values_are_ignored(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"recent_files": ["a.3mf", 5, None, ""], "last_folder": 3, "window_geometry": []}))
    config = load_config(path)
    assert config.recent_files == ["a.3mf"] and config.last_folder is None and config.window_geometry is None


def test_plate_pictures_are_read_into_memory(project_file, monkeypatch):
    project = read_project(project_file)
    assert read_thumbnails(project) == {1: b"\x89PNG\r\n\x1a\n"}  # plate 2's picture is missing
    monkeypatch.setattr(threemf, "MAX_THUMBNAIL_BYTES", 4)
    assert read_thumbnails(project) == {}


def test_wordmark_font_is_archivo_extra_bold_italic_at_125_percent_width(app):
    font = theme.wordmark_font(20)
    assert font.family() == "Archivo"
    assert font.italic() and font.weight() == QFont.Weight.ExtraBold
    assert font.variableAxisValue(QFont.Tag("wdth")) == 125


# ---------------------------------------------------------------------------
# Where the time goes (section 6, item 5)


def result(total: float, features: dict[str, float]) -> SliceResult:
    return SliceResult(total_s=total, feature_times=features)


def test_undefined_is_left_out_when_it_repeats_the_travel_time():
    times = breakdown(result(1000 + 2335, {"Outer wall": 1000, "Travel": 2335, "Undefined": 2333}))
    assert times == {"Outer wall": 1000, "Travel": 2335}
    kept = breakdown(result(5000, {"Outer wall": 1000, "Undefined": 500}))  # adds up to less than the total
    assert kept == {"Outer wall": 1000, "Undefined": 500, NOT_IN_BREAKDOWN: 3500}


def test_colours_follow_the_baseline_order_and_the_rest_is_other():
    names = [f"F{index}" for index in range(10)]
    base = {name: 1000.0 - index * 50 for index, name in enumerate(names)}  # F0 biggest
    faster = dict(base, F0=100.0)  # F0 shrinks a lot in the variant
    chart = build_chart([("V0", result(sum(base.values()) + 30, base)), ("V1", result(sum(faster.values()), faster))])
    assert [item.name for item in chart.series] == [*names[:8], OTHER]
    assert [item.colour for item in chart.series[:8]] == list(theme.SERIES)
    assert chart.series[-1].members == ("F8", "F9", NOT_IN_BREAKDOWN)
    # Same order and colour in every bar; one scale for all bars.
    for bar in chart.bars:
        assert [item.name for item, _ in bar.segments] == [item.name for item in chart.series]
    assert dict((item.name, seconds) for item, seconds in chart.bars[1].segments)["F0"] == 100.0
    assert chart.scale_s == pytest.approx(sum(base.values()) + 30)


def test_time_axis_steps_are_round():
    assert tick_step_s(6 * 3600, 900) == 1800  # 6 hours across 900 px: a tick every 30 minutes (75 px apart)
    assert tick_step_s(6 * 3600, 600) == 3600  # narrower: every hour
    assert tick_step_s(20 * 60, 900) == 5 * 60
    assert tick_step_s(0, 900) == 3600


# ---------------------------------------------------------------------------
# Results (section 6, item 4)


def done_item(name: str, total: float | None, status: str = batch.DONE) -> BatchItem:
    item = BatchItem(name, f"{name} changes", Path(f"{name}.3mf"))
    item.status = status
    if total is not None:
        from hangtime.core.bambu_cli import ProcessOutcome, SliceRun
        from datetime import datetime

        now = datetime.now()
        item.run = SliceRun([], Path("."), 1, ProcessOutcome(0, now, now), "done", SliceResult(total_s=total, weight_g=100.0))
    return item


def test_results_show_the_baseline_first_then_fastest_first(app):
    items = [
        done_item("V1", 18000),
        done_item("V2", None, batch.FAILED),
        done_item("V0", 21137),
        done_item("V3", 16880),
    ]
    assert [item.name for item in ordered(items)] == ["V0", "V3", "V1", "V2"]
    table = ResultsTable()
    table.set_items(items)
    assert [table.item(row, 0).text() for row in range(table.rowCount())] == ["V0", "V3", "V1", "V2"]
    assert table.item(0, 0).font().bold()
    assert table.item(1, 2).text() == "4:41" and table.item(1, 3).text().startswith("-1:11")
    assert table.item(3, 6).text() == "Failed"


# ---------------------------------------------------------------------------
# Suggestions (section 6, item 3; section 4)


def test_one_option_per_rule_and_single_objects_can_be_unticked(app, project_file):
    project = read_project(project_file)
    analysis = rules.analyze(project, project.plate(1), fit_safe=True)
    panel = SuggestionsPanel()
    panel.set_analysis(analysis)
    rows = {row.suggestion.id: row for row in panel._rows}
    assert {"1A", "1B", "4A", "4B"} <= set(rows)
    assert not rows["1B"].check.isEnabled()  # locked in fit-safe mode
    assert rows["4A"].check.isChecked() and not rows["4B"].check.isChecked()

    rows["4B"].check.click()
    assert analysis.find("4B").ticked and not analysis.find("4A").ticked
    assert rows["4B"].check.isChecked() and not rows["4A"].check.isChecked()

    cube = next(iter(rows["4B"].object_checks.values()))
    cube.click()  # its only object unticked: nothing left to change
    assert not analysis.find("4B").ticked and not rows["4B"].check.isChecked()
    rows["4B"].check.click()  # ticked again: the object comes back
    assert analysis.find("4B").objects and cube.isChecked()
    assert "2 test copies" in measure_summary(analysis) and "Vall" in measure_summary(analysis)


# ---------------------------------------------------------------------------
# The window


def test_open_measure_and_show_the_results(app, window_factory, project_file, tmp_path):
    before = sha256(project_file)
    window = window_factory()
    open_and_wait(app, window, project_file)
    assert window.plates.selected == 1
    assert {s.id for s in window.analysis.ticked} == {"1A", "4A"}

    measure_and_wait(app, window)
    measurement = window.measurement
    assert measurement.state == "finished"
    assert [item.name for item in measurement.items] == ["V0", "V1", "V2", "Vall"]
    assert all(item.status == batch.DONE for item in measurement.items)
    assert [window.results.item(row, 0).text() for row in range(window.results.rowCount())] == ["V0", "Vall", "V1", "V2"]
    assert [bar.variant for bar in window.chart.data.bars] == ["V0", "Vall", "V1", "V2"]
    assert "Undefined" not in [item.name for item in window.chart.data.series]
    assert measurement.job.report_path.is_file()
    assert window.changes.text.toPlainText().count("after") >= 1

    assert sha256(project_file) == before  # the opened file is never modified
    assert Path(measurement.job.root).parent == tmp_path / "jobs"
    window.close()
    saved = load_config(tmp_path / "config.json")
    assert saved.recent_files == [str(project_file.absolute())] and saved.window_geometry


def test_fit_safe_switch_keeps_the_choices(app, window_factory, project_file):
    window = window_factory()
    open_and_wait(app, window, project_file)
    window.suggestions.suggestion_toggled(window.analysis.find("4B"), True)
    first = window.analysis
    window.plates.fit_safe.setChecked(False)
    wait_until(app, lambda: window.analysis is not first)
    assert window.analysis.find("4B").ticked and not window.analysis.find("4A").ticked
    assert not window.analysis.find("1B").locked and not window.analysis.find("1B").ticked


def test_closing_while_slicing_asks_and_stops_every_slice(app, window_factory, project_file, monkeypatch):
    slicer = FakeSlicer(slice_results(), block=True)  # slices until cancelled
    window = window_factory(slicer)
    open_and_wait(app, window, project_file)
    window.start_measure()
    wait_until(app, lambda: slicer.running > 0)
    questions: list[str] = []

    def answer(answer_button):
        def question(parent, title, text, *args, **kwargs):
            questions.append(text)
            return answer_button

        return question

    monkeypatch.setattr(QMessageBox, "question", answer(QMessageBox.StandardButton.No))
    assert not window.close()  # "No": the window stays and keeps slicing
    assert window.measurement.running

    monkeypatch.setattr(QMessageBox, "question", answer(QMessageBox.StandardButton.Yes))
    assert window.close()
    assert questions == ["Cancel running slices and quit?"] * 2
    assert not window.measurement.running and slicer.running == 0
    assert all(item.status in batch.FINAL_STATES for item in window.measurement.items)
    assert window.measurement.state == "cancelled" and window.measurement.job.report_path.is_file()


def test_closing_while_writing_copies_stops_before_slicing(app, window_factory, project_file, monkeypatch):
    import threading

    from hangtime.ui import measure

    release = threading.Event()
    writing = threading.Event()
    real_write = measure.write_variant

    def slow_write(*args, **kwargs):
        writing.set()
        release.wait(20)
        return real_write(*args, **kwargs)

    monkeypatch.setattr(measure, "write_variant", slow_write)
    slicer = FakeSlicer(slice_results())
    window = window_factory(slicer)
    open_and_wait(app, window, project_file)
    window.start_measure()
    wait_until(app, writing.is_set)

    def question(*args, **kwargs):
        release.set()  # the copy being written finishes; the next one is never started
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", question)
    assert window.close()
    measurement = window.measurement
    assert measurement.state == "cancelled" and not measurement.running
    assert slicer.calls == []
    assert measurement.job.log_path.read_text(encoding="utf-8").rstrip().endswith("cancelled before slicing")


def test_a_file_changed_after_opening_is_not_measured(app, window_factory, project_file, monkeypatch):
    window = window_factory()
    open_and_wait(app, window, project_file)
    make_project(project_file, {PROJECT_SETTINGS: settings_with(**RULE_SETTINGS, wall_loops="3")})
    warnings: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text, *a, **k: warnings.append(text))
    measure_and_wait(app, window)
    assert window.measurement.state == "failed"
    assert "changed on disk after it was opened" in warnings[0]


def test_error_minus_24_offers_allow_newer_file(app, window_factory, project_file, monkeypatch):
    results = slice_results()
    results["V0"] = result_json(return_code=-24)
    window = window_factory(FakeSlicer(results))
    open_and_wait(app, window, project_file)
    asked: list[str] = []
    monkeypatch.setattr(QMessageBox, "question", lambda parent, title, text, *a, **k: asked.append(text) or QMessageBox.StandardButton.No)
    measure_and_wait(app, window)
    assert [item.name for item in window.measurement.newer_file_failures()] == ["V0"]
    assert asked and "--allow-newer-file" in asked[0]


# ---------------------------------------------------------------------------
# Export (section 6, item 7)


class SlicerForExport(FakeSlicer):
    """The batch tests' fake slicer, plus the sliced 3MF that --export-3mf writes into the run folder."""

    def __call__(self, exe, project, plate, run_dir, *, export_3mf_name=None, **kwargs):
        run = super().__call__(exe, project, plate, run_dir, **kwargs)
        if export_3mf_name and run.ok:
            with zipfile.ZipFile(Path(run_dir) / export_3mf_name, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr(f"Metadata/plate_{plate}.gcode", "; G-code\n")
        return run


def measured_window(app, window_factory, project_file, slicer=None) -> MainWindow:
    window = window_factory(slicer)
    open_and_wait(app, window, project_file)
    measure_and_wait(app, window)
    return window


def save_as(monkeypatch, path: Path, seen: list | None = None) -> None:
    def dialog(parent, caption, directory, *args, **kwargs):
        if seen is not None:
            seen.append(directory)
        return str(path), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", dialog)


def test_export_saves_the_measured_copy_and_the_sliced_file(app, window_factory, project_file, monkeypatch):
    slicer = SlicerForExport(slice_results())
    window = measured_window(app, window_factory, project_file, slicer)
    assert window.results.selected_variant() == "Vall"  # the fastest copy is selected
    assert window.export_button.isEnabled() and "Vall" in window.export_note.text()
    before = sha256(project_file)

    target = project_file.parent / "Test project - faster plate 1.3mf"
    suggested: list[str] = []
    save_as(monkeypatch, target, suggested)
    window.sliced_check.setChecked(True)
    window.export_selected()
    wait_until(app, lambda: not window._exporting)

    assert suggested == [str(target)]  # section 6: "<original name> - faster plate N.3mf" next to the original
    vall = next(item for item in window.measurement.items if item.name == "Vall")
    assert target.read_bytes() == vall.path.read_bytes()  # what was measured is what gets printed
    with zipfile.ZipFile(sliced_path(target)) as archive:
        assert "Metadata/plate_1.gcode" in archive.namelist()
    assert slicer.calls[-1] == "Vall"
    assert "as measured" in window.export_result.text()
    assert sha256(project_file) == before
    log = window.measurement.job.log_path.read_text(encoding="utf-8")
    assert f"exported Vall to {target}" in log
    assert f"saved the sliced file {sliced_path(target)}" in log


def test_v0_cant_be_exported(app, window_factory, project_file):
    window = measured_window(app, window_factory, project_file)
    window.results.selectRow(0)
    assert window.results.selected_variant() == "V0"
    assert not window.export_button.isEnabled() and not window.export_action.isEnabled()
    assert "nothing to export" in window.export_note.text()


def test_export_never_writes_the_opened_file_and_asks_before_replacing(app, window_factory, project_file, monkeypatch, tmp_path):
    window = measured_window(app, window_factory, project_file)
    before = sha256(project_file)
    warnings: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text, *a, **k: warnings.append(text))
    save_as(monkeypatch, Path(str(project_file).upper()))
    window.export_selected()
    assert "never writes over it" in warnings[0] and not window._exporting
    assert sha256(project_file) == before

    other = tmp_path / "other.3mf"
    other.write_bytes(b"keep me")
    asked: list[str] = []
    monkeypatch.setattr(QMessageBox, "question", lambda parent, title, text, *a, **k: asked.append(text) or QMessageBox.StandardButton.No)
    save_as(monkeypatch, other)
    window.export_selected()
    assert "already exists" in asked[0] and not window._exporting
    assert other.read_bytes() == b"keep me"


def test_the_extra_slice_can_be_cancelled_and_stops_when_closing(app, window_factory, project_file, monkeypatch, tmp_path):
    slicer = SlicerForExport(slice_results())
    window = measured_window(app, window_factory, project_file, slicer)
    slicer.block = True  # from now on a slice runs until it's cancelled
    window.sliced_check.setChecked(True)

    first = tmp_path / "first.3mf"
    save_as(monkeypatch, first)
    window.export_selected()
    wait_until(app, lambda: slicer.running > 0)
    assert not window.export_cancel_button.isHidden()
    assert not window.export_button.isEnabled() and not window.open_button.isEnabled()  # locked while exporting
    window.cancel_export()
    wait_until(app, lambda: not window._exporting)
    assert first.is_file() and not sliced_path(first).exists()  # the project is saved before the extra slice
    assert "cancelled" in window.export_result.text()

    second = tmp_path / "second.3mf"
    save_as(monkeypatch, second)
    window.export_selected()
    wait_until(app, lambda: slicer.running > 0)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    assert window.close()
    assert slicer.running == 0 and not sliced_path(second).exists()


def test_dropped_files_must_be_one_local_3mf(tmp_path):
    def mime(*names: str) -> QMimeData:
        data = QMimeData()
        data.setUrls([QUrl.fromLocalFile(str(tmp_path / name)) for name in names])
        return data

    assert MainWindow.dropped_path(mime("a.3mf")) == tmp_path / "a.3mf"
    assert MainWindow.dropped_path(mime("a.stl")) is None
    assert MainWindow.dropped_path(mime("a.3mf", "b.3mf")) is None


def test_settings_dialog_saves_valid_values_only(app, tmp_path, exe, monkeypatch):
    from hangtime.core.cache import ResultCache

    config = Config(bambu_studio_path=str(exe), parallel_slices=2)
    dialog = SettingsDialog(config, ResultCache(tmp_path / "cache"), test_target=None, jobs_root=tmp_path, busy=False)
    assert (dialog.parallel.minimum(), dialog.parallel.maximum()) == (1, 4)
    assert dialog.version_label.text().startswith("Version")
    warnings: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text, *a, **k: warnings.append(text))
    dialog.path_edit.setText(str(tmp_path / "notepad.exe"))
    dialog.accept()
    assert warnings and config.bambu_studio_path == str(exe)  # refused: not a bambu-studio.exe
    dialog.path_edit.setText(str(exe))
    dialog.parallel.setValue(3)
    dialog.timeout.setValue(45)
    dialog.keep_files.setChecked(True)
    dialog.accept()
    assert (config.parallel_slices, config.timeout_minutes, config.keep_debug_files) == (3, 45.0, True)
