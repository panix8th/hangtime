"""Bambu Studio project 3MFs (ZIP archives).

Every 3MF is untrusted (section 7): ZIP member names are never used as file
paths, and archives over the size limits are refused.

Milestone 1 only checks that a file is a Bambu Studio project. Reading plates,
objects and effective settings arrives in milestone 2.
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

MAX_ENTRIES = 10_000
MAX_UNCOMPRESSED_BYTES = 2 * 1024**3
PROJECT_SETTINGS = "Metadata/project_settings.config"
MODEL_SETTINGS = "Metadata/model_settings.config"
# Only in sliced files; stale once a setting changes, so variants and exports leave them out (section 3).
GCODE_ENTRY = re.compile(r"^Metadata/plate_\d+\.gcode(\.md5)?$")


class ProjectError(Exception):
    """A file Hangtime can't work with. The message is written for the user."""


@dataclass(frozen=True)
class ArchiveCheck:
    entry_count: int
    uncompressed_bytes: int
    gcode_entries: tuple[str, ...]


def check_project_archive(path: Path) -> ArchiveCheck:
    """Make sure path is a Bambu Studio project 3MF within the safety limits."""
    path = Path(path)
    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ProjectError(f"{path.name} can't be opened as a 3MF file: {exc}") from exc
    with archive:
        entries = archive.infolist()
        if len(entries) > MAX_ENTRIES:
            raise ProjectError(f"{path.name} has {len(entries):,} entries; Hangtime refuses more than {MAX_ENTRIES:,}.")
        total = sum(entry.file_size for entry in entries)
        if total > MAX_UNCOMPRESSED_BYTES:
            raise ProjectError(f"{path.name} unpacks to {total / 1024**3:.1f} GB; Hangtime refuses more than 2 GB.")
        names = {entry.filename for entry in entries}
    if PROJECT_SETTINGS not in names:
        raise ProjectError(
            f"{path.name} isn't a Bambu Studio project: it has no {PROJECT_SETTINGS}. "
            "Hangtime works with project files saved by Bambu Studio, "
            "not with plain model exports or files from other slicers."
        )
    gcode = tuple(sorted(name for name in names if GCODE_ENTRY.match(name)))
    return ArchiveCheck(entry_count=len(entries), uncompressed_bytes=total, gcode_entries=gcode)
