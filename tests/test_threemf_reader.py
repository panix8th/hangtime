"""The 3MF reader (milestone 2): plates, objects, effective settings with sources, nozzle variants."""

from __future__ import annotations

import re
import warnings
import zipfile

import pytest
from synthetic_3mf import MODEL_SETTINGS_XML, make_project, settings_with

from hangtime import cli
from hangtime.core.threemf import (
    LAYER_HEIGHTS_PROFILE,
    MODEL_SETTINGS,
    PROJECT_SETTINGS,
    ProjectError,
    check_project_archive,
    parse_layer_profiles,
    read_project,
)


@pytest.fixture
def project(tmp_path):
    return read_project(make_project(tmp_path / "Test project.3mf"))


# ---------------------------------------------------------------------------
# Plates and objects


def test_plates_are_sorted_by_number(project):
    assert [plate.number for plate in project.plates] == [1, 2]
    first, second = project.plates
    assert first.object_ids == [5] and second.object_ids == [3]
    assert (first.name, second.name) == ("", "Second")
    assert first.filament_maps == [1, 2, 1]
    assert first.thumbnail == "Metadata/plate_1.png"
    assert second.thumbnail is None  # named in the file, but the picture isn't there
    assert [obj.name for obj in project.plate_objects(first)] == ["Cube"]


def test_an_unknown_plate_is_explained(project):
    with pytest.raises(ProjectError, match=r"has no plate 3 \(its plates: 1, 2\)"):
        project.plate(3)


def test_objects_parts_and_their_overrides(project):
    assert list(project.objects) == [5, 3]  # model_settings.config order
    cube = project.objects[5]
    assert (cube.name, cube.filament, cube.face_count) == ("Cube", 2, 12)
    # name and extruder describe the object, they aren't setting overrides (section 3)
    assert cube.overrides == {"wall_loops": "6", "overhang_2_4_speed": "8,9,10,11"}
    model_part, modifier = cube.parts
    assert (model_part.id, model_part.subtype, model_part.name) == (1, "normal_part", "Cube")
    assert model_part.overrides == {"sparse_infill_density": "40%"}  # matrix and source_file aren't settings
    assert model_part.filament is None
    assert (modifier.subtype, modifier.filament) == ("modifier_part", 3)
    assert cube.filaments() == [2, 3]
    assert project.objects[3].filaments() == [1]


def test_filament_colour(project):
    assert project.filament_colour(2) == "#000000"
    assert project.filament_colour(9) is None


def test_saved_by_and_settings(project):
    assert project.saved_by == "BambuStudio-02.09.02.62"
    assert project.settings["layer_height"] == "0.2"


# ---------------------------------------------------------------------------
# Effective values (section 3: part override, else object override, else project)


def test_effective_value_and_its_source(project):
    plate, cube = project.plate(1), project.objects[5]
    part = cube.parts[0]

    walls = project.effective(plate, cube, "wall_loops")
    assert (walls.source, walls.value, walls.project_raw) == ("object", "6", "2")
    assert project.effective(plate, cube, "wall_loops", part).source == "object"

    layer = project.effective(plate, cube, "layer_height")
    assert (layer.source, layer.value) == ("project", "0.2")

    infill = project.effective(plate, cube, "sparse_infill_density", part)
    assert (infill.source, infill.value, infill.project_raw) == ("part", "40%", "15%")
    assert project.effective(plate, cube, "sparse_infill_density").source == "project"


def test_a_key_the_project_doesnt_know_is_missing(project):
    setting = project.effective(project.plate(1), project.objects[5], "renamed_in_a_future_version")
    assert (setting.source, setting.value, setting.values_in_use) == ("missing", None, ())


# ---------------------------------------------------------------------------
# Per-nozzle-variant settings (section 3)


def test_nozzle_variant_follows_the_plates_filament_maps(project):
    plate = project.plate(1)  # filament_maps "1 2 1"
    variant = project.nozzle_variant(plate, 2)
    # extruder 2 is "Bowden" + "High Flow": entry 3 of print_extruder_variant, whose extruder id is 2
    assert (variant.extruder, variant.name, variant.index, variant.problem) == (2, "Bowden High Flow", 3, "")
    assert project.nozzle_variant(plate, 1).index == 0
    assert project.nozzle_variant(project.plate(2), 3).index == 3  # plate 2 maps filament 3 to extruder 2


