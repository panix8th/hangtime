<p align="center">
  <img src="assets/hangtime-banner.png" alt="Hangtime: faster prints, same fit" width="820">
</p>

<p align="center">
  <img alt="Windows 10 and 11" src="https://img.shields.io/badge/Windows-10%20%7C%2011-0078D4">
  <img alt="Python 3.12 or newer" src="https://img.shields.io/badge/Python-3.12%2B-3776AB">
  <img alt="Bambu Studio 02.09.02.62 or newer" src="https://img.shields.io/badge/Bambu%20Studio-02.09.02.62%2B-101216">
  <img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-FF5B2E">
</p>

**Hangtime finds the settings that make a Bambu Studio print slow, tests faster versions with Bambu Studio's own slicer, and shows you the real time saved.** Fit-safe mode keeps the outer size and every hole identical, so new parts still fit the ones you've already printed.

> Hangtime is an independent project. It is not affiliated with, endorsed by or supported by Bambu Lab.

## Why

Project files downloaded from MakerWorld and similar sites often carry hidden per-object settings: overhang walls slowed to 2 to 8 mm/s, near-solid supports, extra walls, extra support interface layers. Each one looks harmless, but together they can add hours to a single plate. Hangtime finds them, measures what each one really costs, and lets you pick the changes you want.

The name is a pun: overhangs are the classic place where print time hangs.

## Features

- **Reads Bambu Studio project files (.3mf):** every plate with its objects, filament colors and per-object settings, including where each value comes from.
- **Finds time wasters per object,** such as very slow overhang speeds, dense supports, extra walls and top layers, slowed speed overrides and oversized brims.
- **Measures instead of guessing:** every variant, the unchanged baseline included, is sliced by your installed Bambu Studio through its command line. The times are the same ones Bambu Studio shows.
- **Shows the effect of each change** on its own and all combined: total print time, filament weight and a breakdown by feature (overhang wall, support, sparse infill, travel and more).
- **Fit-safe mode,** on by default. It only allows changes that act inside the part or on its supports.
- **Exports a normal project 3MF** that opens in Bambu Studio, optionally with the sliced file next to it. The export is exactly the file that was measured, and the file you opened is never modified.
- **Works offline.** Nothing is uploaded, and there is no telemetry.

## How it works

1. You open a project 3MF and pick a plate.
2. Hangtime reads the plate's settings and checks them against its rules.
3. For every suggestion you tick, it writes a test copy of the project. Only the per-object settings of that plate change; meshes, positions and all other plates stay byte-identical.
4. It slices the baseline, each change on its own and all changes combined with `bambu-studio.exe`, in parallel. Copies that were sliced before come from a cache.
5. It reads the slicer's results (print time, filament weight, time per feature) and shows them side by side.
6. You export the version you like. Hangtime saves the very copy it measured and checks it again.

## Requirements

