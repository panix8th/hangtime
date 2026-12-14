"""The suggestions list, the info box and the Measure button (section 6, item 3).

One row per suggestion: a checkbox, Bambu Studio's GUI label and the keys it
changes, the tags, the one-sentence reason, and per object the current value
with its source and the proposed value. Single objects can be unticked
(section 4). Locked suggestions are greyed out with the reason.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..core import rules
from ..core.threemf import Setting
from . import theme
from .widgets import chip, clear_layout, mono_label, secondary_label

VALUE_WIDTH = 40


def value_text(value: object) -> str:
    text = ",".join(str(item) for item in value) if isinstance(value, list) else str(value)
    text = text.replace("\r", "").replace("\n", "\\n")
    return text if len(text) <= VALUE_WIDTH else text[: VALUE_WIDTH - 3].rstrip() + "..."


def current_text(setting: Setting) -> str:
    """The value in use (per-nozzle settings: the entries in use)."""
    if setting.source == "missing":
        return "not set"
    if setting.per_variant:
        return " / ".join(setting.values_in_use) or "? (nozzle unknown)"
    return value_text(setting.raw)


def proposed_text(setting: Setting, new: str | None) -> str:
    if new is not None:
        return new
    if setting.per_variant:
        project = " / ".join(setting.project_values_in_use) or "?"
    else:
        project = value_text(setting.project_raw) if setting.project_raw is not None else "?"
    return f"{project} (the project's value)"


def measure_summary(analysis: rules.Analysis) -> str:
    plans = rules.variant_plans(analysis)
    singles = [plan.name for plan in plans if plan.name not in ("V0", "Vall")]
    if not singles:
        return "Nothing is ticked, so Measure slices the unchanged plate (V0) only."
    copies = f"{len(singles)} test {'copy' if len(singles) == 1 else 'copies'}"
    text = f"Measure slices the unchanged plate (V0) and {copies} with one ticked suggestion each"
    if any(plan.name == "Vall" for plan in plans):
        text += ", plus Vall with all of them together"
    return text + "."


class SuggestionRow(QFrame):
    """One suggestion (one rule option)."""

    def __init__(self, suggestion: rules.Suggestion, panel: SuggestionsPanel) -> None:
        super().__init__()
        self.suggestion = suggestion
        self.setObjectName("suggestion")
        self.setProperty("locked", bool(suggestion.locked))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(10)
        self.check = QCheckBox()
        self.check.setAccessibleName(f"{suggestion.id} {suggestion.rule.title}")
        self.check.toggled.connect(lambda checked: panel.suggestion_toggled(self.suggestion, checked))
        head.addWidget(self.check, alignment=Qt.AlignmentFlag.AlignTop)
        title = QLabel(f"<b>{_escape(suggestion.rule.title)}</b>")
        title.setTextFormat(Qt.TextFormat.RichText)
        head.addWidget(title)
        keys = sorted({key for proposal in suggestion.changes.values() for key in proposal})
        head.addWidget(mono_label(", ".join(keys)))
        head.addStretch(1)
        for tag in suggestion.tags:
            head.addWidget(chip(tag))
        layout.addLayout(head)

        option = suggestion.option
        prefix = f"Option {option.code}: " if option.code else "Proposed: "
        layout.addWidget(QLabel(prefix + option.label))
        layout.addWidget(secondary_label(suggestion.rule.reason, wrap=True))

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(2)
        self.object_checks: dict[int, QCheckBox] = {}
        row = 0
        for object_id, proposal in suggestion.changes.items():
            name = suggestion.names.get(object_id) or f"Object {object_id}"
            box = QCheckBox(name)
            box.setToolTip(f"Object {object_id}. Untick to leave it unchanged.")
            box.toggled.connect(
                lambda checked, object_id=object_id: panel.object_toggled(self.suggestion, object_id, checked)
            )
            self.object_checks[object_id] = box
            grid.addWidget(box, row, 0, len(proposal), 1, Qt.AlignmentFlag.AlignTop)
            for key, new in proposal.items():
                setting = suggestion.current[object_id][key]
                grid.addWidget(mono_label(key), row, 1)
                grid.addWidget(QLabel(current_text(setting)), row, 2)
                grid.addWidget(secondary_label(f"({setting.source})"), row, 3)
                grid.addWidget(secondary_label("→"), row, 4)
                grid.addWidget(QLabel(f"<b>{_escape(proposed_text(setting, new))}</b>"), row, 5)
                row += 1
        grid.setColumnStretch(6, 1)
        layout.addLayout(grid)

        if suggestion.locked:
            locked = secondary_label(f"Locked. {suggestion.locked}", wrap=True)
            layout.addWidget(locked)
            self.setToolTip(suggestion.locked)

    def sync(self, panel_locked: bool) -> None:
        """Show the suggestion's state: ticked, unticked objects, locked."""
        suggestion = self.suggestion
        self.check.blockSignals(True)
        self.check.setChecked(suggestion.ticked)
        self.check.blockSignals(False)
        self.check.setEnabled(not suggestion.locked and not panel_locked)
        for object_id, box in self.object_checks.items():
            box.blockSignals(True)
            box.setChecked(object_id not in suggestion.excluded and not suggestion.locked)
            box.blockSignals(False)
            box.setEnabled(suggestion.ticked and not suggestion.locked and not panel_locked)
        for child in self.findChildren(QLabel):
            child.setEnabled(not suggestion.locked)