def test_per_nozzle_settings_use_the_entry_in_use(project):
    plate, cube = project.plate(1), project.objects[5]

    model_part = project.effective(plate, cube, "overhang_2_4_speed", cube.parts[0])
    assert model_part.source == "object"
    assert model_part.entries == ("8", "9", "10", "11")  # comma-separated in the override
    assert (model_part.used, model_part.value) == ((3,), "11")
    assert model_part.project_values_in_use == ("53",)

    # The whole object also prints with the modifier's filament 3, which plate 1 maps to extruder 1.
    whole = project.effective(plate, cube, "overhang_2_4_speed")
    assert whole.used == (0, 3)
    assert whole.values_in_use == ("8", "11")
    assert whole.value is None  # two different values in use

    tower = project.effective(project.plate(2), project.objects[3], "outer_wall_speed")
    assert tower.source == "project"
    assert tower.entries == ("200", "210", "220", "230")  # a JSON array in project_settings.config
    assert tower.value == "200"


def test_without_plate_filament_maps_the_project_filament_map_counts(tmp_path):
    xml = MODEL_SETTINGS_XML.replace('<metadata key="filament_maps" value="1 2 1"/>', "")
    project = read_project(make_project(tmp_path / "p.3mf", {MODEL_SETTINGS: xml}))
    plate = project.plate(1)
    assert plate.filament_maps is None
    assert project.nozzle_variant(plate, 2).index == 0  # filament_map ["1", "1", "1"]


def test_nozzle_variant_problems_are_explained(tmp_path):
    path = make_project(tmp_path / "p.3mf", {PROJECT_SETTINGS: settings_with(nozzle_volume_type=["Standard", "Turbo"])})
    project = read_project(path)
    plate, cube = project.plate(1), project.objects[5]

    variant = project.nozzle_variant(plate, 2)
    assert (variant.extruder, variant.name, variant.index) == (2, "Bowden Turbo", None)
    assert "isn't in print_extruder_variant" in variant.problem
    assert project.nozzle_variant(plate, 7).problem == "no filament_maps entry for filament 7"

    speed = project.effective(plate, cube, "overhang_2_4_speed", cube.parts[0])
    assert (speed.used, speed.values_in_use, speed.value) == ((), (), None)


# ---------------------------------------------------------------------------
# First-layer area (section 4) and variable layer height profiles (section 3)


def test_first_layer_area_is_matched_by_name(project):
    assert project.first_layer_area(project.plate(1), project.objects[5]) == 80.0  # the smaller of two
    assert project.first_layer_area(project.plate(2), project.objects[3]) is None  # no plate_2.json


def test_profiles_follow_the_object_list_of_3dmodel_model(project):
    tower, cube = project.objects[3], project.objects[5]
    assert project.object_list == (3, 5)
    assert (project.position(tower), project.position(cube)) == (1, 2)

    check = project.layer_profile(cube)
    # 10 x 10 x 30 box, stretched to 20 mm in y by its component, then turned 90 degrees about X:
    # 20 mm tall. The modifier reaches 100 mm but doesn't count.
    assert check.height == pytest.approx(20.0)
    assert (check.position, check.end_z, check.stale) == (2, 20.0005, False)  # within 0.001 mm
    assert project.layer_profile(tower).height == pytest.approx(40.0)


def test_a_profile_that_misses_the_height_is_stale(tmp_path):
    path = make_project(tmp_path / "p.3mf", {LAYER_HEIGHTS_PROFILE: "object_id=2|0.2;0.1;20.002;0.1\n"})
    project = read_project(path)
    assert project.layer_profile(project.objects[5]).stale is True
    assert project.layer_profile(project.objects[3]) is None


def test_broken_profile_lines_are_skipped():
    text = (
        "object_id=1|0.2;0.2;10;0.2\n"
        "object_id=2|0.2;0.2;10\n"  # odd count
        "nonsense\n"
        "object_id=x|1;2;3;4\n"
        "object_id=3|0.2;abc;1;1\r\n"
    )
    assert parse_layer_profiles(text) == {1: (0.2, 0.2, 10.0, 0.2)}


