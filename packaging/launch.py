"""Entry point of Hangtime.exe (packaging/hangtime.spec). PyInstaller needs a script, and
hangtime/__main__.py uses a relative import, so this starts the same window."""

from hangtime.ui.app import main

raise SystemExit(main())
