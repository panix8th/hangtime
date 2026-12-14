"""Small widgets shared by the window: the header, sections, chips and a wrapping layout."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontMetricsF, QIcon, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
    QWidgetItem,
)

from . import theme


class Wordmark(QWidget):
    """HANGTIME: "HANG" in the text colour, "TIME" in orange (section 1)."""

    def __init__(self, point_size: float = 20, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._font = theme.wordmark_font(point_size)
        metrics = QFontMetricsF(self._font)
        self._hang = metrics.horizontalAdvance("HANG")
        self._baseline = metrics.ascent() + 1
        # Italic letters lean past their advance: leave room on the right.
        width = metrics.horizontalAdvance("HANGTIME") + metrics.height() * 0.25
        self._size = QSize(int(width) + 2, int(metrics.height()) + 2)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Hangtime")

    def sizeHint(self) -> QSize:
        return self._size

    def minimumSizeHint(self) -> QSize:
        return self._size

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setFont(self._font)
        painter.setPen(QColor(theme.PAPER))
        painter.drawText(QPointF(1, self._baseline), "HANG")
        painter.setPen(QColor(theme.ORANGE))
        painter.drawText(QPointF(1 + self._hang, self._baseline), "TIME")


class Switch(QAbstractButton):
    """An on/off switch (the fit-safe switch of section 6)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        return QSize(44, 24)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QRectF(2, 2, 40, 20)
        on = self.isChecked()
        if not self.isEnabled():
            colour = theme.RAISED if not on else "#5A3A30"
        else:
            colour = theme.ORANGE if on else theme.LINE
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(colour))
        painter.drawRoundedRect(track, 10, 10)
        knob = QRectF(track.right() - 18 if on else track.left() + 2, track.top() + 2, 16, 16)
        painter.setBrush(QColor(theme.INK if on else theme.PAPER) if self.isEnabled() else QColor(theme.MUTED))
        painter.drawEllipse(knob)
        if self.hasFocus():
            pen = QPen(QColor(theme.PAPER))
            pen.setWidthF(1.5)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(0.75, 0.75, 42.5, 22.5), 11, 11)


def svg_pixmap(path: str, size: int, ratio: float = 1.0) -> QPixmap:
    """Render an SVG to a crisp pixmap at the screen's pixel ratio."""
    renderer = QSvgRenderer(path)
    pixmap = QPixmap(int(size * ratio), int(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    return pixmap


class Header(QWidget):
    """The logo mark next to the wordmark, and a line for the open file on the right."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(18, 12, 18, 6)
        layout.setSpacing(10)
        mark = QLabel()
        ratio = self.devicePixelRatioF() or 1.0
        mark.setPixmap(svg_pixmap(str(theme.asset_path("hangtime-mark.svg")), 40, ratio))
        mark.setFixedSize(40, 40)
        layout.addWidget(mark)
        layout.addWidget(Wordmark(20))
        layout.addStretch(1)
        self.file_label = secondary_label("")
        self.file_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.file_label)


class Section(QFrame):
    """A panel with a title row (title, optional detail and buttons on the right) and a body."""

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("section")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 12, 16, 14)
        outer.setSpacing(10)
        self.title_row = QHBoxLayout()
        self.title_row.setSpacing(10)
        self.title = QLabel(title)
        self.title.setObjectName("sectionTitle")
        self.title_row.addWidget(self.title)
        self.detail = secondary_label("")
        self.title_row.addWidget(self.detail)
        self.title_row.addStretch(1)
        outer.addLayout(self.title_row)
        self.body = QVBoxLayout()
        self.body.setSpacing(8)
        outer.addLayout(self.body)

    def add_title_widget(self, widget: QWidget) -> None:
        self.title_row.addWidget(widget)


def secondary_label(text: str, wrap: bool = False) -> QLabel:
    label = QLabel(text)
    label.setProperty("secondary", True)
    label.setWordWrap(wrap)
    return label


def mono_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("mono")
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


def chip(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("chip")
    return label


def dot_pixmap(colour: str, size: int = 12, ratio: float = 1.0) -> QPixmap:
    """A filled circle with a thin ring, for filament colours and legend swatches."""
    pixmap = QPixmap(int(size * ratio), int(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QColor(theme.LINE))
    painter.setBrush(QColor(colour))
    painter.drawEllipse(QRectF(0.5, 0.5, size - 1, size - 1))
    painter.end()
    return pixmap


def swatch_pixmap(colour: str, size: int = 12, ratio: float = 1.0) -> QPixmap:
    """A small rounded square, the legend key of a chart colour."""
    pixmap = QPixmap(int(size * ratio), int(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(colour))
    painter.drawRoundedRect(QRectF(0, 0, size, size), 3, 3)
    painter.end()
    return pixmap


def status_icon(kind: str) -> QIcon:
    """An icon for a status: "warning" (triangle) or "critical" (circle with a cross)."""
    size = 14
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    if kind == "warning":
        painter.setBrush(QColor(theme.WARNING))
        painter.drawPolygon([QPoint(7, 1), QPoint(13, 12), QPoint(1, 12)])
        painter.setPen(QColor(theme.INK))
        painter.drawLine(7, 5, 7, 8)
        painter.drawPoint(7, 10)
    else:
        painter.setBrush(QColor(theme.CRITICAL))
        painter.drawEllipse(1, 1, 12, 12)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawLine(5, 5, 9, 9)
        painter.drawLine(9, 5, 5, 9)
    painter.end()
    return QIcon(pixmap)


class FlowLayout(QLayout):
    """Lays widgets out left to right and wraps them into new rows (Qt's flow layout example)."""

    def __init__(self, parent: QWidget | None = None, spacing: int = 6) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def addWidget(self, widget: QWidget) -> None:  # noqa: N802 (Qt naming)
        self.addChildWidget(widget)
        self.addItem(QWidgetItem(widget))

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), move=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect, move=True)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    def _arrange(self, rect: QRect, move: bool) -> int:
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        x, y, row_height = area.x(), area.y(), 0
        for item in self._items:
            if item.widget() is not None and item.widget().isHidden():
                continue
            hint = item.sizeHint()
            if x + hint.width() > area.right() + 1 and row_height > 0:
                x, y, row_height = area.x(), y + row_height + self._spacing, 0
            if move:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._spacing
            row_height = max(row_height, hint.height())
        return y + row_height - rect.y() + margins.bottom()


def clear_layout(layout: QLayout) -> None:
    """Remove and delete every widget and sub-layout of a layout."""
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())