# ---------------------------------------------------------------------------
# Untrusted and broken files (section 7)


def test_reading_leaves_the_file_unchanged(tmp_path):
    path = make_project(tmp_path / "p.3mf")
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    project = read_project(path)
    for obj in project.objects.values():
        project.layer_profile(obj)
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


def test_sliced_gcode_entries_are_listed(tmp_path):
    path = make_project(tmp_path / "p.3mf", {"Metadata/plate_1.gcode": "; G-code", "Metadata/plate_1.gcode.md5": "0"})
    assert read_project(path).gcode_entries == ("Metadata/plate_1.gcode", "Metadata/plate_1.gcode.md5")


def test_an_archive_with_the_same_entry_twice_is_refused(tmp_path):
    path = make_project(tmp_path / "p.3mf")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # zipfile warns about the duplicate name
        with zipfile.ZipFile(path, "a") as archive:
            archive.writestr(MODEL_SETTINGS, b"<config/>")
    with pytest.raises(ProjectError, match="same entry twice"):
        read_project(path)
    with pytest.raises(ProjectError, match="same entry twice"):
        check_project_archive(path)


@pytest.mark.parametrize("name", ["../outside.txt", "/absolute.txt", "C:/drive.txt", "Metadata/../../up.txt"])
def test_entries_with_unsafe_names_are_refused(tmp_path, name):
    path = make_project(tmp_path / "p.3mf", {name: b"x"})
    with pytest.raises(ProjectError, match="unsafe name"):
        read_project(path)


def test_a_project_without_model_settings_is_refused(tmp_path):
    path = make_project(tmp_path / "p.3mf", {MODEL_SETTINGS: None})
    with pytest.raises(ProjectError, match="has no Metadata/model_settings.config"):
        read_project(path)


def test_a_plain_model_export_is_refused(tmp_path):
    path = make_project(tmp_path / "p.3mf", {PROJECT_SETTINGS: None})
    with pytest.raises(ProjectError, match="isn't a Bambu Studio project"):
        read_project(path)


@pytest.mark.parametrize(
    ("entry", "data", "message"),
    [
        (MODEL_SETTINGS, "<config><object id=", "isn't valid XML"),
        (PROJECT_SETTINGS, "{not json", "can't be read"),
        (PROJECT_SETTINGS, "[1, 2]", "doesn't hold settings"),
        ("3D/3dmodel.model", "<model", "can't be read"),
    ],
)
def test_broken_entries_are_explained(tmp_path, entry, data, message):
    path = make_project(tmp_path / "p.3mf", {entry: data})
    with pytest.raises(ProjectError, match=message):
        read_project(path)


# ---------------------------------------------------------------------------
# python -m hangtime.cli info


def test_cli_info_shows_plates_nozzles_and_sources(tmp_path, capsys):
    path = make_project(tmp_path / "Test project.3mf")
    assert cli.main(["info", str(path), "--key", "renamed_in_a_future_version"]) == 0
    out = capsys.readouterr().out
    assert 'Plate 1: "Cube" (object 5); filaments 2 #000000, 3 #FF0000; Metadata/plate_1.png' in out
    assert 'Plate 2 "Second": "Tower" (object 3); filament 1 #FFFFFF; no picture' in out
    assert "#000000 on extruder 2 (Bowden High Flow), entry 3 of per-nozzle settings" in out
    assert "#FF0000 on extruder 1 (Direct Drive Standard), entry 0 of per-nozzle settings" in out
    assert "80.00 mm² touch the plate (Metadata/plate_1.json)" in out
    assert "ends at the object's height (20.00 mm), so Bambu uses it" in out
    assert re.search(r"wall_loops +6 +object +2\n", out)
    assert re.search(r"overhang_2_4_speed +8 / 11 +object +50 / 53 +8,9,10,11\n", out)
    assert re.search(r"layer_height +0\.2 +project\n", out)
    assert re.search(r"renamed_in_a_future_version +- +not in this project\n", out)
    assert re.search(r"sparse_infill_density +40% +part +15% \(project\)\n", out)


