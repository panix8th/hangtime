# Third-party notices

Hangtime itself is released under the MIT License (see [LICENSE](LICENSE)). It uses or works with the following third-party software and assets.

| Component | Used for | License | Shipped with Hangtime |
| --- | --- | --- | --- |
| [Qt for Python (PySide6)](https://www.qt.io/qt-for-python) | User interface | LGPL-3.0 | In `Hangtime.exe` builds |
| [Python](https://www.python.org/) | Runtime | PSF License | In `Hangtime.exe` builds |
| [PyInstaller](https://pyinstaller.org/) | Building `Hangtime.exe` | GPL-2.0 with a bootloader exception that allows distributing the built program under any license | Bootloader in `Hangtime.exe` builds |
| [pytest](https://pytest.org/) | Tests | MIT | No |
| [Archivo](https://github.com/Omnibus-Type/Archivo) | Wordmark font in the app header | SIL Open Font License 1.1 (see `assets/fonts/OFL.txt`) | Yes, in `assets/fonts/` |
| [Bambu Studio](https://github.com/bambulab/BambuStudio) | Slicing, run as a separate program | AGPL-3.0 | No: you install it yourself |

## Notes

- `Hangtime.exe` builds keep the PySide6 and Qt libraries as separate files, so they can be replaced with other versions as the LGPL-3.0 requires. The source code of Qt for Python is available at [code.qt.io](https://code.qt.io/cgit/pyside/pyside-setup.git/).
- Hangtime contains no Bambu Studio code. It starts `bambu-studio.exe` from your own installation and reads the files it writes.
- Bambu Lab, Bambu Studio and MakerWorld are trademarks of their owners. They are named only to describe compatibility.
