r"""Export (section 6, item 7): save the chosen test copy where the user wants it.

The exported project is a byte-for-byte copy of the test copy that was sliced,
so the file that gets printed is exactly the file that was measured (section 2).
After writing it's checked like every variant (section 7): it holds the input's
entries, and only the intended model_settings.config lines differ.

"Also save sliced file" slices the plate once more with --export-3mf and saves
Bambu Studio's sliced file next to the export, named <name>.gcode.3mf.

Hangtime never writes over the file the user opened. Other existing files are
replaced only when the caller says so (the window asks first). A partial file is
written under a temporary name in the target folder and renamed when complete.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import threading
import zipfile
from collections.abc import Callable, Iterable
from pathlib import Path

from .bambu_cli import DEFAULT_TIMEOUT_S, SliceRun, slice_plate
from .threemf import GCODE_ENTRY, MODEL_SETTINGS, Project
from .variants import Edit, VariantError, check_edits, edit_model_settings, verify_variant

SLICED_NAME = "sliced.3mf"  # section 2: --export-3mf takes a bare name and puts the file in --outputdir
SLICED_SUFFIX = ".gcode.3mf"  # Bambu Studio's own name for sliced project files
_CHUNK = 1 << 20


class ExportError(VariantError):
    """The export couldn't be saved or failed its check. No partial file is left behind."""


# ---------------------------------------------------------------------------
# Names


def project_stem(name: str) -> str:
    """The name without .3mf or .gcode.3mf."""
    lowered = name.lower()
    for suffix in (SLICED_SUFFIX, ".3mf"):
        if lowered.endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)]
    return Path(name).stem


def default_export_name(original: Path, plate: int) -> str:
    """Section 6: "<original name> - faster plate N.3mf"."""
    return f"{project_stem(Path(original).name)} - faster plate {plate}.3mf"


def sliced_path(target: Path) -> Path:
    """Where the sliced file goes: next to the exported project, as <name>.gcode.3mf."""
    target = Path(target)
    return target.with_name(project_stem(target.name) + SLICED_SUFFIX)


def same_file(a: Path, b: Path) -> bool:
    """True for the same file, also under another spelling (case, short names, links)."""
    try:
        return os.path.samefile(a, b)
    except OSError:  # one of them doesn't exist
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def check_target(target: Path, *, opened: Path, own: Iterable[Path] = (), overwrite: bool = False) -> Path:
    """Refuse targets Hangtime must not write: the file the user opened (never), its own job
    files, and existing files unless overwrite is set. Returns the absolute target."""
    target = Path(target).absolute()
    if target.suffix.lower() != ".3mf":
        raise ExportError(f"{target.name}: Hangtime saves Bambu Studio project files (.3mf).")
    if same_file(target, opened):
        raise ExportError(f"{target.name} is the file you opened. Hangtime never writes over it; choose another name.")
    for path in own:
        if same_file(target, path):
            raise ExportError(f"{target.name} is one of Hangtime's own job files; choose another name.")
    if not target.parent.is_dir():
        raise ExportError(f"The folder {target.parent} doesn't exist.")
    if target.exists():
        if not target.is_file():
            raise ExportError(f"{target} exists and isn't a file.")
        if not overwrite:
            raise ExportError(f"{target.name} already exists.")
    return target


# ---------------------------------------------------------------------------
# The project


def export_project(
    project: Project,
    plate: int,
    edits: Iterable[Edit],
    measured: Path,
    target: Path,
    *,
    opened: Path,
    fit_safe: bool,
    overwrite: bool = False,
) -> Path:
    """Save the measured test copy as target and check it.

    project is the job's copy of the input (the file the test copy was written from), edits
    the changes the test copy was written with. Returns the absolute target path.
    """
    edits = tuple(edits)
    check_edits(project, plate, edits, fit_safe=fit_safe)  # fit-safe mode holds for exports too (section 7)
    measured = Path(measured)
    target = check_target(target, opened=opened, own=(project.path, measured), overwrite=overwrite)
    _, changes = edit_model_settings(project.model_settings, edits, project.settings)
    dropped, hashes = _entry_hashes(project.path)
    expected = _sha256(measured)

    partial = _partial_path(target)
    try:
        try:
            shutil.copyfile(measured, partial)
        except OSError as exc:
            raise ExportError(f"Saving {target.name} failed: {exc.strerror or exc}") from exc
        if _sha256(partial) != expected:
            raise ExportError(f"Check failed: the saved {target.name} differs from the measured test copy.")
        verify_variant(project, partial, changes, dropped, hashes)  # section 7: verify after every write
        _replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)
    return target


