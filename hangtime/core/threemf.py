r"""Bambu Studio project 3MFs (ZIP archives): checking and reading.

Format facts come from section 3 of the build prompt, "The 3MF file and how to
edit it", checked against files saved by Bambu Studio 02.09.02.62. The entries
Hangtime reads:

    Metadata/project_settings.config    JSON: project-wide process, printer and filament settings
    Metadata/model_settings.config      XML: objects with object- and part-level overrides, and plates
    3D/3dmodel.model                    XML: Bambu's object list and the build transforms
    3D/Objects/object_N.model           XML: meshes, read only to measure object heights
    Metadata/layer_heights_profile.txt  variable layer height profiles
    Metadata/plate_N.json               first-layer contact areas, present once a plate was sliced

Every 3MF is untrusted (section 7): ZIP member names are only looked up inside
the archive, never used as file paths, and archives over the limits are
refused. Nothing in this module writes.
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

MAX_ENTRIES = 10_000
MAX_UNCOMPRESSED_BYTES = 2 * 1024**3
MAX_METADATA_BYTES = 256 * 1024**2  # one settings entry read into memory

PROJECT_SETTINGS = "Metadata/project_settings.config"
MODEL_SETTINGS = "Metadata/model_settings.config"
MODEL_FILE = "3D/3dmodel.model"
LAYER_HEIGHTS_PROFILE = "Metadata/layer_heights_profile.txt"
# Only in sliced files; stale once a setting changes, so variants and exports leave them out (section 3).
GCODE_ENTRY = re.compile(r"^Metadata/plate_\d+\.gcode(\.md5)?$")
_PLATE_JSON = re.compile(r"^Metadata/plate_(\d+)\.json$")

# Section 3: settings holding one value per nozzle variant (Bambu Studio 02.09.02.62). In
# project_settings.config they are JSON arrays; in overrides, comma-separated strings.
PER_VARIANT_KEYS = frozenset(
    """
    initial_layer_speed initial_layer_infill_speed outer_wall_speed inner_wall_speed small_perimeter_speed
    small_perimeter_threshold sparse_infill_speed internal_solid_infill_speed vertical_shell_speed
    top_surface_speed enable_overhang_speed overhang_1_4_speed overhang_2_4_speed overhang_3_4_speed
    overhang_4_4_speed overhang_totally_speed enable_height_slowdown slowdown_start_height
    slowdown_start_speed slowdown_start_acc slowdown_end_height slowdown_end_speed slowdown_end_acc
    bridge_speed gap_infill_speed support_speed support_interface_speed travel_speed travel_speed_z
    default_acceleration travel_acceleration travel_short_distance_acceleration
    initial_layer_travel_acceleration initial_layer_acceleration outer_wall_acceleration
    inner_wall_acceleration sparse_infill_acceleration top_surface_acceleration top_solid_infill_flow_ratio
    """.split()
)

# Object and part metadata that describes the object rather than overriding a setting.
# "extruder" is the object's or part's filament number (1-based).
BOOKKEEPING_KEYS = frozenset(
    {
        "name", "extruder", "matrix", "source_file", "source_object_id", "source_volume_id",
        "source_offset_x", "source_offset_y", "source_offset_z", "source_in_inches", "source_in_meters",
    }
)

# Section 3: Bambu ignores a variable layer height profile whose last z misses the
# object's sliced height by more than this.
PROFILE_TOLERANCE_MM = 0.001


class ProjectError(Exception):
    """A file Hangtime can't work with. The message is written for the user."""


# ---------------------------------------------------------------------------
# The archive


@dataclass(frozen=True)
class ArchiveCheck:
    entry_count: int
    uncompressed_bytes: int
    gcode_entries: tuple[str, ...]


def check_project_archive(path: Path) -> ArchiveCheck:
    """Make sure path is a Bambu Studio project 3MF within the safety limits."""
    path = Path(path)
    with _open_archive(path) as archive:
        entries = archive.infolist()
    _check_entries(entries, path.name)
    names = [entry.filename for entry in entries]
    return ArchiveCheck(
        entry_count=len(entries),
        uncompressed_bytes=sum(entry.file_size for entry in entries),
        gcode_entries=tuple(sorted(name for name in names if GCODE_ENTRY.match(name))),
    )


def _open_archive(path: Path) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ProjectError(f"{path.name} can't be opened as a 3MF file: {exc}") from exc


