r"""Find and run Bambu Studio's command-line slicer, and read what it writes.

The Bambu-specific facts used here come from section 2 of the build prompt,
"Bambu Studio command line (verified facts)", checked against Bambu Studio
02.09.02.62. After a big Bambu Studio update, re-check them first.

bambu-studio.exe is both the GUI and the command-line slicer: with --slice it
runs without a window, writes result.json (and plate_N.gcode on success) into
--outputdir and exits. Its console output is never read (section 2).
"""

from __future__ import annotations

import ctypes
import itertools
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

EXE_NAME = "bambu-studio.exe"
# Section 2: default install path and the default timeout per slice.
DEFAULT_EXE = Path(r"C:\Program Files\Bambu Studio") / EXE_NAME
DEFAULT_TIMEOUT_S = 20 * 60
RESULT_JSON = "result.json"

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ---------------------------------------------------------------------------
# Finding bambu-studio.exe


@dataclass(frozen=True)
class BambuStudio:
    """An installed bambu-studio.exe and where Hangtime found it."""

    path: Path
    source: str  # "argument", "config", "default" or "registry"
    version: str | None  # file version as Bambu writes it, e.g. "02.09.02.62"

    @property
    def source_text(self) -> str:
        return {
            "argument": "given on the command line",
            "config": "saved in config.json",
            "default": "found at the default path",
            "registry": "found in the Windows uninstall entries",
        }.get(self.source, self.source)


def is_bambu_studio_exe(path: Path) -> bool:
    """True for an existing file named bambu-studio.exe, the only program Hangtime starts."""
    try:
        return path.name.lower() == EXE_NAME and path.is_file()
    except OSError:
        return False


def bambu_studio_at(path: str | os.PathLike[str], source: str) -> BambuStudio | None:
    """Return a BambuStudio for path, or None when it isn't an existing bambu-studio.exe."""
    path = Path(path)
    if not is_bambu_studio_exe(path):
        return None
    return BambuStudio(path=path, source=source, version=file_version(path))


def find_bambu_studio(saved_path: str | os.PathLike[str] | None = None) -> BambuStudio | None:
    """Locate bambu-studio.exe, or return None so the caller can ask the user for it.

    Search order (section 2): the path saved in config.json, the default
    install path, then the Windows uninstall entries.
    """
    candidates: list[tuple[Path, str]] = []
    if saved_path:
        candidates.append((Path(saved_path), "config"))
    candidates.append((DEFAULT_EXE, "default"))
    candidates.extend((path, "registry") for path in registry_candidates())
    for path, source in candidates:
        found = bambu_studio_at(path, source)
        if found is not None:
            return found
    return None


