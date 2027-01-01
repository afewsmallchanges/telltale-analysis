# src/telltale/core/library.py
# The clip library: every video lives in its own folder, named by its clip id
# (see clip.py for the layout). One that's only been added (add_video) takes up
# next to no space; importing it as a clip makes its frames.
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
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional

from . import ffmpeg, ingest, timebase
from .clip import FRAMES_DIR, THUMB_FILE, ClipInfo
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
    def videos(self) -> list[ClipInfo]:
        # Every video, imported as a clip or not, oldest first.
        return sorted(self.load_all(), key=lambda c: c.imported_at)

    def clips(self) -> list[ClipInfo]:
        return [c for c in self.videos() if c.frame_count]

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

    def fill_dates(self):
        # Look up when clips were filmed, for those imported before that was saved.
        for info in self.load_all():
            if not info.taken_at and Path(info.source).is_file():
                info.taken_at = ffmpeg.probe(Path(info.source)).taken_at
                info.save()

    # --- tags and details (see labels.py) -----------------------------------
    def tags(self) -> list[str]:
        # Every tag in use.
        return sorted({t for c in self.load_all() for t in c.tags}, key=str.casefold)

    def label(self, cids: Iterable[str], add: Iterable[str], drop: Iterable[str],
              details: dict[str, str]):
        # Add and remove tags, and set details ("" removes one).
        for info in filter(None, map(self.get, cids)):
            info.tags = sorted(set(info.tags) - set(drop) | set(add), key=str.casefold)
            info.details = {k: v for k, v in {**info.details, **details}.items() if v}
            info.save()

    def rename_details(self, names: dict[str, str]):
        # names: old name -> new name
        for info in self.load_all():
            if names.keys() & info.details.keys():
                info.details = {names.get(k, k): v for k, v in info.details.items()}
                info.save()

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
    def add_video(
        self,
        src: Path | str,
        progress: ProgressCallback = ingest.no_progress,
        cancel: Optional[threading.Event] = None,
    ) -> ClipInfo:
        # Add `src` without importing it: just its record and a thumbnail.
        src = _checked(src)
        existing = self.find(src)
        if existing:
            return existing
        video = ffmpeg.probe(src)
        img = ingest.grab_picture(src, (video.duration or 0) / 10)
        with self._new_folder(src) as work:
            work.mkdir()
            ingest.write_thumbnail(img, work / THUMB_FILE)
            return self._keep(src, work, video, 0, img.shape[1], img.shape[0], video.has_audio)

    def import_clip(
        self,
        src: Path | str,
        progress: ProgressCallback = ingest.no_progress,
        cancel: Optional[threading.Event] = None,
    ) -> ClipInfo:
        # Import `src`, or return the existing import (making its frames again
        # if they were unloaded). Runs for a while on big files, so the app
        # calls this from a background thread.
        src = _checked(src)
        existing = self.find(src)
        if existing and existing.frame_count:
            return existing if existing.has_frames else self._reload(existing, src, progress, cancel)

        video = ffmpeg.probe(src)
        rate = timebase.snap_frame_rate(video.fps or 25.0)
        has_audio = video.has_audio
        with self._new_folder(src) as work:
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
            return self._keep(src, work, video, count, w, h, has_audio, existing)

    @contextmanager
    def _new_folder(self, src: Path):
        # Somewhere to put a video together; gone afterwards if it failed.
        work = self.root / f"{clip_id(src)}.part"
        shutil.rmtree(work, ignore_errors=True)
        try:
            yield work
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _keep(self, src: Path, work: Path, video: ffmpeg.ProbeResult, count: int, w: int, h: int,
              has_audio: bool, before: Optional[ClipInfo] = None) -> ClipInfo:
        # Write the record and move the finished folder into the library, in
        # place of `before` (the same video, added but not imported) if given.
        final = self.root / clip_id(src)
        info = ClipInfo(
            id=final.name,
            name=src.name,
            source=str(src),
            frame_rate=str(timebase.snap_frame_rate(video.fps or 25.0)),  # "30000/1001" or "50"
            frame_count=count,
            width=w,
            height=h,
            has_audio=has_audio,
            imported_at=datetime.now().isoformat(timespec="microseconds"),  # orders batch imports
            taken_at=video.taken_at,
            length=video.duration or 0.0,
            tags=before.tags if before else [],
            details=before.details if before else {},
            disk_bytes=folder_bytes(work),
            folder=str(work),
        )
        info.save()
        shutil.rmtree(final, ignore_errors=True)  # `before`, or an old-format import
        work.rename(final)
        info.folder = str(final)
        return info


def _checked(src: Path | str) -> Path:
    src = Path(src).resolve()
    if not src.is_file():
        raise ImportFailed(f"File not found: {src}")
    return src
