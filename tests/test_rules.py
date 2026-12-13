"""The rules of section 4: when they fire, what they propose, fit-safe locks, and the variant plans."""

from __future__ import annotations

import json
import re

import pytest
from synthetic_3mf import RULE_SETTINGS, SETTINGS, make_project, model_settings_with

from hangtime import cli
from hangtime.core.rules import RULES, analyze, check_rule_table, variant_plans
from hangtime.core.threemf import MODEL_SETTINGS, PROJECT_SETTINGS, read_project

# Cube overrides that make every rule fire (the project values in RULE_SETTINGS don't).
EVERYTHING_SLOW = {
    "overhang_2_4_speed": "8,8,8,8",
    "overhang_3_4_speed": "5,5,5,5",
    "overhang_4_4_speed": "4,4,4,4",
    "overhang_totally_speed": "2,2,2,2",
    "support_base_pattern_spacing": "0.5",
    "support_interface_top_layers": "5",
    "wall_loops": "6",
    "top_shell_layers": "8",
    "sparse_infill_density": "25%",
    "ironing_type": "top",
    "brim_width": "20",
    "inner_wall_speed": "100,100,100,100",
    "support_speed": "150,150,150,150",
    "outer_wall_speed": "50,50,50,50",
    "layer_height": "0.12",
}
LARGE_AREA = json.dumps({"bbox_objects": [{"area": 150.0, "id": 1, "name": "Cube"}]})


def _project(tmp_path, overrides=None, *, settings=None, changes=None):
    entries = {
        PROJECT_SETTINGS: json.dumps(settings if settings is not None else {**SETTINGS, **RULE_SETTINGS}),
        MODEL_SETTINGS: model_settings_with(overrides or {}),
        **(changes or {}),
    }
    return read_project(make_project(tmp_path / "Rules test.3mf", entries))


def _ids(analysis, *, ticked=None, locked=None):
    return [
        s.id
        for s in analysis.suggestions
        if (ticked is None or s.ticked == ticked) and (locked is None or bool(s.locked) == locked)
    ]


def test_the_rule_table_is_consistent():
    check_rule_table()
    assert [rule.id for rule in RULES] == list(range(1, 12))
    assert all(rule.reason.endswith(".") and rule.title for rule in RULES)


def test_no_rule_fires_on_fine_settings(tmp_path):
    project = _project(tmp_path)
    analysis = analyze(project, project.plate(1))
    assert analysis.suggestions == [] and analysis.skipped == []


def test_every_rule_fires_on_slow_settings(tmp_path):
    project = _project(tmp_path, EVERYTHING_SLOW, changes={"Metadata/plate_1.json": LARGE_AREA})
    analysis = analyze(project, project.plate(1), fit_safe=False)
    assert _ids(analysis) == ["1A", "1B", "2A", "2B", "3", "4A", "4B", "5", "6", "7", "8", "9", "10", "11"]
    assert _ids(analysis, ticked=True) == ["1A", "2A", "3", "4A", "5", "8", "9", "10", "11"]
    assert _ids(analysis, locked=True) == []

    proposals = {s.id: s.changes[5] for s in analysis.suggestions}
    assert proposals["1A"] == {
        "overhang_2_4_speed": "30",
        "overhang_3_4_speed": "20",
        "overhang_4_4_speed": "10",
        "overhang_totally_speed": "10",
    }
    assert proposals["1B"] == dict.fromkeys(proposals["1A"])  # delete the overrides
    assert proposals["2A"] == {"support_base_pattern_spacing": "1.5"}
    assert proposals["2B"] == {"support_base_pattern_spacing": "2.5"}
    assert proposals["4B"] == {"wall_loops": "3"}
    assert proposals["8"] == {"brim_width": "10"}
    assert proposals["9"] == {"inner_wall_speed": None}  # support_speed isn't slowed
    assert proposals["10"] == {"outer_wall_speed": None}
    assert proposals["11"] == {"layer_height": "0.2"}


def test_fit_safe_mode_locks_options_that_can_change_the_fit(tmp_path):
    project = _project(tmp_path, EVERYTHING_SLOW, changes={"Metadata/plate_1.json": LARGE_AREA})
    analysis = analyze(project, project.plate(1), fit_safe=True)
    assert _ids(analysis, locked=True) == ["1B", "10", "11"]
    assert _ids(analysis, ticked=True) == ["1A", "2A", "3", "4A", "5", "8", "9"]
    assert "option A only" in analysis.find("1B").locked
    with pytest.raises(ValueError, match="locked"):
        analysis.tick("11")


def test_a_small_or_unknown_first_layer_area_keeps_rule_8_and_2b_off(tmp_path):
    for changes in ({}, {"Metadata/plate_1.json": None}):  # 80 mm² in the test project, then no plate_1.json
        project = _project(tmp_path, EVERYTHING_SLOW, changes=changes)
        ids = _ids(analyze(project, project.plate(1)))
        assert "2A" in ids and "2B" not in ids and "8" not in ids


def test_conditions_use_the_entries_in_use(tmp_path):
    # Plate 1 prints the cube's model part on entry 3 and its modifier's filament on entry 0.
    in_use = _project(tmp_path, {"overhang_2_4_speed": "50,50,50,8"})
    assert "1A" in _ids(analyze(in_use, in_use.plate(1)))
    not_in_use = _project(tmp_path, {"overhang_2_4_speed": "50,8,8,50"})
    assert _ids(analyze(not_in_use, not_in_use.plate(1))) == []


