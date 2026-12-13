"""Tests for finding and running bambu-studio.exe and reading its result.json."""

from __future__ import annotations

import copy
import ctypes
import json
import os
import shutil
import sys
import textwrap
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest

from hangtime.core import bambu_cli
from hangtime.core.bambu_cli import (
    ProcessOutcome,
    SlicedObject,
    build_slice_command,
    describe_exit_code,
    evaluate_run,
    file_version,
    find_bambu_studio,
    parse_duration,
    parse_result_json,
    paths_from_uninstall_entry,
    read_gcode_header_times,
    run_process,
    signed_exit_code,
    slice_plate,
)

# The shape of Bambu Studio 02.09.02.62's result.json (section 2), trimmed to the fields Hangtime reads.
SUCCESS = {
    "return_code": 0,
    "error_string": "Success.",
    "plate_index": 1,
    "sliced_plates": [
        {
            "id": 1,
            "total_predication": 21840.5,
            "main_predication": 21600.0,
            "warning_message": "",
            "feature_type_times": {"Outer wall": 812.3, "Overhang wall": 4100.0, "Support": 900.1, "Travel": 600.2},
            "filaments": [{"id": 4, "filament_id": "GFA00", "total_used_g": 98.4, "main_used_g": 97.9}],
            "objects": [{"id": 2, "name": "Modelo 2", "triangle_count": 910212}],
        }
    ],
}

ERROR = {
    "return_code": -51,
    "error_string": "Some objects are too close to each other.",
    "plate_index": 1,
    "sliced_plates": [],
}

HEADER = (
    "; HEADER_BLOCK_START\n"
    "; BambuStudio 02.09.02.62\n"
    "; model printing time: 5h 47m 8s; total estimated time: 5h 52m 16s\n"
    "; total layer number: 997\n"
    "; HEADER_BLOCK_END\n"
)

EXE = Path(r"C:\Program Files\Bambu Studio\bambu-studio.exe")
PROJECT = Path(r"C:\Jobs\Figura da My Melody - Sanrio - NO AMS.3mf")
OUTDIR = Path(r"C:\Jobs\runs\V0")


# --- exit codes -------------------------------------------------------------


def test_exit_codes_convert_from_unsigned():
    assert signed_exit_code(4294967196) == -100
    assert signed_exit_code(0) == 0
    assert signed_exit_code(-100) == -100
    assert signed_exit_code(2**31 - 1) == 2**31 - 1


def test_known_unknown_and_crash_exit_codes():
    assert describe_exit_code(-24)[0] == "File version not supported"
    assert "--allow-newer-file" in describe_exit_code(-24)[1]
    meaning, message = describe_exit_code(-999)
    assert meaning == "Unknown" and "-999" in message
    assert describe_exit_code(signed_exit_code(4294966297))[0] == "Unknown"  # -999 as Windows returns it
    meaning, message = describe_exit_code(signed_exit_code(0xC0000005))
    assert meaning == "Crash" and "0xC0000005" in message


# --- result.json ------------------------------------------------------------


def test_success_sample_reads_the_typo_key():
    result = parse_result_json(SUCCESS, plate=1)
    assert result.return_code == 0
    assert result.error_string == "Success."
    assert result.total_s == 21840.5  # from "total_predication", Bambu's spelling
    assert result.model_s == 21600.0
    assert result.weight_g == pytest.approx(98.4)
    assert result.feature_times == {"Outer wall": 812.3, "Overhang wall": 4100.0, "Support": 900.1, "Travel": 600.2}
    assert result.objects == [SlicedObject(id=2, name="Modelo 2", triangle_count=910212)]
    assert result.time_source == "result.json"


def test_weight_is_the_sum_of_all_filaments():
    data = copy.deepcopy(SUCCESS)
    data["sliced_plates"][0]["filaments"].append({"id": 1, "filament_id": "GFL99", "total_used_g": 1.6})
    assert parse_result_json(data, 1).weight_g == pytest.approx(100.0)


