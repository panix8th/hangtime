from __future__ import annotations

import zipfile

import pytest

from hangtime import cli
from hangtime.core import threemf
from hangtime.core.threemf import PROJECT_SETTINGS, ProjectError, check_project_archive


def _make_3mf(path, entries: dict[str, bytes]):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return path


def test_a_project_passes_and_gcode_entries_are_listed(tmp_path):
    project = _make_3mf(
        tmp_path / "p.3mf",
        {
            "3D/3dmodel.model": b"<model/>",
            PROJECT_SETTINGS: b"{}",
            "Metadata/plate_1.gcode": b"; G-code",
            "Metadata/plate_1.gcode.md5": b"0123",
        },
    )
    check = check_project_archive(project)
    assert check.entry_count == 4
    assert check.gcode_entries == ("Metadata/plate_1.gcode", "Metadata/plate_1.gcode.md5")


def test_a_plain_model_export_is_refused(tmp_path):
    model = _make_3mf(tmp_path / "model.3mf", {"3D/3dmodel.model": b"<model/>"})
    with pytest.raises(ProjectError, match="isn't a Bambu Studio project"):
        check_project_archive(model)


def test_a_file_that_isnt_a_zip_is_refused(tmp_path):
    broken = tmp_path / "broken.3mf"
    broken.write_bytes(b"not a zip")
    with pytest.raises(ProjectError, match="can't be opened"):
        check_project_archive(broken)


def test_too_many_entries_are_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(threemf, "MAX_ENTRIES", 2)
    project = _make_3mf(tmp_path / "p.3mf", {"a": b"", "b": b"", PROJECT_SETTINGS: b"{}"})
    with pytest.raises(ProjectError, match="entries"):
        check_project_archive(project)


def test_too_much_uncompressed_data_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(threemf, "MAX_UNCOMPRESSED_BYTES", 10)
    project = _make_3mf(tmp_path / "p.3mf", {PROJECT_SETTINGS: b"x" * 100})
    with pytest.raises(ProjectError, match="2 GB"):
        check_project_archive(project)


def test_cli_explains_and_stops_for_a_non_project(tmp_path, capsys):
    model = _make_3mf(tmp_path / "model.3mf", {"3D/3dmodel.model": b"<model/>"})
    assert cli.main(["slice", str(model)]) == 2
    assert "isn't a Bambu Studio project" in capsys.readouterr().err
    assert cli.main(["slice", str(tmp_path / "missing.3mf")]) == 2
