r"""Variants: edited copies of a project 3MF, and the checks that prove each one.

Section 3 of the build prompt: a variant differs from its input only in
Metadata/model_settings.config, and there only in object-level
<metadata key=... value=.../> lines of objects on the chosen plate. The writer
edits those lines as text (it never re-serializes the XML), rebuilds the ZIP
with the same entries in the same order and ZIP_DEFLATED compression, and
leaves out stale G-code. Then it verifies the new file; on any mismatch it
deletes the file and raises. Fit-safe mode (section 4) is enforced here, not
only in the window.
"""

from __future__ import annotations

import difflib
import hashlib
import re
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from .threemf import BOOKKEEPING_KEYS, GCODE_ENTRY, MODEL_SETTINGS, PER_VARIANT_KEYS, Project, ProjectError

# Section 4: while fit-safe mode is on, the writer refuses any change to these keys.
FIT_SAFE_LOCKED_KEYS = frozenset(
    """
    layer_height initial_layer_print_height xy_hole_compensation xy_contour_compensation
    elefant_foot_compensation precise_outer_wall precise_z_height wall_sequence line_width
    outer_wall_line_width outer_wall_speed outer_wall_acceleration print_flow_ratio
    top_solid_infill_flow_ratio resolution slice_closing_radius seam_slope_type fuzzy_skin
    support_top_z_distance support_bottom_z_distance support_object_xy_distance
    support_interface_pattern support_interface_spacing
    """.split()
)

_KEY = re.compile(r"[a-z0-9_]+")
_REGION_END = re.compile(rb"[ \t]*<(?:part\b|/object\s*>)")
_METADATA_LINE = re.compile(
    rb'(?P<indent>[ \t]*)<metadata\s+key="(?P<key>[^"]*)"\s+value="(?P<value>[^"]*)"\s*/>[ \t]*(?P<end>\r?\n)?\Z'
)
_COPY_CHUNK = 1 << 20


class VariantError(Exception):
    """A variant couldn't be written, or failed its check. No file is left behind."""


class FitSafeError(VariantError):
    """A change that fit-safe mode doesn't allow (section 4)."""


@dataclass(frozen=True)
class Edit:
    """One change to an object's settings: a new value, or None to delete the object override."""

    object_id: int
    key: str
    value: str | None
    fit_safe: bool = True  # False for rule options that fit-safe mode doesn't allow (section 4)


@dataclass(frozen=True)
class VariantPlan:
    name: str  # "V0", "V1" ... "Vn", "Vall"
    description: str
    edits: tuple[Edit, ...] = ()


@dataclass(frozen=True)
class LineChange:
    """One line of model_settings.config before and after; None when the line is new or deleted."""

    object_id: int
    key: str
    before: str | None
    after: str | None
    value: str | None  # the new value as Bambu Studio reads it, None for a deleted override


@dataclass(frozen=True)
class WrittenVariant:
    path: Path
    changes: tuple[LineChange, ...]
    dropped_entries: tuple[str, ...]  # stale G-code left out (section 3)


@dataclass(frozen=True)
class _RawChange:
    object_id: int
    key: str
    before: bytes | None
    after: bytes | None
    value: str | None


# ---------------------------------------------------------------------------
# Writing


def write_variant(
    project: Project, plate: int, edits: Iterable[Edit], target: Path, *, fit_safe: bool = True
) -> WrittenVariant:
    """Write project with edits to target (a new file) and verify it. Raises VariantError
    (FitSafeError for changes fit-safe mode refuses); then no file is left at target."""
    edits = tuple(edits)
    check_edits(project, plate, edits, fit_safe=fit_safe)
    target = Path(target)
    if target.exists():
        raise VariantError(f"{target} already exists; Hangtime never overwrites a variant.")
    new_settings, raw_changes = edit_model_settings(project.model_settings, edits, project.settings)

    partial = target.with_name(target.name + ".partial")
    dropped: list[str] = []
    source_hashes: dict[str, str] = {}
    try:
        try:
            with zipfile.ZipFile(project.path) as source, zipfile.ZipFile(partial, "x", zipfile.ZIP_DEFLATED) as out:
                if source.read(MODEL_SETTINGS) != project.model_settings:
                    raise VariantError(f"{project.path.name} changed after it was read; read it again.")
                for info in source.infolist():
                    if GCODE_ENTRY.match(info.filename):
                        dropped.append(info.filename)  # stale once a setting changes (section 3)
                        continue
                    stamp = info.date_time if info.date_time[0] >= 1980 else (1980, 1, 1, 0, 0, 0)  # ZIP can't go earlier
                    entry = zipfile.ZipInfo(info.filename, date_time=stamp)
                    entry.compress_type = zipfile.ZIP_DEFLATED
                    entry.external_attr = info.external_attr
                    if info.filename == MODEL_SETTINGS:
                        out.writestr(entry, new_settings)
                        continue
                    entry.file_size = info.file_size  # lets zipfile pick ZIP64 up front for big entries
                    digest = hashlib.sha256()
                    with source.open(info) as reader, out.open(entry, "w") as writer:
                        while chunk := reader.read(_COPY_CHUNK):
                            digest.update(chunk)
                            writer.write(chunk)
                    source_hashes[info.filename] = digest.hexdigest()
        except (zipfile.BadZipFile, OSError, RuntimeError, ProjectError) as exc:
            raise VariantError(f"Writing {target.name} failed: {exc}") from exc
        verify_variant(project, partial, raw_changes, dropped, source_hashes)
        partial.replace(target)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    return WrittenVariant(
        path=target,
        changes=tuple(
            LineChange(c.object_id, c.key, _line_text(c.before), _line_text(c.after), c.value) for c in raw_changes
        ),
        dropped_entries=tuple(dropped),
    )


