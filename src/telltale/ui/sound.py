# src/telltale/ui/sound.py
# Plays a clip's sound (audio.m4a) along with its frames.
#
# The frames set the pace. The player screen says where each clip has got to
# with every frame it shows, and the sound starts there, plays by itself, and
# is put right if it strays.

from __future__ import annotations

import time
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QLoggingCategory, QObject, QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaDevices, QMediaPlayer

MAX_DRIFT_MS = 100     # further than this from the picture: move the sound to match
DRIFT_CHECK_S = 1.0    # ...but at most this often, as each move is a small gap in the sound

# Otherwise every clip's sound is described in the terminal as it's loaded.
# (Warnings and errors still show.)
QLoggingCategory.setFilterRules("qt.multimedia.ffmpeg*.info=false")


class Sound(QObject):
    def __init__(self, parent: QObject):
        super().__init__(parent)
        self._at: Optional[float] = None   # where the clip has got to, in ms (None: silent)
        self._moved = 0.0                  # when the sound was last moved
        self._output = QAudioOutput(self)
        self._player = QMediaPlayer(self)
        self._player.setAudioOutput(self._output)
        self._player.positionChanged.connect(self._check_drift)
        # Headphones plugged in or taken out: use what the system uses now.
        self._devices = QMediaDevices(self)
        self._devices.audioOutputsChanged.connect(
            lambda: self._output.setDevice(QMediaDevices.defaultAudioOutput()))

    def load(self, path: Optional[Path]):
        self._at = None
        self._player.setSource(QUrl.fromLocalFile(str(path)) if path else QUrl())

    def set_volume(self, volume: int, muted: bool):
        # Squared, so the slider sounds even: half way is about half as loud.
        self._output.setVolume((volume / 100) ** 2)
        self._output.setMuted(muted)

    def follow(self, seconds: Optional[float]):
        # The clip is playing and has got to `seconds`; None: it isn't playing.
        before = self._at
        at = None if seconds is None else seconds * 1000
        # Silent outside the clip, and until its sound has loaded (duration 0)
        if at is None or not 0 <= at < self._player.duration() - MAX_DRIFT_MS:
            self._at = None
            if before is not None:
                self._player.pause()
            return
        self._at = at
        if before is None or at < before:  # starting, or gone back (a loop)
            self._move()
            self._player.play()

    def _check_drift(self, position: int):
        if (self._at is not None and abs(position - self._at) > MAX_DRIFT_MS
                and time.monotonic() - self._moved > DRIFT_CHECK_S):
            self._move()

    def _move(self):
        self._moved = time.monotonic()
        self._player.setPosition(round(self._at))
