# src/telltale/core/library.py
# The clip library: every imported clip lives in its own folder, named by its
# clip id (see clip.py for the layout).
#
# A clip's id comes from the contents of the original file, not its name or
# location, so a renamed or moved file is recognised instead of being imported
# a second time.
#
# A clip's frames can be deleted to save space (unload_clip) and are made again
# by importing the original video again; see core/storage.py for when.

from __future__ import annotations

import hashlib
import shutil
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import ffmpeg, ingest, timebase
from .clip import FRAMES_DIR, ClipInfo
from .ingest import ImportCancelled, ImportFailed, ProgressCallback
from .record import Store, folder_bytes

__all__ = ["Library", "clip_id", "ImportCancelled", "ImportFailed"]

_SAMPLE = 1024 * 1024  # bytes read from each end of the file for the id


def clip_id(src: Path) -> str:
    # Hash of the file size plus its first and last 1 MB. Video files carry
    # timestamps and an index at the start or end, so two different
    # recordings never match, and reading 2 MB is instant even for huge files.
    size = src.stat().st_size
    h = hashlib.sha1(str(size).encode())
    with open(src, "rb") as f:
        h.update(f.read(_SAMPLE))
        if size > _SAMPLE:
            f.seek(max(_SAMPLE, size - _SAMPLE))
            h.update(f.read(_SAMPLE))
    return h.hexdigest()[:16]


class Library(Store):
    FOLDER = "library"
    RECORD = ClipInfo
    file_id = staticmethod(clip_id)

    # --- looking clips up ---------------------------------------------------
    def clips(self) -> list[ClipInfo]:
        # Every imported clip, oldest first.
        return sorted(self.load_all(), key=lambda c: c.imported_at)

    def size_on_disk(self, cid: str) -> int:
        # Bytes used by a clip's folder. Measured once, then kept in clip.json.
        info = self.get(cid)
        if info and info.disk_bytes:
            return info.disk_bytes
        total = folder_bytes(self.root / cid)
        if info:
            info.disk_bytes = total
            info.save()
        return total

    def total_size(self, clips: Optional[list[ClipInfo]] = None) -> int:
        return sum(c.disk_bytes or self.size_on_disk(c.id)
                   for c in (self.clips() if clips is None else clips))

    # --- unloading / loading frames -------------------------------------------
    def frames_bytes(self, info: ClipInfo) -> int:
        # Space the clip's frames take up (what unloading it would free).
        if not info.has_frames:
            return 0
        others = sum(f.stat().st_size for f in info.path.iterdir() if f.is_file())
        return max(0, self.size_on_disk(info.id) - others)

    def unload_clip(self, cid: str) -> int:
        # Delete a clip's frames, keeping its record, thumbnail and sound.
        # Returns the bytes freed.
        info = self.get(cid)
        if info is None:
            return 0
        before = self.size_on_disk(cid)
        trash = info.path / (FRAMES_DIR + ".trash")
        shutil.rmtree(trash, ignore_errors=True)
        if info.frames_dir.exists():
            info.frames_dir.rename(trash)  # all at once, so frames/ is never half there
        shutil.rmtree(trash, ignore_errors=True)
        info.disk_bytes = folder_bytes(info.path)
        info.save()
        return max(0, before - info.disk_bytes)

    def _reload(self, info: ClipInfo, src: Path, progress: ProgressCallback,
                cancel: Optional[threading.Event]) -> ClipInfo:
        # Make an unloaded clip's frames again from its original video, `src`.
        # Frame numbers stay the same, so sync, zoom and drawings in scenes
        # still line up.
        work = self.root / f"{info.id}.reload.part"
        shutil.rmtree(work, ignore_errors=True)
        try:
            info.frame_count, w, h = ingest.extract(src, work, info.rate, False, info.duration,
                                                    progress, cancel)
            if (w, h) != (info.width, info.height):
                raise ImportFailed(
                    f"{src.name} now gives {w}×{h} pictures instead of "
                    f"{info.width}×{info.height}, so drawings wouldn't line up.")
            shutil.rmtree(info.frames_dir, ignore_errors=True)  # any partial leftovers
            (work / FRAMES_DIR).rename(info.frames_dir)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        info.disk_bytes = folder_bytes(info.path)
        info.save()
        return info

    # --- importing ----------------------------------------------------------
    def import_clip(
        self,
        src: Path | str,
        progress: ProgressCallback = ingest.no_progress,
        cancel: Optional[threading.Event] = None,
    ) -> ClipInfo:
        # Import `src`, or return the existing import (making its frames again
        # if they were unloaded). Runs for a while on big files, so the app
        # calls this from a background thread.
        src = Path(src).resolve()
        if not src.is_file():
            raise ImportFailed(f"File not found: {src}")
        existing = self.find(src)
        if existing:
            return existing if existing.has_frames else self._reload(existing, src, progress, cancel)

        cid = clip_id(src)
        final = self.root / cid
        work = self.root / f"{cid}.part"
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(final, ignore_errors=True)  # an old-format import

        video = ffmpeg.probe(src)
        rate = timebase.snap_frame_rate(video.fps or 25.0)
        has_audio = video.has_audio
        try:
            try:
                count, w, h = ingest.extract(src, work, rate, has_audio, video.duration,
                                             progress, cancel)
            except ImportFailed:
                if not has_audio:
                    raise
                # Unusual audio shouldn't stop the video importing: retry without it.
                shutil.rmtree(work)
                has_audio = False
                count, w, h = ingest.extract(src, work, rate, has_audio, video.duration,
                                             progress, cancel)
            info = ClipInfo(
                id=cid,
                name=src.name,
                source=str(src),
                frame_rate=str(rate),  # "30000/1001" or "50"
                frame_count=count,
                width=w,
                height=h,
                has_audio=has_audio,
                imported_at=datetime.now().isoformat(timespec="microseconds"),  # orders batch imports
                disk_bytes=folder_bytes(work),
                folder=str(work),
            )
            info.save()
            work.rename(final)
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise
        info.folder = str(final)
        return info
