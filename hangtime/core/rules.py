"""Rules that find time-wasting settings on one plate (section 4 of the build prompt).

The rules are data: RULES is the one table, so a new rule is one more entry.
Each rule has its keys, a condition, one or more options with proposed values,
tags, whether fit-safe mode allows each option, and a one-sentence reason.
Conditions use the effective value (section 3) and, for per-nozzle settings,
the entries in use. Rules never change part-level overrides, and a rule whose
settings this project doesn't have is skipped and listed.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from .threemf import ModelObject, Plate, Project, Setting
from .variants import FIT_SAFE_LOCKED_KEYS, Edit, VariantPlan

LARGE_AREA_MM2 = 100.0  # section 4: first-layer contact needed for the 2.5 mm spacing option and rule 8
OVERHANG_FLOORS = {  # rule 1: mm/s
    "overhang_2_4_speed": 30,
    "overhang_3_4_speed": 20,
    "overhang_4_4_speed": 10,
    "overhang_totally_speed": 10,
}
SLOWED_SPEED_KEYS = ("inner_wall_speed", "sparse_infill_speed", "internal_solid_infill_speed", "support_speed")
TAG_ORDER = ("Time", "Strength", "Surface", "Fit", "Stability", "Adhesion")


class ObjectCheck:
    """One object on the plate as the rules see it: effective values in use and the first-layer area."""

    def __init__(self, project: Project, plate: Plate, obj: ModelObject):
        self.project, self.plate, self.obj = project, plate, obj
        self._settings: dict[str, Setting] = {}

    def setting(self, key: str) -> Setting:
        if key not in self._settings:
            self._settings[key] = self.project.effective(self.plate, self.obj, key)
        return self._settings[key]

    def numbers(self, key: str) -> list[float]:
        """The values in use as numbers ("15%" counts as 15)."""
        return [number for number in map(_number, self.setting(key).values_in_use) if number is not None]

    def below(self, key: str, limit: float) -> bool:
        return any(number < limit for number in self.numbers(key))

    def above(self, key: str, limit: float) -> bool:
        return any(number > limit for number in self.numbers(key))

    def is_on(self, key: str) -> bool:
        return any(value.strip().lower() in ("1", "true") for value in self.setting(key).values_in_use)

    def text(self, key: str) -> str | None:
        return self.setting(key).value

    def overridden(self, key: str) -> bool:
        """The object itself overrides key (part overrides don't count: rules never change them)."""
        return key in self.obj.overrides

    def slowed(self, key: str, share: float = 0.5) -> bool:
        """Rules 9 and 10: the object override's entry in use is below share of the project's."""
        setting = self.setting(key)
        if setting.source != "object":
            return False
        pairs = zip(setting.values_in_use, setting.project_values_in_use)
        return any(
            own is not None and project is not None and own < share * project
            for own, project in ((_number(a), _number(b)) for a, b in pairs)
        )

    @property
    def area(self) -> float | None:
        return self.project.first_layer_area(self.plate, self.obj)

    @property
    def large_area(self) -> bool:
        """Section 4: a missing first-layer area counts as small."""
        return self.area is not None and self.area >= LARGE_AREA_MM2


Proposal = dict[str, "str | None"]  # key -> new value; None deletes the object override


@dataclass(frozen=True)
class Option:
    code: str  # "" for a rule's only option, else "A", "B", ...
    label: str  # the proposed value, as shown
    propose: Callable[[ObjectCheck], Proposal]
    tags: tuple[str, ...]
    fit_safe: bool  # allowed while fit-safe mode is on (section 4)
    ticked: bool = True  # ticked by default
    offered: Callable[[ObjectCheck], bool] = lambda check: True
    locked_reason: str = ""  # shown when fit-safe mode doesn't allow it


@dataclass(frozen=True)
class Rule:
    id: int
    title: str  # Bambu Studio's GUI label
    keys: tuple[str, ...]  # the settings it changes
    reads: tuple[str, ...]  # further settings its condition needs
    fires: Callable[[ObjectCheck], bool]
    options: tuple[Option, ...]
    reason: str  # one sentence

    @property
    def tags(self) -> tuple[str, ...]:
        used = {tag for option in self.options for tag in option.tags}
        return tuple(tag for tag in TAG_ORDER if tag in used)


def _set(key: str, value: str) -> Callable[[ObjectCheck], Proposal]:
    return lambda check: {key: value}


def _overhangs_to_floor(check: ObjectCheck) -> Proposal:
    return {key: str(floor) for key, floor in OVERHANG_FLOORS.items() if check.below(key, floor)}


def _overhang_overrides_removed(check: ObjectCheck) -> Proposal:
    return {key: None for key, floor in OVERHANG_FLOORS.items() if check.below(key, floor) and check.overridden(key)}


def _slowed_overrides_removed(*keys: str) -> Callable[[ObjectCheck], Proposal]:
    return lambda check: {key: None for key in keys if check.slowed(key)}


_FIT_LOCK = "Fit-safe mode is on: this can change the outer surface or size."

RULES: tuple[Rule, ...] = (
    Rule(
        id=1,
        title="Overhang speed",
        keys=tuple(OVERHANG_FLOORS),
        reads=("enable_overhang_speed",),
        fires=lambda c: c.is_on("enable_overhang_speed") and any(c.below(k, f) for k, f in OVERHANG_FLOORS.items()),
        options=(
            Option("A", "30 / 20 / 10 / 10 mm/s", _overhangs_to_floor, ("Time", "Surface"), fit_safe=True),
            Option(
                "B",
                "the project's speeds (object override deleted)",
                _overhang_overrides_removed,
                ("Time", "Surface"),
                fit_safe=False,
                ticked=False,
                locked_reason="Fit-safe mode allows option A only: faster overhangs can sag inside holes.",
            ),
        ),
        reason="Overhangs this slow add time on every layer that has one; 30 / 20 / 10 / 10 mm/s still prints them cleanly.",
    ),
    Rule(
        id=2,
        title="Support base pattern spacing",
        keys=("support_base_pattern_spacing",),
        reads=("enable_support",),
        fires=lambda c: c.is_on("enable_support") and c.below("support_base_pattern_spacing", 1.0),
        options=(
            Option("A", "1.5 mm", _set("support_base_pattern_spacing", "1.5"), ("Time", "Stability"), fit_safe=True),
            Option(
                "B",
                "2.5 mm (Bambu's default)",
                _set("support_base_pattern_spacing", "2.5"),
                ("Time", "Stability"),
                fit_safe=True,
                ticked=False,
                offered=lambda c: c.large_area,
            ),
        ),
        reason="Support lines this close together take long to print and to remove; wider spacing still carries the part.",
    ),
    Rule(
        id=3,
        title="Top interface layers",
        keys=("support_interface_top_layers",),
        reads=("enable_support",),
        fires=lambda c: c.is_on("enable_support") and c.above("support_interface_top_layers", 3),
        options=(Option("", "3", _set("support_interface_top_layers", "3"), ("Time",), fit_safe=True),),
        reason="More than 3 dense interface layers under supported surfaces add time without a better surface.",
    ),
    Rule(
        id=4,
        title="Wall loops",
        keys=("wall_loops",),
        reads=(),
        fires=lambda c: c.above("wall_loops", 4),
        options=(
            Option("A", "4", _set("wall_loops", "4"), ("Time",), fit_safe=True),
            Option("B", "3", _set("wall_loops", "3"), ("Time", "Strength"), fit_safe=True, ticked=False),
        ),
        reason="Walls grow inward from the outline, so fewer loops save time while the outer size and holes stay the same.",
    ),
    Rule(
        id=5,
        title="Top shell layers",
        keys=("top_shell_layers",),
        reads=("top_shell_thickness",),
        fires=lambda c: c.above("top_shell_layers", 6),
        options=(Option("", "5", _set("top_shell_layers", "5"), ("Time",), fit_safe=True),),
        reason="Bambu Studio still prints at least top_shell_thickness, so the extra top layers only add time.",
    ),
    Rule(
        id=6,
        title="Sparse infill density",
        keys=("sparse_infill_density",),
        reads=(),
        fires=lambda c: c.above("sparse_infill_density", 20),
        options=(
            Option("", "15%", _set("sparse_infill_density", "15%"), ("Time", "Strength"), fit_safe=True, ticked=False),
        ),
        reason="Infill above 20% costs time and filament; 15% is enough for most figurines and household parts.",
    ),
    Rule(
        id=7,
        title="Ironing type",
        keys=("ironing_type",),
        reads=(),
        fires=lambda c: (c.text("ironing_type") or "no ironing") != "no ironing",
        options=(
            Option("", "no ironing", _set("ironing_type", "no ironing"), ("Time", "Surface"), fit_safe=True, ticked=False),
        ),
        reason="Ironing smooths top surfaces with an extra slow pass over each of them.",
    ),
    Rule(
        id=8,
        title="Brim width",
        keys=("brim_width",),
        reads=("brim_type",),
        fires=lambda c: c.text("brim_type") != "no_brim" and c.above("brim_width", 15) and c.large_area,
        options=(Option("", "10 mm", _set("brim_width", "10"), ("Time", "Adhesion"), fit_safe=True),),
        reason="A part with this much first-layer contact holds on with a 10 mm brim.",
    ),
    Rule(
        id=9,
        title="Slowed speeds",
        keys=SLOWED_SPEED_KEYS,
        reads=(),
        fires=lambda c: any(c.slowed(key) for key in SLOWED_SPEED_KEYS),
        options=(
            Option(
                "",
                "the project's speed (object override deleted)",
                _slowed_overrides_removed(*SLOWED_SPEED_KEYS),
                ("Time",),
                fit_safe=True,
            ),
        ),
        reason="This object prints these features at less than half the project's speed.",
    ),
    Rule(
        id=10,
        title="Outer wall speed",
        keys=("outer_wall_speed",),
        reads=(),
        fires=lambda c: c.slowed("outer_wall_speed"),
        options=(
            Option(
                "",
                "the project's speed (object override deleted)",
                _slowed_overrides_removed("outer_wall_speed"),
                ("Time", "Surface", "Fit"),
                fit_safe=False,
                locked_reason=_FIT_LOCK,
            ),
        ),
        reason="The outer wall prints at less than half the project's speed.",
    ),
    Rule(
        id=11,
        title="Layer height",
        keys=("layer_height",),
        reads=(),
        fires=lambda c: c.below("layer_height", 0.16),
        options=(
            Option(
                "",
                "0.20 mm",
                _set("layer_height", "0.2"),
                ("Time", "Surface", "Fit"),
                fit_safe=False,
                locked_reason=_FIT_LOCK,
            ),
        ),
        reason="Layers below 0.16 mm take much longer; 0.20 mm is Bambu Studio's standard height.",
    ),
)


# ---------------------------------------------------------------------------
# Analysis of one plate


@dataclass
class Suggestion:
    """One rule option for the objects on the plate where it fires. Unticking an object leaves it out."""

    rule: Rule
    option: Option
    changes: dict[int, Proposal]  # object id -> proposal
    current: dict[int, dict[str, Setting]]  # object id -> the settings it changes, as they are now
    names: dict[int, str]  # object id -> name
    locked: str = ""  # why fit-safe mode doesn't allow it
    ticked: bool = False
    excluded: set[int] = field(default_factory=set)

    @property
    def id(self) -> str:
        return f"{self.rule.id}{self.option.code}"

    @property
    def tags(self) -> tuple[str, ...]:
        return self.option.tags

    @property
    def objects(self) -> list[int]:
        return [object_id for object_id in self.changes if object_id not in self.excluded]

    def edits(self) -> list[Edit]:
        return [
            Edit(object_id, key, value, fit_safe=self.option.fit_safe)
            for object_id in self.objects
            for key, value in self.changes[object_id].items()
        ]

    @property
    def summary(self) -> str:
        return f"{self.id} {self.rule.title}: {self.option.label}"


@dataclass(frozen=True)
class InfoItem:
    """Shown, never changed (section 4)."""

    topic: str
    text: str


@dataclass(frozen=True)
class SkippedRule:
    rule: Rule
    missing: tuple[str, ...]


@dataclass
class Analysis:
    project: Project
    plate: Plate
    fit_safe: bool
    suggestions: list[Suggestion]
    info: list[InfoItem]
    skipped: list[SkippedRule]

    def find(self, suggestion_id: str) -> Suggestion:
        for suggestion in self.suggestions:
            if suggestion.id.lower() == suggestion_id.strip().lower():
                return suggestion
        known = ", ".join(s.id for s in self.suggestions) or "none"
        raise KeyError(f"No suggestion {suggestion_id} on this plate (suggestions: {known}).")

    def tick(self, suggestion_id: str) -> None:
        """Tick one suggestion; other options of the same rule get unticked."""
        chosen = self.find(suggestion_id)
        if chosen.locked:
            raise ValueError(f"{chosen.id} is locked. {chosen.locked}")
        for suggestion in self.suggestions:
            if suggestion.rule is chosen.rule:
                suggestion.ticked = suggestion is chosen

    def untick(self, suggestion_id: str) -> None:
        self.find(suggestion_id).ticked = False

    @property
    def ticked(self) -> list[Suggestion]:
        return [s for s in self.suggestions if s.ticked and s.edits()]


def analyze(project: Project, plate: Plate, *, fit_safe: bool = True, rules: tuple[Rule, ...] = RULES) -> Analysis:
    """Run every rule on every object of the plate (section 4)."""
    objects = project.plate_objects(plate)
    checks = [ObjectCheck(project, plate, obj) for obj in objects]
    suggestions: list[Suggestion] = []
    skipped: list[SkippedRule] = []
    for rule in rules:
        missing = tuple(key for key in (*rule.keys, *rule.reads) if key not in project.settings)
        if missing:
            skipped.append(SkippedRule(rule, missing))
            continue
        found: dict[str, Suggestion] = {}
        for check in checks:
            if not rule.fires(check):
                continue
            for option in rule.options:
                proposal = option.propose(check) if option.offered(check) else {}
                if not proposal:
                    continue
                suggestion = found.setdefault(option.code, Suggestion(rule, option, {}, {}, {}))
                suggestion.changes[check.obj.id] = proposal
                suggestion.current[check.obj.id] = {key: check.setting(key) for key in proposal}
                suggestion.names[check.obj.id] = check.obj.name
        for option in rule.options:
            suggestion = found.get(option.code)
            if suggestion is None:
                continue
            if fit_safe and not option.fit_safe:
                suggestion.locked = option.locked_reason or _FIT_LOCK
            suggestion.ticked = option.ticked and not suggestion.locked
            suggestions.append(suggestion)
    return Analysis(project, plate, fit_safe, suggestions, _info(project, plate, checks), skipped)


def variant_plans(analysis: Analysis) -> list[VariantPlan]:
    """Section 5: V0 unchanged, V1..Vn one per ticked suggestion alone, and Vall with all of them
    (only when there are at least two, since otherwise it equals V1)."""
    ticked = analysis.ticked
    plans = [VariantPlan("V0", "baseline, unchanged")]
    plans += [VariantPlan(f"V{n}", s.summary, tuple(s.edits())) for n, s in enumerate(ticked, 1)]
    if len(ticked) > 1:
        edits = tuple(edit for s in ticked for edit in s.edits())
        plans.append(VariantPlan("Vall", "all ticked: " + ", ".join(s.id for s in ticked), edits))
    return plans


def check_rule_table(rules: tuple[Rule, ...] = RULES) -> None:
    """Options that change a fit-safe locked key must say fit_safe=False (tests call this)."""
    for rule in rules:
        for option in rule.options:
            if option.fit_safe and FIT_SAFE_LOCKED_KEYS.intersection(rule.keys):
                raise AssertionError(f"Rule {rule.id}{option.code} changes a locked key but is marked fit-safe.")


# ---------------------------------------------------------------------------
# Info only (section 4): shown, never changed


def _info(project: Project, plate: Plate, checks: list[ObjectCheck]) -> list[InfoItem]:
    items: list[InfoItem] = []
    for check in checks:
        obj = check.obj
        profile = project.layer_profile(obj)
        if profile is not None and profile.stale:
            items.append(
                InfoItem(
                    "Layer height profile",
                    f'"{obj.name}": its variable layer height profile ends at {profile.end_z:.2f} mm, but the object '
                    f"is {profile.height:.2f} mm tall, so Bambu Studio ignores it and prints every layer at "
                    f"{check.text('layer_height') or 'the project'} mm.",
                )
            )
        for part in obj.parts:
            if part.overrides:
                values = ", ".join(f"{key} {value}" for key, value in sorted(part.overrides.items()))
                items.append(InfoItem("Part settings", f'"{obj.name}", part "{part.name}": {values}.'))

    filaments = sorted({number for check in checks for number in check.obj.filaments()})
    if len(filaments) > 1:
        items.append(
            InfoItem(
                "Multi-color",
                f"{len(filaments)} filaments on this plate: the prime tower and flushing take time that "
                "process settings can't remove. Measuring shows how much.",
            )
        )
    for number in filaments:
        text = _filament_limits(project, plate, number)
        if text:
            items.append(InfoItem("Filament limits", text))
    return items


def _filament_limits(project: Project, plate: Plate, filament: int) -> str:
    """Max volumetric speed and slow_down_layer_time: filament profile settings, outside Hangtime's scope."""
    settings = project.settings
    pieces = []
    speeds = settings.get("filament_max_volumetric_speed")
    if isinstance(speeds, list):
        index = None
        owners, variants = settings.get("filament_self_index"), settings.get("filament_extruder_variant")
        variant = project.nozzle_variant(plate, filament).name
        if isinstance(owners, list) and isinstance(variants, list) and variant:
            for position, (owner, name) in enumerate(zip(owners, variants)):
                if str(owner) == str(filament) and name == variant:
                    index = position
                    break
        elif len(speeds) == len(settings.get("filament_colour") or []):
            index = filament - 1
        if index is not None and index < len(speeds):
            pieces.append(f"at most {speeds[index]} mm³/s")
    slowdown = settings.get("slow_down_layer_time")
    if isinstance(slowdown, list) and 1 <= filament <= len(slowdown):
        pieces.append(f"layers faster than {slowdown[filament - 1]} s are slowed down")
    if not pieces:
        return ""
    kinds = settings.get("filament_type")
    kind = f" ({kinds[filament - 1]})" if isinstance(kinds, list) and 1 <= filament <= len(kinds) else ""
    return f"Filament {filament}{kind}: " + ", ".join(pieces) + ". These come from the filament profile."


def _number(text: str | None) -> float | None:
    if text is None:
        return None
    match = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*%?\s*", str(text))
    return float(match.group(1)) if match else None