def _check_entries(entries: list[zipfile.ZipInfo], file_name: str) -> None:
    if len(entries) > MAX_ENTRIES:
        raise ProjectError(f"{file_name} has {len(entries):,} entries; Hangtime refuses more than {MAX_ENTRIES:,}.")
    total = sum(entry.file_size for entry in entries)
    if total > MAX_UNCOMPRESSED_BYTES:
        raise ProjectError(f"{file_name} unpacks to {total / 1024**3:.1f} GB; Hangtime refuses more than 2 GB.")
    names = [entry.filename for entry in entries]
    if len(set(names)) != len(names):
        raise ProjectError(f"{file_name} holds the same entry twice; Hangtime refuses such archives.")
    for name in names:
        parts = PurePosixPath(name.replace("\\", "/")).parts
        if name.startswith(("/", "\\")) or ".." in parts or ":" in name:
            raise ProjectError(f"{file_name} holds an entry with an unsafe name ({name!r}); Hangtime refuses it.")
    if PROJECT_SETTINGS not in names:
        raise ProjectError(
            f"{file_name} isn't a Bambu Studio project: it has no {PROJECT_SETTINGS}. "
            "Hangtime works with project files saved by Bambu Studio, "
            "not with plain model exports or files from other slicers."
        )


MAX_THUMBNAIL_BYTES = 8 * 1024**2


def read_thumbnails(project: "Project") -> dict[int, bytes]:
    """The plate pictures (Metadata/plate_N.png) by plate number (section 5, step 1).

    They are read into memory only, never written anywhere; a missing,
    oversized or unreadable picture is simply left out."""
    wanted = {plate.thumbnail: plate.number for plate in project.plates if plate.thumbnail}
    pictures: dict[int, bytes] = {}
    if not wanted:
        return pictures
    try:
        with zipfile.ZipFile(project.path) as archive:
            for info in archive.infolist():
                number = wanted.get(info.filename)
                if number is None or info.file_size > MAX_THUMBNAIL_BYTES:
                    continue
                try:
                    pictures[number] = archive.read(info)
                except (zipfile.BadZipFile, OSError, RuntimeError):
                    continue
    except (zipfile.BadZipFile, OSError):
        return {}
    return pictures


def _read_entry(archive: zipfile.ZipFile, info: zipfile.ZipInfo, file_name: str) -> bytes:
    if info.file_size > MAX_METADATA_BYTES:
        raise ProjectError(f"{info.filename} in {file_name} is {info.file_size / 1024**2:.0f} MB; that's too big to read.")
    try:
        return archive.read(info)
    except (zipfile.BadZipFile, OSError, RuntimeError) as exc:  # RuntimeError: encrypted entries
        raise ProjectError(f"{info.filename} in {file_name} can't be read: {exc}") from exc


# ---------------------------------------------------------------------------
# What a project holds


@dataclass(frozen=True)
class Part:
    """A part of an object (<part> in model_settings.config). Its overrides are read, never changed."""

    id: int | None
    subtype: str  # "normal_part", "modifier_part", "negative_part", "support_blocker", "support_enforcer"
    metadata: dict[str, str]

    @property
    def name(self) -> str:
        return self.metadata.get("name", "")

    @property
    def filament(self) -> int | None:
        """The part's own filament number, when it has one (0 means: the object's)."""
        number = _as_int(self.metadata.get("extruder"))
        return number if number else None

    @property
    def is_model_part(self) -> bool:
        return self.subtype == "normal_part"

    @property
    def overrides(self) -> dict[str, str]:
        return {key: value for key, value in self.metadata.items() if key not in BOOKKEEPING_KEYS}


@dataclass(frozen=True)
class ModelObject:
    """An object in model_settings.config: <metadata key value> lines directly inside <object> are its overrides."""

    id: int
    metadata: dict[str, str]
    parts: tuple[Part, ...]
    face_count: int | None

    @property
    def name(self) -> str:
        return self.metadata.get("name", "")

    @property
    def filament(self) -> int:
        """The object's filament number (1-based), the "extruder" metadata (section 3)."""
        number = _as_int(self.metadata.get("extruder"))
        return number if number and number > 0 else 1

    @property
    def overrides(self) -> dict[str, str]:
        return {key: value for key, value in self.metadata.items() if key not in BOOKKEEPING_KEYS}

    def filaments(self) -> list[int]:
        """Filaments the object prints with: each model part's (its own, else the object's), plus
        those of modifiers that set one. Colors painted onto a mesh aren't seen here."""
        used = {part.filament or self.filament for part in self.parts if part.is_model_part}
        used.update(part.filament for part in self.parts if part.subtype == "modifier_part" and part.filament)
        return sorted(used) or [self.filament]


