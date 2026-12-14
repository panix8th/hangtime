"""The results table and the changes view (section 6, items 4 and 6).

The table: variant, what it changes, total time, change against the
baseline, filament grams, change in grams, status. The baseline is the first
row and highlighted; the others are sorted by time. The changes view shows the
exact model_settings.config lines of the selected variant, before and after.
"""

from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ..core import batch
from ..core.batch import BatchItem
from ..core.formatting import format_grams, format_hm, format_signed_grams, format_signed_hm
from . import theme
from .widgets import status_icon

COLUMNS = ("Variant", "Changes", "Time", "vs baseline", "Filament", "vs baseline", "Status")
SAVING = "#53C556"  # a time saving: the success text colour for dark surfaces
BASELINE_TINT = QColor(255, 91, 46, 28)  # the orange accent, faint


def ordered(items: list[BatchItem], baseline: str = "V0") -> list[BatchItem]:
    """The baseline first, then finished copies fastest first, then the rest in queue order."""
    base = [item for item in items if item.name == baseline]
    timed = [item for item in items if item.name != baseline and item.result is not None and item.result.total_s is not None]
    timed.sort(key=lambda item: item.result.total_s)
    rest = [item for item in items if item.name != baseline and item not in timed]
    return base + timed + rest


def format_elapsed(seconds: float | None) -> str:
    seconds = max(0, int(seconds or 0))
    return f"{seconds // 60}:{seconds % 60:02d}"


def status_text(item: BatchItem) -> str:
    if item.status == batch.QUEUED:
        return "Queued"
    if item.status == batch.SLICING:
        return f"Slicing {format_elapsed(item.elapsed_s)}"
    if item.status == batch.FAILED:
        return "Failed"
    if item.status == batch.CANCELLED:
        return "Cancelled"
    parts = ["Cached" if item.cached else f"Sliced in {format_elapsed(item.elapsed_s)}"]
    if item.warnings:
        parts.append(f"{len(item.warnings)} warning{'s' if len(item.warnings) != 1 else ''}")
    return ", ".join(parts)


class ResultsTable(QTableWidget):
    variant_selected = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(0, len(COLUMNS), parent)
        self.setHorizontalHeaderLabels(COLUMNS)
        self.verticalHeader().setVisible(False)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setShowGrid(False)
        self.setWordWrap(False)
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for column in range(len(COLUMNS)):  # headers line up with their cells: numbers right, text left
            right = column in (2, 3, 4, 5)
            horizontal = Qt.AlignmentFlag.AlignRight if right else Qt.AlignmentFlag.AlignLeft
            self.horizontalHeaderItem(column).setTextAlignment(horizontal | Qt.AlignmentFlag.AlignVCenter)
        self.itemSelectionChanged.connect(self._selection_changed)
        self.baseline = "V0"
        self._rows: dict[str, int] = {}
        self._items: list[BatchItem] = []
        self._filling = False

    def set_items(self, items: list[BatchItem], baseline: str = "V0") -> None:
        """Show the copies; called again on every status change."""
        selected = self.selected_variant()
        self.baseline = baseline
        self._items = ordered(items, baseline)
        base = next((item for item in self._items if item.name == baseline), None)
        base_result = base.result if base is not None else None
        self._filling = True
        self.setRowCount(len(self._items))
        self._rows = {}
        mono = theme.mono_font(10)
        for row, item in enumerate(self._items):
            self._rows[item.name] = row
            is_base = item is base
            result = item.result
            cells = [item.name, item.description, "", "", "", "", status_text(item)]
            saving = None
            if result is not None and result.total_s is not None:
                cells[2] = format_hm(result.total_s)
                cells[4] = format_grams(result.weight_g) if result.weight_g is not None else "-"
                if not is_base and base_result is not None and base_result.total_s:
                    delta = result.total_s - base_result.total_s
                    cells[3] = f"{format_signed_hm(delta)}  ({delta / base_result.total_s * 100:+.1f}%)"
                    saving = delta < 0 and cells[3][0] == "-"
                    if result.weight_g is not None and base_result.weight_g is not None:
                        cells[5] = format_signed_grams(result.weight_g - base_result.weight_g)
            for column, text in enumerate(cells):
                cell = QTableWidgetItem(text)
                if column in (2, 3, 4, 5):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    cell.setFont(mono)
                if is_base:
                    cell.setBackground(QBrush(BASELINE_TINT))
                    if column == 0:
                        font = QFont(cell.font())
                        font.setBold(True)
                        cell.setFont(font)
                self.setItem(row, column, cell)
            self.item(row, 1).setToolTip(item.description)
            if saving:
                self.item(row, 3).setForeground(QBrush(QColor(SAVING)))
            self._decorate_status(row, item)
        self._filling = False
        if selected in self._rows:
            self.selectRow(self._rows[selected])
        self.setFixedHeight(self.horizontalHeader().sizeHint().height() + sum(self.rowHeight(r) for r in range(self.rowCount())) + 4)

    def refresh_running(self) -> None:
        """Update the elapsed time of the copies being sliced (every second)."""
        for item in self._items:
            if item.status == batch.SLICING and item.name in self._rows:
                cell = self.item(self._rows[item.name], 6)
                if cell is not None:
                    cell.setText(status_text(item))

    def _decorate_status(self, row: int, item: BatchItem) -> None:
        cell = self.item(row, 6)
        if item.status == batch.FAILED:
            cell.setIcon(status_icon("critical"))
            cell.setToolTip(item.error_text())
        elif item.warnings:
            cell.setIcon(status_icon("warning"))
            cell.setToolTip("\n".join(item.warnings))
        elif item.status == batch.CANCELLED:
            cell.setToolTip("Cancelled before it finished.")

    def selected_variant(self) -> str | None:
        rows = self.selectionModel().selectedRows() if self.selectionModel() else []
        if not rows:
            return None
        cell = self.item(rows[0].row(), 0)
        return cell.text() if cell is not None else None

    def _selection_changed(self) -> None:
        if not self._filling:
            name = self.selected_variant()
            if name:
                self.variant_selected.emit(name)