- Windows 10 or 11 (64-bit)
- [Bambu Studio](https://github.com/bambulab/BambuStudio/releases) 02.09.02.62 or newer, installed
- Python 3.12 or newer, when running from source

Hangtime was developed and tested with a Bambu Lab X2D. Other Bambu Lab printers should work as well, because Hangtime only edits settings and leaves the slicing to Bambu Studio. Reports from other printers are welcome.

## Install and run

**From a release:** if the repository's Releases page has a Hangtime download, unzip it anywhere and run `Hangtime.exe`. Keep the folder together: `Hangtime.exe` needs the `_internal` folder next to it. No Python needed.

**From source:**

```bat
git clone https://github.com/YOUR-USERNAME/hangtime.git
cd hangtime
run.bat
```

`run.bat` creates a virtual environment in `.venv` on the first start, installs the requirements and opens Hangtime. On later starts it opens right away.

On first start Hangtime looks for Bambu Studio in its default folder and in the Windows uninstall entries. If it can't find it, it asks you to pick `bambu-studio.exe`.

## Using Hangtime

1. **Open a project:** drag a `.3mf` onto the window, use File > Open (Ctrl+O), or pick one of the last five files under File > Open recent.
2. **Pick a plate:** each card shows the plate's picture, its objects and their filament colors.
3. **Choose fit-safe mode:** leave it on if the parts must fit pieces you've already printed.
4. **Review the suggestions:** each one shows the current value and where it comes from, the proposed value, the affected objects and its trade-offs. Untick a suggestion or single objects you don't want. Some rules offer two options; only one of them can be ticked. Greyed-out rows are locked by fit-safe mode and say why.
5. **Click Measure.** Hangtime slices the unchanged plate (V0), one test copy per ticked suggestion (V1, V2 ...) and Vall with all of them together. A detailed plate takes about half a minute to a few minutes per copy. Cancel stops every running slice.
6. **Compare:** the results table lists V0 first, then the copies from fastest to slowest, with time and filament against V0. "Where the time goes" shows one bar per copy, split by feature; hover a segment for its time, or switch to a table. "Changes" lists the exact lines each copy changes.
7. **Export:** select a copy in the results and click Export (or File > Export, Ctrl+E). Hangtime suggests `<original name> - faster plate N.3mf` next to the original. Tick "Also save sliced file" to also get `<name>.gcode.3mf`, sliced once more by Bambu Studio and ready to print. Open the project in Bambu Studio, check it and print as usual.

Hangtime never writes over the file you opened, and it asks before replacing any other file.

## Settings

File > Settings (Ctrl+,):

- **Bambu Studio:** the path to `bambu-studio.exe` and its version. Leave it empty to use the installation Hangtime finds itself. **Test** slices the selected plate of the open file, unchanged, and shows the time.
- **Parallel slices:** how many copies Bambu Studio slices at the same time, 1 to 4 (default 2). Parallel slices give the same times as one at a time; lower the number if the PC gets sluggish.
- **Time limit per slice:** a slice that takes longer is stopped and marked failed (default 20 minutes).
- **Keep debug files:** keeps each copy's sliced G-code in the job folder.
- **Result cache:** how many results are cached, and **Clear cache** to slice everything again next time.

Hangtime also remembers the window's size and position, the last folder and the recent files.

## Fit-safe mode

Fit-safe mode is for parts of an assembly whose other parts are already printed. It is on by default.

**Allowed:** wall count (walls grow inward from the outline), infill, top layers, support density and support interface layer count, brim width, ironing, and moderate overhang speeds.

**Never changed in fit-safe mode:** layer height, first layer height, hole and contour compensation, elephant foot compensation, precise wall and precise Z height, wall order, line widths, outer wall speed and acceleration, flow ratios, slicing resolution and gap closing radius, seam slopes, fuzzy skin, and everything that defines the surface where a part rests on supports (support Z and XY gaps, interface pattern and spacing).

**Never changed in any mode:** meshes, positions, rotations, scale and variable layer height profiles.

## What Hangtime checks

| Check | Suggestion | Trade-off |
| --- | --- | --- |
| Overhang wall speeds below 30 / 20 / 10 / 10 mm/s | 30 / 20 / 10 / 10 mm/s, or the project's own values (fit-safe off only) | Overhang surfaces can get slightly rougher |
| Support base spacing below 1.0 mm | 1.5 mm, or 2.5 mm for parts standing on a large area | Lighter supports |
| More than 3 top support interface layers | 3 | None expected: pattern, spacing and gaps stay |
| More than 4 walls | 4, optionally 3 | Slightly less strength with 3 |
| More than 6 top layers | 5 (Bambu Studio still keeps its minimum top thickness) | None expected |
| Sparse infill above 20% | 15% (unticked by default) | Less strength |
| Ironing on | Off (unticked by default) | Less smooth top surfaces |
| Brim wider than 15 mm on parts with a large footprint | 10 mm | Slightly less bed adhesion |
| Per-object speed overrides below half the project value | The project value | None expected |
| Outer wall speed override (fit-safe off only) | The project value | Surface quality, dimensions |
| Layer height below 0.16 mm (fit-safe off only) | 0.20 mm | Visible layer lines, steps on holes |

Hangtime also reports, without changing anything: variable layer height profiles that Bambu Studio ignores because they no longer match the part's height, part-level overrides, and prime tower and flush time on multi-color plates.

## Where Hangtime keeps its files

Everything lives in `%LOCALAPPDATA%\Hangtime\`:

- `config.json`: settings, such as the path to Bambu Studio and the number of parallel slices
- `cache\`: results of earlier slices, so unchanged variants aren't sliced twice
- `jobs\`: one folder per measurement with a copy of the opened file (`input.3mf`), the test copies (`variants\`), the slicer's output (`runs\`), `report.json` and `log.txt`. Results > Open job folder opens it.
- `error.log`: only written when Hangtime hits an unexpected error

Job folders aren't deleted automatically. Delete old ones whenever you like.

## Troubleshooting

- **Bambu Studio not found:** set the path to `bambu-studio.exe` in Settings. The default is `C:\Program Files\Bambu Studio\bambu-studio.exe`.
- **"File version not supported" (code -24):** the project was saved by a newer Bambu Studio. Update Bambu Studio, or accept Hangtime's offer to slice it anyway.
- **A variant shows "no effect" or another warning in Status:** hover the row for the warning. "No effect" means the change didn't reach the slicer, often because the object prints with a different nozzle variant than expected. Please report it with the job's `log.txt`.
- **Times differ from what Bambu Studio shows:** make sure Hangtime uses the same Bambu Studio installation you slice with in the app (Settings shows its version). Two slices of the same file can differ by a second or two.
- **Slicing is slow or the PC gets sluggish:** lower the number of parallel slices in Settings.
- **A slice is stopped at the time limit:** raise the time limit in Settings.
- **"Changed on disk after it was opened":** the project was saved again while Hangtime had it open. Open it again, then measure.
- **Export says a file couldn't be saved:** close it in Bambu Studio or any other program that has it open, then export again.
- **Hangtime.exe shows an error or closes:** the details are in `%LOCALAPPDATA%\Hangtime\error.log`.
- **Reporting a bug:** attach the `log.txt` from the job folder and say which Bambu Studio and Windows versions you use. Please don't attach model files you're not allowed to share.

## Privacy

Hangtime makes no network connections and collects no data. Your files stay on your PC.

## Development

```bat
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt
python -m hangtime
```

Tests:

```bat
pytest -m "not bambu"
pytest
```

The first command runs the unit tests, the same ones GitHub Actions runs. The second one also runs the tests marked `bambu`, which need Bambu Studio installed and a project file in `tests\fixtures\` (see [tests/fixtures/README.md](tests/fixtures/README.md)).

Build a standalone `Hangtime.exe`:

```bat
python -m PyInstaller packaging\hangtime.spec
```

The build lands in `dist\Hangtime\` (add `--noconfirm` to replace an earlier one). It's a one-folder build, so the Qt libraries stay replaceable as the LGPL-3.0 requires. Zip that folder to share it.

Command-line tools, handy for checks and bug reports (each takes `--help`):

- `python -m hangtime.cli slice project.3mf --plate 1`: slices one plate, unchanged, and prints the results
- `python -m hangtime.cli info project.3mf`: plates, objects and effective settings
- `python -m hangtime.cli analyze project.3mf --plate 1`: the suggestions for a plate (`--no-fit-safe` turns fit-safe mode off)
- `python -m hangtime.cli measure project.3mf --plate 1`: writes and slices the test copies, like the Measure button
- `python -m hangtime.cli clear-cache`: deletes every cached result

Project layout:

```text
hangtime/
  __main__.py        starts the window (python -m hangtime)
  cli.py             the command-line tools
  core/              everything without a user interface
    bambu_cli.py     finds and runs bambu-studio.exe, reads result.json
    threemf.py       reads 3MF files: plates, objects, effective settings
    rules.py         the time-waster rules (one table)
    variants.py      writes and verifies test copies
    batch.py         the slicing queue: parallel slices, cancel, sanity checks, report.json
    cache.py         results of earlier slices
    jobs.py          job folders and log.txt
    export.py        saves the chosen copy and the sliced file
    config.py        config.json
    formatting.py    times and weights as text
  ui/                the PySide6 window, dialogs and widgets
assets/              icon, logo, banner and the Archivo font
packaging/           PyInstaller spec and launcher
tests/               pytest tests; fixtures/ is ignored by git
```

**Never commit model files.** Most models on MakerWorld aren't licensed for redistribution. `*.3mf` files and `tests/fixtures/` are in `.gitignore`.

New rules go in `hangtime/core/rules.py`. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License and credits

- Hangtime is released under the [MIT License](LICENSE).
- [Bambu Studio](https://github.com/bambulab/BambuStudio) is made by Bambu Lab and licensed under AGPL-3.0. Hangtime runs it as a separate program and contains none of its code.
- The wordmark font is [Archivo](https://github.com/Omnibus-Type/Archivo), under the SIL Open Font License 1.1.
- Third-party licenses are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- Bambu Lab, Bambu Studio and MakerWorld are trademarks of their owners and are used here only to describe compatibility.
