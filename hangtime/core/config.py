r"""Hangtime's own folder and settings file (section 5).

Everything lives under %LOCALAPPDATA%\Hangtime\: config.json, cache\ and jobs\.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

_KNOWN_KEYS = ("bambu_studio_path", "parallel_slices", "timeout_minutes", "keep_debug_files")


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
    extra: dict = field(default_factory=dict)  # keys this version doesn't know, kept when saving


def load_config(path: Path | None = None) -> Config:
    """Read config.json; a missing or broken file gives the defaults."""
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
    )
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)