def test_missing_feature_type_times_still_gives_the_total():
    data = copy.deepcopy(SUCCESS)
    del data["sliced_plates"][0]["feature_type_times"]
    result = parse_result_json(data, 1)
    assert result.feature_times is None
    assert result.total_s == 21840.5


def test_unknown_feature_names_are_kept():
    data = copy.deepcopy(SUCCESS)
    data["sliced_plates"][0]["feature_type_times"]["Undefined"] = 12.5
    assert parse_result_json(data, 1).feature_times["Undefined"] == 12.5


def test_error_sample():
    result = parse_result_json(ERROR, 1)
    assert result.return_code == -51
    assert result.error_string == "Some objects are too close to each other."
    assert result.total_s is None and result.weight_g is None and result.feature_times is None


def test_plate_entry_is_picked_by_id():
    data = copy.deepcopy(SUCCESS)
    second = copy.deepcopy(data["sliced_plates"][0])
    second.update(id=2, total_predication=100.0)
    data["sliced_plates"].append(second)
    assert parse_result_json(data, 2).total_s == 100.0
    assert parse_result_json(data, 3).total_s is None


# --- G-code header fallback -------------------------------------------------


def test_durations():
    assert parse_duration("5h 52m 16s") == 21136
    assert parse_duration("1d 2h 3m 4s") == 93784
    assert parse_duration("45m 3s") == 2703
    assert parse_duration("12s") == 12
    assert parse_duration("soon") is None


def test_gcode_header_times(tmp_path):
    gcode = tmp_path / "plate_1.gcode"
    gcode.write_text(HEADER, encoding="utf-8")
    assert read_gcode_header_times(gcode) == (20828, 21136)


# --- evaluating a finished run ----------------------------------------------


def _outcome(raw: int = 0, **flags) -> ProcessOutcome:
    now = datetime.now()
    return ProcessOutcome(raw, now, now, **flags)


def test_successful_run(tmp_path):
    (tmp_path / "result.json").write_text(json.dumps(SUCCESS), encoding="utf-8")
    run = evaluate_run(["bambu-studio.exe"], tmp_path, 1, _outcome(0), 1200)
    assert run.ok and run.code == 0 and run.error_text() == ""
    assert run.result.total_s == 21840.5


def test_return_code_from_result_json_wins(tmp_path):
    (tmp_path / "result.json").write_text(json.dumps(ERROR), encoding="utf-8")
    run = evaluate_run(["bambu-studio.exe"], tmp_path, 1, _outcome(1), 1200)
    assert run.status == "failed" and run.code == -51
    assert "Validation error (code -51)" in run.error_text()
    assert "Some objects are too close to each other." in run.error_text()


def test_exit_code_is_used_without_result_json(tmp_path):
    run = evaluate_run(["bambu-studio.exe"], tmp_path, 1, _outcome(4294967272), 1200)  # -24
    assert run.status == "failed" and run.code == -24
    assert "--allow-newer-file" in run.error_text()


def test_time_falls_back_to_the_gcode_header(tmp_path):
    data = copy.deepcopy(SUCCESS)
    del data["sliced_plates"][0]["total_predication"]
    del data["sliced_plates"][0]["main_predication"]
    (tmp_path / "result.json").write_text(json.dumps(data), encoding="utf-8")
    (tmp_path / "plate_1.gcode").write_text(HEADER, encoding="utf-8")
    run = evaluate_run(["bambu-studio.exe"], tmp_path, 1, _outcome(0), 1200)
    assert run.ok
    assert run.result.total_s == 21136 and run.result.model_s == 20828
    assert run.result.time_source == "G-code header"


def test_success_without_any_time_is_a_failure(tmp_path):
    run = evaluate_run(["bambu-studio.exe"], tmp_path, 1, _outcome(0), 1200)
    assert run.status == "failed"
    assert run.error_text().startswith("Bambu Studio reported success, but") and "print time" in run.error_text()