@dataclass(frozen=True)
class Plate:
    number: int  # plater_id, 1-based
    metadata: dict[str, str]
    instances: tuple[tuple[int, int], ...]  # (object id, instance id) of every <model_instance>
    thumbnail: str | None  # archive entry of the plate picture, when there is one

    @property
    def name(self) -> str:
        return self.metadata.get("plater_name", "")

    @property
    def object_ids(self) -> list[int]:
        ids: list[int] = []
        for object_id, _ in self.instances:
            if object_id not in ids:
                ids.append(object_id)
        return ids

    @property
    def filament_maps(self) -> list[int] | None:
        """Physical extruder (1-based) per filament on this plate, from "1 1 1 1"."""
        return _int_list(self.metadata.get("filament_maps"))


@dataclass(frozen=True)
class NozzleVariant:
    """Which entry of a per-variant setting a filament prints with (section 3)."""

    filament: int
    extruder: int | None  # physical extruder, 1-based
    name: str | None  # e.g. "Direct Drive Standard"
    index: int | None  # position in print_extruder_variant
    problem: str = ""  # why index is None


@dataclass(frozen=True)
class Setting:
    """One setting's effective value for an object or part, and where it comes from."""

    key: str
    source: str  # "part", "object", "project" or "missing"
    raw: Any  # as stored: an override's text, or the project's JSON value
    project_raw: Any  # the project's value, for comparison
    entries: tuple[str, ...] | None = None  # per-variant keys: every entry
    project_entries: tuple[str, ...] | None = None
    used: tuple[int, ...] = ()  # per-variant keys: the entries in use

    @property
    def per_variant(self) -> bool:
        return self.entries is not None

    @property
    def values_in_use(self) -> tuple[str, ...]:
        if self.entries is None:
            return () if self.raw is None else (_text(self.raw),)
        return _pick(self.entries, self.used)

    @property
    def project_values_in_use(self) -> tuple[str, ...]:
        if self.project_entries is None:
            return () if self.project_raw is None else (_text(self.project_raw),)
        return _pick(self.project_entries, self.used)

    @property
    def value(self) -> str | None:
        """The value in use when there's exactly one, else None."""
        values = set(self.values_in_use)
        return values.pop() if len(values) == 1 else None


@dataclass(frozen=True)
class Component:
    """A <component> of an object in 3D/3dmodel.model."""

    path: str | None  # archive entry holding the mesh object, None when it's in 3dmodel.model itself
    object_id: int | None  # the mesh object's id inside that entry; matches <part id> in model_settings
    transform: tuple[float, ...] | None


@dataclass(frozen=True)
class LayerProfileCheck:
    """A variable layer height profile against the object's real height (section 3)."""

    object_id: int
    position: int
    end_z: float
    height: float | None

    @property
    def stale(self) -> bool | None:
        """True when Bambu ignores the profile; None when the height is unknown."""
        if self.height is None:
            return None
        return abs(self.end_z - self.height) > PROFILE_TOLERANCE_MM


