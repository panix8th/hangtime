# Changelog

All notable changes to Hangtime are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Reading Bambu Studio project files: plates, objects, filament colors and effective per-object settings with their source.
- Time-waster rules for overhang speeds, support density, support interface layers, walls, top layers, infill, ironing, brim width, slowed speed overrides and layer height.
- Fit-safe mode, on by default, which never changes settings that affect outer size or holes.
- Test copies that change only the chosen plate's per-object settings, verified after writing.
- Slicing with the installed Bambu Studio command line, in parallel, with a result cache.
- Results table with print time, filament weight and time per feature, compared to the baseline.
- Export of the chosen variant as a project 3MF.