def test_timeout_and_cancel(tmp_path):
    run = evaluate_run(["bambu-studio.exe"], tmp_path, 1, _outcome(1, timed_out=True), 1200)
    assert run.status == "timeout" and "20 minutes" in run.error_text()
    run = evaluate_run(["bambu-studio.exe"], tmp_path, 1, _outcome(1, cancelled=True), 1200)
    assert run.status == "cancelled"


def test_log_lines_hold_command_times_and_codes(tmp_path):
    (tmp_path / "result.json").write_text(json.dumps(ERROR), encoding="utf-8")
    command = build_slice_command(EXE, PROJECT, 1, OUTDIR)
    run = evaluate_run(command, tmp_path, 1, _outcome(4294967245), 1200)  # -51
    text = "\n".join(run.log_lines())
    assert '"C:\\Program Files\\Bambu Studio\\bambu-studio.exe" --slice 1' in text
    assert "raw 4294967245, converted -51" in text
    assert 'return_code -51, error_string "Some objects are too close to each other."' in text
    assert "started:" in text and "ended:" in text


# --- the command line -------------------------------------------------------


def test_slice_command():
    assert build_slice_command(EXE, PROJECT, 1, OUTDIR) == [
        str(EXE), "--slice", "1", "--debug", "2", "--outputdir", str(OUTDIR), str(PROJECT),
    ]


def test_optional_flags():
    command = build_slice_command(EXE, PROJECT, 3, OUTDIR, allow_newer_file=True, export_3mf_name="sliced.3mf")
    assert command[1:3] == ["--slice", "3"]
    flag = command.index("--allow-newer-file")
    assert command[flag + 1].startswith("--")  # a boolean flag takes no separate value
    assert command[command.index("--export-3mf") + 1] == "sliced.3mf"
    assert command[-1] == str(PROJECT)


def test_plate_0_and_export_paths_are_refused():
    with pytest.raises(ValueError):
        build_slice_command(EXE, PROJECT, 0, OUTDIR)
    with pytest.raises(ValueError):
        build_slice_command(EXE, PROJECT, 1, OUTDIR, export_3mf_name=r"C:\out\sliced.3mf")


def test_only_bambu_studio_is_started(tmp_path):
    other = tmp_path / "other.exe"
    other.write_bytes(b"MZ")
    with pytest.raises(FileNotFoundError):
        slice_plate(other, tmp_path / "project.3mf", 1, tmp_path / "run")


def test_every_slice_gets_a_new_run_folder(tmp_path):
    exe = tmp_path / "bambu-studio.exe"
    exe.write_bytes(b"MZ")
    (tmp_path / "run").mkdir()
    with pytest.raises(FileExistsError):
        slice_plate(exe, tmp_path / "project.3mf", 1, tmp_path / "run")


# --- finding bambu-studio.exe -----------------------------------------------


@pytest.fixture
def no_installed_studio(monkeypatch, tmp_path):
    monkeypatch.setattr(bambu_cli, "DEFAULT_EXE", tmp_path / "missing" / "bambu-studio.exe")
    monkeypatch.setattr(bambu_cli, "registry_candidates", lambda: [])


def test_saved_path_comes_first(tmp_path):
    exe = tmp_path / "bambu-studio.exe"
    exe.write_bytes(b"MZ")
    found = find_bambu_studio(exe)
    assert found.path == exe and found.source == "config"


def test_registry_is_the_last_resort(tmp_path, monkeypatch, no_installed_studio):
    exe = tmp_path / "Bambu Studio" / "bambu-studio.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(bambu_cli, "registry_candidates", lambda: [exe])
    found = find_bambu_studio(tmp_path / "gone" / "bambu-studio.exe")
    assert found.path == exe and found.source == "registry"


def test_other_programs_are_never_accepted(tmp_path, no_installed_studio):
    other = tmp_path / "notepad.exe"
    other.write_bytes(b"MZ")
    assert find_bambu_studio(other) is None