@dataclass
class Project:
    path: Path
    entries: tuple[zipfile.ZipInfo, ...]
    settings: dict[str, Any]  # project_settings.config
    model_settings: bytes  # model_settings.config exactly as stored
    objects: dict[int, ModelObject]  # in model_settings.config order
    plates: tuple[Plate, ...]  # by plate number
    object_list: tuple[int, ...]  # Bambu's object list: objects in 3D/3dmodel.model order
    components: dict[int, tuple[Component, ...]]
    build_transforms: dict[int, tuple[tuple[float, ...] | None, ...]]  # per object, one per instance
    layer_profiles: dict[int, tuple[float, ...]]  # position -> z1, h1, z2, h2, ...
    plate_infos: dict[int, dict]  # plate number -> Metadata/plate_N.json
    saved_by: str | None  # e.g. "BambuStudio-02.09.02.62"
    _heights: dict[int, float | None] = field(default_factory=dict, repr=False)

    @property
    def gcode_entries(self) -> tuple[str, ...]:
        return tuple(sorted(e.filename for e in self.entries if GCODE_ENTRY.match(e.filename)))

    def plate(self, number: int) -> Plate:
        for plate in self.plates:
            if plate.number == number:
                return plate
        numbers = ", ".join(str(p.number) for p in self.plates) or "none"
        raise ProjectError(f"{self.path.name} has no plate {number} (its plates: {numbers}).")

    def plate_objects(self, plate: Plate) -> list[ModelObject]:
        return [self.objects[object_id] for object_id in plate.object_ids if object_id in self.objects]

    def filament_colour(self, filament: int) -> str | None:
        """filament_colour[filament - 1] from the project settings (section 3)."""
        colours = self.settings.get("filament_colour")
        if isinstance(colours, list) and 1 <= filament <= len(colours):
            return str(colours[filament - 1])
        return None

    def nozzle_variant(self, plate: Plate, filament: int) -> NozzleVariant:
        """Section 3: extruder e = filament_maps[filament - 1] on the plate; variant name =
        extruder_type[e - 1] + " " + nozzle_volume_type[e - 1]; index = where print_extruder_id
        is e and print_extruder_variant is that name."""
        maps = plate.filament_maps or _int_list(self.settings.get("filament_map"))
        if not maps or not 1 <= filament <= len(maps):
            return NozzleVariant(filament, None, None, None, f"no filament_maps entry for filament {filament}")
        extruder = maps[filament - 1]
        types, volumes = self.settings.get("extruder_type"), self.settings.get("nozzle_volume_type")
        if not (isinstance(types, list) and isinstance(volumes, list)) or not 1 <= extruder <= min(len(types), len(volumes)):
            return NozzleVariant(filament, extruder, None, None, f"no extruder_type or nozzle_volume_type for extruder {extruder}")
        name = f"{types[extruder - 1]} {volumes[extruder - 1]}"
        ids, variants = self.settings.get("print_extruder_id"), self.settings.get("print_extruder_variant")
        if not (isinstance(ids, list) and isinstance(variants, list)):
            return NozzleVariant(filament, extruder, name, None, "the project has no print_extruder_variant list")
        for index, (extruder_id, variant) in enumerate(zip(ids, variants)):
            if str(extruder_id) == str(extruder) and variant == name:
                return NozzleVariant(filament, extruder, name, index)
        return NozzleVariant(filament, extruder, name, None, f'"{name}" for extruder {extruder} isn\'t in print_extruder_variant')

    def nozzle_variants(self, plate: Plate, obj: ModelObject, part: Part | None = None) -> list[NozzleVariant]:
        """The nozzle variants an object (or one part) prints with on a plate."""
        if part is not None:
            filaments = [part.filament or obj.filament]
        else:
            filaments = obj.filaments()
        return [self.nozzle_variant(plate, filament) for filament in filaments]

    def effective(self, plate: Plate, obj: ModelObject, key: str, part: Part | None = None) -> Setting:
        """Section 3: part override, else object override, else project_settings.config."""
        project_raw = self.settings.get(key)
        if part is not None and key in part.overrides:
            source, raw = "part", part.overrides[key]
        elif key in obj.overrides:
            source, raw = "object", obj.overrides[key]
        elif project_raw is not None:
            source, raw = "project", project_raw
        else:
            return Setting(key, "missing", None, None)
        if key not in PER_VARIANT_KEYS:
            return Setting(key, source, raw, project_raw)
        entries = _entries(raw)
        project_entries = _entries(project_raw) if project_raw is not None else None
        used = sorted({v.index for v in self.nozzle_variants(plate, obj, part) if v.index is not None})
        return Setting(key, source, raw, project_raw, entries, project_entries, tuple(used))

    def first_layer_area(self, plate: Plate, obj: ModelObject) -> float | None:
        """First-layer contact area in mm² from Metadata/plate_N.json, matched by object name (section 4).
        With several objects of that name, the smallest area counts."""
        info = self.plate_infos.get(plate.number)
        if not isinstance(info, dict) or not isinstance(info.get("bbox_objects"), list):
            return None
        areas = [
            area
            for item in info["bbox_objects"]
            if isinstance(item, Mapping) and item.get("name") == obj.name
            and (area := _as_float(item.get("area"))) is not None
        ]
        return min(areas) if areas else None

    def position(self, obj: ModelObject) -> int | None:
        """The object's 1-based position in Bambu's object list (used by layer_heights_profile.txt)."""
        try:
            return self.object_list.index(obj.id) + 1
        except ValueError:
            return None

    def object_height(self, obj: ModelObject) -> float | None:
        """The object's height as it stands on the plate, in mm, from its meshes and rotation.
        Reads mesh entries, so the first call per object can take a second for big meshes."""
        if obj.id not in self._heights:
            self._heights[obj.id] = self._measure_height(obj)
        return self._heights[obj.id]

    def layer_profile(self, obj: ModelObject) -> LayerProfileCheck | None:
        position = self.position(obj)
        values = self.layer_profiles.get(position) if position else None
        if position is None or not values or len(values) < 4:
            return None
        return LayerProfileCheck(obj.id, position, values[-2], self.object_height(obj))

    def _measure_height(self, obj: ModelObject) -> float | None:
        components = self.components.get(obj.id)
        transforms = self.build_transforms.get(obj.id)
        if not components or not transforms or transforms[0] is None:
            return None
        subtypes = {part.id: part.subtype for part in obj.parts}
        wanted: dict[str, dict[str, list]] = {}  # entry -> mesh object id -> [(a, b, c, t)]
        for component in components:
            if component.path is None or component.object_id is None or component.transform is None:
                return None
            if subtypes.get(component.object_id, "normal_part") != "normal_part":
                continue  # modifiers, negative parts and support blockers don't add height
            matrix = _compose(component.transform, transforms[0])
            # 3MF transforms act on row vectors: z' = x*m02 + y*m12 + z*m22 + m32.
            functional = (matrix[2], matrix[5], matrix[8], matrix[11])
            wanted.setdefault(component.path, {}).setdefault(str(component.object_id), []).append(functional)
        if not wanted:
            return None
        low, high = float("inf"), float("-inf")
        with _open_archive(self.path) as archive:
            names = {info.filename for info in archive.infolist()}
            for entry, objects in wanted.items():
                if entry not in names:
                    return None
                for ranges in _z_ranges(archive, entry, objects):
                    low, high = min(low, ranges[0]), max(high, ranges[1])
        return high - low if high >= low else None


