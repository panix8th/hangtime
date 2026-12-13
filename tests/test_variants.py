"""The variant writer and its checks (section 3), and fit-safe mode in the writer (section 4)."""

from __future__ import annotations

import zipfile

import pytest
from synthetic_3mf import MODEL_SETTINGS_XML, make_project

from hangtime.core import variants
from hangtime.core.rules import analyze
from hangtime.core.threemf import MODEL_SETTINGS, read_project
from hangtime.core.variants import (
    Edit,
    FitSafeError,
    VariantError,
    _RawChange,
    check_model_settings,
    write_variant,
)


def _entries(path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as archive:
        return {info.filename: archive.read(info) for info in archive.infolist()}


def _no_leftovers(folder) -> bool:
    return not list(folder.glob("*.partial"))


@pytest.fixture
def project(tmp_path):
    return read_project(make_project(tmp_path / "input.3mf"))


# ---------------------------------------------------------------------------
# Writing


def test_replace_insert_and_delete_touch_only_their_lines(project, tmp_path):
    edits = [
        Edit(5, "wall_loops", "4"),  # replace
        Edit(5, "top_shell_layers", "5"),  # insert before the first <part
        Edit(5, "overhang_2_4_speed", None),  # delete: the project value applies again
    ]
    written = write_variant(project, 1, edits, tmp_path / "V1.3mf")

    expected = MODEL_SETTINGS_XML.replace(
        '    <metadata key="wall_loops" value="6"/>\n'
        '    <metadata key="overhang_2_4_speed" value="8,9,10,11"/>\n'
        '    <metadata face_count="12"/>\n'
        '    <part id="1"',
        '    <metadata key="wall_loops" value="4"/>\n'
        '    <metadata face_count="12"/>\n'
        '    <metadata key="top_shell_layers" value="5"/>\n'
        '    <part id="1"',
    )
    before, after = _entries(project.path), _entries(written.path)
    assert after[MODEL_SETTINGS] == expected.encode()
    assert list(after) == list(before)  # same entries, same order
    assert {name: data for name, data in after.items() if name != MODEL_SETTINGS} == {
        name: data for name, data in before.items() if name != MODEL_SETTINGS
    }
    with zipfile.ZipFile(written.path) as archive:
        assert {info.compress_type for info in archive.infolist()} == {zipfile.ZIP_DEFLATED}

    assert [(c.key, c.before, c.after) for c in written.changes] == [
        ("wall_loops", '    <metadata key="wall_loops" value="6"/>', '    <metadata key="wall_loops" value="4"/>'),
        ("top_shell_layers", None, '    <metadata key="top_shell_layers" value="5"/>'),
        ("overhang_2_4_speed", '    <metadata key="overhang_2_4_speed" value="8,9,10,11"/>', None),
    ]
    assert written.dropped_entries == ()
    cube = read_project(written.path).objects[5]
    assert cube.overrides == {"wall_loops": "4", "top_shell_layers": "5"}


def test_a_per_nozzle_value_is_written_to_every_entry(project, tmp_path):
    written = write_variant(project, 1, [Edit(5, "overhang_2_4_speed", "30")], tmp_path / "V1.3mf")
    assert written.changes[0].after.strip() == '<metadata key="overhang_2_4_speed" value="30,30,30,30"/>'
    assert written.changes[0].value == "30,30,30,30"


def test_crlf_files_keep_their_line_ends(tmp_path):
    crlf = MODEL_SETTINGS_XML.replace("\n", "\r\n")
    project = read_project(make_project(tmp_path / "input.3mf", {MODEL_SETTINGS: crlf}))
    written = write_variant(project, 1, [Edit(5, "top_shell_layers", "5")], tmp_path / "V1.3mf")
    expected = crlf.replace('    <part id="1"', '    <metadata key="top_shell_layers" value="5"/>\r\n    <part id="1"')
    assert _entries(written.path)[MODEL_SETTINGS] == expected.encode()


def test_baseline_copy_is_identical_and_leaves_out_gcode(tmp_path):
    source = make_project(
        tmp_path / "input.3mf", {"Metadata/plate_1.gcode": "; G-code", "Metadata/plate_1.gcode.md5": "0123"}
    )
    project = read_project(source)
    written = write_variant(project, 1, [], tmp_path / "V0.3mf")
    assert written.changes == ()
    assert written.dropped_entries == ("Metadata/plate_1.gcode", "Metadata/plate_1.gcode.md5")
    before = _entries(source)
    del before["Metadata/plate_1.gcode"], before["Metadata/plate_1.gcode.md5"]
    assert _entries(written.path) == before


def test_values_are_escaped_for_xml(project, tmp_path):
    written = write_variant(project, 1, [Edit(5, "support_style", 'a<b>&"c"')], tmp_path / "V1.3mf")
    assert 'value="a&lt;b&gt;&amp;&quot;c&quot;"' in written.changes[0].after
    assert read_project(written.path).objects[5].overrides["support_style"] == 'a<b>&"c"'


# ---------------------------------------------------------------------------
# Fit-safe mode (section 4): the writer itself refuses


@pytest.mark.parametrize("key", ["layer_height", "xy_hole_compensation"])
def test_fit_safe_mode_refuses_locked_keys(project, tmp_path, key):
    target = tmp_path / "V1.3mf"
    with pytest.raises(FitSafeError, match=key):
        write_variant(project, 1, [Edit(5, key, "0.3")], target, fit_safe=True)
    assert not target.exists() and _no_leftovers(tmp_path)
    write_variant(project, 1, [Edit(5, key, "0.3")], target, fit_safe=False)  # allowed with fit-safe mode off
    assert target.exists()


def test_fit_safe_mode_refuses_options_it_doesnt_allow(project, tmp_path):
    with pytest.raises(FitSafeError):
        write_variant(project, 1, [Edit(5, "overhang_2_4_speed", None, fit_safe=False)], tmp_path / "V1.3mf")


def test_every_fit_safe_key_is_refused(project, tmp_path):
    for key in sorted(variants.FIT_SAFE_LOCKED_KEYS):
        with pytest.raises(FitSafeError):
            write_variant(project, 1, [Edit(5, key, "1")], tmp_path / f"{key}.3mf", fit_safe=True)
    assert [path.name for path in tmp_path.iterdir()] == ["input.3mf"]


# ---------------------------------------------------------------------------
# Refusals


@pytest.mark.parametrize(
    ("edits", "message"),
    [
        ([Edit(3, "wall_loops", "3")], "isn't on plate 1"),
        ([Edit(5, "extruder", "1")], "isn't a setting"),
        ([Edit(5, "name", "Renamed")], "isn't a setting"),
        ([Edit(5, "wall_loops", "4"), Edit(5, "wall_loops", "3")], "Two changes"),
        ([Edit(5, "top_shell_layers", None)], "no override of top_shell_layers"),
        ([Edit(5, "wall_loops", "6")], "already has wall_loops = 6"),
        ([Edit(5, "wall_loops", "4\n")], "isn't a valid value"),
        ([Edit(5, "Wall Loops", "4")], "isn't a setting"),
    ],
)
def test_bad_edits_are_refused(project, tmp_path, edits, message):
    target = tmp_path / "V1.3mf"
    with pytest.raises(VariantError, match=message):
        write_variant(project, 1, edits, target, fit_safe=False)
    assert not target.exists() and _no_leftovers(tmp_path)


def test_an_existing_file_is_never_overwritten(project, tmp_path):
    target = tmp_path / "V1.3mf"
    target.write_bytes(b"mine")
    with pytest.raises(VariantError, match="already exists"):
        write_variant(project, 1, [], target)
    assert target.read_bytes() == b"mine"


def test_the_input_file_is_never_modified(project, tmp_path):
    before = (project.path.read_bytes(), project.path.stat().st_mtime_ns)
    write_variant(project, 1, [Edit(5, "wall_loops", "4")], tmp_path / "V1.3mf")
    assert (project.path.read_bytes(), project.path.stat().st_mtime_ns) == before


# ---------------------------------------------------------------------------
# The check after writing: abort on any mismatch


def test_an_unintended_change_aborts_the_write(project, tmp_path, monkeypatch):
    real = variants.edit_model_settings

    def sloppy(data, edits, settings):
        new, changes = real(data, edits, settings)
        return new.replace(b'value="Tower"', b'value="Tower 2"'), changes  # one line too many

    monkeypatch.setattr(variants, "edit_model_settings", sloppy)
    target = tmp_path / "V1.3mf"
    with pytest.raises(VariantError, match="more than the intended lines"):
        write_variant(project, 1, [Edit(5, "wall_loops", "4")], target)
    assert not target.exists() and _no_leftovers(tmp_path)


def test_broken_xml_aborts_the_write(project, tmp_path, monkeypatch):
    monkeypatch.setattr(variants, "edit_model_settings", lambda data, edits, settings: (data + b"<oops", []))
    with pytest.raises(VariantError, match="isn't valid XML"):
        write_variant(project, 1, [], tmp_path / "V1.3mf")
    assert _no_leftovers(tmp_path)


def test_a_change_in_the_wrong_object_is_caught():
    old = MODEL_SETTINGS_XML.encode()
    before = b'    <metadata key="wall_loops" value="6"/>\n'
    after = b'    <metadata key="wall_loops" value="4"/>\n'
    new = old.replace(before, after)
    check_model_settings(old, new, [_RawChange(5, "wall_loops", before, after, "4")])  # right object: fine
    with pytest.raises(VariantError, match="isn't as intended"):
        check_model_settings(old, new, [_RawChange(3, "wall_loops", before, after, "4")])


def test_a_damaged_copy_of_another_entry_is_caught(project, tmp_path, monkeypatch):
    real_open = zipfile.ZipFile.open

    def corrupting_open(self, name, mode="r", *args, **kwargs):
        handle = real_open(self, name, mode, *args, **kwargs)
        target = getattr(name, "filename", name)
        if mode == "w" and target == "3D/Objects/object_2.model":
            original_write = handle.write
            handle.write = lambda data: original_write(data.replace(b"40", b"41"))
        return handle

    monkeypatch.setattr(zipfile.ZipFile, "open", corrupting_open)
    with pytest.raises(VariantError, match="object_2.model .*differs from the input"):
        write_variant(project, 1, [], tmp_path / "V0.3mf")
    assert _no_leftovers(tmp_path)


# ---------------------------------------------------------------------------
# The test file (section 7)


@pytest.mark.bambu
def test_variant_with_rules_1a_2_3_4_on_the_test_file(my_melody, tmp_path):
    project = read_project(my_melody)
    analysis = analyze(project, project.plate(1), fit_safe=True)
    edits = [edit for s in analysis.suggestions if s.id in ("1A", "2A", "3", "4A") for edit in s.edits()]
    written = write_variant(project, 1, edits, tmp_path / "variant.3mf", fit_safe=True)

    assert {(c.object_id, c.key, c.after.strip()) for c in written.changes} == {
        (2, "overhang_2_4_speed", '<metadata key="overhang_2_4_speed" value="30,30,30,30,30,30"/>'),
        (2, "overhang_3_4_speed", '<metadata key="overhang_3_4_speed" value="20,20,20,20,20,20"/>'),
        (2, "overhang_4_4_speed", '<metadata key="overhang_4_4_speed" value="10,10,10,10,10,10"/>'),
        (2, "overhang_totally_speed", '<metadata key="overhang_totally_speed" value="10,10,10,10,10,10"/>'),
        (2, "support_base_pattern_spacing", '<metadata key="support_base_pattern_spacing" value="1.5"/>'),
        (2, "support_interface_top_layers", '<metadata key="support_interface_top_layers" value="3"/>'),
        (2, "wall_loops", '<metadata key="wall_loops" value="4"/>'),
    }
    with zipfile.ZipFile(my_melody) as before, zipfile.ZipFile(written.path) as after:
        assert after.namelist() == before.namelist()
        for name in before.namelist():
            if name != MODEL_SETTINGS:
                assert after.read(name) == before.read(name), name
        old, new = before.read(MODEL_SETTINGS).splitlines(), after.read(MODEL_SETTINGS).splitlines()
    assert len(new) == len(old)
    assert sum(1 for a, b in zip(old, new) if a != b) == 7


@pytest.mark.bambu
def test_the_reference_file_changes_only_the_first_overhang_entries(my_melody, my_melody_faster):
    with zipfile.ZipFile(my_melody) as original, zipfile.ZipFile(my_melody_faster) as reference:
        old, new = original.read(MODEL_SETTINGS).splitlines(), reference.read(MODEL_SETTINGS).splitlines()
    assert len(new) == len(old)
    changed = {(a.strip().decode(), b.strip().decode()) for a, b in zip(old, new) if a != b}
    line = '<metadata key="{}" value="{}"/>'.format
    assert changed == {
        (line("overhang_2_4_speed", "8,50,50,50,50,50"), line("overhang_2_4_speed", "30,50,50,50,50,50")),
        (line("overhang_3_4_speed", "6,20,20,30,20,20"), line("overhang_3_4_speed", "20,20,20,30,20,20")),
        (line("overhang_4_4_speed", "4,10,10,10,10,10"), line("overhang_4_4_speed", "10,10,10,10,10,10")),
        (line("overhang_totally_speed", "2,10,10,10,10,10"), line("overhang_totally_speed", "10,10,10,10,10,10")),
        (line("support_base_pattern_spacing", "0.5"), line("support_base_pattern_spacing", "1.5")),
        (line("support_interface_top_layers", "5"), line("support_interface_top_layers", "3")),
        (line("wall_loops", "5"), line("wall_loops", "4")),
    }
