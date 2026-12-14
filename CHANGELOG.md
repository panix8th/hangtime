# Changelog

All notable changes to Hangtime are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - 2026-12-14

The first version.

### Added

- Reading Bambu Studio project files: plates, objects, filament colors and effective per-object settings with their source.
- Time-waster rules for overhang speeds, support density, support interface layers, walls, top layers, infill, ironing, brim width, slowed speed overrides and layer height. Rules whose settings are missing are skipped and listed.
- Fit-safe mode, on by default, which never changes settings that affect outer size or holes. The writer enforces it, not only the window.
- Test copies that change only the chosen plate's per-object settings, verified after writing.
- Slicing with the installed Bambu Studio command line, 1 to 4 copies at a time, with a result cache, cancel and a `log.txt` and `report.json` per job.
- Sanity warnings when a change has no effect on the time it should change, or changes filament use a lot.
- A desktop window: plate cards, suggestions with per-object choices, a results table, a chart of where the time goes, the exact changed lines, settings, recent files and drag and drop.
- Export of the chosen variant as a project 3MF that is exactly the measured copy, optionally with the sliced file (`.gcode.3mf`) next to it.
- `Hangtime.exe`, a one-folder build made with `packaging/hangtime.spec`.
- Command-line tools for checks and bug reports: `slice`, `info`, `analyze`, `measure` and `clear-cache`.