# ---------------------------------------------------------------------------
# Reading


def read_project(path: Path) -> Project:
    """Read a Bambu Studio project 3MF. Raises ProjectError with a message for the user."""
    path = Path(path)
    with _open_archive(path) as archive:
        entries = archive.infolist()
        _check_entries(entries, path.name)
        by_name = {entry.filename: entry for entry in entries}

        settings = _parse_json_object(_read_entry(archive, by_name[PROJECT_SETTINGS], path.name), PROJECT_SETTINGS, path.name)
        if MODEL_SETTINGS not in by_name:
            raise ProjectError(f"{path.name} has no {MODEL_SETTINGS}, so its objects and plates can't be read.")
        model_settings = _read_entry(archive, by_name[MODEL_SETTINGS], path.name)
        objects, plates = _parse_model_settings(model_settings, set(by_name), path.name)
        if MODEL_FILE not in by_name:
            raise ProjectError(f"{path.name} has no {MODEL_FILE}; the file is damaged.")
        object_list, components, transforms, saved_by = _parse_model_file(archive, by_name[MODEL_FILE], path.name)

        profiles: dict[int, tuple[float, ...]] = {}
        if LAYER_HEIGHTS_PROFILE in by_name:
            text = _read_entry(archive, by_name[LAYER_HEIGHTS_PROFILE], path.name).decode("utf-8", errors="replace")
            profiles = parse_layer_profiles(text)

        plate_infos: dict[int, dict] = {}
        for name, entry in by_name.items():
            match = _PLATE_JSON.match(name)
            if match:
                try:
                    info = json.loads(_read_entry(archive, entry, path.name).decode("utf-8-sig"))
                except ValueError:
                    continue  # a damaged plate_N.json only costs the first-layer area
                if isinstance(info, dict):
                    plate_infos[int(match.group(1))] = info

    return Project(
        path=path,
        entries=tuple(entries),
        settings=settings,
        model_settings=model_settings,
        objects=objects,
        plates=plates,
        object_list=object_list,
        components=components,
        build_transforms=transforms,
        layer_profiles=profiles,
        plate_infos=plate_infos,
        saved_by=saved_by,
    )


def _parse_json_object(data: bytes, entry: str, file_name: str) -> dict[str, Any]:
    try:
        value = json.loads(data.decode("utf-8-sig"))
    except ValueError as exc:
        raise ProjectError(f"{entry} in {file_name} can't be read: {exc}") from exc
    if not isinstance(value, dict):
        raise ProjectError(f"{entry} in {file_name} doesn't hold settings.")
    return value


