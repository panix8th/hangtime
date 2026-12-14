r"""Colours, fonts, the icon and the dark theme (section 1, "Name and look").

The brand colours come from section 1. The panel and line colours are one or
two steps off the ink, for the surfaces between window and text. The chart
colours are the dark steps of a validated categorical palette, used in its
fixed order (8 hues at most; the rest is folded into "Other").
"""

from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import QApplication, QProxyStyle, QStyle

# Brand colours (section 1).
INK = "#101216"  # window background
PAPER = "#F4F5F7"  # text and the mark
SECONDARY = "#9AA0AA"  # secondary text
ORANGE = "#FF5B2E"  # accent on dark backgrounds
ORANGE_ON_LIGHT = "#E5461C"  # accent on light backgrounds
# Surfaces one or two steps off the ink.
PANEL = "#171A1F"
RAISED = "#1F2329"
LINE = "#2A2F37"
SELECTION = "#2E3440"
MUTED = "#5C626C"  # disabled text
# Status colours: fixed meaning, always shown with an icon and a label.
WARNING = "#FBB315"
CRITICAL = "#DC3C3D"
# Chart series, in this fixed order; OTHER is the neutral for everything past the eighth.
SERIES = ("#338CED", "#E76624", "#00A888", "#D28E05", "#E24D8B", "#0AAC23", "#9887EF", "#EB6263")
OTHER = "#6B717B"

MONO_FAMILY = "Consolas"

STYLE_SHEET = f"""
QWidget {{ font-size: 10pt; }}
QMainWindow, QDialog {{ background: {INK}; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
QFrame#section {{ background: {PANEL}; border: 1px solid {LINE}; border-radius: 10px; }}
QLabel#sectionTitle {{ font-size: 12pt; font-weight: 600; }}
QLabel[secondary="true"] {{ color: {SECONDARY}; }}
QLabel#mono {{ font-family: {MONO_FAMILY}; color: {SECONDARY}; }}
QLabel#chip {{ background: {LINE}; border-radius: 8px; padding: 1px 8px; font-size: 8.5pt; }}
QLabel#dropHint {{ color: {SECONDARY}; font-size: 11pt; }}
QPushButton {{
    background: {RAISED}; border: 1px solid {LINE}; border-radius: 6px; padding: 6px 14px; color: {PAPER};
}}
QPushButton:hover {{ background: #252A31; border-color: #3A404A; }}
QPushButton:pressed {{ background: {LINE}; }}
QPushButton:checked {{ background: {SELECTION}; border-color: #3A404A; }}
QPushButton:disabled {{ color: {MUTED}; background: {PANEL}; }}
QPushButton#primary {{
    background: {ORANGE}; border: none; color: {INK}; font-weight: 700; padding: 8px 22px;
}}
QPushButton#primary:hover {{ background: #FF7350; }}
QPushButton#primary:disabled {{ background: #3A2A24; color: #7A6A64; }}
QTableWidget, QPlainTextEdit, QLineEdit, QSpinBox, QDoubleSpinBox {{
    background: {PANEL}; border: 1px solid {LINE}; border-radius: 6px; selection-background-color: {SELECTION};
}}
QLineEdit, QSpinBox, QDoubleSpinBox {{ padding: 4px 6px; }}
QTableWidget {{ gridline-color: {LINE}; }}
QTableWidget::item {{ padding: 4px 8px; }}
QTableWidget::item:selected {{ background: {SELECTION}; color: {PAPER}; }}
QHeaderView::section {{
    background: {RAISED}; color: {SECONDARY}; border: none; border-bottom: 1px solid {LINE}; padding: 6px 8px;
}}
QToolTip {{ background: {RAISED}; color: {PAPER}; border: 1px solid {LINE}; padding: 6px; }}
QMenuBar {{ background: {INK}; }}
QMenuBar::item:selected {{ background: {RAISED}; }}
QMenu {{ background: {RAISED}; border: 1px solid {LINE}; }}
QMenu::item:selected {{ background: {SELECTION}; }}
QFrame#plateCard {{ background: {RAISED}; border: 1px solid {LINE}; border-radius: 8px; }}
QFrame#plateCard:hover {{ border-color: #3A404A; }}
QFrame#plateCard[selected="true"] {{ border: 2px solid {ORANGE}; }}
QFrame#suggestion {{ background: {RAISED}; border: 1px solid {LINE}; border-radius: 8px; }}
QFrame#suggestion[locked="true"] {{ background: {PANEL}; }}
QFrame#infoBox {{ background: {PANEL}; border: 1px dashed {LINE}; border-radius: 8px; }}
QStatusBar {{ color: {SECONDARY}; }}
"""


def asset_path(name: str) -> Path:
    """A file in assets\\: next to the package when run from source, inside the bundle in Hangtime.exe."""
    bundle = getattr(sys, "_MEIPASS", None)
    base = Path(bundle) if bundle else Path(__file__).resolve().parents[2]
    return base / "assets" / name


