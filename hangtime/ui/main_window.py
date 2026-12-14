"""The main window (section 6): one window, top to bottom.

1. Open a file (drag and drop, File > Open, the last 5 files)
2. Plate cards and the fit-safe switch
3. Suggestions, the info box and Measure
4. Results
5. Where the time goes
6. Changes of the selected variant
7. Export of the selected variant

Reading, analysing, writing copies, slicing and exporting run in background
threads; the window changes only in the GUI thread, through Qt signals (tasks.py).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from html import escape
from pathlib import Path

from PySide6.QtCore import QByteArray, QMimeData, Qt, QThreadPool, QTimer, QUrl
from PySide6.QtGui import QAction, QCloseEvent, QDesktopServices, QDragEnterEvent, QDropEvent, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..core import batch, rules
from ..core.bambu_cli import DEFAULT_EXE, BambuStudio, SliceRun, bambu_studio_at, find_bambu_studio, slice_plate
from ..core.batch import BatchItem
from ..core.cache import ResultCache
from ..core.config import Config, default_cache_dir, load_config, save_config
from ..core.export import ExportError, default_export_name, export_project, export_sliced, same_file, sliced_path
from ..core.formatting import format_hm, format_hms, format_signed_hm
from ..core.jobs import file_sha256
from ..core.threemf import Project, read_project, read_thumbnails
from . import theme
from .measure import MeasureRequest, Measurement
from .plates import PlatesPanel
from .results import ChangesView, ResultsTable, ordered
from .settings_dialog import AboutDialog, SettingsDialog
from .suggestions import SuggestionsPanel
from .tasks import Task, error_text
from .time_chart import TimeChart
from .widgets import Header, Section, secondary_label

PROJECT_FILTER = "Bambu Studio projects (*.3mf)"
EXE_FILTER = "Bambu Studio (bambu-studio.exe)"


@dataclass(frozen=True)
class LoadedProject:
    path: Path
    sha256: str  # when it was opened; the job's copy must match it
    project: Project
    thumbnails: dict[int, bytes]


@dataclass(frozen=True)
class ExportOutcome:
    variant: str
    target: Path  # the saved project
    sliced: Path | None  # where the sliced file was to go; None when it wasn't asked for
    measured_s: float  # the variant's measured print time
    run: SliceRun | None = None  # the extra slice for the sliced file
    cancelled: bool = False  # the sliced file was cancelled; the project is saved
    error: str = ""  # why the sliced file wasn't saved


def sliced_time_text(sliced_s: float | None, measured_s: float) -> str:
    """The sliced file's print time against the measured one (section 7: within 1%)."""
    if sliced_s is None:
        return "Bambu Studio reported no print time for it."
    difference = sliced_s - measured_s
    if abs(difference) <= 0.01 * measured_s:
        return f"{format_hm(sliced_s)}, as measured."
    return f"{format_hm(sliced_s)}, which differs from the measured {format_hm(measured_s)} by {format_signed_hm(difference)}."


def load_project_file(path: Path) -> LoadedProject:
    """Runs in a pool thread. The file is only read."""
    path = Path(path).absolute()
    sha256 = file_sha256(path)
    project = read_project(path)
    return LoadedProject(path, sha256, project, read_thumbnails(project))


def carry_choices(old: rules.Analysis) -> dict[str, tuple[bool, frozenset[int]]]:
    """What the user ticked, by suggestion id, to keep it when the plate is checked again."""
    return {s.id: (s.ticked, frozenset(s.excluded)) for s in old.suggestions}


def apply_choices(analysis: rules.Analysis, choices: dict[str, tuple[bool, frozenset[int]]]) -> None:
    """Restore earlier choices. A rule whose ticked option is now locked keeps its defaults."""
    by_rule: dict[int, list[rules.Suggestion]] = {}
    for suggestion in analysis.suggestions:
        by_rule.setdefault(suggestion.rule.id, []).append(suggestion)
    for suggestions in by_rule.values():
        known = [s for s in suggestions if s.id in choices]
        if not known or any(choices[s.id][0] and s.locked for s in known):
            continue
        for suggestion in suggestions:
            ticked, excluded = choices.get(suggestion.id, (False, frozenset()))
            suggestion.ticked = ticked and not suggestion.locked
            suggestion.excluded = set(excluded) & set(suggestion.changes)


