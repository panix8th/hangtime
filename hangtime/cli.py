r"""Hangtime's command line, for development and troubleshooting (no window).

    python -m hangtime.cli info "<project>.3mf" [--plate N] [--key KEY] [--all]
    python -m hangtime.cli slice "<project>.3mf" [--plate N]

`info` lists a project's plates and shows, for each object on one plate, the
filament and nozzle it prints with and the effective value of its settings,
with where each value comes from. `slice` slices one plate of an unchanged
project with your installed Bambu Studio and prints the print time, the
filament weight and the time per feature, so they can be compared with what
the Bambu Studio GUI shows. The file you name is never modified: `info` only
reads it, and `slice` works on a copy inside a new job folder.
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
from pathlib import Path

from . import __version__
from .core import bambu_cli, threemf
from .core.config import load_config
from .core.formatting import format_dhms, format_grams, format_hm
from .core.jobs import start_job

PROGRESS_EVERY_S = 30

# The settings the rules in section 4 of the build prompt look at. `info` shows them for every
# object, overridden or not. Milestone 3 takes them from the rules table in rules.py instead.
RULE_KEYS = (
    "layer_height",
    "wall_loops",
    "top_shell_layers",
    "top_shell_thickness",
    "sparse_infill_density",
    "ironing_type",
    "brim_width",
    "enable_support",
    "support_base_pattern_spacing",
    "support_interface_top_layers",
    "enable_overhang_speed",
    "overhang_2_4_speed",
    "overhang_3_4_speed",
    "overhang_4_4_speed",
    "overhang_totally_speed",
    "outer_wall_speed",
    "inner_wall_speed",
    "sparse_infill_speed",
    "internal_solid_infill_speed",
    "support_speed",
)
VALUE_WIDTH = 40  # longer values (G-code snippets, long lists) are cut short in tables


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    args = _parser().parse_args(argv)
    return args.func(args)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m hangtime.cli", description="Hangtime's command line.")
    parser.add_argument("--version", action="version", version=f"Hangtime {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    info_cmd = commands.add_parser(
        "info", help="show a project's plates, objects and effective settings (only reads the file)"
    )
    info_cmd.add_argument("project", type=Path, help="a Bambu Studio project .3mf")
    info_cmd.add_argument("--plate", type=int, default=1, help="the plate to show in detail, starting at 1 (default: 1)")
    info_cmd.add_argument(
        "--key", action="append", default=[], metavar="KEY", help="also show this setting; repeat for more"
    )
    info_cmd.add_argument(
        "--all", action="store_true", help="show every setting, not only overrides and the settings the rules use"
    )
    info_cmd.set_defaults(func=cmd_info)

    slice_cmd = commands.add_parser("slice", help="slice one plate of an unchanged project and print the results")
    slice_cmd.add_argument("project", type=Path, help="a Bambu Studio project .3mf")
    slice_cmd.add_argument("--plate", type=int, default=1, help="plate number, starting at 1 (default: 1)")
    slice_cmd.add_argument("--exe", type=Path, help="the bambu-studio.exe to use instead of the detected one")
    slice_cmd.add_argument(
        "--timeout", type=float, metavar="MINUTES", help="stop the slice after this many minutes (default: 20)"
    )
    slice_cmd.add_argument(
        "--jobs-dir", type=Path, help=r"where to create the job folder (default: %%LOCALAPPDATA%%\Hangtime\jobs)"
    )
    slice_cmd.add_argument("--keep-files", action="store_true", help="keep plate_N.gcode in the run folder")
    slice_cmd.add_argument(
        "--allow-newer-file",
        action="store_true",
        help="slice a project saved by a newer Bambu Studio (only after error -24)",
    )
    slice_cmd.set_defaults(func=cmd_slice)
    return parser


def cmd_info(args: argparse.Namespace) -> int:
    path: Path = args.project
    if not path.is_file():
        return _fail(f"File not found: {path}")
    try:
        project = threemf.read_project(path)
        plate = project.plate(args.plate)
    except threemf.ProjectError as exc:
        return _fail(str(exc))

    _print_rows(
        [
            ("Project", str(path)),
            ("Saved by", project.saved_by or "unknown"),
            ("Printer", _value_text(project.settings.get("printer_settings_id", "unknown"))),
            ("Process", _value_text(project.settings.get("print_settings_id", "unknown"))),
        ]
    )
    if project.gcode_entries:
        print(f"\nThe file holds sliced G-code ({', '.join(project.gcode_entries)}); Hangtime's test copies leave it out.")

    print(f"\nPlates ({len(project.plates)})")
    for item in project.plates:
        print(f"  {_plate_line(project, item)}")

    objects = project.plate_objects(plate)
    print(f"\nPlate {plate.number} in detail: {_count(len(objects), 'object')}")
    for obj in objects:
        _print_object(project, plate, obj, args.key, args.all)
    return 0


def _plate_line(project: threemf.Project, plate: threemf.Plate) -> str:
    objects = project.plate_objects(plate)
    title = f"Plate {plate.number}" + (f' "{plate.name}"' if plate.name else "")
    pieces = [f"{title}: " + (", ".join(f'"{obj.name}" (object {obj.id})' for obj in objects) or "no objects")]
    filaments = sorted({number for obj in objects for number in obj.filaments()})
    if filaments:
        colours = ", ".join(f"{number} {project.filament_colour(number) or '(colour unknown)'}" for number in filaments)
        pieces.append(("filament " if len(filaments) == 1 else "filaments ") + colours)
    pieces.append(plate.thumbnail or "no picture")
    return "; ".join(pieces)


def _print_object(
    project: threemf.Project, plate: threemf.Plate, obj: threemf.ModelObject, extra_keys: list[str], show_all: bool
) -> None:
    faces = f"{obj.face_count:,} faces, " if obj.face_count is not None else ""
    print(f'\n  Object {obj.id} "{obj.name}" ({faces}{_count(len(obj.parts), "part")})')

    rows = []
    for variant in project.nozzle_variants(plate, obj):
        colour = project.filament_colour(variant.filament) or "colour unknown"
        if variant.index is None:
            nozzle = f"nozzle unknown: {variant.problem}"
        else:
            nozzle = f"extruder {variant.extruder} ({variant.name}), entry {variant.index} of per-nozzle settings"
        rows.append((f"Filament {variant.filament}", f"{colour} on {nozzle}"))

    area = project.first_layer_area(plate, obj)
    if area is None:
        rows.append(("First layer", f"area unknown (no Metadata/plate_{plate.number}.json entry), treated as small"))
    else:
        rows.append(("First layer", f"{area:.2f} mm² touch the plate (Metadata/plate_{plate.number}.json)"))

    # Section 3: Bambu ignores a profile that doesn't end at the object's height. Info only.
    check = project.layer_profile(obj)
    if check is None:
        profile = "no variable layer height profile"
    elif check.stale is None:
        profile = f"profile {check.position} ends at {check.end_z:.2f} mm; the object's height couldn't be measured"
    elif check.stale:
        profile = (
            f"profile {check.position} ends at {check.end_z:.2f} mm, but the object is {check.height:.2f} mm tall: "
            "Bambu ignores the profile (info only)"
        )
    else:
        profile = f"profile {check.position} ends at the object's height ({check.height:.2f} mm), so Bambu uses it"
    rows.append(("Layer heights", profile))

    for part in obj.parts:
        overrides = part.overrides
        detail = _count(len(overrides), "part override") if overrides else "no part overrides"
        rows.append((f"Part {part.id}", f'"{part.name}" ({part.subtype}), {detail}'))
    _print_rows(rows, indent="    ")

    # Section 3: effective value = part override, else object override, else project.
    keys = sorted(obj.overrides)
    if show_all:
        others = sorted(set(project.settings) - set(keys)) + list(extra_keys)
    else:
        others = [*RULE_KEYS, *extra_keys]
    keys += [key for key in dict.fromkeys(others) if key not in keys]
    print()
    _print_table(
        ("Setting", "In use", "From", "Project value", "All nozzle entries"),
        [_setting_cells(project.effective(plate, obj, key)) for key in keys],
    )

    for part in obj.parts:
        if part.overrides:
            print(f"\n    Part {part.id} \"{part.name}\" overrides")
            rows = []
            for key in sorted(part.overrides):
                own = _setting_cells(project.effective(plate, obj, key, part))
                below = project.effective(plate, obj, key)
                without = "not set" if below.source == "missing" else f"{_setting_cells(below)[1]} ({below.source})"
                rows.append((own[0], own[1], own[2], without, own[4]))
            _print_table(("Setting", "In use", "From", "Without the part override", "All nozzle entries"), rows)


def _setting_cells(setting: threemf.Setting) -> tuple[str, str, str, str, str]:
    """Setting, value in use, source, project value (when it differs in source), per-nozzle entries."""
    if setting.source == "missing":
        return (setting.key, "-", "not in this project", "", "")
    if setting.per_variant:
        in_use = _in_use_text(setting.values_in_use)
    else:
        in_use = _value_text(setting.raw)
    if setting.source == "project":
        project_value = ""
    elif setting.project_raw is None:
        project_value = "not set"
    elif setting.per_variant:
        project_value = _in_use_text(setting.project_values_in_use)
    else:
        project_value = _value_text(setting.project_raw)
    entries = _value_text(",".join(setting.entries)) if setting.entries is not None else ""
    return (setting.key, in_use, setting.source, project_value, entries)


def _in_use_text(values: tuple[str, ...]) -> str:
    return " / ".join(values) if values else "? (nozzle unknown)"


def _value_text(value: object) -> str:
    """A setting value on one line, cut to VALUE_WIDTH characters."""
    text = ",".join(str(item) for item in value) if isinstance(value, list) else str(value)
    text = text.replace("\r", "").replace("\n", "\\n")
    return text if len(text) <= VALUE_WIDTH else text[: VALUE_WIDTH - 3].rstrip() + "..."


def _print_table(headers: tuple[str, ...], rows: list[tuple[str, ...]], indent: str = "    ") -> None:
    widths = [max(len(row[column]) for row in (headers, *rows)) for column in range(len(headers))]
    for row in (headers, *rows):
        print(indent + "  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" + ("" if number == 1 else "s")


def cmd_slice(args: argparse.Namespace) -> int:
    project: Path = args.project
    if not project.is_file():
        return _fail(f"File not found: {project}")
    if args.plate < 1:
        return _fail("Plate numbers start at 1.")
    try:
        check = threemf.check_project_archive(project)
    except threemf.ProjectError as exc:
        return _fail(str(exc))

    config = load_config()
    if args.exe is not None:
        studio = bambu_cli.bambu_studio_at(args.exe, "argument")
        if studio is None:
            return _fail(f"{args.exe} isn't an existing bambu-studio.exe.")
    else:
        studio = bambu_cli.find_bambu_studio(config.bambu_studio_path)
        if studio is None:
            return _fail(
                "Bambu Studio wasn't found: not in config.json, not at the default path "
                f"({bambu_cli.DEFAULT_EXE}) and not in the Windows uninstall entries. Pass its path with --exe."
            )

    timeout_minutes = args.timeout if args.timeout is not None else config.timeout_minutes
    job = start_job(project, jobs_root=args.jobs_dir)
    job.log(f"bambu-studio.exe {studio.path} (version {studio.version}, {studio.source_text})")
    _print_rows(
        [
            ("Hangtime", __version__),
            ("Bambu Studio", str(studio.path)),
            ("", f"version {studio.version or 'unknown'}, {studio.source_text}"),
            ("Project", str(project)),
            ("Plate", str(args.plate)),
            ("Job folder", str(job.root)),
        ]
    )
    if check.gcode_entries:
        print(f"\nNote: the project holds sliced G-code ({', '.join(check.gcode_entries)}); Bambu Studio slices it again.")

    print(f"\nSlicing plate {args.plate} with Bambu Studio. A detailed plate can take several minutes.", flush=True)
    run = _slice_with_progress(studio, job, args.plate, timeout_minutes * 60, args.allow_newer_file)
    job.log(*run.log_lines())
    if run.ok and not args.keep_files:
        run.gcode_path.unlink(missing_ok=True)

    if not run.ok:
        print(f"\nSlicing failed ({run.status}). {run.error_text()}")
        print(f"Details: {job.log_path}")
        return 1
    _print_result(run)
    print(f"\nresult.json and log.txt are in {job.root}")
    return 0


def _slice_with_progress(
    studio: bambu_cli.BambuStudio, job, plate: int, timeout_s: float, allow_newer_file: bool
) -> bambu_cli.SliceRun:
    """Slice in a worker thread, print the elapsed time now and then, and cancel on Ctrl+C."""
    cancel = threading.Event()
    outcome: dict = {}

    def work() -> None:
        try:
            outcome["run"] = bambu_cli.slice_plate(
                studio.path,
                job.input_copy,
                plate,
                job.run_dir("V0"),
                timeout_s=timeout_s,
                allow_newer_file=allow_newer_file,
                cancel=cancel,
            )
        except BaseException as exc:  # handed to the main thread below
            outcome["error"] = exc

    worker = threading.Thread(target=work, name="slice", daemon=True)
    started = time.monotonic()
    next_report = started + PROGRESS_EVERY_S
    worker.start()
    try:
        while worker.is_alive():
            worker.join(timeout=1)  # short waits keep Ctrl+C responsive
            if worker.is_alive() and time.monotonic() >= next_report:
                print(f"  still slicing, {format_dhms(time.monotonic() - started)}", flush=True)
                next_report += PROGRESS_EVERY_S
    except KeyboardInterrupt:
        print("\nCancelling: stopping Bambu Studio...", flush=True)
        cancel.set()
        worker.join()
    if "error" in outcome:
        raise outcome["error"]
    return outcome["run"]


def _print_result(run: bambu_cli.SliceRun) -> None:
    result = run.result
    assert result is not None and result.total_s is not None
    print(f"\nPlate {run.plate} (times from {result.time_source})")
    rows = [("Total print time", f"{format_hm(result.total_s)}  ({format_dhms(result.total_s)}, {result.total_s:.1f} s)")]
    if result.model_s is not None:
        rows.append(("Model print time", f"{format_hm(result.model_s)}  ({format_dhms(result.model_s)}, {result.model_s:.1f} s)"))
    rows.append(("Filament", format_grams(result.weight_g) if result.weight_g is not None else "not reported"))
    for item in result.filaments:
        rows.append(("", f"filament {item.id} ({item.filament_id or 'no id'}): {format_grams(item.total_used_g)}"))
    for obj in result.objects:
        triangles = f", {obj.triangle_count:,} triangles" if obj.triangle_count is not None else ""
        rows.append(("Object", f"{obj.name} (id {obj.id}{triangles})"))
    rows.append(("Slicing took", format_dhms(run.outcome.elapsed_s)))
    _print_rows(rows)

    if result.feature_times is None:
        print("\nresult.json has no time per feature (feature_type_times).")
    else:
        print("\nWhere the time goes")
        items = sorted(result.feature_times.items(), key=lambda item: item[1], reverse=True)
        features_s = sum(seconds for _, seconds in items)
        rest = result.total_s - features_s
        if rest >= 1:
            items.append(("(not in the breakdown)", rest))
        width = max(len(name) for name, _ in items)
        for name, seconds in items:
            share = seconds / result.total_s * 100 if result.total_s else 0.0
            print(f"  {name:<{width}}  {format_dhms(seconds):>11}  {seconds:9.1f} s  {share:5.1f} %")
        if rest <= -1:
            print(f"  The features add up to {features_s:.1f} s, {-rest:.1f} s more than the total print time.")
    print(f"\nWarnings: {result.warning or 'none'}")


def _print_rows(rows: list[tuple[str, str]], indent: str = "  ") -> None:
    width = max(len(label) for label, _ in rows)
    for label, value in rows:
        print(f"{indent}{label:<{width}}  {value}".rstrip())


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
