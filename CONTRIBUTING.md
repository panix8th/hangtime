# Contributing to Hangtime

Thanks for helping. Bug reports, new rules and fixes are all welcome.

## Before you start

- For a bug, open an issue with the bug report form. Attach the job's `log.txt` and say which Bambu Studio version you use.
- For a bigger change or a new rule, open an issue first so we can agree on it before you write code.

## Set up

```bat
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt
python -m hangtime
```

You need Windows and an installed Bambu Studio to run the app and the tests marked `bambu`.

## Tests

```bat
pytest -m "not bambu"
pytest
```

- `pytest -m "not bambu"` runs the unit tests. They must pass on every pull request; GitHub Actions runs them too.
- `pytest` also runs the tests marked `bambu`. They need Bambu Studio and a project file in `tests\fixtures\`. Run them before you send a change that touches slicing, the 3MF writer or the rules.

## Adding a rule

Rules live in one table in `hangtime/core/rules.py`. Each rule has:

- an `id` and the setting keys it reads and writes
- a condition, written against the effective value (object override, else project value)
- one or more proposed values
- tags: Time, Strength, Surface, Fit, Stability, Adhesion
- whether it is allowed in fit-safe mode
- a one-sentence explanation in plain English

A rule that touches a setting on the fit-safe locked list must be marked as not allowed in fit-safe mode. Add a unit test for the rule's condition and, if you can, a `bambu` test showing that the change lowers the print time.

## Ground rules

- **Never commit model files** (`.3mf`, `.stl`, `.gcode`). Most models aren't licensed for redistribution. Use your own files in `tests\fixtures\`, which git ignores.
- Hangtime must never modify the file the user opened, and test copies may only change the intended lines of `Metadata/model_settings.config`. Keep the writer's verification step.
- No network access at runtime and no telemetry.
- Keep `README.md` and `CHANGELOG.md` up to date with user-facing changes.

## Style

- Python 3.12+, type hints, short functions, clear names.
- Code in `hangtime/core/` must not import Qt, so it can be tested without a window.
- Comments that rely on a Bambu Studio detail (a command-line flag, a `result.json` field, a setting key) say so, because these can change between Bambu Studio versions.

## Code of conduct

By taking part you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md).