class MainWindow(QMainWindow):
    def __init__(
        self,
        config: Config | None = None,
        *,
        jobs_root: Path | None = None,
        cache_root: Path | None = None,
        slice_fn: Callable | None = None,
        config_path: Path | None = None,
    ) -> None:
        super().__init__()
        self.config = config if config is not None else load_config(config_path)
        self.config_path = config_path  # None: %LOCALAPPDATA%\Hangtime\config.json
        self.jobs_root = jobs_root
        self.cache_root = cache_root or default_cache_dir()
        self.slice_fn = slice_fn  # tests pass a fake slicer

        self.loaded: LoadedProject | None = None
        self.analysis: rules.Analysis | None = None
        self.measurement: Measurement | None = None
        self._load_task: Task | None = None
        self._analysis_task: Task | None = None
        self._analysis_generation = 0
        self._analysis_wanted: tuple[int, bool, dict | None] | None = None
        self._settings_dialog: SettingsDialog | None = None
        self._export_task: Task | None = None
        self._exporting = False  # until the window has heard how the export ended
        self._export_slices = False  # the running export also saves the sliced file
        self._export_folder: Path | None = None
        self._closing = False  # once set, late results update nothing and open no dialog

        self.setWindowTitle("Hangtime")
        self.setWindowIcon(theme.app_icon())
        self.setAcceptDrops(True)
        self._build_menus()
        self._build_body()
        self.statusBar().showMessage("Open a Bambu Studio project to start.")
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._restore_geometry()

    # ------------------------------------------------------------------------
    # Building the window

    def _build_menus(self) -> None:
        file_menu = self.menuBar().addMenu("&File")
        self.open_action = QAction("&Open...", self)
        self.open_action.setShortcut(QKeySequence.StandardKey.Open)
        self.open_action.triggered.connect(self.choose_file)
        file_menu.addAction(self.open_action)
        self.recent_menu = file_menu.addMenu("Open &recent")
        self.export_action = QAction("&Export...", self)
        self.export_action.setShortcut(QKeySequence("Ctrl+E"))
        self.export_action.setEnabled(False)
        self.export_action.triggered.connect(self.export_selected)
        file_menu.addAction(self.export_action)
        file_menu.addSeparator()
        settings_action = QAction("&Settings...", self)
        settings_action.setShortcut(QKeySequence("Ctrl+,"))
        settings_action.triggered.connect(self.open_settings)
        file_menu.addAction(settings_action)
        file_menu.addSeparator()
        quit_action = QAction("&Quit", self)
        quit_action.setShortcut(QKeySequence("Ctrl+Q"))
        quit_action.triggered.connect(self.close)
        file_menu.addAction(quit_action)
        help_menu = self.menuBar().addMenu("&Help")
        about_action = QAction("&About Hangtime", self)
        about_action.triggered.connect(self.show_about)
        help_menu.addAction(about_action)
        self._rebuild_recent()

    def _build_body(self) -> None:
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        column = QVBoxLayout(content)
        column.setContentsMargins(18, 4, 18, 18)
        column.setSpacing(14)

        self.header = Header()
        column.addWidget(self.header)

        # 1. The file
        self.file_section = Section("Project")
        self.file_text = QLabel("Drop a Bambu Studio project (.3mf) here, or open one.")
        self.file_text.setObjectName("dropHint")
        self.file_text.setTextFormat(Qt.TextFormat.RichText)
        self.file_text.setWordWrap(True)
        self.file_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        row = QHBoxLayout()
        row.addWidget(self.file_text, 1)
        self.open_button = QPushButton("Open...")
        self.open_button.clicked.connect(self.choose_file)
        row.addWidget(self.open_button, alignment=Qt.AlignmentFlag.AlignTop)
        self.file_section.body.addLayout(row)
        column.addWidget(self.file_section)

        # 2. Plates and fit-safe mode
        self.plate_section = Section("Plate")
        self.plates = PlatesPanel()
        self.plates.plate_selected.connect(self._plate_selected)
        self.plates.fit_safe_changed.connect(self._fit_safe_changed)
        self.plate_section.body.addWidget(self.plates)
        column.addWidget(self.plate_section)

        # 3. Suggestions
        self.suggestion_section = Section("Suggestions")
        self.suggestions = SuggestionsPanel()
        self.suggestions.measure_clicked.connect(self.start_measure)
        self.suggestion_section.body.addWidget(self.suggestions)
        column.addWidget(self.suggestion_section)

        # 4. Results
        self.results_section = Section("Results")
        self.job_button = QPushButton("Open job folder")
        self.job_button.setToolTip("The test copies, result.json files, report.json and log.txt of this measurement.")
        self.job_button.clicked.connect(self._open_job_folder)
        self.results_section.add_title_widget(self.job_button)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.clicked.connect(self.cancel_measure)
        self.results_section.add_title_widget(self.cancel_button)
        self.results_note = secondary_label("", wrap=True)
        self.results_section.body.addWidget(self.results_note)
        self.results = ResultsTable()
        self.results.variant_selected.connect(self._variant_selected)
        self.results_section.body.addWidget(self.results)
        column.addWidget(self.results_section)

        # 5. Where the time goes
        self.chart_section = Section("Where the time goes")
        self.table_button = QPushButton("Show as table")
        self.table_button.setCheckable(True)
        self.table_button.toggled.connect(self._toggle_table)
        self.chart_section.add_title_widget(self.table_button)
        self.chart = TimeChart()
        self.chart_section.body.addWidget(self.chart)
        column.addWidget(self.chart_section)

        # 6. Changes
        self.changes_section = Section("Changes")
        self.changes = ChangesView()
        self.changes_section.body.addWidget(self.changes)
        column.addWidget(self.changes_section)

        # 7. Export
        self.export_section = Section("Export")
        self.export_folder_button = QPushButton("Open folder")
        self.export_folder_button.setToolTip("The folder with the exported file.")
        self.export_folder_button.clicked.connect(self._open_export_folder)
        self.export_section.add_title_widget(self.export_folder_button)
        self.export_note = secondary_label("", wrap=True)
        self.export_section.body.addWidget(self.export_note)
        row = QHBoxLayout()
        self.sliced_check = QCheckBox("Also save sliced file")
        self.sliced_check.setToolTip(
            "Slices the plate once more with Bambu Studio and saves the sliced file (.gcode.3mf) next to the project."
        )
        row.addWidget(self.sliced_check)
        row.addStretch(1)
        self.export_cancel_button = QPushButton("Cancel")
        self.export_cancel_button.clicked.connect(self.cancel_export)
        row.addWidget(self.export_cancel_button)
        self.export_button = QPushButton("Export...")
        self.export_button.setObjectName("primary")
        self.export_button.clicked.connect(self.export_selected)
        row.addWidget(self.export_button)
        self.export_section.body.addLayout(row)
        self.export_result = QLabel()
        self.export_result.setWordWrap(True)
        self.export_result.setTextFormat(Qt.TextFormat.RichText)
        self.export_result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.export_section.body.addWidget(self.export_result)
        column.addWidget(self.export_section)

        column.addStretch(1)
        self.scroll.setWidget(content)
        self.setCentralWidget(self.scroll)
        for section in (self.plate_section, self.suggestion_section):
            section.hide()
        self._hide_results()

    def _hide_results(self) -> None:
        for section in (self.results_section, self.chart_section, self.changes_section, self.export_section):
            section.hide()
        self.export_result.clear()
        self.export_result.hide()
        self.export_folder_button.hide()

    # ------------------------------------------------------------------------
    # Opening a file

    def choose_file(self) -> None:
        if self._busy():
            return
        start = self.config.last_folder if self.config.last_folder and Path(self.config.last_folder).is_dir() else str(Path.home())
        path, _ = QFileDialog.getOpenFileName(self, "Open a Bambu Studio project", start, PROJECT_FILTER)
        if path:
            self.open_file(Path(path))

    def open_file(self, path: Path) -> None:
        if self._measuring() or self._exporting:
            work = "Measuring" if self._measuring() else "An export"
            QMessageBox.information(self, "Hangtime", f"{work} is running. Cancel it or let it finish, then open another file.")
            return
        if self._load_task is not None and not self._load_task.ended:
            return
        path = Path(path)
        if path.suffix.lower() != ".3mf":
            QMessageBox.warning(self, "Open", "Hangtime opens Bambu Studio project files (.3mf).")
            return
        if not path.is_file():
            QMessageBox.warning(self, "Open", f"File not found: {path}")
            self.config.forget_file(path)
            self._save_config()
            self._rebuild_recent()
            return
        self.statusBar().showMessage(f"Reading {path.name}...")
        self._set_controls()
        self._load_task = Task(lambda task: load_project_file(path), on_done=self._loaded, on_failed=self._load_failed)
        self._load_task.start()
        self._set_controls()

    def _loaded(self, loaded: LoadedProject) -> None:
        self.loaded = loaded
        self.analysis = None
        self.measurement = None
        self._hide_results()
        self.config.remember_file(loaded.path)
        self._save_config()
        self._rebuild_recent()
        self.header.file_label.setText(loaded.path.name)
        self._show_file(loaded)
        self.plates.set_project(loaded.project, loaded.thumbnails)
        self.plate_section.show()
        self.suggestion_section.show()
        self.suggestions.set_analysis(None)
        first = self.plates.first_selectable()
        if first is None:
            self.statusBar().showMessage("This project has no objects on any plate.")
        else:
            self.plates.select(first)
            self._analyze(first)
        self._set_controls()

    def _load_failed(self, message: str) -> None:
        self._set_controls()
        self.statusBar().showMessage("The file couldn't be opened.", 8000)
        QMessageBox.warning(self, "Open", message)

    def _show_file(self, loaded: LoadedProject) -> None:
        project = loaded.project
        plates = len(project.plates)
        saved = project.saved_by.replace("BambuStudio-", "Bambu Studio ") if project.saved_by else "an unknown program"
        name = loaded.path.name.replace("&", "&amp;").replace("<", "&lt;")
        folder = str(loaded.path.parent).replace("&", "&amp;").replace("<", "&lt;")
        self.file_text.setText(
            f"<span style='color:{theme.PAPER}; font-size:12pt'><b>{name}</b></span><br>"
            f"<span style='color:{theme.SECONDARY}'>{folder}<br>{plates} plate{'s' if plates != 1 else ''}, "
            f"saved by {saved}. Hangtime only reads this file; it works on copies.</span>"
        )
        self.open_button.setText("Open another...")

    def _rebuild_recent(self) -> None:
        self.recent_menu.clear()
        for item in self.config.recent_files:
            action = QAction(item if len(item) <= 90 else "..." + item[-87:], self)
            action.setToolTip(item)
            action.triggered.connect(lambda checked=False, item=item: self.open_file(Path(item)))
            self.recent_menu.addAction(action)
        if self.config.recent_files:
            self.recent_menu.addSeparator()
            clear = QAction("Clear list", self)
            clear.triggered.connect(self._clear_recent)
            self.recent_menu.addAction(clear)
        else:
            empty = QAction("No recent files", self)
            empty.setEnabled(False)
            self.recent_menu.addAction(empty)

    def _clear_recent(self) -> None:
        self.config.recent_files = []
        self._save_config()
        self._rebuild_recent()

    # drag and drop (section 6, item 1)

    @staticmethod
    def dropped_path(mime: QMimeData) -> Path | None:
        if not mime.hasUrls():
            return None
        urls = [url for url in mime.urls() if url.isLocalFile()]
        if len(urls) != 1:
            return None
        path = Path(urls[0].toLocalFile())
        return path if path.suffix.lower() == ".3mf" else None

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self.dropped_path(event.mimeData()) is not None and not self._busy():
            event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:
        if self.dropped_path(event.mimeData()) is not None and not self._busy():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        path = self.dropped_path(event.mimeData())
        if path is not None:
            event.acceptProposedAction()
            self.open_file(path)

    # ------------------------------------------------------------------------
    # Analysing a plate

    def _plate_selected(self, number: int) -> None:
        self.measurement = None
        self._hide_results()
        self._analyze(number)

    def _fit_safe_changed(self, on: bool) -> None:
        if self.loaded is None or self.plates.selected is None:
            return
        choices = carry_choices(self.analysis) if self.analysis is not None else None
        self._analyze(self.plates.selected, choices)

    def _analyze(self, plate: int, choices: dict | None = None) -> None:
        self._analysis_wanted = (plate, self.plates.fit_safe.isChecked(), choices)
        self.suggestions.set_measure_enabled(False)
        if self._analysis_task is not None and not self._analysis_task.ended:
            return  # started when the running check ends: one at a time
        self._start_analysis()

    def _start_analysis(self) -> None:
        if self._analysis_wanted is None or self.loaded is None:
            return
        plate_number, fit_safe, choices = self._analysis_wanted
        self._analysis_wanted = None
        self._analysis_generation += 1
        generation, loaded = self._analysis_generation, self.loaded
        self.statusBar().showMessage(f"Checking plate {plate_number}...")

        def work(task: Task):
            plate = loaded.project.plate(plate_number)
            return generation, loaded, rules.analyze(loaded.project, plate, fit_safe=fit_safe), choices

        self._analysis_task = Task(work, on_done=self._analyzed, on_failed=self._analysis_failed).start()

    def _analyzed(self, result) -> None:
        generation, loaded, analysis, choices = result
        if self._analysis_wanted is not None:
            self._start_analysis()
            return
        if generation != self._analysis_generation or loaded is not self.loaded:
            return
        if choices:
            apply_choices(analysis, choices)
        self.analysis = analysis
        self.suggestions.set_analysis(analysis)
        count = len(analysis.suggestions)
        self.statusBar().showMessage(
            f"Plate {analysis.plate.number}: {count} suggestion{'s' if count != 1 else ''}.", 8000
        )
        self._set_controls()

    def _analysis_failed(self, message: str) -> None:
        if self._analysis_wanted is not None:
            self._start_analysis()
            return
        self.statusBar().showMessage("The plate couldn't be checked.", 8000)
        QMessageBox.warning(self, "Hangtime", message)
        self._set_controls()

    # ------------------------------------------------------------------------
    # Measuring

    def start_measure(self, allow_newer_file: bool = False) -> None:
        if self.analysis is None or self.loaded is None or self._busy():
            return
        studio = self.bambu_studio(ask=True)
        if studio is None:
            return
        analysis = self.analysis
        request = MeasureRequest(
            source=self.loaded.path,
            sha256=self.loaded.sha256,
            project=self.loaded.project,
            plate=analysis.plate.number,
            plans=tuple(rules.variant_plans(analysis)),
            fit_safe=analysis.fit_safe,
            exe=studio.path,
            exe_version=studio.version,
            parallel=self.config.parallel_slices,
            timeout_s=self.config.timeout_minutes * 60,
            keep_files=self.config.keep_debug_files,
            allow_newer_file=allow_newer_file,
            jobs_root=self.jobs_root,
            cache_root=self.cache_root,
        )
        measurement = Measurement(request, slice_fn=self.slice_fn, parent=self)
        measurement.stage.connect(self._stage)
        measurement.items_ready.connect(self._items_ready)
        measurement.item_changed.connect(self._item_changed)
        measurement.finished.connect(self._measured)
        measurement.failed.connect(self._measure_failed)
        self.measurement = measurement
        self._hide_results()
        self.results.set_items([])
        self.results_note.setText("Writing the test copies...")
        self.results_section.show()
        measurement.start()
        self._set_controls()
        QTimer.singleShot(0, lambda: self.scroll.ensureWidgetVisible(self.results_section, 0, 40))

    def cancel_measure(self) -> None:
        if self._measuring():
            self.measurement.cancel()
            self.cancel_button.setEnabled(False)

    def _stage(self, text: str) -> None:
        self.statusBar().showMessage(text)
        if self.measurement is not None and self.measurement.state == "preparing":
            self.results_note.setText(text)

    def _items_ready(self, items: list[BatchItem]) -> None:
        self.results.set_items(items)
        self._update_progress()
        self._timer.start()

    def _item_changed(self, item: BatchItem) -> None:
        if self.measurement is None or item not in self.measurement.items:
            return
        self.results.set_items(self.measurement.items)
        self._update_progress()

    def _tick(self) -> None:
        self.results.refresh_running()
        self._update_progress()

    def _update_progress(self) -> None:
        if self.measurement is None or self.measurement.state != "slicing":
            return
        items = self.measurement.items
        done = sum(item.status in batch.FINAL_STATES for item in items)
        slicing = [item.name for item in items if item.status == batch.SLICING]
        text = f"{done} of {len(items)} copies finished"
        if slicing:
            text += f"; slicing {', '.join(slicing)}"
        if self.measurement.cancelled:
            text = "Cancelling: stopping Bambu Studio..."
        self.results_note.setText(text + ".")

    def _measured(self, items: list[BatchItem]) -> None:
        measurement = self.measurement
        self._timer.stop()
        if self._closing:
            return
        self._set_controls()
        if measurement is None:
            return
        self.results.set_items(items)
        base = next((item for item in items if item.name == "V0"), None)
        done = [item for item in ordered(items) if item.result is not None and item.result.total_s]
        if base is not None and base.result is not None and base.result.total_s:
            self.chart.set_results([(item.name, item.result) for item in done])
            self.chart_section.show()
            self.suggestions.set_measured_notes(self._baseline_notes(base))
        else:
            self.chart_section.hide()
        self.changes_section.show()
        self.export_section.show()
        self.results_note.setText(self._summary(items, measurement))
        self.statusBar().showMessage("Measuring cancelled." if measurement.cancelled else "Measuring finished.", 10000)
        best = next((item for item in ordered(items) if item.name != "V0" and item.result is not None), None)
        pick = best or base
        if pick is not None:
            self.results.selectRow(ordered(items).index(pick))
            self._variant_selected(pick.name)
        newer = measurement.newer_file_failures()
        if newer and not measurement.cancelled:
            self._offer_newer_file_retry(newer)
        elif base is not None and base.status == batch.FAILED:
            QMessageBox.warning(self, "Measure", f"The unchanged plate (V0) didn't slice. {base.error_text()}")

    def _measure_failed(self, message: str) -> None:
        self._timer.stop()
        if self._closing:
            return
        self._set_controls()
        job = self.measurement.job if self.measurement is not None else None
        self.results_note.setText(f"Measuring stopped. {message}")
        details = f"\n\nDetails are in {job.log_path}" if job is not None else ""
        QMessageBox.warning(self, "Measure", message + details)

    def _offer_newer_file_retry(self, items: list[BatchItem]) -> None:
        names = ", ".join(item.name for item in items)
        answer = QMessageBox.question(
            self,
            "Newer project file",
            f"Bambu Studio says this project was saved by a newer version than the installed one "
            f"(error -24, copies {names}).\n\nUpdating Bambu Studio is the safe fix. Hangtime can also "
            "measure again with --allow-newer-file, which asks Bambu Studio to load the file anyway; "
            "the times are then less certain.\n\nMeasure again with --allow-newer-file?",
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.start_measure(allow_newer_file=True)

    @staticmethod
    def _summary(items: list[BatchItem], measurement: Measurement) -> str:
        base = next((item for item in items if item.name == "V0"), None)
        parts = []
        if base is not None and base.result is not None and base.result.total_s:
            parts.append(f"V0 (unchanged) takes {format_hm(base.result.total_s)}.")
            others = [i for i in ordered(items) if i is not base and i.result is not None and i.result.total_s]
            if others:
                best = others[0]
                delta = best.result.total_s - base.result.total_s
                share = delta / base.result.total_s * 100
                parts.append(f"Fastest: {best.name} at {format_hm(best.result.total_s)} ({format_signed_hm(delta)}, {share:+.1f}%).")
        failed = [item.name for item in items if item.status == batch.FAILED]
        cancelled = [item.name for item in items if item.status == batch.CANCELLED]
        if failed:
            parts.append(f"Failed: {', '.join(failed)}.")
        if cancelled:
            parts.append(f"Cancelled: {', '.join(cancelled)}.")
        if measurement.request.allow_newer_file:
            parts.append("Sliced with --allow-newer-file.")
        warned = sum(1 for item in items if item.warnings)
        if warned:
            parts.append(f"{warned} {'copy has' if warned == 1 else 'copies have'} warnings: see Status.")
        return " ".join(parts)

    @staticmethod
    def _baseline_notes(base: BatchItem) -> list[str]:
        """Time the baseline spends on the prime tower and flushing: no process setting removes it."""
        times = (base.result.feature_times or {}) if base.result is not None else {}
        notes = []
        for name, seconds in sorted(times.items()):
            lowered = name.lower()
            if ("prime" in lowered or "flush" in lowered) and seconds >= 1:
                notes.append(f"Measured: the unchanged plate spends {format_hms(seconds)} on {name}.")
        return notes

    def _variant_selected(self, name: str) -> None:
        if self.measurement is None:
            return
        item = next((item for item in self.measurement.items if item.name == name), None)
        names = {obj.id: obj.name for obj in self.loaded.project.objects.values()} if self.loaded else {}
        self.changes.show_item(item, names)
        self._update_export()

    def _toggle_table(self, on: bool) -> None:
        self.chart.show_table(on)
        self.table_button.setText("Show as chart" if on else "Show as table")

    def _open_job_folder(self) -> None:
        if self.measurement is not None and self.measurement.job is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.measurement.job.root)))

    # ------------------------------------------------------------------------
    # Exporting (section 6, item 7)

    def _export_candidate(self) -> tuple[BatchItem | None, str]:
        """The selected variant when it can be exported; else None and the reason."""
        measurement = self.measurement
        if measurement is None or measurement.job is None or measurement.state not in ("finished", "cancelled"):
            return None, "Measure first: a variant can be exported once it has been sliced."
        name = self.results.selected_variant()
        item = next((item for item in measurement.items if item.name == name), None)
        if item is None:
            return None, "Select a variant in the results table to export it."
        if item.name == "V0":
            return None, "V0 is the unchanged plate, so there's nothing to export. Select another variant in the results."
        if item.status != batch.DONE or item.result is None or not item.result.total_s:
            return None, f"{item.name} wasn't measured, so it can't be exported. Select a measured variant."
        return item, ""

    def _update_export(self) -> None:
        item, reason = self._export_candidate()
        if item is not None:
            text = f"Saves {item.name} ({item.description}) as a project 3MF that opens in Bambu Studio"
            base = next((i for i in self.measurement.items if i.name == "V0"), None)
            if base is not None and base.result is not None and base.result.total_s:
                delta = item.result.total_s - base.result.total_s
                text += f": {format_hm(item.result.total_s)}, {format_signed_hm(delta)} against V0"
            reason = text + ". The file you opened stays as it is."
        self.export_note.setText(reason)
        can = item is not None and not self._busy()
        self.export_button.setEnabled(can)
        self.export_action.setEnabled(can)
        self.sliced_check.setEnabled(not self._exporting)
        slicing = self._exporting and self._export_slices  # only the extra slice can be cancelled
        self.export_cancel_button.setVisible(slicing)
        self.export_cancel_button.setEnabled(slicing and self._export_task is not None and not self._export_task.cancelled)

    def export_selected(self) -> None:
        """Save As for the selected variant, then save it (and the sliced file) in the background."""
        item, reason = self._export_candidate()
        if item is None or self._busy():
            if reason:
                self.statusBar().showMessage(reason, 8000)
            return
        measurement = self.measurement
        request, job = measurement.request, measurement.job
        opened = request.source
        folder = opened.parent if opened.parent.is_dir() else Path(self.config.last_folder or Path.home())
        suggested = folder / default_export_name(opened, request.plate)
        path_text, _ = QFileDialog.getSaveFileName(
            self,
            f"Export {item.name}",
            str(suggested),
            PROJECT_FILTER,
            options=QFileDialog.Option.DontConfirmOverwrite,  # asked below, together with the sliced file
        )
        if not path_text:
            return
        target = Path(path_text).absolute()
        if target.suffix.lower() != ".3mf":
            target = target.with_name(target.name + ".3mf")
        sliced = sliced_path(target) if self.sliced_check.isChecked() else None
        if sliced is not None and same_file(sliced, target):
            QMessageBox.warning(
                self, "Export", f"{target.name} ends in .gcode.3mf, the sliced file's name. Choose a name ending in .3mf only."
            )
            return
        for path in (target, sliced):
            if path is not None and same_file(path, opened):
                QMessageBox.warning(
                    self, "Export", f"{path.name} is the file you opened. Hangtime never writes over it; choose another name."
                )
                return
        existing = [path for path in (target, sliced) if path is not None and path.exists()]
        if existing:
            one = len(existing) == 1
            names = "\n".join(path.name for path in existing)
            answer = QMessageBox.question(
                self,
                "Export",
                f"{'This file already exists' if one else 'These files already exist'} in {target.parent}:\n\n"
                f"{names}\n\nReplace {'it' if one else 'them'}?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return

        plan = next(plan for plan in request.plans if plan.name == item.name)
        timeout_s = self.config.timeout_minutes * 60
        keep_files = self.config.keep_debug_files
        slice_fn = self.slice_fn or slice_plate
        measured_s = item.result.total_s

        def work(task: Task) -> ExportOutcome:
            task.report(f"Saving {target.name}...")
            project = read_project(job.input_copy)  # the copy the test copies were written from
            saved = export_project(
                project, request.plate, plan.edits, item.path, target, opened=opened, fit_safe=request.fit_safe, overwrite=True
            )
            job.log(f"exported {item.name} to {saved}")
            if sliced is None:
                return ExportOutcome(item.name, saved, None, measured_s)
            if task.cancelled:
                return ExportOutcome(item.name, saved, sliced, measured_s, cancelled=True)
            task.report(f"Saved {saved.name}. Slicing plate {request.plate} once more for the sliced file...")
            try:
                run = export_sliced(
                    request.exe,
                    item.path,
                    request.plate,
                    job.new_run_dir(f"{item.name}-export"),
                    sliced,
                    opened=opened,
                    timeout_s=timeout_s,
                    allow_newer_file=request.allow_newer_file,
                    overwrite=True,
                    keep_files=keep_files,
                    cancel=task.cancel_event,
                    slice_fn=slice_fn,
                )
            except (ExportError, OSError) as exc:
                job.log(f"sliced file not saved: {exc}")
                return ExportOutcome(item.name, saved, sliced, measured_s, error=error_text(exc))
            job.log(*run.log_lines())
            if run.ok:
                job.log(f"saved the sliced file {sliced}")
            return ExportOutcome(item.name, saved, sliced, measured_s, run=run, cancelled=run.status == "cancelled")

        self._exporting = True
        self._export_slices = sliced is not None
        self.export_result.setText(escape(f"Saving {target.name}..."))
        self.export_result.show()
        self._export_task = Task(
            work, on_done=self._exported, on_failed=self._export_failed, on_progress=self._export_progress
        ).start()
        self._set_controls()

    def cancel_export(self) -> None:
        if self._export_task is not None and not self._export_task.ended:
            self._export_task.cancel()
            self.export_cancel_button.setEnabled(False)
            self.statusBar().showMessage("Cancelling the export...")

    def _export_progress(self, text: str) -> None:
        if self._closing:
            return
        self.statusBar().showMessage(text)
        self.export_result.setText(escape(text))

    def _exported(self, outcome: ExportOutcome) -> None:
        self._exporting = False
        if self._closing:
            return
        self._set_controls()
        lines = [f"Saved <b>{escape(outcome.target.name)}</b> in {escape(str(outcome.target.parent))}."]
        problem = ""
        if outcome.sliced is not None:
            run = outcome.run
            if outcome.cancelled:
                lines.append("The sliced file wasn't saved: cancelled.")
            elif outcome.error or (run is not None and not run.ok):
                problem = outcome.error or run.error_text()
                lines.append(f"The sliced file wasn't saved. {escape(problem)}")
            elif run is not None and run.result is not None:
                lines.append(
                    f"Also saved the sliced file <b>{escape(outcome.sliced.name)}</b>: "
                    f"{escape(sliced_time_text(run.result.total_s, outcome.measured_s))}"
                )
        self.export_result.setText("<br>".join(lines))
        self.export_result.show()
        self._export_folder = outcome.target.parent
        self.export_folder_button.show()
        self.statusBar().showMessage(f"Exported {outcome.variant} as {outcome.target.name}.", 10000)
        if problem:
            QMessageBox.warning(self, "Export", f"{outcome.target.name} was saved, but the sliced file wasn't.\n\n{problem}")

    def _export_failed(self, message: str) -> None:
        self._exporting = False
        if self._closing:
            return
        self._set_controls()
        self.export_result.setText(escape(f"Not exported. {message}"))
        self.export_result.show()
        self.statusBar().showMessage("The export didn't work.", 8000)
        QMessageBox.warning(self, "Export", message)

    def _open_export_folder(self) -> None:
        if self._export_folder is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._export_folder)))

    # ------------------------------------------------------------------------
    # Bambu Studio, settings, about

    def bambu_studio(self, ask: bool) -> BambuStudio | None:
        """Section 2: config.json, the default path, the uninstall entries; else ask and save."""
        studio = find_bambu_studio(self.config.bambu_studio_path)
        if studio is not None or not ask:
            return studio
        answer = QMessageBox.question(
            self,
            "Bambu Studio not found",
            "Hangtime slices with Bambu Studio, but bambu-studio.exe wasn't found: not in Hangtime's "
            f"settings, not at {DEFAULT_EXE} and not in the Windows uninstall entries.\n\n"
            "Choose bambu-studio.exe now?",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return None
        path, _ = QFileDialog.getOpenFileName(self, "Choose bambu-studio.exe", str(DEFAULT_EXE.parent), EXE_FILTER)
        studio = bambu_studio_at(path, "config") if path else None
        if path and studio is None:
            QMessageBox.warning(self, "Bambu Studio", f"{path} isn't bambu-studio.exe.")
        if studio is not None:
            self.config.bambu_studio_path = str(studio.path)
            self._save_config()
        return studio

    def check_bambu_studio(self) -> None:
        """At start: if Bambu Studio isn't found, ask for it (section 2)."""
        if self.bambu_studio(ask=False) is None:
            self.bambu_studio(ask=True)

    def open_settings(self) -> None:
        target = None
        if self.loaded is not None and self.plates.selected is not None:
            target = (self.loaded.path, self.plates.selected)
        busy = self._measuring()
        dialog = SettingsDialog(
            self.config, ResultCache(self.cache_root), test_target=target, jobs_root=self.jobs_root, busy=busy, parent=self
        )
        self._settings_dialog = dialog
        if dialog.exec() == SettingsDialog.DialogCode.Accepted:
            self._save_config()
        self._settings_dialog = None
        dialog.deleteLater()

    def show_about(self) -> None:
        AboutDialog(self).exec()

    # ------------------------------------------------------------------------
    # State

    def _measuring(self) -> bool:
        """A measurement the window hasn't finished showing (its state turns final in this thread)."""
        return self.measurement is not None and self.measurement.state in ("preparing", "slicing")

    def _busy(self) -> bool:
        loading = self._load_task is not None and not self._load_task.ended
        return loading or self._measuring() or self._exporting

    def _set_controls(self) -> None:
        """Enable what can be used now: nothing changes the plate or the ticks while measuring
        or exporting."""
        measuring = self._measuring()
        loading = self._load_task is not None and not self._load_task.ended
        busy = measuring or loading or self._exporting
        self.open_action.setEnabled(not busy)
        self.recent_menu.setEnabled(not busy)
        self.open_button.setEnabled(not busy)
        self.plates.set_locked(busy)
        self.suggestions.set_locked(busy)
        self.suggestions.set_measure_enabled(not busy and self.analysis is not None)
        self.cancel_button.setVisible(measuring)
        self.cancel_button.setEnabled(measuring)
        self.job_button.setVisible(self.measurement is not None and self.measurement.job is not None and not measuring)
        self._update_export()

    def _save_config(self) -> None:
        try:
            save_config(self.config, self.config_path)
        except OSError as exc:
            self.statusBar().showMessage(f"Settings couldn't be saved: {exc}", 8000)

    def _restore_geometry(self) -> None:
        geometry = self.config.window_geometry
        if geometry and self.restoreGeometry(QByteArray.fromBase64(geometry.encode("ascii"))):
            return
        self.resize(1180, 880)

    def closeEvent(self, event: QCloseEvent) -> None:
        measurement = self.measurement
        slicing = measurement is not None and measurement.running
        export = self._export_task if self._export_task is not None and not self._export_task.ended else None
        if slicing or export is not None:
            answer = QMessageBox.question(
                self,
                "Hangtime",
                "Cancel running slices and quit?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.statusBar().showMessage("Stopping Bambu Studio...")
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                # Every slicer process tree is killed before the window goes.
                if slicing:
                    measurement.cancel()
                    measurement.wait_stopped(60)
                if export is not None:
                    export.cancel()
                    export.wait(60)
            finally:
                QApplication.restoreOverrideCursor()
        self._closing = True
        if measurement is not None:
            measurement.finish_quietly()  # report.json of a queue that ended just now
        if self._settings_dialog is not None:
            self._settings_dialog.reject()  # stops a running test slice
        for task in (self._load_task, self._analysis_task):
            if task is not None:
                task.cancel()
        QThreadPool.globalInstance().waitForDone(30000)
        self._timer.stop()
        self.config.window_geometry = bytes(self.saveGeometry().toBase64().data()).decode("ascii")
        self._save_config()
        event.accept()
