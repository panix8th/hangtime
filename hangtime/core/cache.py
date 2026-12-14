r"""The result cache (section 5).

A test copy that was sliced before isn't sliced again. The key is a SHA-256
over everything the slice depends on:

- the copy's Metadata/model_settings.config and Metadata/project_settings.config,
- the name, CRC32 and size of every other ZIP entry,
- the plate number,
- the size and modified time of bambu-studio.exe (a Bambu Studio update changes them).

Each cached result is a folder cache\<key>\ with the result.json Bambu Studio
wrote and a meta.json for troubleshooting. Only successful slices whose time
came from result.json are kept: the G-code header fallback can't be replayed,
because the G-code is deleted after a slice.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .. import __version__
from .bambu_cli import RESULT_JSON, SliceRun
from .threemf import MODEL_SETTINGS, PROJECT_SETTINGS

KEY_FORMAT = "hangtime-cache-1"  # change it when the key or the stored files change
META_JSON = "meta.json"
_KEY = re.compile(r"[0-9a-f]{64}")
_LEFTOVER = re.compile(r"[0-9a-f]{64}\.[0-9a-f]{32}\.tmp")  # an interrupted store()


class CacheError(Exception):
    """The key couldn't be computed: the copy or bambu-studio.exe can't be read."""


def cache_key(project: Path, plate: int, exe: Path) -> str:
    """The cache key of one plate of one copy, sliced by one bambu-studio.exe (section 5)."""
    digest = hashlib.sha256()

    def add(label: str, value: bytes) -> None:
        # Length-prefixed fields: two different inputs never give the same byte stream.
        for part in (label.encode("utf-8", "surrogatepass"), value):
            digest.update(len(part).to_bytes(8, "big"))
            digest.update(part)

    add("format", KEY_FORMAT.encode())
    try:
        with zipfile.ZipFile(project) as archive:
            for info in sorted(archive.infolist(), key=lambda item: item.filename):
                if info.filename in (MODEL_SETTINGS, PROJECT_SETTINGS):
                    add(f"entry {info.filename}", _entry_sha256(archive, info))
                else:
                    add(f"crc {info.filename}", f"{info.CRC:08x} {info.file_size}".encode())
        stat = Path(exe).stat()
    except (OSError, zipfile.BadZipFile, RuntimeError, ValueError) as exc:
        raise CacheError(str(exc) or type(exc).__name__) from exc
    add("plate", str(plate).encode())
    add("exe", f"{stat.st_size} {stat.st_mtime_ns}".encode())
    return digest.hexdigest()


def _entry_sha256(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    entry = hashlib.sha256()
    with archive.open(info) as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            entry.update(chunk)
    return entry.digest()


@dataclass(frozen=True)
class ResultCache:
    """Cached slice results in one folder (by default %LOCALAPPDATA%\\Hangtime\\cache)."""

    root: Path

    def entry(self, key: str) -> Path:
        if not _KEY.fullmatch(key):
            raise ValueError(f"not a cache key: {key!r}")
        return self.root / key

    def fetch(self, key: str, run_dir: Path) -> bool:
        """Copy a cached result.json into a new run folder; False when the key isn't cached."""
        source = self.entry(key) / RESULT_JSON
        if not source.is_file():
            return False
        run_dir.mkdir(parents=True, exist_ok=False)
        shutil.copyfile(source, run_dir / RESULT_JSON)
        return True

    def store(self, key: str, run: SliceRun, details: dict | None = None) -> bool:
        """Keep a successful slice's result.json. False when it can't be cached or already is."""
        if not run.ok or run.result is None or run.result.time_source != "result.json":
            return False
        folder = self.entry(key)
        if folder.exists():
            return False
        self.root.mkdir(parents=True, exist_ok=True)
        temporary = self.root / f"{key}.{uuid.uuid4().hex}.tmp"
        temporary.mkdir()
        try:
            shutil.copyfile(run.run_dir / RESULT_JSON, temporary / RESULT_JSON)
            meta = {
                "hangtime": __version__,
                "key_format": KEY_FORMAT,
                "stored": datetime.now().isoformat(timespec="seconds"),
                **(details or {}),
            }
            (temporary / META_JSON).write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            # A rename, so a reader never sees a half-written entry.
            temporary.rename(folder)
        except OSError:
            shutil.rmtree(temporary, ignore_errors=True)
            if folder.exists():  # another slice of the same copy stored it first
                return False
            raise
        return True

    def forget(self, key: str) -> None:
        """Delete one cached result, for example a damaged one."""
        shutil.rmtree(self.entry(key), ignore_errors=True)

    def count(self) -> int:
        if not self.root.is_dir():
            return 0
        return sum(1 for child in self.root.iterdir() if child.is_dir() and _KEY.fullmatch(child.name))

    def clear(self) -> int:
        """Delete every cached result, and leftovers of interrupted writes. Returns how many results.

        Only folders named like a cache key are touched, nothing else in the folder."""
        if not self.root.is_dir():
            return 0
        count = 0
        for child in self.root.iterdir():
            if not child.is_dir() or child.is_symlink():
                continue
            if _KEY.fullmatch(child.name):
                shutil.rmtree(child)
                count += 1
            elif _LEFTOVER.fullmatch(child.name):
                shutil.rmtree(child, ignore_errors=True)
        return count
