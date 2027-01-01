# src/telltale/core/ffmpeg.py
# Finding FFmpeg and reading basic facts about a video file.
#
# Prefers the FFmpeg bundled with the imageio-ffmpeg pip package, so the app
# behaves the same on every distro. Set IMAGEIO_FFMPEG_EXE to force a
# specific binary.

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Optional


class FFmpegMissing(Exception):
    pass


def ffmpeg_exe() -> str:
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        exe = shutil.which("ffmpeg")
        if not exe:
            raise FFmpegMissing(
                "FFmpeg not found. Install it with `pip install imageio-ffmpeg` "
                "or your distro's ffmpeg package."
            ) from None
        return exe


@cache
def major_version(exe: str) -> int:
    out = subprocess.run([exe, "-version"], capture_output=True, text=True).stdout
    m = re.search(r"ffmpeg version n?(\d+)", out)
    return int(m.group(1)) if m else 7


@dataclass
class ProbeResult:
    duration: Optional[float]   # seconds
    fps: Optional[float]        # as FFmpeg reports it, e.g. 29.97
    has_audio: bool
    taken_at: str               # when it was filmed, ISO date/time


def probe(src: Path) -> ProbeResult:
    # Reads FFmpeg's description of the file (no ffprobe needed).
    err = subprocess.run(
        [ffmpeg_exe(), "-hide_banner", "-nostdin", "-i", str(src)],
        capture_output=True,
        errors="replace",  # file names and titles can be in any encoding
    ).stderr

    duration = fps = None
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", err)
    if m:
        h, mnt, s = m.groups()
        duration = int(h) * 3600 + int(mnt) * 60 + float(s)

    video_line = next((line for line in err.splitlines() if "Video:" in line), "")
    m = re.search(r"(\d+(?:\.\d+)?)\s*fps", video_line) or re.search(
        r"(\d+(?:\.\d+)?)\s*tbr", video_line
    )
    if m:
        fps = float(m.group(1))

    has_audio = any("Audio:" in line for line in err.splitlines() if "Stream #" in line)
    return ProbeResult(duration, fps, has_audio, _taken_at(src, err))


def _taken_at(src: Path, description: str) -> str:
    # The date the camera saved in the video, in local time; failing that, the
    # file's own date. (GoPros save local time but label it UTC.)
    m = re.search(r"creation_?(?:date|time)\s*:\s*([\d-]+T[\d:]+)\S*?([+-]\d{4}|Z)", description)
    if m:
        t = datetime.strptime(m[1] + m[2], "%Y-%m-%dT%H:%M:%S%z")
        if t.year > 1980:  # cameras with no clock set say 1904 or 1970
            return (t if "GoPro" in description else t.astimezone()).strftime("%Y-%m-%dT%H:%M:%S")
    return datetime.fromtimestamp(src.stat().st_mtime).isoformat(timespec="seconds")
