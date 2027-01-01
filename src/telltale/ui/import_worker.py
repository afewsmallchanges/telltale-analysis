# src/telltale/ui/import_worker.py
# Imports videos into the library on a background thread, so the window stays
# responsive. Already-imported videos finish instantly, and an unloaded clip's
# frames are made again.

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from ..core.clip import ClipInfo
from ..core.library import ImportCancelled, Library


class ImportWorker(QThread):
    progress = Signal(float, str)   # overall 0.0-1.0, label e.g. "2 of 5: start.mp4"

    def __init__(self, library: Library, paths: list[Path], add_only: bool = False, parent=None):
        # add_only: just add the videos, without importing them as clips.
        super().__init__(parent)
        self._import = library.add_video if add_only else library.import_clip
        self.paths = paths
        self.cancel_event = threading.Event()
        # The results: read them once it has finished.
        self.imported: list[ClipInfo] = []
        self.errors: list[tuple[str, str]] = []   # file name, message

    def run(self):
        total = len(self.paths)
        for i, path in enumerate(self.paths):
            if self.cancel_event.is_set():
                return
            label = f"{i + 1} of {total}: {path.name}" if total > 1 else path.name

            def report(f, i=i, label=label):
                self.progress.emit((i + f) / total, label)

            report(0.0)
            try:
                self.imported.append(self._import(path, report, self.cancel_event))
            except ImportCancelled:
                return
            except Exception as e:  # report and carry on with the next file
                self.errors.append((path.name, str(e)))