def check_edits(project: Project, plate: int, edits: Iterable[Edit], *, fit_safe: bool) -> None:
    """Refuse edits that a variant may not contain (sections 3, 4 and 7)."""
    try:
        on_plate = set(project.plate(plate).object_ids)
    except ProjectError as exc:
        raise VariantError(str(exc)) from exc
    seen: set[tuple[int, str]] = set()
    for edit in edits:
        if fit_safe and edit.key in FIT_SAFE_LOCKED_KEYS:
            raise FitSafeError(
                f"Fit-safe mode is on, so {edit.key} can't change: it can change the outer size, holes or surface."
            )
        if fit_safe and not edit.fit_safe:
            raise FitSafeError(f"Fit-safe mode is on, and this change to {edit.key} isn't allowed in it.")
        if edit.object_id not in on_plate:
            raise VariantError(
                f"Object {edit.object_id} isn't on plate {plate}; variants only change objects of the chosen plate."
            )
        if edit.key in BOOKKEEPING_KEYS or not _KEY.fullmatch(edit.key):
            raise VariantError(f"{edit.key!r} isn't a setting Hangtime may change.")
        if (edit.object_id, edit.key) in seen:
            raise VariantError(f"Two changes to {edit.key} of object {edit.object_id}.")
        seen.add((edit.object_id, edit.key))
        if edit.value is not None and (not edit.value or any(ch in edit.value for ch in "\r\n\t\0")):
            raise VariantError(f"{edit.value!r} isn't a valid value for {edit.key}.")


def override_text(settings: dict, key: str, value: str) -> str:
    """Section 3: an override of a per-nozzle setting sets every entry of the list to the
    value, so it applies whichever nozzle Bambu Studio picks."""
    if key in PER_VARIANT_KEYS:
        project_value = settings.get(key)
        count = len(project_value) if isinstance(project_value, list) and project_value else 1
        return ",".join([value] * count)
    return value


def edit_model_settings(data: bytes, edits: Iterable[Edit], settings: dict) -> tuple[bytes, list[_RawChange]]:
    """Section 3: replace, insert or delete single <metadata key=... value=.../> lines inside the
    target <object> blocks, before their first <part>. Every other byte stays as it is."""
    lines = data.splitlines(keepends=True)
    by_object: dict[int, list[Edit]] = {}
    for edit in edits:
        by_object.setdefault(edit.object_id, []).append(edit)

    replace: dict[int, bytes] = {}
    delete: set[int] = set()
    insert: dict[int, list[bytes]] = {}
    changes: list[_RawChange] = []
    for object_id, object_edits in by_object.items():
        start_pattern = re.compile(rb'[ \t]*<object\s+id="%d"[\s/>]' % object_id)
        starts = [index for index, line in enumerate(lines) if start_pattern.match(line)]
        if len(starts) != 1:
            raise VariantError(f'{MODEL_SETTINGS} has {len(starts)} <object id="{object_id}"> blocks instead of 1.')
        start = starts[0]
        end = next((index for index in range(start + 1, len(lines)) if _REGION_END.match(lines[index])), None)
        if end is None:
            raise VariantError(f"Object {object_id} in {MODEL_SETTINGS} has no <part> or </object> line.")

        found: dict[str, tuple[int, re.Match[bytes]]] = {}
        for index in range(start + 1, end):
            match = _METADATA_LINE.match(lines[index])
            if match:
                key = match.group("key").decode("utf-8", errors="replace")
                if key in found:
                    raise VariantError(f"Object {object_id} sets {key} twice in {MODEL_SETTINGS}.")
                found[key] = (index, match)
        line_end = b"\r\n" if lines[start].endswith(b"\r\n") else b"\n"
        if "name" in found:
            indent = found["name"][1].group("indent")
        else:
            indent = re.match(rb"[ \t]*", lines[start]).group() + b"  "

        for edit in object_edits:
            if edit.value is None:
                if edit.key not in found:
                    raise VariantError(f"Object {object_id} has no override of {edit.key} to delete.")
                index, _ = found[edit.key]
                delete.add(index)
                changes.append(_RawChange(object_id, edit.key, lines[index], None, None))
                continue
            text = override_text(settings, edit.key, edit.value)
            value = escape(text, {'"': "&quot;"}).encode("utf-8")
            if edit.key in found:
                index, match = found[edit.key]
                if match.group("value") == value:
                    raise VariantError(f"Object {object_id} already has {edit.key} = {text}.")
                line = lines[index]
                replace[index] = line[: match.start("value")] + value + line[match.end("value") :]
                changes.append(_RawChange(object_id, edit.key, line, replace[index], text))
            else:
                line = indent + b'<metadata key="' + edit.key.encode("ascii") + b'" value="' + value + b'"/>' + line_end
                insert.setdefault(end, []).append(line)
                changes.append(_RawChange(object_id, edit.key, None, line, text))

    out: list[bytes] = []
    for index, line in enumerate(lines):
        out.extend(insert.get(index, ()))
        if index not in delete:
            out.append(replace.get(index, line))
    return b"".join(out), changes


