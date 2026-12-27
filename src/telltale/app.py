# app.py
# Starts the app. Run with `telltale`, or `python -m telltale [clip]`.

#from __future__ import annotations

import os
import sys
from pathlib import Path

from PySide6.QtCore import QEvent
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from .ui.icons import ICON_DIR
from .ui.main_window import APP_TITLE, MainWindow
from .ui import theme

APP_ID = "io.github.afewsmallchanges.TelltaleAnalysis"


def packaged() -> bool:
    return bool(getattr(sys, "frozen", False)) or "FLATPAK_ID" in os.environ


class TelltaleApp(QApplication):
    # macOS hands over files opened from Finder ("Open With", or dropped on
    # the Dock icon) as events, not on the command line. Files arriving
    # before the window exists wait for it.
    def __init__(self, argv: list[str]):
        super().__init__(argv)
        self.window = None
        self.waiting: list[Path] = []

    def event(self, e) -> bool:
        if e.type() == QEvent.Type.FileOpen and e.file():
            path = Path(e.file())
            if self.window is None:
                self.waiting.append(path)
            else:
                self.window.import_paths([path], play_after=True)
            return True
        return super().event(e)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv if argv is None else argv
    
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except (AttributeError, OSError):
            pass

    if packaged():
        #app.setDesktopFileName(APP_ID)
        QApplication.setDesktopFileName(APP_ID)

    app = TelltaleApp(argv)
    app.setApplicationName(APP_TITLE)
    app.setWindowIcon(QIcon(str(ICON_DIR / "telltale.svg")))
    theme.apply()  # the saved colour scheme (File → Settings → Appearance)
    
    win = MainWindow()
    win.show()
    app.window = win
    opened = [Path(a) for a in argv[1:] if not a.startswith("-psn_")] + app.waiting
    if opened:
        win.import_paths(opened, play_after=True)

    return app.exec()
