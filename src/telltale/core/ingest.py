# src/telltale/core/ingest.py
# Turns a video file into a clip folder: one JPEG per frame, plus the audio
# and a thumbnail. (Library.import_clip decides where the folder goes.)
#
# Why one JPEG per frame: normal H.264/H.265 footage only stores a complete
# picture every few seconds, so stepping *backwards* one frame means decoding
# everything since that picture (~250 ms at 1080p). With each frame in its
# own file, showing any frame is one JPEG decode (~6 ms at 1080p), in either
# direction. The cost is disk space: ~100-300 KB per 1080p frame.

from __future__ import annotations

import subprocess
import tempfile
import threading
from fractions import Fraction
from pathlib import Path
from typing import Callable, Optional, Sequence

import cv2
import numpy as np

from . import ffmpeg
from .clip import AUDIO_FILE, FRAME_PATTERN, FRAMES_DIR, THUMB_FILE

JPEG_QUALITY = 3      # FFmpeg -q:v scale, 2 (best) .. 31 (worst)
AUDIO_BITRATE = "192k"
THUMB_WIDTH = 320

ProgressCallback = Callable[[float], object]


def no_progress(_fraction: float):
    pass


class ImportCancelled(Exception):
    pass


class ImportFailed(Exception):
    pass


def build_command(src: Path, dest: Path, rate: Fraction, with_audio: bool, exe: str) -> list[str]:
    cmd = [exe, "-hide_banner", "-nostdin", "-y",
           "-progress", "pipe:1", "-nostats",
           "-i", str(src)]

    # Video -> frames/000000.jpg ... at an exact, constant frame rate, so
    # "frame N" always means the same moment in time.
    cmd += ["-map", "0:v:0"]
    cmd += ["-fps_mode", "cfr"] if ffmpeg.major_version(exe) >= 5 else ["-vsync", "cfr"]
    cmd += ["-r", f"{rate.numerator}/{rate.denominator}",
            "-c:v", "mjpeg", "-q:v", str(JPEG_QUALITY), "-pix_fmt", "yuvj420p",
            "-start_number", "0",
            str(dest / FRAMES_DIR / FRAME_PATTERN)]

    # Audio -> audio.m4a. Silence is added where there's none (sound can start
    # later than the picture), so a moment is at the same time in both.
    if with_audio:
        cmd += ["-map", "0:a:0", "-af", "aresample=async=1:first_pts=0", "-c:a", "aac", "-b:a", AUDIO_BITRATE,
                str(dest / AUDIO_FILE)]
    return cmd


def extract(
    src: Path,
    dest: Path,
    rate: Fraction,
    with_audio: bool,
    duration: Optional[float] = None,
    progress: ProgressCallback = no_progress,
    cancel: Optional[threading.Event] = None,
) -> tuple[int, int, int]:
    # Fills the (empty) folder `dest`. Returns (frame_count, width, height).
    # `progress` gets values 0.0-1.0; setting `cancel` raises ImportCancelled.
    # On failure, `dest` may be left half-filled: the caller deletes it.
    (dest / FRAMES_DIR).mkdir(parents=True, exist_ok=True)
    cmd = build_command(src, dest, rate, with_audio, ffmpeg.ffmpeg_exe())
    with (tempfile.TemporaryFile("w+", errors="replace") as log,
          subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=log, text=True) as proc):
        try:
            for line in proc.stdout:
                if cancel is not None and cancel.is_set():
                    raise ImportCancelled()
                key, _, value = line.strip().partition("=")
                if key == "out_time_us" and duration and value.isdigit():
                    progress(min(int(value) / 1e6 / duration, 0.99))
            failed = proc.wait() != 0
        finally:
            proc.kill()  # does nothing if it has finished
        if failed:
            log.seek(0)
            tail = "".join(log.readlines()[-15:]).strip()
            raise ImportFailed(f"FFmpeg could not import {src.name}:\n{tail}")

    frames = sorted((dest / FRAMES_DIR).glob("*.jpg"))
    if not frames:
        raise ImportFailed(f"No video frames found in {src.name}")
    # The library's thumbnail is taken 10% in (skips black starts).
    img = cv2.imdecode(np.fromfile(frames[len(frames) // 10], dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ImportFailed(f"Could not read the frames made from {src.name}")
    write_thumbnail(img, dest / THUMB_FILE)
    progress(1.0)
    return len(frames), img.shape[1], img.shape[0]


def grab_picture(src: Path, seconds: float) -> np.ndarray:
    # One picture from a video, without importing it.
    for at in (seconds, 0):  # (the length it was worked out from can be wrong)
        out = subprocess.run(
            [ffmpeg.ffmpeg_exe(), "-v", "error", "-nostdin", "-ss", f"{at:.3f}", "-i", str(src),
             "-map", "0:v:0", "-frames:v", "1", "-c:v", "mjpeg", "-q:v", "3",
             "-pix_fmt", "yuvj420p", "-f", "image2pipe", "-"], capture_output=True)
        if out.stdout:
            return cv2.imdecode(np.frombuffer(out.stdout, dtype=np.uint8), cv2.IMREAD_COLOR)
    raise ImportFailed(f"FFmpeg could not read {src.name}:\n"
                       + out.stderr.decode(errors="replace").strip()[-1500:])


def write_image(path: Path, img: np.ndarray, params: Sequence[int] = ()):
    # (cv2.imwrite can't handle every file name on Windows.)
    ok, buf = cv2.imencode(path.suffix, img, params)
    if not ok:
        raise ImportFailed(f"Could not save {path.name}")
    buf.tofile(path)


def write_thumbnail(img: np.ndarray, out: Path):
    # Small preview of a clip or board for the library.
    h, w = img.shape[:2]
    small = cv2.resize(img, (THUMB_WIDTH, max(1, round(h * THUMB_WIDTH / w))),
                       interpolation=cv2.INTER_AREA if w > THUMB_WIDTH else cv2.INTER_LINEAR)
    write_image(out, small, [cv2.IMWRITE_JPEG_QUALITY, 85])