@lru_cache(maxsize=1)
def _archivo_family() -> str | None:
    font_id = QFontDatabase.addApplicationFont(str(asset_path("fonts/Archivo-Italic-Variable.ttf")))
    families = QFontDatabase.applicationFontFamilies(font_id) if font_id >= 0 else []
    return families[0] if families else None


def wordmark_font(point_size: float) -> QFont:
    """Archivo ExtraBold Italic at 125 % width (section 1); Segoe UI Black Italic as the fallback."""
    family = _archivo_family()
    if family:
        font = QFont(family)
        font.setWeight(QFont.Weight.ExtraBold)
        font.setVariableAxis(QFont.Tag("wght"), 800)
        font.setVariableAxis(QFont.Tag("wdth"), 125)
    else:
        font = QFont("Segoe UI Black")
        font.setWeight(QFont.Weight.Black)
    font.setItalic(True)
    font.setPointSizeF(point_size)
    return font


def mono_font(point_size: float = 9.5) -> QFont:
    font = QFont(MONO_FAMILY)
    font.setStyleHint(QFont.StyleHint.Monospace)
    font.setPointSizeF(point_size)
    return font


def app_icon() -> QIcon:
    return QIcon(str(asset_path("hangtime-icon.ico")))


class HangtimeStyle(QProxyStyle):
    """Fusion, with checkboxes that stay visible on a dark background."""

    def drawPrimitive(self, element, option, painter, widget=None) -> None:
        if element in (QStyle.PrimitiveElement.PE_IndicatorCheckBox, QStyle.PrimitiveElement.PE_IndicatorItemViewItemCheck):
            self._draw_check(option, painter)
            return
        super().drawPrimitive(element, option, painter, widget)

    @staticmethod
    def _draw_check(option, painter) -> None:
        state = option.state
        enabled = bool(state & QStyle.StateFlag.State_Enabled)
        on = bool(state & QStyle.StateFlag.State_On)
        partly = bool(state & QStyle.StateFlag.State_NoChange)
        hover = bool(state & QStyle.StateFlag.State_MouseOver)
        outer = QRectF(option.rect).adjusted(0.5, 0.5, -0.5, -0.5)
        size = min(outer.width(), outer.height())
        box = QRectF(outer.center().x() - size / 2, outer.center().y() - size / 2, size, size)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if on or partly:
            fill = QColor(ORANGE if enabled else "#5A3A30")
            border = fill
        else:
            fill = QColor(RAISED if enabled else PANEL)
            border = QColor("#9AA0AA" if hover and enabled else "#6B717B" if enabled else LINE)
        painter.setPen(QPen(border, 1.2))
        painter.setBrush(fill)
        painter.drawRoundedRect(box, 3, 3)
        mark = QPen(QColor(INK if enabled else MUTED), max(1.6, size * 0.14))
        mark.setCapStyle(Qt.PenCapStyle.RoundCap)
        mark.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(mark)
        if on:
            path = QPainterPath()
            path.moveTo(box.left() + size * 0.24, box.top() + size * 0.53)
            path.lineTo(box.left() + size * 0.43, box.top() + size * 0.71)
            path.lineTo(box.left() + size * 0.77, box.top() + size * 0.31)
            painter.drawPath(path)
        elif partly:
            middle = box.center().y()
            painter.drawLine(QPointF(box.left() + size * 0.28, middle), QPointF(box.right() - size * 0.28, middle))
        painter.restore()


def apply_theme(app: QApplication) -> None:
    """The dark theme: Fusion with Hangtime's colours (section 1: dark by default)."""
    app.setStyle(HangtimeStyle("Fusion"))
    palette = QPalette()
    colours = {
        QPalette.ColorRole.Window: INK,
        QPalette.ColorRole.WindowText: PAPER,
        QPalette.ColorRole.Base: PANEL,
        QPalette.ColorRole.AlternateBase: RAISED,
        QPalette.ColorRole.Text: PAPER,
        QPalette.ColorRole.Button: RAISED,
        QPalette.ColorRole.ButtonText: PAPER,
        QPalette.ColorRole.BrightText: PAPER,
        QPalette.ColorRole.ToolTipBase: RAISED,
        QPalette.ColorRole.ToolTipText: PAPER,
        QPalette.ColorRole.PlaceholderText: SECONDARY,
        QPalette.ColorRole.Highlight: SELECTION,
        QPalette.ColorRole.HighlightedText: PAPER,
        QPalette.ColorRole.Link: ORANGE,
        QPalette.ColorRole.Light: LINE,
        QPalette.ColorRole.Midlight: LINE,
        QPalette.ColorRole.Mid: LINE,
        QPalette.ColorRole.Dark: INK,
        QPalette.ColorRole.Shadow: "#000000",
    }
    for role, colour in colours.items():
        palette.setColor(role, QColor(colour))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(MUTED))
    app.setPalette(palette)
    app.setStyleSheet(STYLE_SHEET)