def _parse_model_settings(data: bytes, names: set[str], file_name: str) -> tuple[dict[int, ModelObject], tuple[Plate, ...]]:
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ProjectError(f"{MODEL_SETTINGS} in {file_name} isn't valid XML: {exc}") from exc

    objects: dict[int, ModelObject] = {}
    for element in root.findall("object"):
        object_id = _as_int(element.get("id"))
        if object_id is None:
            continue
        metadata: dict[str, str] = {}
        parts: list[Part] = []
        face_count = None
        for child in element:
            if child.tag == "metadata":
                key = child.get("key")
                if key is not None:
                    metadata[key] = child.get("value", "")
                elif child.get("face_count") is not None:
                    face_count = _as_int(child.get("face_count"))
            elif child.tag == "part":
                part_metadata = {m.get("key"): m.get("value", "") for m in child.findall("metadata") if m.get("key") is not None}
                parts.append(Part(_as_int(child.get("id")), child.get("subtype", "normal_part"), part_metadata))
        objects[object_id] = ModelObject(object_id, metadata, tuple(parts), face_count)

    plates: list[Plate] = []
    for element in root.findall("plate"):
        metadata = {m.get("key"): m.get("value", "") for m in element.findall("metadata") if m.get("key") is not None}
        number = _as_int(metadata.get("plater_id"))
        if number is None:
            continue
        instances = []
        for instance in element.findall("model_instance"):
            values = {m.get("key"): m.get("value", "") for m in instance.findall("metadata")}
            object_id = _as_int(values.get("object_id"))
            if object_id is not None:
                instances.append((object_id, _as_int(values.get("instance_id")) or 0))
        thumbnail = metadata.get("thumbnail_file") or f"Metadata/plate_{number}.png"
        plates.append(Plate(number, metadata, tuple(instances), thumbnail if thumbnail in names else None))
    plates.sort(key=lambda plate: plate.number)
    return objects, tuple(plates)


def _parse_model_file(
    archive: zipfile.ZipFile, entry: zipfile.ZipInfo, file_name: str
) -> tuple[tuple[int, ...], dict[int, tuple[Component, ...]], dict[int, tuple], str | None]:
    """Bambu's object list (top-level objects with a build item, in resource order),
    their components, their build transforms and the Application metadata."""
    resources: list[int] = []
    components: dict[int, list[Component]] = {}
    transforms: dict[int, list] = {}
    saved_by = None
    stack: list[ET.Element] = []
    current: int | None = None
    try:
        with archive.open(entry) as stream:
            for event, element in ET.iterparse(stream, events=("start", "end")):
                tag = _local(element.tag)
                if event == "start":
                    parent = _local(stack[-1].tag) if stack else ""
                    stack.append(element)
                    if tag == "object" and parent == "resources":
                        current = _as_int(element.get("id"))
                        if current is not None:
                            resources.append(current)
                    elif tag == "component" and current is not None:
                        path = next((v for k, v in element.attrib.items() if _local(k) == "path"), None)
                        components.setdefault(current, []).append(
                            Component(
                                path.lstrip("/") if path else None,
                                _as_int(element.get("objectid")),
                                _transform(element.get("transform")),
                            )
                        )
                    elif tag == "item" and parent == "build":
                        object_id = _as_int(element.get("objectid"))
                        if object_id is not None:
                            transforms.setdefault(object_id, []).append(_transform(element.get("transform")))
                    continue
                stack.pop()
                if tag == "object" and stack and _local(stack[-1].tag) == "resources":
                    current = None
                elif tag == "metadata" and element.get("name") == "Application" and len(stack) == 1:
                    saved_by = (element.text or "").strip() or None
                if tag in ("vertex", "triangle") and stack:
                    stack[-1].remove(element)  # meshes inside 3dmodel.model: keep memory flat
    except (ET.ParseError, zipfile.BadZipFile, OSError) as exc:
        raise ProjectError(f"{MODEL_FILE} in {file_name} can't be read: {exc}") from exc
    object_list = tuple(object_id for object_id in resources if object_id in transforms)
    return (
        object_list,
        {key: tuple(value) for key, value in components.items()},
        {key: tuple(value) for key, value in transforms.items()},
        saved_by,
    )


