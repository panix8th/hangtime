"""Where the time goes (section 6, item 5): one horizontal stacked bar per variant, from
feature_type_times, drawn with QPainter.

Colours: the baseline's biggest feature takes series slot 1, the next slot 2,
and so on, and every bar draws its segments in that same order. So a feature
keeps one colour in every bar, the biggest features come first, and only
neighbouring slots ever touch (the palette is validated for neighbours). Past
eight features the rest is folded into a neutral "Other". All bars share one
scale. Hovering a segment shows its seconds; the table view lists every number.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QMouseEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from ..core.bambu_cli import SliceResult
from ..core.formatting import format_hm, format_hms, format_signed_hm
from . import theme
from .widgets import FlowLayout, clear_layout, swatch_pixmap

OTHER = "Other"
NOT_IN_BREAKDOWN = "Not in the breakdown"
UNDEFINED = "Undefined"
DUPLICATE_TOLERANCE_S = 60.0

ROW_HEIGHT = 30
BAR_HEIGHT = 16  # thin marks: well under the 24 px cap
GAP = 2.0  # surface gap between segments
RADIUS = 4.0  # rounded data end
AXIS_HEIGHT = 24
TICK_STEPS_MIN = (5, 10, 15, 30, 60, 120, 180, 240, 360, 480, 720, 1440)


def breakdown(result: SliceResult) -> dict[str, float]:
    """feature_type_times so that it adds up to the total print time.

    Bambu Studio 02.09.02.62 also lists the travel time as "Undefined": the
    features then add up to the total plus "Undefined" (found in milestone 1),
    so it's left out. Time no feature covers is "Not in the breakdown"."""
    times = {name: float(seconds) for name, seconds in (result.feature_times or {}).items() if seconds and seconds > 0}
    total = result.total_s
    if total and UNDEFINED in times:
        excess = sum(times.values()) - total
        if abs(excess - times[UNDEFINED]) <= max(DUPLICATE_TOLERANCE_S, 0.01 * total):
            del times[UNDEFINED]
    if total:
        rest = total - sum(times.values())
        if rest >= 1.0:
            times[NOT_IN_BREAKDOWN] = rest
    return times


@dataclass(frozen=True)
class Series:
    name: str
    colour: str
    members: tuple[str, ...]  # the features it stands for (several for "Other")


@dataclass
class Bar:
    variant: str
    total_s: float
    times: dict[str, float]  # every feature, unfolded
    segments: list[tuple[Series, float]] = field(default_factory=list)


@dataclass
class ChartData:
    series: list[Series]
    bars: list[Bar]
    features: list[str]  # every feature, biggest first (for the table)

    @property
    def scale_s(self) -> float:
        return max((sum(seconds for _, seconds in bar.segments) for bar in self.bars), default=0.0)


def build_chart(rows: list[tuple[str, SliceResult]]) -> ChartData:
    """rows: (variant, result) with the baseline first."""
    if not rows:
        return ChartData([], [], [])
    times = [breakdown(result) for _, result in rows]
    base = times[0]
    features = {name for bar in times for name in bar}
    largest = {name: max(bar.get(name, 0.0) for bar in times) for name in features}
    ranked = sorted(features - {NOT_IN_BREAKDOWN}, key=lambda name: (-base.get(name, 0.0), -largest[name], name))
    named = ranked[: len(theme.SERIES)]
    folded = tuple(ranked[len(theme.SERIES) :]) + ((NOT_IN_BREAKDOWN,) if NOT_IN_BREAKDOWN in features else ())
    series = [Series(name, theme.SERIES[index], (name,)) for index, name in enumerate(named)]
    if folded:
        series.append(Series(OTHER, theme.OTHER, folded))
    bars = []
    for (variant, result), bar_times in zip(rows, times):
        bar = Bar(variant, result.total_s or sum(bar_times.values()), bar_times)
        for item in series:
            seconds = sum(bar_times.get(name, 0.0) for name in item.members)
            if seconds > 0:
                bar.segments.append((item, seconds))
        bars.append(bar)
    table_features = ranked + ([NOT_IN_BREAKDOWN] if NOT_IN_BREAKDOWN in features else [])
    return ChartData(series, bars, table_features)


