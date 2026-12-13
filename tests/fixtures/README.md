# Test fixtures

Put your own Bambu Studio project files (`.3mf`) here to run the tests marked `bambu`. Everything in this folder except this file is ignored by git, because most models aren't licensed for redistribution.

The tests look for files by name and skip themselves when a file is missing. The names they expect are listed in `tests/conftest.py`.
