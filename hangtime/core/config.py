r"""Hangtime's own folder and settings file (section 5).

Everything lives under %LOCALAPPDATA%\Hangtime\: config.json, cache\ and jobs\.
config.json holds the settings from the Settings dialog plus what the window
remembers (section 6): the last 5 files, the last used folder and its size
and position.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

RECENT_FILES = 5  # section 6: a recent-files menu with the last 5 files
_KNOWN_KEYS = (
    "bambu_studio_path",
    "parallel_slices",
    "timeout_minutes",
    "keep_debug_files",
    "recent_files",
    "last_folder",
    "window_geometry",
)


def app_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Hangtime"


def config_path() -> Path:
    return app_data_dir() / "config.json"


def default_jobs_dir() -> Path:
    return app_data_dir() / "jobs"


def default_cache_dir() -> Path:
    return app_data_dir() / "cache"


@dataclass
class Config:
    bambu_studio_path: str | None = None
    parallel_slices: int = 2  # 1 to 4 (section 2)
    timeout_minutes: float = 20.0  # per slice (section 2)
    keep_debug_files: bool = False
    recent_files: list[str] = field(default_factory=list)  # newest first
    last_folder: str | None = None
    window_geometry: str | None = None  # Qt's saveGeometry(), base64
    extra: dict = field(default_factory=dict)  # keys this version doesn't know, kept when saving

    def remember_file(self, path: str | os.PathLike[str]) -> None:
        """Put a file first in the recent files (no duplicates, at most 5) and remember its folder."""
        text = str(Path(path))
        others = [item for item in self.recent_files if os.path.normcase(item) != os.path.normcase(text)]
        self.recent_files = [text, *others][:RECENT_FILES]
        self.last_folder = str(Path(path).parent)

    def forget_file(self, path: str | os.PathLike[str]) -> None:
        text = os.path.normcase(str(Path(path)))
        self.recent_files = [item for item in self.recent_files if os.path.normcase(item) != text]


def load_config(path: Path | None = None) -> Config:
    """Read config.json; a missing or broken file gives the defaults, a bad value its default."""
    path = path or config_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Config()
    if not isinstance(data, dict):
        return Config()
    config = Config(extra={k: v for k, v in data.items() if k not in _KNOWN_KEYS})
    value = data.get("bambu_studio_path")
    if isinstance(value, str) and value:
        config.bambu_studio_path = value
    value = data.get("parallel_slices")
    if isinstance(value, int) and not isinstance(value, bool):
        config.parallel_slices = min(4, max(1, value))
    value = data.get("timeout_minutes")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        config.timeout_minutes = float(value)
    value = data.get("keep_debug_files")
    if isinstance(value, bool):
        config.keep_debug_files = value
    value = data.get("recent_files")
    if isinstance(value, list):
        config.recent_files = [item for item in value if isinstance(item, str) and item][:RECENT_FILES]
    value = data.get("last_folder")
    if isinstance(value, str) and value:
        config.last_folder = value
    value = data.get("window_geometry")
    if isinstance(value, str) and value:
        config.window_geometry = value
    return config


def save_config(config: Config, path: Path | None = None) -> None:
    """Write config.json atomically (a temporary file, then a rename)."""
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = dict(config.extra)
    data.update(
        bambu_studio_path=config.bambu_studio_path,
        parallel_slices=config.parallel_slices,
        timeout_minutes=config.timeout_minutes,
        keep_debug_files=config.keep_debug_files,
        recent_files=list(config.recent_files),
        last_folder=config.last_folder,
        window_geometry=config.window_geometry,
    )
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)