def tick_step_s(scale_s: float, width: float, min_px: float = 70.0) -> float:
    """A round tick step (minutes to hours) that leaves at least min_px between labels."""
    if scale_s <= 0 or width <= 0:
        return 3600.0
    for minutes in TICK_STEPS_MIN:
        step = minutes * 60.0
        if width * step / scale_s >= min_px:
            return step
    return TICK_STEPS_MIN[-1] * 60.0


class BarsWidget(QWidget):
    """The bars, the time axis and the hover tooltips."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.data = ChartData([], [], [])
        self._hits: list[tuple[QRectF, str]] = []
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Where the time goes")
        self.setAccessibleDescription("Stacked bars of the print time per feature; the table view lists every value.")

    def set_data(self, data: ChartData) -> None:
        self.data = data
        self.setFixedHeight(max(1, len(data.bars)) * ROW_HEIGHT + AXIS_HEIGHT + 6)
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(640, self.height())

    # --- geometry ------------------------------------------------------------

    def _layout(self, metrics: QFontMetricsF) -> tuple[float, float, float]:
        """Left edge of the bars, their full width and the pixels per second."""
        label_width = max((metrics.horizontalAdvance(bar.variant) for bar in self.data.bars), default=0.0)
        left = label_width + 14
        right_space = metrics.horizontalAdvance("00:00") + 14
        width = max(40.0, self.width() - left - right_space)
        scale = self.data.scale_s
        return left, width, (width / scale if scale > 0 else 0.0)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = QFont(self.font())
        metrics = QFontMetricsF(font)
        self._hits = []
        if not self.data.bars or self.data.scale_s <= 0:
            painter.setPen(QColor(theme.SECONDARY))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No time per feature in the results.")
            return
        left, width, per_s = self._layout(metrics)
        rows_bottom = len(self.data.bars) * ROW_HEIGHT

        # Gridlines and the time axis: solid hairlines, one step off the surface.
        step = tick_step_s(self.data.scale_s, width)
        painter.setPen(QPen(QColor(theme.LINE), 1))
        ticks = int(math.floor(self.data.scale_s / step)) + 1
        for index in range(ticks):
            x = round(left + index * step * per_s) + 0.5
            painter.drawLine(QPointF(x, 0), QPointF(x, rows_bottom))
        painter.setPen(QColor(theme.SECONDARY))
        for index in range(ticks):
            x = left + index * step * per_s
            label = format_hm(index * step)
            label_width = metrics.horizontalAdvance(label)
            painter.drawText(QPointF(x - label_width / 2, rows_bottom + 6 + metrics.ascent()), label)

        base = self.data.bars[0]
        for row, bar in enumerate(self.data.bars):
            top = row * ROW_HEIGHT
            bar_top = top + (ROW_HEIGHT - BAR_HEIGHT) / 2
            # Row label (the variant) and the bar's one end label (its total).
            painter.setPen(QColor(theme.PAPER))
            text_y = top + (ROW_HEIGHT + metrics.ascent() - metrics.descent()) / 2
            painter.drawText(QPointF(left - 10 - metrics.horizontalAdvance(bar.variant), text_y), bar.variant)
            x = left
            for index, (item, seconds) in enumerate(bar.segments):
                length = seconds * per_s
                last = index == len(bar.segments) - 1
                drawn = length if last else length - GAP
                if drawn >= 0.75:
                    self._draw_segment(painter, QRectF(x, bar_top, drawn, BAR_HEIGHT), item.colour, rounded=last)
                hit = QRectF(x, top, max(length, 1.0), ROW_HEIGHT)
                self._hits.append((hit, self._tooltip(bar, base, item, seconds)))
                x += length
            painter.setPen(QColor(theme.SECONDARY))
            painter.drawText(QPointF(x + 8, text_y), format_hm(bar.total_s))

    @staticmethod
    def _draw_segment(painter: QPainter, rect: QRectF, colour: str, rounded: bool) -> None:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(colour))
        if not rounded or rect.width() <= RADIUS:
            painter.drawRect(rect)
            return
        # Square at the baseline side, 4 px rounded at the data end.
        path = QPainterPath()
        path.addRoundedRect(rect, RADIUS, RADIUS)
        square = QPainterPath()
        square.addRect(QRectF(rect.left(), rect.top(), rect.width() - RADIUS, rect.height()))
        painter.drawPath(path.united(square))

    def _tooltip(self, bar: Bar, base: Bar, item: Series, seconds: float) -> str:
        share = seconds / bar.total_s * 100 if bar.total_s else 0.0
        lines = [
            f"{bar.variant} · {item.name}",
            f"{format_hms(seconds)} ({seconds:,.0f} s), {share:.1f}% of {format_hm(bar.total_s)}",
        ]
        if item.name == OTHER:
            for name in item.members:
                value = bar.times.get(name, 0.0)
                if value > 0:
                    lines.append(f"  {name}: {format_hms(value)} ({value:,.0f} s)")
        if bar is not base:
            base_seconds = sum(base.times.get(name, 0.0) for name in item.members)
            lines.append(f"{base.variant}: {format_hms(base_seconds)}, change {format_signed_hm(seconds - base_seconds)}")
        return "\n".join(lines)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        position = event.position()
        for rect, text in self._hits:
            if rect.contains(position):
                QToolTip.showText(event.globalPosition().toPoint(), text, self, rect.toRect())
                return
        QToolTip.hideText()

    def leaveEvent(self, event) -> None:
        QToolTip.hideText()
        super().leaveEvent(event)


class TimeChart(QWidget):
    """Legend, bars, and a table view with every value (switched from outside)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self._legend_holder = QWidget()
        self._legend = FlowLayout(self._legend_holder, spacing=14)
        layout.addWidget(self._legend_holder)
        self.bars = BarsWidget()
        layout.addWidget(self.bars)
        self.table = QTableWidget()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.hide()
        layout.addWidget(self.table)
        self.data = ChartData([], [], [])

    @property
    def showing_table(self) -> bool:
        return not self.table.isHidden()

    def show_table(self, table: bool) -> None:
        self.table.setVisible(table)
        self._legend_holder.setVisible(not table)
        self.bars.setVisible(not table)
        self._fit()

    def set_results(self, rows: list[tuple[str, SliceResult]]) -> None:
        self.data = build_chart(rows)
        clear_layout(self._legend)
        ratio = self.devicePixelRatioF() or 1.0
        for item in self.data.series:
            entry = QWidget()
            entry_layout = QHBoxLayout(entry)
            entry_layout.setContentsMargins(0, 0, 0, 0)
            entry_layout.setSpacing(6)
            swatch = QLabel()
            swatch.setPixmap(swatch_pixmap(item.colour, 12, ratio))
            entry_layout.addWidget(swatch)
            entry_layout.addWidget(QLabel(item.name))
            if item.name == OTHER:
                entry.setToolTip("Also in Other: " + ", ".join(item.members))
            self._legend.addWidget(entry)
        self.bars.set_data(self.data)
        self._fill_table()
        self._fit()

    def _fill_table(self) -> None:
        bars, features = self.data.bars, self.data.features
        self.table.clear()
        self.table.setColumnCount(len(bars))
        self.table.setRowCount(len(features) + 1)
        self.table.setHorizontalHeaderLabels([bar.variant for bar in bars])
        self.table.setVerticalHeaderLabels([*features, "Total"])
        mono = theme.mono_font()
        for column, bar in enumerate(bars):
            for row, name in enumerate(features):
                value = bar.times.get(name, 0.0)
                cell = QTableWidgetItem(format_hms(value) if value else "-")
                cell.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                cell.setFont(mono)
                cell.setToolTip(f"{bar.variant} · {name}: {value:,.0f} s")
                self.table.setItem(row, column, cell)
            total = QTableWidgetItem(format_hms(bar.total_s))
            total.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            bold = QFont(mono)
            bold.setBold(True)
            total.setFont(bold)
            self.table.setItem(len(features), column, total)
        self.table.resizeColumnsToContents()

    def _fit(self) -> None:
        """Every row of the table and every legend line visible: no scrolling inside the chart."""
        header = self.table.horizontalHeader().sizeHint().height()
        rows = sum(self.table.rowHeight(row) for row in range(self.table.rowCount()))
        self.table.setFixedHeight(header + rows + 4)
        self._legend_holder.setFixedHeight(self._legend.heightForWidth(max(1, self.width())))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._legend_holder.setFixedHeight(self._legend.heightForWidth(max(1, self.width())))
