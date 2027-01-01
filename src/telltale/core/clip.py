# src/telltale/core/clip.py
# ClipInfo: the record kept for each imported clip, saved as clip.json in
# the clip's library folder:
#
#   <library>/<clip id>/
#       clip.json        this record
#       frames/          000000.jpg, 000001.jpg, ... one file per frame
#       audio.m4a        the clip's sound (only if the original had any)
#       thumb.jpg        small preview picture for the library
#
# Unloading a project deletes frames/ (by far the biggest part) to save disk
# space; the rest stays, so the clip still shows in the library and in scene
# thumbnails. Loading makes frames/ again from the original video.
#
# A video that was only added to the library (not imported for frame stepping)
# has the same record with a frame_count of 0, and no frames/ or audio.m4a.

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Optional

from . import timebase
from .record import Record

# Bump when the folder layout or import settings change. Clips imported with
# an older version are imported again the next time they are opened.
FORMAT_VERSION = 1

FRAMES_DIR = "frames"
FRAME_PATTERN = "%06d.jpg"
AUDIO_FILE = "audio.m4a"
THUMB_FILE = "thumb.jpg"


@dataclass
class ClipInfo(Record):
    META_FILE = "clip.json"

    id: str                 # from the original file's contents (see library.clip_id)
    name: str               # original file name, e.g. "start_race3.mp4"
    source: str             # where the original was last seen
    frame_rate: str         # exact, e.g. "30000/1001" or "50"
    frame_count: int        # 0 = a video that hasn't been imported as a clip
    width: int
    height: int
    has_audio: bool = False
    imported_at: str = ""   # ISO date/time
    taken_at: str = ""      # when it was filmed, ISO date/time ("" = not looked up yet)
    length: float = 0.0     # seconds, as the video file says (see duration)
    tags: list[str] = field(default_factory=list)             # see labels.py
    details: dict[str, str] = field(default_factory=dict)     # "Wind strength": "15 kts"
    disk_bytes: int = 0     # space used by this clip's folder (0 = not measured yet)
    version: int = FORMAT_VERSION
    # Not saved: where this clip's folder is right now.
    folder: str = field(default="", compare=False)

    # --- frame rate ---------------------------------------------------------
    @property
    def rate(self) -> Fraction:
        return Fraction(self.frame_rate)

    @property
    def fps(self) -> float:
        return float(self.rate)

    @property
    def duration(self) -> float:
        return timebase.frame_to_seconds(self.frame_count, self.rate) or self.length

    # --- finding it ---------------------------------------------------------
    @property
    def source_folder(self) -> str:
        return str(Path(self.source).parent)

    @property
    def search_text(self) -> str:
        return " · ".join([self.name, *self.tags, *(f"{k} {v}" for k, v in self.details.items())])

    # --- files --------------------------------------------------------------
    def frame_path(self, n: int) -> Path:
        return self.frames_dir / (FRAME_PATTERN % n)

    @property
    def audio_path(self) -> Optional[Path]:
        return self.path / AUDIO_FILE if self.has_audio else None

    @property
    def thumb_path(self) -> Path:
        return self.path / THUMB_FILE

    @property
    def frames_dir(self) -> Path:
        return self.path / FRAMES_DIR

    @property
    def has_frames(self) -> bool:
        # False once the frames were deleted (its project was unloaded). The
        # last frame is checked: frames/ is only ever removed or added whole.
        return self.frame_path(self.frame_count - 1).is_file()

    def check(self):
        if self.version != FORMAT_VERSION or self.frame_count < 0:
            raise ValueError("not a complete, current-version clip")
