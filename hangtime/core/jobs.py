r"""Job folders and the slice log (section 5).

One job folder per analysis, under %LOCALAPPDATA%\Hangtime\jobs\:

    <yyyymmdd-hhmmss>-<short file name>\
        input.3mf        a copy of the opened file, which itself is never touched
        variants\        test copies
        runs\<variant>\  one bambu-studio.exe output folder per slice (result.json)
        report.json
        log.txt

batch.py slices the copies through a queue; cache.py keeps results between jobs.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import threading
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .. import __version__
from .config import default_jobs_dir

SHORT_NAME_LENGTH = 24  # keeps job paths well under Windows' 260-character limit


def short_name(file_name: str, max_length: int = SHORT_NAME_LENGTH) -> str:
    """An ASCII-only, shortened file name for folder names. Exports keep the original name."""
    stem = Path(file_name).stem
    ascii_only = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^A-Za-z0-9]+", "-", ascii_only).strip("-")
    return cleaned[:max_length].rstrip("-") or "project"


@dataclass
class Job:
    root: Path
    source: Path  # the file the user opened; never modified
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def input_copy(self) -> Path:
        return self.root / "input.3mf"

    @property
    def log_path(self) -> Path:
        return self.root / "log.txt"

    @property
    def report_path(self) -> Path:
        return self.root / "report.json"

    def run_dir(self, variant: str) -> Path:
        return self.root / "runs" / variant

    def new_run_dir(self, name: str) -> Path:
        """A run folder that doesn't exist yet: runs\\<name>, else runs\\<name>-2 and so on."""
        base = self.run_dir(name)
        path, counter = base, 2
        while path.exists():
            path = base.with_name(f"{name}-{counter}")
            counter += 1
        return path

    def variant_path(self, variant: str) -> Path:
        """Where a test copy goes: variants\\<name>.3mf, a fixed name (section 7)."""
        folder = self.root / "variants"
        folder.mkdir(exist_ok=True)
        return folder / f"{variant}.3mf"

    def log(self, *lines: str) -> None:
        """Append lines to log.txt with a timestamp; safe to call from several threads."""
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock, open(self.log_path, "a", encoding="utf-8", newline="\n") as handle:
            for line in lines:
                handle.write(f"[{stamp}] {line}\n")


def file_sha256(path: Path, chunk: int = 1 << 20) -> str:
    """The SHA-256 of a file, read in chunks. The window compares the job's copy with the file
    as it was opened, so a file changed on disk in between is noticed."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while block := handle.read(chunk):
            digest.update(block)
    return digest.hexdigest()


def start_job(source: Path, jobs_root: Path | None = None, now: datetime | None = None) -> Job:
    """Create a new job folder and copy the opened file into it as input.3mf."""
    source = Path(source).absolute()
    root_dir = Path(jobs_root).absolute() if jobs_root is not None else default_jobs_dir()
    base = f"{(now or datetime.now()):%Y%m%d-%H%M%S}-{short_name(source.name)}"
    root = root_dir / base
    counter = 2
    while True:
        try:
            root.mkdir(parents=True, exist_ok=False)
            break
        except FileExistsError:
            root = root_dir / f"{base}-{counter}"
            counter += 1
    job = Job(root=root, source=source)
    shutil.copyfile(source, job.input_copy)
    job.log(f"Hangtime {__version__}", f"opened {source}", f"copied to {job.input_copy}")
    return job