class SuggestionsPanel(QWidget):
    """The suggestions of one plate, the info box and the Measure button."""

    changed = Signal()  # ticks or objects changed
    measure_clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.analysis: rules.Analysis | None = None
        self._rows: list[SuggestionRow] = []
        self._locked = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self._empty = secondary_label("", wrap=True)
        layout.addWidget(self._empty)
        self._list = QVBoxLayout()
        self._list.setSpacing(8)
        layout.addLayout(self._list)

        self.info = QFrame()
        self.info.setObjectName("infoBox")
        info_layout = QVBoxLayout(self.info)
        info_layout.setContentsMargins(12, 10, 12, 10)
        info_layout.setSpacing(4)
        info_layout.addWidget(
            QLabel(f"<b>Info only</b> &nbsp;<span style='color:{theme.SECONDARY}'>Hangtime doesn't change these.</span>")
        )
        self._info_lines = QVBoxLayout()
        self._info_lines.setSpacing(4)
        info_layout.addLayout(self._info_lines)
        self._measured_lines = QVBoxLayout()
        self._measured_lines.setSpacing(4)
        info_layout.addLayout(self._measured_lines)
        layout.addWidget(self.info)

        bottom = QHBoxLayout()
        bottom.setSpacing(12)
        self.summary = secondary_label("", wrap=True)
        bottom.addWidget(self.summary, 1)
        self.measure_button = QPushButton("Measure")
        self.measure_button.setObjectName("primary")
        self.measure_button.setToolTip("Write the test copies and slice them with Bambu Studio.")
        self.measure_button.clicked.connect(self.measure_clicked)
        bottom.addWidget(self.measure_button)
        layout.addLayout(bottom)
        self.set_analysis(None)

    # --- content -------------------------------------------------------------

    def set_analysis(self, analysis: rules.Analysis | None) -> None:
        self.analysis = analysis
        self._rows.clear()
        clear_layout(self._list)
        clear_layout(self._info_lines)
        clear_layout(self._measured_lines)
        if analysis is None:
            self._empty.setText("Open a project to see suggestions.")
            self._empty.show()
            self.info.hide()
            self.summary.setText("")
            self.measure_button.setEnabled(False)
            return
        if analysis.suggestions:
            self._empty.hide()
        else:
            self._empty.setText("No suggestions: none of Hangtime's rules fires on this plate.")
            self._empty.show()
        for suggestion in analysis.suggestions:
            row = SuggestionRow(suggestion, self)
            self._rows.append(row)
            self._list.addWidget(row)

        lines = [f"<b>{_escape(item.topic)}:</b> {_escape(item.text)}" for item in analysis.info]
        lines += [
            f"<b>Skipped rule {skipped.rule.id}, {_escape(skipped.rule.title)}:</b> this project has no "
            f"{_escape(', '.join(skipped.missing))}."
            for skipped in analysis.skipped
        ]
        for text in lines or ["Nothing to report for this plate."]:
            label = QLabel(text)
            label.setTextFormat(Qt.TextFormat.RichText)
            label.setWordWrap(True)
            self._info_lines.addWidget(label)
        self.info.show()
        self._sync()

    def set_measured_notes(self, lines: list[str]) -> None:
        """Facts the baseline slice showed (prime tower, flushing): shown in the info box."""
        clear_layout(self._measured_lines)
        for text in lines:
            label = secondary_label(text, wrap=True)
            self._measured_lines.addWidget(label)

    def set_locked(self, locked: bool) -> None:
        """While measuring, nothing can be ticked or unticked."""
        self._locked = locked
        self._sync()

    def set_measure_enabled(self, enabled: bool) -> None:
        self.measure_button.setEnabled(enabled and self.analysis is not None)

    # --- ticking -----------------------------------------------------------

    def suggestion_toggled(self, suggestion: rules.Suggestion, checked: bool) -> None:
        assert self.analysis is not None
        if checked:
            if not suggestion.objects:
                suggestion.excluded.clear()  # ticked again with every object unticked: all of them
            self.analysis.tick(suggestion.id)  # unticks the rule's other options
        else:
            self.analysis.untick(suggestion.id)
        self._sync()
        self.changed.emit()

    def object_toggled(self, suggestion: rules.Suggestion, object_id: int, checked: bool) -> None:
        if checked:
            suggestion.excluded.discard(object_id)
        else:
            suggestion.excluded.add(object_id)
        if not suggestion.objects:
            suggestion.ticked = False  # nothing left to change
        self._sync()
        self.changed.emit()

    def _sync(self) -> None:
        for row in self._rows:
            row.sync(self._locked)
        if self.analysis is not None:
            self.summary.setText(measure_summary(self.analysis))


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
