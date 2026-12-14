"""Export (milestone 6): the saved project is the measured test copy, checked again, and the
file the user opened is never written. A fake slicer stands in for --export-3mf."""

from __future__ import annotations

import hashlib
import json
import zipfile
from datetime import datetime
from pathlib import Path

import pytest
from synthetic_3mf import make_project
from test_batch import result_json

from hangtime.core.bambu_cli import ProcessOutcome, build_slice_command, evaluate_run
from hangtime.core.export import (
    ExportError,
    check_target,
    default_export_name,
    export_project,
    export_sliced,
    project_stem,
    sliced_path,
)
from hangtime.core.threemf import read_project
from hangtime.core.variants import Edit, FitSafeError, VariantError, write_variant

EDITS = (Edit(5, "wall_loops", "4"), Edit(5, "top_shell_layers", "5"))


class SlicerWritingExport:
    """Like bambu-studio.exe with --export-3mf: result.json, the G-code and the sliced 3MF,
    which the CLI puts into --outputdir under the bare name it was given (section 2)."""

    def __init__(self, code: int = 0, writes_file: bool = True, total: float = 16880.0):
        self.code, self.writes_file, self.total = code, writes_file, total
        self.calls: list[tuple[str, str | None]] = []

    def __call__(self, exe, project, plate, run_dir, *, timeout_s, allow_newer_file=False, export_3mf_name=None, cancel=None, **_):
        run_dir = Path(run_dir).absolute()
        run_dir.mkdir(parents=True, exist_ok=False)
        self.calls.append((Path(project).name, export_3mf_name))
        started = datetime.now()
        data = result_json(total=self.total, return_code=self.code)
        (run_dir / "result.json").write_text(json.dumps(data), encoding="utf-8")
        if self.code == 0:
            (run_dir / f"plate_{plate}.gcode").write_text("; G-code\n", encoding="utf-8")
            if self.writes_file and export_3mf_name:
                with zipfile.ZipFile(run_dir / export_3mf_name, "w", zipfile.ZIP_DEFLATED) as archive:
                    archive.writestr(f"Metadata/plate_{plate}.gcode", "; G-code\n")
        command = build_slice_command(exe, Path(project), plate, run_dir, export_3mf_name=export_3mf_name)
        outcome = ProcessOutcome(self.code + 2**32 if self.code < 0 else self.code, started, datetime.now())
        return evaluate_run(command, run_dir, plate, outcome, timeout_s)


def sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@pytest.fixture
def exe(tmp_path) -> Path:
    path = tmp_path / "Bambu Studio" / "bambu-studio.exe"
    path.parent.mkdir()
    path.write_bytes(b"MZ not really Bambu Studio")
    return path


@pytest.fixture
def opened(tmp_path) -> Path:
    """The file the user opened, saved sliced: it holds stale G-code."""
    folder = tmp_path / "Modelle Ü"
    folder.mkdir()
    return make_project(folder / "Figura da My Melody - Sanrio.3mf", {"Metadata/plate_1.gcode": "; old G-code\n"})


@pytest.fixture
def job(tmp_path, opened) -> tuple:
    """A job folder: the copy of the opened file and a measured test copy written from it."""
    root = tmp_path / "job"
    (root / "variants").mkdir(parents=True)
    copy = root / "input.3mf"
    copy.write_bytes(opened.read_bytes())
    project = read_project(copy)
    return project, write_variant(project, 1, EDITS, root / "variants" / "V1.3mf").path


def test_default_names():
    original = Path(r"C:\Models\Figura da My Melody - Sanrio - NO AMS.3mf")
    assert default_export_name(original, 1) == "Figura da My Melody - Sanrio - NO AMS - faster plate 1.3mf"
    assert default_export_name(Path("Benchy.gcode.3mf"), 2) == "Benchy - faster plate 2.3mf"
    assert sliced_path(Path(r"C:\Out\Benchy - faster plate 2.3mf")) == Path(r"C:\Out\Benchy - faster plate 2.gcode.3mf")
    assert project_stem("Café ü.3MF") == "Café ü"


