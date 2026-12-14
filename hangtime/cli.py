r"""Hangtime's command line, for development and troubleshooting (no window).

    python -m hangtime.cli info "<project>.3mf" [--plate N] [--key KEY] [--all]
    python -m hangtime.cli analyze "<project>.3mf" [--plate N] [--no-fit-safe]
    python -m hangtime.cli measure "<project>.3mf" [--plate N] [--tick IDS] [--untick IDS]
                                   [--variants NAMES] [--reference OTHER.3mf]
                                   [--parallel N] [--no-cache]
    python -m hangtime.cli slice "<project>.3mf" [--plate N]
    python -m hangtime.cli clear-cache

`info` lists a project's plates and shows, for each object on one plate, the
filament and nozzle it prints with and the effective value of its settings,
with where each value comes from. `analyze` runs the rules on one plate and
lists the suggestions. `measure` writes the test copies (V0 unchanged, one per
ticked suggestion, and Vall), slices them through a queue, reusing cached
results, and compares the times. `slice` slices one plate of an unchanged
project. `clear-cache` deletes the cached results. The file you name is never
modified: `info` and `analyze` only read it, `measure` and `slice` work on a
copy inside a new job folder.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import threading
import time
from pathlib import Path

from . import __version__
from .core import bambu_cli, batch, rules, threemf, variants
from .core.cache import ResultCache
from .core.config import default_cache_dir, load_config
from .core.formatting import (
    format_dhms,
    format_grams,
    format_hm,
    format_hms,
    format_signed_grams,
    format_signed_hm,
)
from .core.jobs import start_job

PROGRESS_EVERY_S = 30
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
    _add_project_arguments(info_cmd, plate_help="the plate to show in detail")
    info_cmd.add_argument(
        "--key", action="append", default=[], metavar="KEY", help="also show this setting; repeat for more"
    )
    info_cmd.add_argument(
        "--all", action="store_true", help="show every setting, not only overrides and the settings the rules use"
    )
    info_cmd.set_defaults(func=cmd_info)

    analyze_cmd = commands.add_parser("analyze", help="list the suggestions for one plate (only reads the file)")
    _add_project_arguments(analyze_cmd)
    _add_fit_safe_argument(analyze_cmd)
    analyze_cmd.set_defaults(func=cmd_analyze)

    measure_cmd = commands.add_parser(
        "measure", help="write test copies for one plate, slice them through a queue and compare the times"
    )
    _add_project_arguments(measure_cmd)
    _add_fit_safe_argument(measure_cmd)
    measure_cmd.add_argument("--tick", default="", metavar="IDS", help="tick these suggestions, e.g. 4B,6")
    measure_cmd.add_argument("--untick", default="", metavar="IDS", help="untick these suggestions, e.g. 5")
    measure_cmd.add_argument(
        "--variants", metavar="NAMES", help="slice only these besides V0, e.g. Vall or V1,V3 (default: all)"
    )
    measure_cmd.add_argument("--reference", type=Path, help="also slice this project file's plate, for comparison")
    measure_cmd.add_argument(
        "--parallel",
        type=int,
        choices=range(batch.MIN_PARALLEL, batch.MAX_PARALLEL + 1),
        metavar="N",
        help="slice up to N copies at once, 1 to 4 (default: parallel_slices in config.json, else 2)",
    )
    measure_cmd.add_argument(
        "--no-cache", action="store_true", help="slice every copy, even one whose result is cached"
    )
    _add_cache_argument(measure_cmd)
    _add_slicer_arguments(measure_cmd)
    measure_cmd.set_defaults(func=cmd_measure)

    slice_cmd = commands.add_parser("slice", help="slice one plate of an unchanged project and print the results")
    _add_project_arguments(slice_cmd)
    _add_slicer_arguments(slice_cmd)
    slice_cmd.set_defaults(func=cmd_slice)

    clear_cmd = commands.add_parser("clear-cache", help="delete every cached slice result")
    _add_cache_argument(clear_cmd)
    clear_cmd.set_defaults(func=cmd_clear_cache)
    return parser


def _add_cache_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--cache-dir", type=Path, help=r"the folder of cached results (default: %%LOCALAPPDATA%%\Hangtime\cache)"
    )


def _add_project_arguments(parser: argparse.ArgumentParser, plate_help: str = "the plate") -> None:
    parser.add_argument("project", type=Path, help="a Bambu Studio project .3mf")
    parser.add_argument("--plate", type=int, default=1, help=f"{plate_help}, starting at 1 (default: 1)")


def _add_fit_safe_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--no-fit-safe",
        dest="fit_safe",
        action="store_false",
        help="also allow changes that can change the outer size, holes or surface",
    )


def _add_slicer_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--exe", type=Path, help="the bambu-studio.exe to use instead of the detected one")
    parser.add_argument(
        "--timeout", type=float, metavar="MINUTES", help="stop a slice after this many minutes (default: 20)"
    )
    parser.add_argument(
        "--jobs-dir", type=Path, help=r"where to create the job folder (default: %%LOCALAPPDATA%%\Hangtime\jobs)"
    )
    parser.add_argument("--keep-files", action="store_true", help="keep plate_N.gcode in the run folders")
    parser.add_argument(
        "--allow-newer-file",
        action="store_true",
        help="slice a project saved by a newer Bambu Studio (only after error -24)",
    )


# ---------------------------------------------------------------------------
# info


def cmd_info(args: argparse.Namespace) -> int:
    loaded = _read(args.project, args.plate)
    if isinstance(loaded, int):
        return loaded
    project, plate = loaded

    _print_rows(
        [
            ("Project", str(args.project)),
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
        others = [*_rule_keys(), *extra_keys]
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


def _rule_keys() -> list[str]:
    """Every setting the rules in rules.py read or change."""
    return list(dict.fromkeys(key for rule in rules.RULES for key in (*rule.keys, *rule.reads)))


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


# ---------------------------------------------------------------------------
# analyze


def cmd_analyze(args: argparse.Namespace) -> int:
    loaded = _read(args.project, args.plate)
    if isinstance(loaded, int):
        return loaded
    project, plate = loaded
    analysis = rules.analyze(project, plate, fit_safe=args.fit_safe)
    print(f"Plate {plate.number} of {args.project.name}")
    _print_analysis(analysis)
    return 0


def _print_analysis(analysis: rules.Analysis) -> None:
    if analysis.fit_safe:
        print("Fit-safe mode on: keeps outer size and holes identical, for parts that must fit pieces already printed.")
    else:
        print("Fit-safe mode off: changes may alter the outer size, holes or surface.")

    print("\nSuggestions ([x] ticked, [ ] not ticked, [-] locked)")
    if not analysis.suggestions:
        print("  none: no rule fires on this plate")
    for suggestion in analysis.suggestions:
        mark = "[-]" if suggestion.locked else "[x]" if suggestion.ticked else "[ ]"
        tags = ", ".join(suggestion.tags)
        print(f"  {mark} {suggestion.id:<4} {suggestion.rule.title}: {suggestion.option.label}   ({tags})")
        for object_id in suggestion.changes:
            changes = "; ".join(
                _change_text(suggestion.current[object_id][key], value)
                for key, value in suggestion.changes[object_id].items()
            )
            print(f'           "{suggestion.names[object_id]}": {changes}')
        print(f"           {suggestion.rule.reason}")
        if suggestion.locked:
            print(f"           Locked. {suggestion.locked}")

    print("\nInfo only (Hangtime doesn't change these)")
    if not analysis.info:
        print("  nothing to report")
    for item in analysis.info:
        print(f"  {item.topic}: {item.text}")

    if analysis.skipped:
        print("\nSkipped rules (settings missing from this project)")
        for skipped in analysis.skipped:
            print(f"  {skipped.rule.id} {skipped.rule.title}: no {', '.join(skipped.missing)}")


def _change_text(setting: threemf.Setting, new: str | None) -> str:
    now = _in_use_text(setting.values_in_use) if setting.per_variant else _value_text(setting.raw)
    if new is None:
        if setting.per_variant:
            after = _in_use_text(setting.project_values_in_use)
        else:
            after = _value_text(setting.project_raw)
        after += " (project)"
    else:
        after = new
    return f"{setting.key} {now} ({setting.source}) -> {after}"


# ---------------------------------------------------------------------------
# measure


def cmd_measure(args: argparse.Namespace) -> int:
    path: Path = args.project
    if not path.is_file():
        return _fail(f"File not found: {path}")
    if args.plate < 1:
        return _fail("Plate numbers start at 1.")
    try:
        threemf.check_project_archive(path)
        if args.reference is not None:
            if not args.reference.is_file():
                return _fail(f"File not found: {args.reference}")
            threemf.check_project_archive(args.reference)
    except threemf.ProjectError as exc:
        return _fail(str(exc))
    config = load_config()
    studio = _find_studio(args.exe, config)
    if isinstance(studio, int):
        return studio

    job = start_job(path, jobs_root=args.jobs_dir)
    job.log(f"bambu-studio.exe {studio.path} (version {studio.version}, {studio.source_text})")
    try:
        project = threemf.read_project(job.input_copy)  # the copy: nothing else touches it
        plate = project.plate(args.plate)
    except threemf.ProjectError as exc:
        return _fail(str(exc))

    analysis = rules.analyze(project, plate, fit_safe=args.fit_safe)
    try:
        for suggestion_id in _ids(args.tick):
            analysis.tick(suggestion_id)
        for suggestion_id in _ids(args.untick):
            analysis.untick(suggestion_id)
    except (KeyError, ValueError) as exc:
        return _fail(str(exc.args[0]))

    plans = rules.variant_plans(analysis)
    if args.variants:
        wanted = {name.lower() for name in _ids(args.variants)} | {"v0"}
        unknown = wanted - {plan.name.lower() for plan in plans}
        if unknown:
            known = ", ".join(plan.name for plan in plans)
            return _fail(f"No variant {', '.join(sorted(unknown))} (variants: {known}).")
        plans = [plan for plan in plans if plan.name.lower() in wanted]

    _print_rows(
        [
            ("Hangtime", __version__),
            ("Bambu Studio", f"{studio.path} (version {studio.version or 'unknown'})"),
            ("Project", str(path)),
            ("Plate", str(plate.number)),
            ("Job folder", str(job.root)),
        ]
    )
    print()
    _print_analysis(analysis)

    print("\nTest copies")
    items: list[batch.BatchItem] = []
    for plan in plans:
        try:
            written = variants.write_variant(
                project, plate.number, plan.edits, job.variant_path(plan.name), fit_safe=args.fit_safe
            )
        except variants.VariantError as exc:
            job.log(f"{plan.name}: not written: {exc}")
            return _fail(f"{plan.name} couldn't be written: {exc}")
        job.log(f"{plan.name}: wrote {written.path} ({plan.description})")
        for change in written.changes:
            job.log(f"  {_line_change_text(change)}")
        print(f"  {plan.name}: {plan.description}")
        for change in written.changes:
            print(f"      {_line_change_text(change)}")
        if written.dropped_entries:
            print(f"      left out stale G-code: {', '.join(written.dropped_entries)}")
        items.append(batch.BatchItem(plan.name, plan.description, written.path, written.changes))
    if args.reference is not None:
        copy = job.variant_path("reference")
        shutil.copyfile(args.reference, copy)
        job.log(f"reference: copied {args.reference.absolute()} to {copy}")
        print(f"  reference: {args.reference.name} (a copy, sliced as it is)")
        items.append(batch.BatchItem("reference", args.reference.name, copy, changes=None))

    cache = None if args.no_cache else ResultCache((args.cache_dir or default_cache_dir()).absolute())
    status = _StatusPrinter(width=max(len(item.name) for item in items))
    runner = batch.BatchRunner(
        studio.path,
        job,
        plate.number,
        parallel=args.parallel if args.parallel is not None else config.parallel_slices,
        timeout_s=(args.timeout if args.timeout is not None else config.timeout_minutes) * 60,
        allow_newer_file=args.allow_newer_file,
        keep_files=args.keep_files or config.keep_debug_files,
        cache=cache,
        on_change=status.changed,
    )
    copies = f"{len(items)} {'copy' if len(items) == 1 else 'copies'}"
    where = f"cached results in {cache.root}" if cache is not None else "without the cache"
    print(f"\nSlicing {copies} of plate {plate.number}, {runner.parallel} at a time ({where})...", flush=True)
    runner.start(items)
    _wait_for(runner, status)

    _print_comparison(items)
    batch.write_report(
        job.report_path,
        items,
        project=str(path.absolute()),
        plate=plate.number,
        fit_safe=args.fit_safe,
        bambu_studio={"path": str(studio.path), "version": studio.version},
        parallel_slices=runner.parallel,
        cancelled=runner.cancelled,
    )
    print(f"\nTest copies, result.json files, report.json and log.txt are in {job.root}")
    return 0 if all(item.status == batch.DONE for item in items) else 1


class _StatusPrinter:
    """One line per status change. Called from the slicing threads, so printing takes a lock."""

    def __init__(self, width: int) -> None:
        self.width = width
        self._lock = threading.Lock()

    def changed(self, item: batch.BatchItem) -> None:
        if item.status == batch.SLICING:
            text = "slicing"
        elif item.status == batch.DONE and item.result is not None:
            total = format_hm(item.result.total_s)
            text = f"{total}, cached" if item.cached else f"{total}, took {format_dhms(item.elapsed_s or 0.0)}"
        elif item.status == batch.FAILED:
            text = f"failed. {item.error_text()}"
        elif item.status == batch.CANCELLED:
            text = "cancelled"
        else:
            return
        self._print(f"  {item.name:<{self.width}}  {text}")

    def progress(self, items: list[batch.BatchItem]) -> None:
        running = [f"{item.name} {format_dhms(item.elapsed_s or 0.0)}" for item in items if item.status == batch.SLICING]
        if running:
            self._print(f"  still slicing: {', '.join(running)}")

    def _print(self, line: str) -> None:
        with self._lock:
            print(line, flush=True)


def _wait_for(runner: batch.BatchRunner, status: _StatusPrinter) -> None:
    """Wait for the queue and report progress now and then. Ctrl+C cancels every slice."""
    next_report = time.monotonic() + PROGRESS_EVERY_S
    while True:
        try:
            if runner.wait(1):  # short waits keep Ctrl+C responsive on Windows
                return
            if time.monotonic() >= next_report:
                status.progress(runner.items)
                next_report += PROGRESS_EVERY_S
        except KeyboardInterrupt:
            if not runner.cancelled:
                print("\nCancelling: stopping Bambu Studio...", flush=True)
                runner.cancel()


def _print_comparison(items: list[batch.BatchItem]) -> None:
    done = [item for item in items if item.result is not None]
    base = next((item for item in done if item.name == "V0"), None)
    print("\nResults (V0 first, then fastest first)")
    if base is None:
        print("  The baseline V0 didn't slice, so nothing can be compared.")
    else:
        baseline = base.result
        ordered = [base, *sorted((item for item in done if item is not base), key=lambda item: item.result.total_s)]
        rows = []
        for item in ordered:
            result = item.result
            is_base = item is base
            overhang = (result.feature_times or {}).get("Overhang wall")
            notes = (["cached"] if item.cached else []) + ([_count(len(item.warnings), "warning")] if item.warnings else [])
            rows.append(
                (
                    item.name,
                    _cut(item.description, 42),
                    format_hm(result.total_s),
                    "" if is_base else format_signed_hm(result.total_s - baseline.total_s),
                    "" if is_base else f"{(result.total_s - baseline.total_s) / baseline.total_s * 100:+.1f}%",
                    format_grams(result.weight_g) if result.weight_g is not None else "-",
                    ""
                    if is_base or result.weight_g is None or baseline.weight_g is None
                    else format_signed_grams(result.weight_g - baseline.weight_g),
                    format_hms(overhang) if overhang is not None else "-",
                    ", ".join(notes),
                )
            )
        _print_table(
            ("Variant", "Changes", "Time", "vs V0", "", "Filament", "vs V0", "Overhang wall", "Status"), rows, indent="  "
        )
        for item in ordered:
            for warning in item.warnings:
                print(f"  {item.name}: warning: {warning}")
    for item in items:
        if item.status == batch.CANCELLED:
            print(f"  {item.name}: cancelled")
        elif item.status != batch.DONE:
            print(f"  {item.name}: failed. {item.error_text()}")
    if base is None:
        return

    # Where the time goes: one column per variant, features sorted by the baseline's time.
    features: dict[str, float] = {}
    for item in ordered:
        for feature, seconds in (item.result.feature_times or {}).items():
            features[feature] = max(features.get(feature, 0.0), seconds)
    base_times = baseline.feature_times or {}
    names = sorted(features, key=lambda feature: (-base_times.get(feature, 0.0), -features[feature]))
    if names:
        print("\nWhere the time goes (h:mm:ss)")
        header = ("Feature", *(item.name for item in ordered))
        table = [
            (feature, *(format_hms((item.result.feature_times or {}).get(feature, 0.0)) for item in ordered))
            for feature in names
        ]
        _print_table(header, table, indent="  ")


def _line_change_text(change: variants.LineChange) -> str:
    before = change.before.strip() if change.before is not None else "(new line)"
    after = change.after.strip() if change.after is not None else "(line deleted)"
    return f'object {change.object_id}: {before}  ->  {after}'


def _ids(text: str) -> list[str]:
    return [item.strip() for item in text.split(",") if item.strip()]


# ---------------------------------------------------------------------------
# slice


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
    studio = _find_studio(args.exe, config)
    if isinstance(studio, int):
        return studio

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
    run = _slice_with_progress(
        studio, job.input_copy, args.plate, job.run_dir("V0"), timeout_minutes * 60, args.allow_newer_file
    )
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


# ---------------------------------------------------------------------------
# clear-cache


def cmd_clear_cache(args: argparse.Namespace) -> int:
    cache = ResultCache((args.cache_dir or default_cache_dir()).absolute())
    try:
        count = cache.clear()
    except OSError as exc:
        return _fail(f"The cache couldn't be cleared: {exc}")
    print(f"Deleted {_count(count, 'cached result')} from {cache.root}.")
    return 0


def _find_studio(exe: Path | None, config) -> bambu_cli.BambuStudio | int:
    if exe is not None:
        studio = bambu_cli.bambu_studio_at(exe, "argument")
        if studio is None:
            return _fail(f"{exe} isn't an existing bambu-studio.exe.")
        return studio
    studio = bambu_cli.find_bambu_studio(config.bambu_studio_path)
    if studio is None:
        return _fail(
            "Bambu Studio wasn't found: not in config.json, not at the default path "
            f"({bambu_cli.DEFAULT_EXE}) and not in the Windows uninstall entries. Pass its path with --exe."
        )
    return studio


def _slice_with_progress(
    studio: bambu_cli.BambuStudio, project: Path, plate: int, run_dir: Path, timeout_s: float, allow_newer_file: bool
) -> bambu_cli.SliceRun:
    """Slice in a worker thread, print the elapsed time now and then, and cancel on Ctrl+C."""
    cancel = threading.Event()
    outcome: dict = {}

    def work() -> None:
        try:
            outcome["run"] = bambu_cli.slice_plate(
                studio.path,
                project,
                plate,
                run_dir,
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


# ---------------------------------------------------------------------------
# Shared helpers


def _read(path: Path, plate_number: int) -> tuple[threemf.Project, threemf.Plate] | int:
    if not path.is_file():
        return _fail(f"File not found: {path}")
    try:
        project = threemf.read_project(path)
        return project, project.plate(plate_number)
    except threemf.ProjectError as exc:
        return _fail(str(exc))


def _in_use_text(values: tuple[str, ...]) -> str:
    return " / ".join(values) if values else "? (nozzle unknown)"


def _value_text(value: object) -> str:
    """A setting value on one line, cut to VALUE_WIDTH characters."""
    text = ",".join(str(item) for item in value) if isinstance(value, list) else str(value)
    return _cut(text.replace("\r", "").replace("\n", "\\n"), VALUE_WIDTH)


def _cut(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 3].rstrip() + "..."


def _print_table(headers: tuple[str, ...], rows: list[tuple[str, ...]], indent: str = "    ") -> None:
    widths = [max(len(row[column]) for row in (headers, *rows)) for column in range(len(headers))]
    for row in (headers, *rows):
        print(indent + "  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())


def _print_rows(rows: list[tuple[str, str]], indent: str = "  ") -> None:
    width = max(len(label) for label, _ in rows)
    for label, value in rows:
        print(f"{indent}{label:<{width}}  {value}".rstrip())


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" + ("" if number == 1 else "s")


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