def test_cli_info_all_cuts_long_values_short(tmp_path, capsys):
    path = make_project(tmp_path / "p.3mf")
    assert cli.main(["info", str(path), "--plate", "2", "--all"]) == 0
    out = capsys.readouterr().out
    assert 'Object 3 "Tower"' in out and 'Object 5 "Cube"' not in out
    assert re.search(r"machine_start_gcode +G28\\nG1 Z5 ; a long multi-line value\.\.\. +project\n", out)


def test_cli_info_explains_bad_input(tmp_path, capsys):
    path = make_project(tmp_path / "p.3mf")
    assert cli.main(["info", str(path), "--plate", "3"]) == 2
    assert "has no plate 3" in capsys.readouterr().err
    assert cli.main(["info", str(tmp_path / "missing.3mf")]) == 2
    assert "File not found" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# The test file (section 7). Needs tests/fixtures/, which only exists on Agit's PC.


@pytest.mark.bambu
def test_plates_of_the_test_file(my_melody):
    project = read_project(my_melody)
    assert [(plate.number, plate.object_ids) for plate in project.plates] == [(1, [2]), (2, [6]), (3, [8]), (4, [4])]
    names = {plate.number: [obj.name for obj in project.plate_objects(plate)] for plate in project.plates}
    assert names == {1: ["Modelo 2"], 2: ["Modelo 1_2"], 3: ["Modelo 1_3"], 4: ["Modelo 1_1"]}


@pytest.mark.bambu
def test_plate_1_filament_and_nozzle_variant_of_the_test_file(my_melody):
    project = read_project(my_melody)
    plate, head = project.plate(1), project.objects[2]
    assert head.filament == 4
    assert project.filament_colour(4) == "#EC008C"
    assert plate.metadata["filament_maps"] == "1 1 1 1"
    variant = project.nozzle_variant(plate, 4)
    assert (variant.extruder, variant.name, variant.index) == (1, "Direct Drive Standard", 0)


@pytest.mark.bambu
def test_object_2_overrides_of_the_test_file(my_melody):
    project = read_project(my_melody)
    plate, head = project.plate(1), project.objects[2]
    expected = {
        "wall_loops": "5",
        "top_shell_layers": "7",
        "brim_width": "70",
        "enable_support": "1",
        "support_base_pattern_spacing": "0.5",
        "support_interface_top_layers": "5",
        "support_interface_spacing": "0.22",
        "support_interface_pattern": "concentric",
        "overhang_2_4_speed": "8,50,50,50,50,50",
        "overhang_3_4_speed": "6,20,20,30,20,20",
        "overhang_4_4_speed": "4,10,10,10,10,10",
        "overhang_totally_speed": "2,10,10,10,10,10",
    }
    assert {key: head.overrides.get(key) for key in expected} == expected
    for key in expected:
        assert project.effective(plate, head, key).source == "object", key
    in_use = {key: project.effective(plate, head, key).value for key in expected if key.startswith("overhang_")}
    assert in_use == {
        "overhang_2_4_speed": "8",
        "overhang_3_4_speed": "6",
        "overhang_4_4_speed": "4",
        "overhang_totally_speed": "2",
    }


@pytest.mark.bambu
def test_project_values_and_first_layer_area_of_the_test_file(my_melody):
    project = read_project(my_melody)
    plate, head = project.plate(1), project.objects[2]
    expected = {"layer_height": "0.18", "wall_loops": "3", "sparse_infill_density": "10%"}
    assert {key: project.settings[key] for key in expected} == expected
    assert project.effective(plate, head, "layer_height").source == "project"
    assert project.first_layer_area(plate, head) == pytest.approx(3.26, abs=0.005)


@pytest.mark.bambu
def test_every_layer_height_profile_of_the_test_file_is_stale(my_melody):
    project = read_project(my_melody)
    head = project.objects[2]
    check = project.layer_profile(head)
    assert check.position == 1
    assert check.height == pytest.approx(118.31, abs=0.005)  # section 3: the head is 118.31 mm tall
    ends = sorted(round(values[-2], 2) for values in project.layer_profiles.values())
    assert ends == [17.19, 29.79, 56.34, 134.99]
    assert all(project.layer_profile(obj).stale for obj in project.objects.values())