# ---------------------------------------------------------------------------
# Checking (section 3: "After writing, verify and abort on any mismatch")


def verify_variant(
    project: Project, path: Path, changes: list[_RawChange], dropped: list[str], source_hashes: dict[str, str]
) -> None:
    """The archive opens and testzip() is clean; it holds the input's entries in the input's
    order (minus dropped G-code), all ZIP_DEFLATED; every entry but model_settings.config is
    byte-identical; model_settings.config parses as XML and differs only in the intended lines."""
    name = path.name
    try:
        with zipfile.ZipFile(path) as archive:
            damaged = archive.testzip()
            if damaged is not None:
                raise VariantError(f"Check failed: entry {damaged} of {name} is damaged.")
            infos = archive.infolist()
            expected = [info.filename for info in project.entries if info.filename not in dropped]
            if [info.filename for info in infos] != expected:
                raise VariantError(f"Check failed: {name} doesn't hold the input's entries in the input's order.")
            for info in infos:
                if info.compress_type != zipfile.ZIP_DEFLATED:
                    raise VariantError(f"Check failed: {info.filename} in {name} isn't deflated.")
                if info.filename == MODEL_SETTINGS:
                    continue
                digest = hashlib.sha256()
                with archive.open(info) as reader:
                    while chunk := reader.read(_COPY_CHUNK):
                        digest.update(chunk)
                if digest.hexdigest() != source_hashes.get(info.filename):
                    raise VariantError(f"Check failed: {info.filename} in {name} differs from the input.")
            new_settings = archive.read(MODEL_SETTINGS)
    except (zipfile.BadZipFile, OSError, RuntimeError, KeyError) as exc:
        raise VariantError(f"Check failed: {name} can't be read back: {exc}") from exc
    check_model_settings(project.model_settings, new_settings, changes)


def check_model_settings(old: bytes, new: bytes, changes: list[_RawChange]) -> None:
    """The edited model_settings.config parses as XML, a line diff against the original shows
    exactly the intended lines, and each object's overrides are what the edits asked for."""
    try:
        new_root = ET.fromstring(new)
        old_root = ET.fromstring(old)
    except ET.ParseError as exc:
        raise VariantError(f"Check failed: the new {MODEL_SETTINGS} isn't valid XML: {exc}") from exc

    old_lines, new_lines = old.splitlines(keepends=True), new.splitlines(keepends=True)
    removed: list[bytes] = []
    added: list[bytes] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False).get_opcodes():
        if tag != "equal":
            removed += old_lines[i1:i2]
            added += new_lines[j1:j2]
    if sorted(removed) != sorted(c.before for c in changes if c.before is not None) or sorted(added) != sorted(
        c.after for c in changes if c.after is not None
    ):
        raise VariantError(f"Check failed: the new {MODEL_SETTINGS} differs in more than the intended lines.")

    wanted: dict[int, dict[str, str | None]] = {}
    for change in changes:
        wanted.setdefault(change.object_id, {})[change.key] = change.value
    old_objects, new_objects = _object_metadata(old_root), _object_metadata(new_root)
    if list(old_objects) != list(new_objects):
        raise VariantError(f"Check failed: the objects in the new {MODEL_SETTINGS} differ.")
    for object_id, metadata in old_objects.items():
        expected = dict(metadata)
        for key, value in wanted.get(object_id, {}).items():
            if value is None:
                expected.pop(key, None)
            else:
                expected[key] = value
        if new_objects[object_id] != expected:
            raise VariantError(f"Check failed: object {object_id} in the new {MODEL_SETTINGS} isn't as intended.")


def _object_metadata(root: ET.Element) -> dict[int | str, dict[str, str]]:
    objects: dict[int | str, dict[str, str]] = {}
    for element in root.findall("object"):
        object_id = element.get("id", "")
        key = int(object_id) if object_id.isdigit() else object_id
        objects[key] = {m.get("key"): m.get("value", "") for m in element.findall("metadata") if m.get("key")}
    return objects


def _line_text(line: bytes | None) -> str | None:
    return None if line is None else line.decode("utf-8", errors="replace").rstrip("\r\n")