def test_overhang_floors_only_raise_what_is_below_them(tmp_path):
    project = _project(tmp_path, {"overhang_2_4_speed": "8,8,8,8", "overhang_3_4_speed": "40,40,40,40"})
    suggestion = analyze(project, project.plate(1)).find("1A")
    assert suggestion.changes[5] == {"overhang_2_4_speed": "30"}  # 40 mm/s isn't slowed down to 20
    project = _project(tmp_path, {"overhang_2_4_speed": "8,8,8,8"}, settings={**SETTINGS, **RULE_SETTINGS, "enable_overhang_speed": ["0"] * 4})
    assert "1A" not in _ids(analyze(project, project.plate(1)))  # overhang speeds are off


def test_supports_off_keeps_support_rules_quiet(tmp_path):
    settings = {**SETTINGS, **RULE_SETTINGS, "enable_support": "0"}
    project = _project(tmp_path, EVERYTHING_SLOW, settings=settings)
    ids = _ids(analyze(project, project.plate(1)))
    assert not {"2A", "2B", "3"} & set(ids)


def test_rules_whose_settings_are_missing_are_skipped_and_listed(tmp_path):
    settings = {key: value for key, value in {**SETTINGS, **RULE_SETTINGS}.items() if key != "ironing_type"}
    project = _project(tmp_path, {"wall_loops": "6"}, settings=settings)
    analysis = analyze(project, project.plate(1))
    assert [(s.rule.id, s.missing) for s in analysis.skipped] == [(7, ("ironing_type",))]
    assert _ids(analysis) == ["4A", "4B"]


def test_ticking_one_option_unticks_the_others_of_its_rule(tmp_path):
    project = _project(tmp_path, {"wall_loops": "6", "top_shell_layers": "8"})
    analysis = analyze(project, project.plate(1))
    analysis.tick("4b")
    assert _ids(analysis, ticked=True) == ["4B", "5"]
    analysis.untick("5")
    assert _ids(analysis, ticked=True) == ["4B"]
    with pytest.raises(KeyError, match="No suggestion 7"):
        analysis.tick("7")


def test_variant_plans_follow_section_5(tmp_path):
    project = _project(tmp_path, {"wall_loops": "6", "top_shell_layers": "8"})
    analysis = analyze(project, project.plate(1))
    plans = variant_plans(analysis)
    assert [(plan.name, len(plan.edits)) for plan in plans] == [("V0", 0), ("V1", 1), ("V2", 1), ("Vall", 2)]
    assert plans[1].description == "4A Wall loops: 4"
    analysis.untick("5")
    assert [plan.name for plan in variant_plans(analysis)] == ["V0", "V1"]  # Vall would equal V1


def test_unticked_objects_are_left_out(tmp_path):
    project = _project(tmp_path, {"wall_loops": "6"})
    analysis = analyze(project, project.plate(1))
    suggestion = analysis.find("4A")
    suggestion.excluded.add(5)
    assert suggestion.edits() == [] and analysis.ticked == []


def test_info_items(tmp_path):
    stale = "object_id=2|0.2;0.1;25;0.1\n"  # the cube is 20 mm tall
    project = _project(tmp_path, changes={"Metadata/layer_heights_profile.txt": stale})
    topics = {item.topic: item.text for item in analyze(project, project.plate(1)).info}
    assert "ends at 25.00 mm, but the object is 20.00 mm tall" in topics["Layer height profile"]
    assert topics["Part settings"] == '"Cube", part "Cube": sparse_infill_density 40%.'
    assert topics["Multi-color"].startswith("2 filaments on this plate")


def test_cli_analyze(tmp_path, capsys):
    path = make_project(
        tmp_path / "p.3mf",
        {
            PROJECT_SETTINGS: json.dumps({**SETTINGS, **RULE_SETTINGS}),
            MODEL_SETTINGS: model_settings_with({"wall_loops": "6", "layer_height": "0.12"}),
        },
    )
    assert cli.main(["analyze", str(path)]) == 0
    out = capsys.readouterr().out
    assert "Fit-safe mode on" in out
    assert re.search(r"\[x\] 4A +Wall loops: 4 +\(Time\)", out)
    assert re.search(r"\[ \] 4B +Wall loops: 3 +\(Time, Strength\)", out)
    assert re.search(r"\[-\] 11 +Layer height: 0\.20 mm", out)
    assert '"Cube": wall_loops 6 (object) -> 4' in out
    assert "Locked. Fit-safe mode is on" in out


# ---------------------------------------------------------------------------
# The test file (section 7): plate 1 with fit-safe mode on


@pytest.mark.bambu
def test_rules_on_plate_1_of_the_test_file(my_melody):
    project = read_project(my_melody)
    analysis = analyze(project, project.plate(1), fit_safe=True)
    fired = {s.rule.id for s in analysis.suggestions}
    assert fired == {1, 2, 3, 4, 5}  # 8 (brim) and 11 (layer height) don't fire
    assert _ids(analysis, locked=False) == ["1A", "2A", "3", "4A", "4B"] + ["5"]  # 1: option A only
    assert _ids(analysis, locked=True) == ["1B"]
    assert analysis.find("2A").changes == {2: {"support_base_pattern_spacing": "1.5"}}  # 1.5 mm only: area is small
    assert _ids(analysis, ticked=True) == ["1A", "2A", "3", "4A", "5"]
    assert analysis.skipped == []
    assert any(item.topic == "Layer height profile" for item in analysis.info)