def test_uninstall_entry_paths():
    # Bambu Studio 02.09.02.62 leaves InstallLocation empty.
    entry = {
        "InstallLocation": "",
        "DisplayIcon": r"C:\Program Files\Bambu Studio\bambu-studio.exe",
        "UninstallString": r"C:\Program Files\Bambu Studio\Uninstall.exe",
    }
    assert paths_from_uninstall_entry(entry) == [EXE, EXE]
    exe = Path(r"D:\Apps\Bambu Studio\bambu-studio.exe")
    entry = {
        "InstallLocation": '"D:\\Apps\\Bambu Studio\\"',
        "DisplayIcon": '"D:\\Apps\\Bambu Studio\\bambu-studio.exe",0',
        "UninstallString": '"D:\\Apps\\Bambu Studio\\Uninstall.exe" /S',
    }
    assert paths_from_uninstall_entry(entry) == [exe, exe, exe]


def test_file_version_reads_the_version_resource():
    kernel32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "kernel32.dll"
    version = file_version(kernel32)
    assert version and version.count(".") == 3


# --- running processes ------------------------------------------------------


def _alive(pid: int) -> bool:
    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        return code.value == 259  # STILL_ACTIVE
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def test_timeout_kills_the_whole_process_tree(tmp_path):
    parent = tmp_path / "parent.py"
    parent.write_text(
        textwrap.dedent(
            """
            import pathlib, subprocess, sys, time
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
            pathlib.Path(sys.argv[1]).write_text(str(child.pid))
            time.sleep(120)
            """
        ),
        encoding="utf-8",
    )
    pid_file = tmp_path / "child.pid"
    outcome = run_process([sys.executable, str(parent), str(pid_file)], cwd=tmp_path, timeout_s=5)
    assert outcome.timed_out and not outcome.cancelled
    assert outcome.elapsed_s < 60
    child = int(pid_file.read_text())
    deadline = time.monotonic() + 10
    while _alive(child) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not _alive(child)


def test_cancel_stops_the_process(tmp_path):
    cancel = threading.Event()
    timer = threading.Timer(0.5, cancel.set)
    timer.start()
    outcome = run_process([sys.executable, "-c", "import time; time.sleep(120)"], cwd=tmp_path, timeout_s=120, cancel=cancel)
    timer.cancel()
    assert outcome.cancelled and not outcome.timed_out
    assert outcome.elapsed_s < 60


def test_arguments_with_spaces_accents_and_umlauts_arrive_intact(tmp_path):
    folder = tmp_path / "Café Müller – Ärger"
    folder.mkdir()
    target = folder / "Figura da My Melody - Sanrio - NO AMS.txt"
    script = "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text(sys.argv[2], encoding='utf-8')"
    outcome = run_process([sys.executable, "-c", script, str(target), "Größe é ü"], cwd=folder, timeout_s=60)
    assert outcome.raw_exit_code == 0
    assert target.read_text(encoding="utf-8") == "Größe é ü"


# --- with Bambu Studio and the test file ------------------------------------


@pytest.mark.bambu
def test_slice_plate_1_of_the_test_file(bambu_studio, my_melody, tmp_path):
    project = tmp_path / "input.3mf"
    shutil.copyfile(my_melody, project)
    run = slice_plate(bambu_studio.path, project, 1, tmp_path / "run")
    try:
        assert run.ok, run.error_text()
        result = run.result
        assert result.time_source == "result.json"
        assert result.total_s > 0 and 0 < result.model_s <= result.total_s
        assert result.weight_g > 0
        assert "Overhang wall" in result.feature_times
        assert [(o.name, o.triangle_count) for o in result.objects] == [("Modelo 2", 910212)]
        # The G-code header, the fallback source, agrees with result.json.
        _, header_total = read_gcode_header_times(run.gcode_path)
        assert header_total == pytest.approx(result.total_s, abs=1)
    finally:
        run.gcode_path.unlink(missing_ok=True)
