"""The Settings dialog and the About dialog (section 6, "Settings dialog"; section 1).

Settings: the bambu-studio.exe path with its detected version and a Test
button that slices the selected plate of the open file unchanged, parallel
slices (1 to 4), the time limit per slice, keeping debug files, and clearing
the result cache.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..core import bambu_cli
from ..core.bambu_cli import SliceRun
from ..core.batch import MAX_PARALLEL, MIN_PARALLEL
from ..core.cache import ResultCache
from ..core.config import Config
from ..core.formatting import format_dhms, format_grams, format_hm
from ..core.jobs import start_job
from . import theme
from .tasks import Task
from .widgets import Wordmark, secondary_label, svg_pixmap

EXE_FILTER = "Bambu Studio (bambu-studio.exe)"


def describe_studio(path_text: str) -> str:
    """The line under the path field: the detected version, or what's wrong."""
    if not path_text.strip():
        return "Not set: Hangtime looks at the default install folder and the Windows uninstall entries."
    studio = bambu_cli.bambu_studio_at(path_text.strip(), "config")
    if studio is None:
        return "This isn't an existing bambu-studio.exe."
    return f"Version {studio.version or 'unknown'}"


class SettingsDialog(QDialog):
    def __init__(
        self,
        config: Config,
        cache: ResultCache,
        *,
        test_target: tuple[Path, int] | None,
        jobs_root: Path | None,
        busy: bool,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(560)
        self.config = config
        self.cache = cache
        self.test_target = test_target
        self.jobs_root = jobs_root
        self._test_task: Task | None = None

        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        studio_box = QGroupBox("Bambu Studio")
        studio_layout = QVBoxLayout(studio_box)
        path_row = QHBoxLayout()
        self.path_edit = QLineEdit(config.bambu_studio_path or "")
        found = bambu_cli.find_bambu_studio(config.bambu_studio_path)
        if not self.path_edit.text() and found is not None:
            self.path_edit.setPlaceholderText(str(found.path))
        self.path_edit.textChanged.connect(self._path_changed)
        path_row.addWidget(self.path_edit, 1)
        browse = QPushButton("Browse...")
        browse.clicked.connect(self._browse)
        path_row.addWidget(browse)
        studio_layout.addLayout(path_row)
        self.version_label = secondary_label("", wrap=True)
        studio_layout.addWidget(self.version_label)
        test_row = QHBoxLayout()
        self.test_button = QPushButton("Test")
        self.test_button.setToolTip("Slice the selected plate of the open file, unchanged, and show the result.")
        self.test_button.clicked.connect(self._test)
        self.test_button.setEnabled(not busy)
        test_row.addWidget(self.test_button, alignment=Qt.AlignmentFlag.AlignTop)
        self.test_result = secondary_label(
            "Measuring is running; test later." if busy else "Slices the selected plate of the open file, unchanged.",
            wrap=True,
        )
        test_row.addWidget(self.test_result, 1)
        studio_layout.addLayout(test_row)
        layout.addWidget(studio_box)

        slicing_box = QGroupBox("Slicing")
        form = QFormLayout(slicing_box)
        self.parallel = QSpinBox()
        self.parallel.setRange(MIN_PARALLEL, MAX_PARALLEL)
        self.parallel.setValue(config.parallel_slices)
        self.parallel.setToolTip("How many copies Bambu Studio slices at the same time.")
        form.addRow("Parallel slices", self.parallel)
        self.timeout = QSpinBox()
        self.timeout.setRange(1, 600)
        self.timeout.setSuffix(" min")
        self.timeout.setValue(max(1, round(config.timeout_minutes)))
        self.timeout.setToolTip("A slice that takes longer is stopped and marked failed.")
        form.addRow("Time limit per slice", self.timeout)
        self.keep_files = QCheckBox("Keep debug files (each copy's sliced G-code stays in the job folder)")
        self.keep_files.setChecked(config.keep_debug_files)
        form.addRow("", self.keep_files)
        layout.addWidget(slicing_box)

        cache_box = QGroupBox("Result cache")
        cache_layout = QHBoxLayout(cache_box)
        self.cache_label = secondary_label("", wrap=True)
        cache_layout.addWidget(self.cache_label, 1)
        self.clear_button = QPushButton("Clear cache")
        self.clear_button.clicked.connect(self._clear_cache)
        self.clear_button.setEnabled(not busy)
        cache_layout.addWidget(self.clear_button)
        layout.addWidget(cache_box)
        self._show_cache_count()

        footer = QHBoxLayout()
        footer.addWidget(secondary_label(f"Hangtime {__version__}"))
        footer.addStretch(1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        footer.addWidget(buttons)
        layout.addLayout(footer)
        self._path_changed(self.path_edit.text())

    # --- fields ------------------------------------------------------------

    def _path_changed(self, text: str) -> None:
        if not text.strip() and self.path_edit.placeholderText():
            found = bambu_cli.find_bambu_studio(None)
            if found is not None:
                self.version_label.setText(f"Version {found.version or 'unknown'}, {found.source_text}.")
                return
        self.version_label.setText(describe_studio(text))

    def _browse(self) -> None:
        start = self.path_edit.text().strip() or self.path_edit.placeholderText() or str(bambu_cli.DEFAULT_EXE)
        path, _ = QFileDialog.getOpenFileName(self, "Choose bambu-studio.exe", str(Path(start).parent), EXE_FILTER)
        if path:
            self.path_edit.setText(str(Path(path)))

    def chosen_exe(self) -> Path | None:
        text = self.path_edit.text().strip() or self.path_edit.placeholderText().strip()
        return Path(text) if text else None

    # --- test slice --------------------------------------------------------

    def _test(self) -> None:
        exe = self.chosen_exe()
        studio = bambu_cli.bambu_studio_at(exe, "config") if exe is not None else None
        if studio is None:
            self.test_result.setText("Choose an existing bambu-studio.exe first.")
            return
        if self.test_target is None:
            self.test_result.setText("Open a project first: the test slices its selected plate, unchanged.")
            return
        source, plate = self.test_target
        timeout_s = self.timeout.value() * 60
        jobs_root = self.jobs_root
        self.test_button.setEnabled(False)
        self.test_result.setText(f"Slicing plate {plate} of {source.name}, unchanged...")

        def work(task: Task) -> SliceRun:
            job = start_job(source, jobs_root=jobs_root)
            job.log(f"settings test: bambu-studio.exe {studio.path} (version {studio.version})")
            run = bambu_cli.slice_plate(
                studio.path, job.input_copy, plate, job.run_dir("test"), timeout_s=timeout_s, cancel=task.cancel_event
            )
            job.log("test:", *run.log_lines())
            if run.ok:
                run.gcode_path.unlink(missing_ok=True)
            return run

        self._test_task = Task(work, on_done=self._tested, on_failed=self._test_failed).start()

    def _tested(self, run: SliceRun) -> None:
        self.test_button.setEnabled(True)
        result = run.result
        if run.ok and result is not None and result.total_s is not None:
            grams = format_grams(result.weight_g) if result.weight_g is not None else "unknown filament"
            self.test_result.setText(
                f"It works. Plate {run.plate}: {format_hm(result.total_s)} and {grams} "
                f"(sliced in {format_dhms(run.outcome.elapsed_s)})."
            )
        else:
            self.test_result.setText(f"The test slice failed ({run.status}). {run.error_text()}")

    def _test_failed(self, message: str) -> None:
        self.test_button.setEnabled(True)
        self.test_result.setText(f"The test slice failed. {message}")

    # --- cache -------------------------------------------------------------

    def _show_cache_count(self) -> None:
        count = self.cache.count()
        self.cache_label.setText(f"{count} cached result{'s' if count != 1 else ''} in {self.cache.root}")

    def _clear_cache(self) -> None:
        answer = QMessageBox.question(self, "Clear cache", "Delete every cached slice result? Measuring then slices every copy again.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            count = self.cache.clear()
        except OSError as exc:
            QMessageBox.warning(self, "Clear cache", f"The cache couldn't be cleared: {exc}")
            return
        self._show_cache_count()
        self.cache_label.setText(self.cache_label.text() + f" (deleted {count})")

    # --- closing -----------------------------------------------------------

    def accept(self) -> None:
        text = self.path_edit.text().strip()
        if text and bambu_cli.bambu_studio_at(text, "config") is None:
            QMessageBox.warning(self, "Settings", f"{text} isn't an existing bambu-studio.exe.")
            return
        self.config.bambu_studio_path = text or None
        self.config.parallel_slices = self.parallel.value()
        self.config.timeout_minutes = float(self.timeout.value())
        self.config.keep_debug_files = self.keep_files.isChecked()
        super().accept()

    def done(self, result: int) -> None:
        if self._test_task is not None and not self._test_task.ended:
            self._test_task.cancel()  # stops the test slice; its process tree is killed
        super().done(result)


class AboutDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("About Hangtime")
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        head = QHBoxLayout()
        mark = QLabel()
        mark.setPixmap(svg_pixmap(str(theme.asset_path("hangtime-mark.svg")), 56, self.devicePixelRatioF() or 1.0))
        head.addWidget(mark)
        head.addWidget(Wordmark(24), alignment=Qt.AlignmentFlag.AlignVCenter)
        head.addStretch(1)
        layout.addLayout(head)
        layout.addWidget(QLabel(f"Version {__version__}"))
        layout.addWidget(
            secondary_label(
                "Finds the settings that make a Bambu Studio print slow, writes test copies with faster "
                "settings and measures them with Bambu Studio's own slicer. It works offline and never "
                "changes the file you open.",
                wrap=True,
            )
        )
        layout.addWidget(
            secondary_label(
                "MIT License. Archivo font: SIL Open Font License 1.1. Qt for Python (PySide6): LGPL-3.0. "
                "Bambu Studio is a separate program by Bambu Lab, run from your own installation.",
                wrap=True,
            )
        )
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.setFixedWidth(440)
