"""The plate cards and the fit-safe switch (section 6, item 2)."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPixmap
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from ..core.threemf import Plate, Project
from . import theme
from .widgets import Switch, dot_pixmap, secondary_label

THUMBNAIL_SIZE = 116
CARD_WIDTH = 172
MAX_NAMES = 3
FIT_SAFE_TEXT = "Keeps outer size and holes identical, for parts that must fit pieces already printed."


def filament_colour(text: str | None) -> QColor | None:
    """Bambu writes colours as #RRGGBB or #RRGGBBAA (QColor reads 8 digits as #AARRGGBB)."""
    if not text:
        return None
    value = text.strip().lstrip("#")
    try:
        if len(value) == 6:
            return QColor(int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16))
        if len(value) == 8:
            return QColor(int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16), int(value[6:8], 16))
    except ValueError:
        return None
    return None


class PlateCard(QFrame):
    """One plate: picture, number and name, object names and filament colour dots."""

    clicked = Signal(int)

    def __init__(self, project: Project, plate: Plate, thumbnail: bytes | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.number = plate.number
        objects = project.plate_objects(plate)
        self.selectable = bool(objects)
        self.setObjectName("plateCard")
        self.setProperty("selected", False)
        self.setFixedWidth(CARD_WIDTH)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus if self.selectable else Qt.FocusPolicy.NoFocus)
        if self.selectable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        picture = QLabel()
        picture.setFixedSize(THUMBNAIL_SIZE + 30, THUMBNAIL_SIZE)
        picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pixmap = QPixmap()
        if thumbnail and pixmap.loadFromData(thumbnail) and not pixmap.isNull():
            ratio = self.devicePixelRatioF() or 1.0
            scaled = pixmap.scaled(
                int(THUMBNAIL_SIZE * ratio),
                int(THUMBNAIL_SIZE * ratio),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            scaled.setDevicePixelRatio(ratio)
            picture.setPixmap(scaled)
        else:
            picture.setText("No picture")
            picture.setProperty("secondary", True)
        layout.addWidget(picture, alignment=Qt.AlignmentFlag.AlignHCenter)

        title = QLabel(f"<b>Plate {plate.number}</b>" + (f"  {_escape(plate.name)}" if plate.name else ""))
        title.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(title)

        if objects:
            names = [obj.name or f"Object {obj.id}" for obj in objects]
            shown = names[:MAX_NAMES]
            extra = len(names) - len(shown)
            text = "\n".join(shown) + (f"\n+{extra} more" if extra else "")
            objects_label = secondary_label(text, wrap=True)
            objects_label.setToolTip("\n".join(names))
        else:
            objects_label = secondary_label("Empty plate")
        layout.addWidget(objects_label)

        dots = QHBoxLayout()
        dots.setSpacing(4)
        filaments = sorted({number for obj in objects for number in obj.filaments()})
        ratio = self.devicePixelRatioF() or 1.0
        for number in filaments:
            raw = project.filament_colour(number)
            colour = filament_colour(raw)
            dot = QLabel()
            dot.setPixmap(dot_pixmap(colour.name(QColor.NameFormat.HexRgb) if colour else theme.SECONDARY, 14, ratio))
            dot.setToolTip(f"Filament {number}: {raw or 'colour unknown'}")
            dot.setAccessibleName(f"Filament {number}")
            dots.addWidget(dot)
        dots.addStretch(1)
        layout.addLayout(dots)
        layout.addStretch(1)

        self.setAccessibleName(f"Plate {plate.number}")
        self.setToolTip("" if self.selectable else "This plate has no objects.")

    def set_selected(self, selected: bool) -> None:
        self.setProperty("selected", selected)
        self.style().unpolish(self)
        self.style().polish(self)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.selectable and self.isEnabled():
            self.clicked.emit(self.number)
        super().mousePressEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space) and self.selectable:
            self.clicked.emit(self.number)
            return
        super().keyPressEvent(event)


class PlatesPanel(QWidget):
    """A row of plate cards (scrolls sideways when there are many) and the fit-safe switch."""

    plate_selected = Signal(int)
    fit_safe_changed = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        holder = QWidget()
        self._row = QHBoxLayout(holder)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(10)
        self._row.addStretch(1)
        self._scroll.setWidget(holder)
        layout.addWidget(self._scroll)

        switch_row = QHBoxLayout()
        switch_row.setSpacing(10)
        self.fit_safe = Switch()
        self.fit_safe.setChecked(True)  # section 6: on by default
        self.fit_safe.setAccessibleName("Fit-safe mode")
        self.fit_safe.toggled.connect(self.fit_safe_changed)
        switch_row.addWidget(self.fit_safe)
        text = QVBoxLayout()
        text.setSpacing(0)
        title = QLabel("<b>Fit-safe mode</b>")
        title.setBuddy(self.fit_safe)
        text.addWidget(title)
        text.addWidget(secondary_label(FIT_SAFE_TEXT, wrap=True))
        switch_row.addLayout(text, 1)
        layout.addLayout(switch_row)

        self._cards: dict[int, PlateCard] = {}
        self.selected: int | None = None

    def set_project(self, project: Project, thumbnails: dict[int, bytes]) -> None:
        for card in self._cards.values():
            card.setParent(None)
            card.deleteLater()
        self._cards.clear()
        self.selected = None
        for plate in project.plates:
            card = PlateCard(project, plate, thumbnails.get(plate.number))
            card.clicked.connect(self._clicked)
            self._row.insertWidget(self._row.count() - 1, card)
            self._cards[plate.number] = card
        height = max((card.sizeHint().height() for card in self._cards.values()), default=0)
        scrollbar = self._scroll.horizontalScrollBar().sizeHint().height()
        self._scroll.setFixedHeight(height + scrollbar + 4)

    def first_selectable(self) -> int | None:
        return next((number for number, card in self._cards.items() if card.selectable), None)

    def select(self, number: int) -> None:
        self.selected = number
        for card_number, card in self._cards.items():
            card.set_selected(card_number == number)
        card = self._cards.get(number)
        if card is not None:
            self._scroll.ensureWidgetVisible(card)

    def set_locked(self, locked: bool) -> None:
        """While measuring, the plate and fit-safe mode can't change."""
        for card in self._cards.values():
            card.setEnabled(not locked)
        self.fit_safe.setEnabled(not locked)

    def _clicked(self, number: int) -> None:
        if number != self.selected:
            self.select(number)
            self.plate_selected.emit(number)


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