def _entry_hashes(path: Path) -> tuple[list[str], dict[str, str]]:
    """The input's stale G-code entries (left out of variants) and the SHA-256 of every other
    entry but model_settings.config. Entry names are only used as keys, never as paths."""
    dropped: list[str] = []
    hashes: dict[str, str] = {}
    try:
        with zipfile.ZipFile(path) as archive:
            for info in archive.infolist():
                if GCODE_ENTRY.match(info.filename):
                    dropped.append(info.filename)
                elif info.filename != MODEL_SETTINGS:
                    digest = hashlib.sha256()
                    with archive.open(info) as reader:
                        while chunk := reader.read(_CHUNK):
                            digest.update(chunk)
                    hashes[info.filename] = digest.hexdigest()
    except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
        raise ExportError(f"The job's copy of the project can't be read: {exc}") from exc
    return dropped, hashes


# ---------------------------------------------------------------------------
# The sliced file


def export_sliced(
    exe: Path,
    measured: Path,
    plate: int,
    run_dir: Path,
    target: Path,
    *,
    opened: Path,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    allow_newer_file: bool = False,
    overwrite: bool = False,
    keep_files: bool = False,
    cancel: threading.Event | None = None,
    slice_fn: Callable[..., SliceRun] = slice_plate,
) -> SliceRun:
    """Slice the measured test copy once more with --export-3mf and save the sliced file as
    target. Returns the slice run; when it didn't work (run.ok is False), nothing is saved."""
    measured = Path(measured)
    target = check_target(target, opened=opened, own=(measured,), overwrite=overwrite)
    run = slice_fn(
        exe,
        measured,
        plate,
        run_dir,
        timeout_s=timeout_s,
        allow_newer_file=allow_newer_file,
        export_3mf_name=SLICED_NAME,
        cancel=cancel,
    )
    if not run.ok:
        return run
    produced = Path(run.run_dir) / SLICED_NAME
    check_sliced_file(produced, plate)
    partial = _partial_path(target)
    try:
        try:
            shutil.copyfile(produced, partial)
        except OSError as exc:
            raise ExportError(f"Saving {target.name} failed: {exc.strerror or exc}") from exc
        _replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)
    if not keep_files:
        for leftover in (produced, run.gcode_path):
            leftover.unlink(missing_ok=True)
    return run


def check_sliced_file(path: Path, plate: int) -> None:
    """Bambu Studio's sliced 3MF opens cleanly and holds the plate's G-code."""
    if not path.is_file():
        raise ExportError("Bambu Studio sliced the plate but didn't write the sliced file.")
    try:
        with zipfile.ZipFile(path) as archive:
            if archive.testzip() is not None:
                raise ExportError("The sliced file Bambu Studio wrote is damaged.")
            if f"Metadata/plate_{plate}.gcode" not in archive.namelist():
                raise ExportError(f"The sliced file Bambu Studio wrote holds no G-code for plate {plate}.")
    except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
        raise ExportError(f"The sliced file Bambu Studio wrote can't be read: {exc}") from exc


# ---------------------------------------------------------------------------
# Files


def _partial_path(target: Path) -> Path:
    """A new, empty file in the target's folder, renamed to the target when complete."""
    try:
        handle, name = tempfile.mkstemp(prefix="~hangtime-", suffix=".partial", dir=target.parent)
    except OSError as exc:
        raise ExportError(f"Hangtime can't write to {target.parent}: {exc.strerror or exc}") from exc
    os.close(handle)
    return Path(name)


def _replace(partial: Path, target: Path) -> None:
    try:
        os.replace(partial, target)
    except OSError as exc:
        raise ExportError(
            f"{target.name} couldn't be saved: {exc.strerror or exc}. Is it open in another program?"
        ) from exc


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            while block := handle.read(_CHUNK):
                digest.update(block)
    except OSError as exc:
        raise ExportError(f"{Path(path).name} can't be read: {exc.strerror or exc}") from exc
    return digest.hexdigest()


__all__ = [
    "ExportError",
    "SLICED_SUFFIX",
    "check_sliced_file",
    "check_target",
    "default_export_name",
    "export_project",
    "export_sliced",
    "project_stem",
    "same_file",
    "sliced_path",
]
