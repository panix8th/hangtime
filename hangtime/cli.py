r"""Hangtime's command line, for development and troubleshooting (no window).

    python -m hangtime.cli slice "<project>.3mf" [--plate N]

Slices one plate of an unchanged project with your installed Bambu Studio and
prints the print time, the filament weight and the time per feature, so they
can be compared with what the Bambu Studio GUI shows. The file you name is
never modified: Hangtime slices a copy inside a new job folder.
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


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    args = _parser().parse_args(argv)
    return args.func(args)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m hangtime.cli", description="Hangtime's command line.")
    parser.add_argument("--version", action="version", version=f"Hangtime {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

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


def _print_rows(rows: list[tuple[str, str]]) -> None:
    width = max(len(label) for label, _ in rows)
    for label, value in rows:
        print(f"  {label:<{width}}  {value}")


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