class ChangesView(QWidget):
    """The selected variant's lines of model_settings.config, before and after."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.text = QTextBrowser()
        self.text.setOpenLinks(False)
        self.text.setMinimumHeight(60)
        layout.addWidget(self.text)
        self.show_item(None, {})

    def show_item(self, item: BatchItem | None, object_names: dict[int, str]) -> None:
        if item is None:
            self.text.setHtml(_html("<p style='color:%s'>Select a row in the results to see its changes.</p>" % theme.SECONDARY))
            self._fit()
            return
        parts = [f"<p><b>{escape(item.name)}</b> &nbsp;{escape(item.description)}</p>"]
        if item.changes is None:
            parts.append(f"<p style='color:{theme.SECONDARY}'>A copy of another file, sliced as it is.</p>")
        elif not item.changes:
            parts.append(f"<p style='color:{theme.SECONDARY}'>The unchanged baseline: no line differs from your file.</p>")
        else:
            by_object: dict[int, list] = {}
            for change in item.changes:
                by_object.setdefault(change.object_id, []).append(change)
            for object_id, changes in by_object.items():
                name = object_names.get(object_id, "")
                label = f'Object {object_id} "{escape(name)}"' if name else f"Object {object_id}"
                parts.append(f"<p style='margin-bottom:2px'>{label}</p>")
                lines = []
                for change in changes:
                    before = escape(change.before.strip()) if change.before is not None else "(no line: no object override yet)"
                    after = escape(change.after.strip()) if change.after is not None else "(line deleted: the project's value applies)"
                    lines.append(f"<span style='color:{theme.SECONDARY}'>before  {before}</span>")
                    lines.append(f"after   {after}")
                parts.append(f"<pre style='font-family:{theme.MONO_FAMILY}; margin-top:0'>" + "\n".join(lines) + "</pre>")
        for warning in item.warnings:
            parts.append(f"<p>⚠ Warning: {escape(warning)}</p>")
        if item.status == batch.FAILED:
            parts.append(f"<p>✖ Failed: {escape(item.error_text())}</p>")
        parts.append(f"<p style='color:{theme.SECONDARY}'>Test copy: {escape(str(item.path))}</p>")
        self.text.setHtml(_html("".join(parts)))
        self._fit()

    def _fit(self) -> None:
        document = self.text.document()
        document.setTextWidth(max(200, self.text.viewport().width()))
        self.text.setFixedHeight(int(document.size().height()) + 16)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()


def _html(body: str) -> str:
    return f"<html><body style='color:{theme.PAPER}'>{body}</body></html>"