def parse_layer_profiles(text: str) -> dict[int, tuple[float, ...]]:
    """Lines "object_id=N|z1;h1;z2;h2;..." where N is the object's 1-based position in Bambu's object list."""
    profiles: dict[int, tuple[float, ...]] = {}
    for line in text.splitlines():
        head, _, values = line.partition("|")
        match = re.fullmatch(r"\s*object_id\s*=\s*(\d+)\s*", head)
        if not match:
            continue
        try:
            numbers = tuple(float(v) for v in values.split(";") if v.strip())
        except ValueError:
            continue
        if len(numbers) >= 4 and len(numbers) % 2 == 0:
            profiles[int(match.group(1))] = numbers
    return profiles


# ---------------------------------------------------------------------------
# Meshes (only for object heights)

_MESH_TAG = re.compile(rb"<(?:[A-Za-z_][\w.\-]*:)?(object|vertex)\b([^>]*)>")
_MESH_ATTRIBUTE = re.compile(rb'\b(id|x|y|z)\s*=\s*"([^"]*)"')


def _z_ranges(archive: zipfile.ZipFile, entry: str, objects: dict[str, list]) -> list[tuple[float, float]]:
    """For each wanted (mesh object id, functional a, b, c, t): the min and max of a*x + b*y + c*z + t
    over that object's vertices. Streams the entry, so huge meshes stay out of memory."""
    found = {object_id: [[float("inf"), float("-inf")] for _ in functionals] for object_id, functionals in objects.items()}
    current = None
    tail = b""
    with archive.open(entry) as stream:
        while True:
            chunk = stream.read(8 << 20)
            data = tail + chunk
            cut = len(data) if not chunk else data.rfind(b">") + 1
            data, tail = data[:cut], data[cut:]
            for match in _MESH_TAG.finditer(data):
                attributes = dict(_MESH_ATTRIBUTE.findall(match.group(2)))
                if match.group(1) == b"object":
                    current = attributes.get(b"id", b"").decode("ascii", errors="replace")
                elif current in objects:
                    try:
                        x, y, z = float(attributes[b"x"]), float(attributes[b"y"]), float(attributes[b"z"])
                    except (KeyError, ValueError):
                        continue
                    for (a, b, c, t), bounds in zip(objects[current], found[current]):
                        value = a * x + b * y + c * z + t
                        if value < bounds[0]:
                            bounds[0] = value
                        if value > bounds[1]:
                            bounds[1] = value
            if not chunk:
                break
    return [(low, high) for bounds in found.values() for low, high in bounds if low <= high]


def _transform(text: str | None) -> tuple[float, ...] | None:
    """A 3MF transform: 12 numbers, m00 m01 m02 m10 m11 m12 m20 m21 m22 m30 m31 m32; identity when absent."""
    if not text:
        return (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0)
    try:
        values = tuple(float(v) for v in text.split())
    except ValueError:
        return None
    return values if len(values) == 12 else None


def _compose(first: tuple[float, ...], then: tuple[float, ...]) -> tuple[float, ...]:
    """The 3MF transform that applies first, then then (row vectors: p * first * then)."""
    a = [first[0:3], first[3:6], first[6:9], first[9:12]]
    b = [then[0:3], then[3:6], then[6:9], then[9:12]]
    rows = [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
    rows.append([sum(a[3][k] * b[k][j] for k in range(3)) + b[3][j] for j in range(3)])
    return tuple(value for row in rows for value in row)


# ---------------------------------------------------------------------------
# Small helpers


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _entries(raw: Any) -> tuple[str, ...]:
    """Per-variant entries: a JSON array in project_settings.config, "8,50,50" in an override."""
    if isinstance(raw, list):
        return tuple(_text(value) for value in raw)
    return tuple(part.strip() for part in _text(raw).split(","))


def _pick(entries: tuple[str, ...], used: tuple[int, ...]) -> tuple[str, ...]:
    if len(entries) == 1:
        return entries  # a single value applies to every nozzle variant
    return tuple(entries[index] for index in used if index < len(entries))


def _text(value: Any) -> str:
    if isinstance(value, list):
        return ",".join(_text(item) for item in value)
    return str(value)


def _int_list(value: Any) -> list[int] | None:
    if isinstance(value, list):
        items = [_as_int(item) for item in value]
    elif isinstance(value, str) and value.strip():
        items = [_as_int(item) for item in re.split(r"[\s,]+", value.strip())]
    else:
        return None
    return items if items and all(item is not None for item in items) else None


def _as_int(value: Any) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