def test_the_export_is_the_measured_copy_and_the_input_stays(tmp_path, opened, job):
    project, measured = job
    before = sha256(opened)
    target = opened.parent / default_export_name(opened, 1)
    saved = export_project(project, 1, EDITS, measured, target, opened=opened, fit_safe=True)
    assert saved == target.absolute()
    assert target.read_bytes() == measured.read_bytes()  # what was measured is what gets printed
    assert sha256(opened) == before
    assert sorted(path.name for path in opened.parent.iterdir()) == sorted([opened.name, target.name])  # no partial file
    with zipfile.ZipFile(target) as archive:
        assert "Metadata/plate_1.gcode" not in archive.namelist()  # stale G-code stays out


def test_the_opened_file_is_never_written(opened, job):
    project, measured = job
    before = sha256(opened)
    for spelling in (opened, Path(str(opened).upper()), opened.parent / "." / opened.name):
        with pytest.raises(ExportError, match="the file you opened"):
            export_project(project, 1, EDITS, measured, spelling, opened=opened, fit_safe=True, overwrite=True)
    assert sha256(opened) == before
    with pytest.raises(ExportError, match="own job files"):
        export_project(project, 1, EDITS, measured, measured, opened=opened, fit_safe=True, overwrite=True)


def test_other_files_are_replaced_only_when_allowed(tmp_path, opened, job):
    project, measured = job
    target = tmp_path / "taken.3mf"
    target.write_bytes(b"someone else's file")
    with pytest.raises(ExportError, match="already exists"):
        export_project(project, 1, EDITS, measured, target, opened=opened, fit_safe=True)
    assert target.read_bytes() == b"someone else's file"
    export_project(project, 1, EDITS, measured, target, opened=opened, fit_safe=True, overwrite=True)
    assert target.read_bytes() == measured.read_bytes()


def test_a_copy_that_doesnt_match_its_changes_is_not_saved(tmp_path, opened, job):
    project, measured = job
    target = tmp_path / "out.3mf"
    with pytest.raises(VariantError, match="Check failed"):
        export_project(project, 1, EDITS[:1], measured, target, opened=opened, fit_safe=True)
    assert not target.exists()
    assert not list(tmp_path.glob("*.partial"))


def test_fit_safe_mode_holds_for_exports(tmp_path, opened, job):
    project, measured = job
    with pytest.raises(FitSafeError):
        export_project(
            project, 1, [Edit(5, "layer_height", "0.3")], measured, tmp_path / "out.3mf", opened=opened, fit_safe=True
        )


def test_targets_must_be_3mf_in_an_existing_folder(tmp_path, opened):
    with pytest.raises(ExportError, match=r"\.3mf"):
        check_target(tmp_path / "out.stl", opened=opened)
    with pytest.raises(ExportError, match="doesn't exist"):
        check_target(tmp_path / "missing" / "out.3mf", opened=opened)


def test_the_sliced_file_is_saved_next_to_the_export(tmp_path, opened, job, exe):
    _, measured = job
    slicer = SlicerWritingExport()
    target = opened.parent / "Figura - faster plate 1.gcode.3mf"
    run = export_sliced(exe, measured, 1, tmp_path / "job" / "runs" / "V1-export", target, opened=opened, slice_fn=slicer)
    assert run.ok and run.result.total_s == 16880
    assert slicer.calls == [("V1.3mf", "sliced.3mf")]  # the measured copy, and a bare file name (section 2)
    assert "--export-3mf" in run.command
    with zipfile.ZipFile(target) as archive:
        assert archive.namelist() == ["Metadata/plate_1.gcode"]
    assert not (run.run_dir / "sliced.3mf").exists() and not run.gcode_path.exists()  # debug files not kept


def test_nothing_is_saved_when_the_slice_fails(tmp_path, opened, job, exe):
    _, measured = job
    target = tmp_path / "out.gcode.3mf"
    run = export_sliced(exe, measured, 1, tmp_path / "run", target, opened=opened, slice_fn=SlicerWritingExport(code=-100))
    assert not run.ok and not target.exists()
    with pytest.raises(ExportError, match="didn't write the sliced file"):
        export_sliced(exe, measured, 1, tmp_path / "run2", target, opened=opened, slice_fn=SlicerWritingExport(writes_file=False))
    assert not target.exists()
    with pytest.raises(ExportError, match="the file you opened"):
        export_sliced(exe, measured, 1, tmp_path / "run3", opened, opened=opened, overwrite=True, slice_fn=SlicerWritingExport())