_UNINSTALL_KEYS = (
    ("HKEY_LOCAL_MACHINE", r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ("HKEY_LOCAL_MACHINE", r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    ("HKEY_CURRENT_USER", r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
)
_UNINSTALL_VALUES = ("DisplayName", "InstallLocation", "DisplayIcon", "UninstallString")


def registry_candidates() -> list[Path]:
    """Possible bambu-studio.exe paths from uninstall entries whose DisplayName has "Bambu Studio"."""
    if sys.platform != "win32":
        return []
    import winreg

    found: list[Path] = []
    for hive_name, key_path in _UNINSTALL_KEYS:
        try:
            key = winreg.OpenKey(getattr(winreg, hive_name), key_path)
        except OSError:
            continue
        with key:
            for index in itertools.count():
                try:
                    sub_name = winreg.EnumKey(key, index)
                except OSError:
                    break
                try:
                    with winreg.OpenKey(key, sub_name) as sub:
                        values = {name: _registry_string(sub, name) for name in _UNINSTALL_VALUES}
                except OSError:
                    continue
                if "bambu studio" in (values["DisplayName"] or "").lower():
                    found.extend(paths_from_uninstall_entry(values))
    return found


def paths_from_uninstall_entry(values: Mapping[str, str | None]) -> list[Path]:
    """Candidate exe paths from one uninstall entry.

    Section 2 says to use InstallLocation. Bambu Studio 02.09.02.62's installer
    leaves it empty (seen on the test PC) but sets DisplayIcon to the exe and
    UninstallString to Uninstall.exe in the same folder, so those are tried too.
    """
    paths: list[Path] = []
    location = (values.get("InstallLocation") or "").strip().strip('"')
    if location:
        paths.append(Path(location) / EXE_NAME)
    icon = re.sub(r",\s*-?\d+\s*$", "", (values.get("DisplayIcon") or "").strip()).strip().strip('"')
    if icon.lower().endswith(".exe"):
        paths.append(Path(icon))
    uninstaller = _exe_from_command_line(values.get("UninstallString"))
    if uninstaller is not None:
        paths.append(uninstaller.parent / EXE_NAME)
    return paths


def _exe_from_command_line(command: str | None) -> Path | None:
    command = (command or "").strip()
    if command.startswith('"'):
        end = command.find('"', 1)
        return Path(command[1:end]) if end > 1 else None
    match = re.match(r"(.+?\.exe)(\s|$)", command, re.IGNORECASE)
    return Path(match.group(1)) if match else None


def _registry_string(key, name: str) -> str | None:
    import winreg

    try:
        value, kind = winreg.QueryValueEx(key, name)
    except OSError:
        return None
    if not isinstance(value, str):
        return None
    return os.path.expandvars(value) if kind == winreg.REG_EXPAND_SZ else value


class _FixedFileInfo(ctypes.Structure):
    _fields_ = [
        (name, ctypes.c_uint32)
        for name in (
            "dwSignature", "dwStrucVersion", "dwFileVersionMS", "dwFileVersionLS",
            "dwProductVersionMS", "dwProductVersionLS", "dwFileFlagsMask", "dwFileFlags",
            "dwFileOS", "dwFileType", "dwFileSubtype", "dwFileDateMS", "dwFileDateLS",
        )
    ]


def file_version(path: Path) -> str | None:
    """The exe's file version as Explorer shows it; Bambu writes it as "02.09.02.62"."""
    if sys.platform != "win32":
        return None
    from ctypes import wintypes

    try:
        dll = ctypes.WinDLL("version.dll")
    except OSError:
        return None
    get_size = dll.GetFileVersionInfoSizeW
    get_size.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    get_size.restype = wintypes.DWORD
    get_info = dll.GetFileVersionInfoW
    get_info.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    get_info.restype = wintypes.BOOL
    query = dll.VerQueryValueW
    query.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
    query.restype = wintypes.BOOL

    size = get_size(str(path), None)
    if not size:
        return None
    data = ctypes.create_string_buffer(size)
    if not get_info(str(path), 0, size, data):
        return None
    pointer = ctypes.c_void_p()
    length = wintypes.UINT()

    # The FileVersion text first, in the file's first language and code page.
    if query(data, "\\VarFileInfo\\Translation", ctypes.byref(pointer), ctypes.byref(length)) and length.value >= 4:
        language, codepage = ctypes.cast(pointer, ctypes.POINTER(ctypes.c_uint16 * 2)).contents
        block = f"\\StringFileInfo\\{language:04x}{codepage:04x}\\FileVersion"
        if query(data, block, ctypes.byref(pointer), ctypes.byref(length)) and length.value:
            # Some files add words after the number, e.g. "10.0.26100.1 (WinBuild.160101.0800)".
            text = ctypes.wstring_at(pointer.value, length.value).split("\x00", 1)[0].strip()
            if text:
                return text.split()[0]
    # Fallback: the numeric version, padded the way Bambu writes it.
    if query(data, "\\", ctypes.byref(pointer), ctypes.byref(length)) and length.value >= ctypes.sizeof(_FixedFileInfo):
        info = _FixedFileInfo.from_address(pointer.value)
        parts = (
            info.dwFileVersionMS >> 16, info.dwFileVersionMS & 0xFFFF,
            info.dwFileVersionLS >> 16, info.dwFileVersionLS & 0xFFFF,
        )
        return ".".join(f"{part:02d}" for part in parts)
    return None


# ---------------------------------------------------------------------------
# Exit codes (section 2)


def signed_exit_code(raw: int) -> int:
    """Bambu exits with negative codes; Windows hands them to Python as unsigned 32-bit numbers."""
    if raw >= 2**31:
        raw -= 2**32
    return raw


# code: (short meaning from Bambu's table, plain-language message)
EXIT_CODES: dict[int, tuple[str, str]] = {
    0: ("Success", "The plate was sliced."),
    -2: ("Invalid parameters", "Bambu Studio rejected the command line. This is a bug in Hangtime: please report it with the command line from log.txt."),
    -3: ("File not found", "Bambu Studio couldn't find a file. Check that the project file and the job folder still exist."),
    -5: ("Config file error", "Bambu Studio couldn't read the settings stored in the project."),
    -15: ("Machine change not supported", "Bambu Studio can't change the printer of this project on the command line."),
    -16: ("Machine change not supported", "Bambu Studio can't change the printer of this project on the command line."),
    -17: ("Process not compatible", "The project's process settings don't fit its printer."),
    -18: ("Invalid values in 3MF", "The project contains a setting value Bambu Studio doesn't accept. For a test copy this usually means a bad edit."),
    -24: ("File version not supported", "The project was saved by a newer Bambu Studio. Update Bambu Studio, or retry with --allow-newer-file."),
    -50: ("No suitable objects", "Nothing to slice: the plate is empty or every object on it was skipped."),
    -51: ("Validation error", "Bambu Studio found a problem with the plate while checking it before slicing."),
    -52: ("Objects partly outside the plate", "Some objects lie partly outside the build plate."),
    -58: ("Slicing time over limit", "Slicing took longer than the time limit passed to Bambu Studio."),
    -59: ("Triangle count over limit", "The plate has more triangles than the limit passed to Bambu Studio."),
    -60: ("No suitable objects", "Nothing to slice: the plate is empty or every object on it was skipped."),
    -61: ("Filament doesn't match bed type", "A filament on this plate doesn't suit the selected bed type."),
    -62: ("Filaments with different temperatures", "The filaments on this plate need temperatures that are too far apart."),
    -63: ("Object collision", "Objects on this plate would collide while printing."),
    -64: ("Object collision", "Objects on this plate would collide while printing."),
    -100: ("Slicing error", "Bambu Studio couldn't slice the plate."),
    -101: ("G-code path conflicts", "Some G-code paths conflict with each other."),
    -102: ("Path in unprintable area", "Some paths lie in an area the printer can't reach."),
    -104: ("Path outside the plate", "Some paths lie outside the printable area."),
}

# Windows status codes a crashed process exits with.
_CRASH_CODES = {
    0xC0000005: "access violation",
    0xC00000FD: "stack overflow",
    0xC000013A: "stopped with Ctrl+C",
    0xC0000135: "a DLL is missing",
    0xC0000374: "heap corruption",
    0xC0000409: "stack buffer overrun",
}


def describe_exit_code(code: int) -> tuple[str, str]:
    """(Short meaning, plain-language message) for a converted Bambu exit code."""
    if code in EXIT_CODES:
        return EXIT_CODES[code]
    unsigned = code & 0xFFFFFFFF
    if 0xC0000000 <= unsigned <= 0xCFFFFFFF:  # Windows error status, not one of Bambu's small negative codes
        what = _CRASH_CODES.get(unsigned, "Windows error")
        return ("Crash", f"Bambu Studio crashed (0x{unsigned:08X}, {what}).")
    return ("Unknown", f"Bambu Studio stopped with an unknown error code ({code}).")


# ---------------------------------------------------------------------------
# result.json and the G-code header (section 2)


@dataclass(frozen=True)
class SlicedObject:
    id: int | None
    name: str
    triangle_count: int | None


@dataclass(frozen=True)
class FilamentUse:
    id: int | None
    filament_id: str
    total_used_g: float
    main_used_g: float | None


@dataclass
class SliceResult:
    """The numbers one slice produced."""

    return_code: int | None = None
    error_string: str = ""
    plate_index: int | None = None
    total_s: float | None = None  # total_predication: full print time including preparation
    model_s: float | None = None  # main_predication
    weight_g: float | None = None  # sum of total_used_g
    feature_times: dict[str, float] | None = None  # None when result.json has no feature_type_times
    warning: str = ""
    objects: list[SlicedObject] = field(default_factory=list)
    filaments: list[FilamentUse] = field(default_factory=list)
    time_source: str | None = None  # "result.json" or "G-code header"


def parse_result_json(data: Mapping, plate: int | None = None) -> SliceResult:
    """Read the fields Hangtime uses from Bambu's result.json.

    The time keys really are spelled "predication" (Bambu's typo). All times
    are seconds, from the same "Normal" mode estimate the GUI shows.
    """
    result = SliceResult(
        return_code=_as_int(data.get("return_code")),
        error_string=str(data.get("error_string") or ""),
        plate_index=_as_int(data.get("plate_index")),
    )
    plates = data.get("sliced_plates")
    if not isinstance(plates, list):
        return result
    entry = _pick_plate(plates, plate if plate is not None else result.plate_index)
    if entry is None:
        return result

    result.total_s = _as_float(entry.get("total_predication"))
    result.model_s = _as_float(entry.get("main_predication"))
    if result.total_s is not None:
        result.time_source = "result.json"
    result.warning = str(entry.get("warning_message") or "")

    times = entry.get("feature_type_times")
    if isinstance(times, Mapping):
        # Bambu's feature names ("Overhang wall", "Support", ...); unknown names are kept as they are.
        result.feature_times = {
            str(name): seconds
            for name, seconds in ((name, _as_float(value)) for name, value in times.items())
            if seconds is not None
        }

    filaments = entry.get("filaments")
    if isinstance(filaments, list):
        for item in filaments:
            if not isinstance(item, Mapping):
                continue
            grams = _as_float(item.get("total_used_g"))
            if grams is None:
                continue
            result.filaments.append(
                FilamentUse(
                    id=_as_int(item.get("id")),
                    filament_id=str(item.get("filament_id") or ""),
                    total_used_g=grams,
                    main_used_g=_as_float(item.get("main_used_g")),
                )
            )
        result.weight_g = sum(f.total_used_g for f in result.filaments)

    objects = entry.get("objects")
    if isinstance(objects, list):
        for item in objects:
            if isinstance(item, Mapping):
                result.objects.append(
                    SlicedObject(
                        id=_as_int(item.get("id")),
                        name=str(item.get("name") or ""),
                        triangle_count=_as_int(item.get("triangle_count")),
                    )
                )
    return result


def _pick_plate(plates: list, plate: int | None) -> Mapping | None:
    entries = [p for p in plates if isinstance(p, Mapping)]
    for entry in entries:
        if plate is not None and _as_int(entry.get("id")) == plate:
            return entry
    return entries[0] if len(entries) == 1 else None


def _as_float(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_int(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    number = _as_float(value)
    return int(number) if number is not None and number.is_integer() else None


_HEADER_TIMES = re.compile(
    r"^;\s*model printing time:\s*(?P<model>[^;\r\n]*?)\s*;\s*total estimated time:\s*(?P<total>[^;\r\n]*)",
    re.MULTILINE,
)
_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)\s*([dhms])\b")
_UNIT_SECONDS = {"d": 86400, "h": 3600, "m": 60, "s": 1}


def parse_duration(text: str) -> float | None:
    """Seconds from Bambu's "1d 5h 49m 12s" style; any of the parts may be missing."""
    parts = _DURATION_PART.findall(text)
    if not parts:
        return None
    return sum(float(number) * _UNIT_SECONDS[unit] for number, unit in parts)


def read_gcode_header_times(gcode: Path, max_bytes: int = 256 * 1024) -> tuple[float | None, float | None]:
    """(model, total) seconds from the G-code header line
    "; model printing time: 5h 49m 12s; total estimated time: 6h 0m 31s"."""
    with open(gcode, "rb") as handle:
        head = handle.read(max_bytes).decode("utf-8", errors="replace")
    match = _HEADER_TIMES.search(head)
    if not match:
        return None, None
    return parse_duration(match["model"]), parse_duration(match["total"])


# ---------------------------------------------------------------------------
# Running a slice


def build_slice_command(
    exe: Path,
    project: Path,
    plate: int,
    outdir: Path,
    *,
    allow_newer_file: bool = False,
    export_3mf_name: str | None = None,
) -> list[str]:
    """The argument list for one plate (section 2). Never joined into a shell string."""
    if plate < 1:
        # --slice 0 would slice every plate.
        raise ValueError(f"plate numbers start at 1, got {plate}")
    command = [str(exe), "--slice", str(plate), "--debug", "2", "--outputdir", str(outdir)]
    if allow_newer_file:
        # Boolean flag: no separate value, or the value is read as an input file.
        command.append("--allow-newer-file")
    if export_3mf_name is not None:
        # The CLI prefixes this with --outputdir itself, so a full path would be doubled.
        if not export_3mf_name or Path(export_3mf_name).name != export_3mf_name:
            raise ValueError(f"--export-3mf takes a bare file name, got {export_3mf_name!r}")
        command += ["--export-3mf", export_3mf_name]
    command.append(str(project))  # the input 3MF is positional and goes last
    return command


@dataclass
class ProcessOutcome:
    raw_exit_code: int | None
    started: datetime
    ended: datetime
    timed_out: bool = False
    cancelled: bool = False

    @property
    def elapsed_s(self) -> float:
        return (self.ended - self.started).total_seconds()


def run_process(
    command: list[str],
    cwd: Path,
    timeout_s: float,
    cancel: threading.Event | None = None,
    on_started: Callable[[int], None] | None = None,
    poll_s: float = 0.25,
) -> ProcessOutcome:
    """Run an argument list (no shell) and wait for it, killing the whole tree on timeout or cancel.

    Output is discarded: bambu-studio.exe is a GUI-subsystem program whose
    stdout and stderr don't come back reliably through pipes (section 2).
    """
    started = datetime.now()
    process = subprocess.Popen(
        command,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=_NO_WINDOW,
    )
    if on_started is not None:
        on_started(process.pid)
    deadline = time.monotonic() + timeout_s
    timed_out = cancelled = False
    while True:
        try:
            process.wait(timeout=poll_s)
            break
        except subprocess.TimeoutExpired:
            pass
        if cancel is not None and cancel.is_set():
            cancelled = True
        elif time.monotonic() >= deadline:
            timed_out = True
        else:
            continue
        kill_process_tree(process.pid)
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        break
    return ProcessOutcome(process.returncode, started, datetime.now(), timed_out, cancelled)


def kill_process_tree(pid: int) -> None:
    """Kill a process and all of its children (taskkill /PID <pid> /T /F, section 6)."""
    taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
    try:
        subprocess.run(
            [str(taskkill), "/PID", str(pid), "/T", "/F"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_NO_WINDOW,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


@dataclass
class SliceRun:
    """One call of bambu-studio.exe --slice and what came of it."""

    command: list[str]
    run_dir: Path
    plate: int
    outcome: ProcessOutcome
    status: str  # "done", "failed", "timeout" or "cancelled"
    result: SliceResult | None = None
    code: int | None = None  # return_code from result.json, else the converted exit code
    meaning: str = ""
    message: str = ""  # plain-language explanation when status isn't "done"

    @property
    def ok(self) -> bool:
        return self.status == "done"

    @property
    def exit_code(self) -> int | None:
        raw = self.outcome.raw_exit_code
        return None if raw is None else signed_exit_code(raw)

    @property
    def gcode_path(self) -> Path:
        return self.run_dir / f"plate_{self.plate}.gcode"

    def error_text(self) -> str:
        """One paragraph for the user; empty when the slice worked."""
        if self.ok:
            return ""
        text = self.message
        if self.code and self.status == "failed":
            text = f"{self.meaning} (code {self.code}). {text}"
        if self.result is not None and self.result.error_string:
            text += f' Bambu Studio says: "{self.result.error_string}"'
        return text

    def log_lines(self) -> list[str]:
        """What log.txt records for every slice (section 5)."""
        raw = self.outcome.raw_exit_code
        lines = [
            f"slice plate {self.plate} in {self.run_dir}",
            f"  command:   {subprocess.list2cmdline(self.command)}",
            f"  started:   {self.outcome.started:%Y-%m-%d %H:%M:%S}",
            f"  ended:     {self.outcome.ended:%Y-%m-%d %H:%M:%S} ({self.outcome.elapsed_s:.1f} s)",
            f"  exit code: raw {raw}, converted {self.exit_code}",
        ]
        if self.result is not None:
            lines.append(f'  result.json: return_code {self.result.return_code}, error_string "{self.result.error_string}"')
        else:
            lines.append("  result.json: not written")
        lines.append(f"  status:    {self.status}")
        if not self.ok:
            lines.append(f"  error:     {self.error_text()}")
        return lines


def slice_plate(
    exe: Path,
    project: Path,
    plate: int,
    run_dir: Path,
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    allow_newer_file: bool = False,
    export_3mf_name: str | None = None,
    cancel: threading.Event | None = None,
    on_started: Callable[[int], None] | None = None,
) -> SliceRun:
    """Slice one plate of a project 3MF with bambu-studio.exe into a new run folder."""
    exe = Path(exe)
    if not is_bambu_studio_exe(exe):
        raise FileNotFoundError(f"{exe} isn't an existing {EXE_NAME}")
    project = Path(project).absolute()
    run_dir = Path(run_dir).absolute()
    # A new, empty folder per slice, so an old result.json can never be read by mistake.
    run_dir.mkdir(parents=True, exist_ok=False)
    command = build_slice_command(
        exe, project, plate, run_dir, allow_newer_file=allow_newer_file, export_3mf_name=export_3mf_name
    )
    # cwd is the run folder, so nothing can land in the install folder.
    outcome = run_process(command, cwd=run_dir, timeout_s=timeout_s, cancel=cancel, on_started=on_started)
    return evaluate_run(command, run_dir, plate, outcome, timeout_s)


def evaluate_run(command: list[str], run_dir: Path, plate: int, outcome: ProcessOutcome, timeout_s: float) -> SliceRun:
    """Turn a finished process and its run folder into a SliceRun."""
    run = SliceRun(command=command, run_dir=run_dir, plate=plate, outcome=outcome, status="failed")
    if outcome.cancelled:
        run.status, run.message = "cancelled", "The slice was cancelled."
        return run
    if outcome.timed_out:
        run.status = "timeout"
        run.message = f"Bambu Studio didn't finish within {timeout_s / 60:g} minutes and was stopped."
        return run

    result_path = run_dir / RESULT_JSON
    if result_path.is_file():
        try:
            data = json.loads(result_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            run.message = f"result.json couldn't be read: {exc}"
            return run
        if not isinstance(data, Mapping):
            run.message = "result.json doesn't hold the expected object."
            return run
        run.result = parse_result_json(data, plate)

    # Prefer return_code from result.json over the process exit code (section 2).
    if run.result is not None and run.result.return_code is not None:
        run.code = run.result.return_code
    else:
        run.code = run.exit_code
    run.meaning, run.message = describe_exit_code(run.code) if run.code is not None else ("", "")

    if run.code != 0:
        if run.result is None:
            run.message += " Bambu Studio wrote no result.json."
        return run

    if run.result is None:
        run.result = SliceResult(return_code=0)
    if run.result.total_s is None and run.gcode_path.is_file():
        # Fallback when result.json lacks the time: the G-code header.
        model_s, total_s = read_gcode_header_times(run.gcode_path)
        if total_s is not None:
            run.result.total_s, run.result.time_source = total_s, "G-code header"
            if run.result.model_s is None:
                run.result.model_s = model_s
    if run.result.total_s is None:
        run.message = "Bambu Studio reported success, but neither result.json nor the G-code holds a print time."
        return run
    run.status, run.message = "done", ""
    return run
