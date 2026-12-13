from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import hangtime.core
from hangtime import __version__
from hangtime.core.config import Config, app_data_dir, load_config, save_config
from hangtime.core.jobs import short_name, start_job


def test_short_names_are_ascii_and_short():
    assert short_name("Figura da My Melody - Sanrio - NO AMS.3mf") == "Figura-da-My-Melody-Sanr"
    assert short_name("Café Müller.3mf") == "Cafe-Muller"
    assert short_name("圣诞节玉桂狗.3mf") == "project"
    assert len(short_name("x" * 300 + ".3mf")) == 24


def test_a_job_copies_the_input_and_never_touches_it(tmp_path):
    source = tmp_path / "Café Müller – long name.3mf"
    source.write_bytes(b"PK original")
    when = datetime(2026, 12, 13, 16, 30, 12)
    job = start_job(source, jobs_root=tmp_path / "jobs", now=when)
    assert job.root.name == "20261213-163012-Cafe-Muller-long-name"
    assert job.input_copy.read_bytes() == b"PK original"
    assert source.read_bytes() == b"PK original"
    assert start_job(source, jobs_root=tmp_path / "jobs", now=when).root.name.endswith("-2")
    job.log("slice plate 1")
    log = job.log_path.read_text(encoding="utf-8")
    assert f"Hangtime {__version__}" in log and str(source) in log and "slice plate 1" in log


def test_config_round_trip_keeps_unknown_keys(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"bambu_studio_path": "D:/BS/bambu-studio.exe", "parallel_slices": 9, "later": [1]}))
    config = load_config(path)
    assert config.bambu_studio_path == "D:/BS/bambu-studio.exe"
    assert config.parallel_slices == 4  # 1 to 4
    assert config.extra == {"later": [1]}
    save_config(config, path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["later"] == [1] and data["parallel_slices"] == 4


def test_missing_or_broken_config_gives_defaults(tmp_path):
    assert load_config(tmp_path / "missing.json") == Config()
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert load_config(broken) == Config()


def test_app_folder_is_under_localappdata(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert app_data_dir() == tmp_path / "Hangtime"


def test_core_does_not_import_qt():
    core = Path(hangtime.core.__file__).parent
    qt_import = re.compile(r"^\s*(?:from|import)\s+(?:PySide6|PyQt\d|shiboken6)\b", re.MULTILINE)
    assert [p.name for p in core.glob("*.py") if qt_import.search(p.read_text(encoding="utf-8"))] == []
