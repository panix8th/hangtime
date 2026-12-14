r"""Starts the window: `python -m hangtime` (run.bat uses pythonw, so no console opens).

A .3mf path given on the command line is opened at start. Unexpected errors
are written to %LOCALAPPDATA%\Hangtime\error.log and shown in a message box,
since pythonw has no console to print them to.
"""

from __future__ import annotations

import ctypes
import sys
import traceback
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QThreadPool, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from .. import __version__
from ..core.config import app_data_dir
from . import theme
from .main_window import MainWindow

APP_USER_MODEL_ID = "Hangtime.Hangtime"


def _set_app_user_model_id() -> None:
    """Gives the taskbar Hangtime's icon instead of Python's."""
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except (AttributeError, OSError):
        pass


def _excepthook(kind, value, tb) -> None:
    text = "".join(traceback.format_exception(kind, value, tb))
    log = app_data_dir() / "error.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] Hangtime {__version__}\n{text}\n")
    except OSError:
        pass
    if QApplication.instance() is not None:
        QMessageBox.critical(None, "Hangtime", f"Something went wrong: {value}\n\nDetails were written to {log}.")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    _set_app_user_model_id()
    app = QApplication(argv)
    app.setApplicationName("Hangtime")
    app.setApplicationVersion(__version__)
    theme.apply_theme(app)
    app.setWindowIcon(theme.app_icon())
    sys.excepthook = _excepthook

    window = MainWindow()
    window.show()
    files = [arg for arg in argv[1:] if arg.lower().endswith(".3mf")]

    def at_start() -> None:
        window.check_bambu_studio()
        if files:
            window.open_file(Path(files[0]))

    QTimer.singleShot(0, at_start)
    code = app.exec()
    QThreadPool.globalInstance().waitForDone(30000)
    return code
