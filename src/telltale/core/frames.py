# frames.py
# Reading an imported clip's frames (one JPEG per frame, see clip.py), with
# a cache, and decoding ahead on background threads.
#
# picture(n, size) gives a frame ready for the screen: BGRA (H × W × 4), the
# layout Qt draws without converting (QImage.Format_RGB32), shrunk to `size`
# (the picture's size on screen) or full size when size is None. Decoding,
# shrinking and converting all run in OpenCV, which lets other threads run
# meanwhile, so several views decode at once on several CPU cores:
#   request(n, size)          start decoding a frame now (to be shown next)
#   prefetch(frames, size)    decode these in the background, dropping any
#                             earlier requests not in the list
#   picture(n, size)          the frame: from the cache, by waiting for its
#                             decode, or by decoding it right here.
# No Qt in here.

from __future__ import annotations

import os
import threading
from collections import OrderedDict
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from typing import Iterable, Optional

import cv2
import numpy as np

from . import timebase
from .clip import ClipInfo

Size = Optional[tuple[int, int]]   # (width, height) to shrink to; None = full size

_pool: Optional[ThreadPoolExecutor] = None
_pool_lock = threading.Lock()


def decode_threads() -> int:
    # One per CPU thread, leaving one for the window; at least 2, at most 8.
    return max(2, min(8, (os.cpu_count() or 2) - 1))


def _executor() -> ThreadPoolExecutor:
    # One pool of decode threads shared by every clip (made when first needed).
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=decode_threads(), thread_name_prefix="frames")
        return _pool


class FrameSource:
    def __init__(self, info: ClipInfo, cache_mb: int = 256):
        self.info = info
        self.fps = info.fps
        self.width = info.width
        self.height = info.height
        self.frame_count = info.frame_count
        self._cache_limit = max(0, cache_mb) * 1024 * 1024    # bytes
        self._cache: OrderedDict[tuple[int, Size], np.ndarray] = OrderedDict()
        self._cached_bytes = 0
        self._pending: dict[tuple[int, Size], Future] = {}
        self._lock = threading.Lock()

    # --- frames for the screen --------------------------------------------------
    def picture(self, n: int, size: Size = None) -> np.ndarray:
        # Frame n (clamped to the clip) as BGRA at `size` (None: full size).
        key = (self.clamp(n), self._fit(size))
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None:
                self._cache.move_to_end(key)
                return hit
            future = self._pending.get(key)
        if future is not None:
            try:
                return future.result()       # being decoded: wait for it
            except CancelledError:
                pass
        return self._decode(*key)            # not asked for yet: decode it here

    def request(self, n: int, size: Size = None):
        # Start decoding frame n now, if it isn't cached or on its way.
        self._submit((self.clamp(n), self._fit(size)))

    def prefetch(self, frames: Iterable[int], size: Size = None):
        # Decode these frames in the background, in this order. Earlier
        # requests that aren't wanted any more, and haven't started, are dropped.
        size = self._fit(size)
        wanted = [(self.clamp(n), size) for n in frames]
        keep = set(wanted)
        with self._lock:
            stale = [(k, f) for k, f in self._pending.items() if k not in keep]
        for key, future in stale:
            if future.cancel():
                with self._lock:
                    self._pending.pop(key, None)
        for key in wanted:
            self._submit(key)

    def close(self):
        # Stop decoding for this clip (it's no longer shown).
        with self._lock:
            pending = list(self._pending.values())
            self._pending.clear()
            self._cache.clear()
            self._cached_bytes = 0
        for future in pending:
            future.cancel()

    # --- full-size RGB (tests, exports) -----------------------------------------
    def frame(self, n: int) -> np.ndarray:
        # Frame n (clamped) as a full-size H × W × 3 RGB array; not cached.
        return cv2.cvtColor(self._read(self.clamp(n)), cv2.COLOR_BGR2RGB)

    # --- details ----------------------------------------------------------------
    def _fit(self, size: Size) -> Size:
        # Full size if `size` isn't smaller (never enlarge).
        if size is None:
            return None
        w, h = int(size[0]), int(size[1])
        if w >= self.width or h >= self.height or w < 1 or h < 1:
            return None
        return (w, h)

    def _submit(self, key: tuple[int, Size]):
        with self._lock:
            if key in self._cache or key in self._pending:
                return
            future = _executor().submit(self._decode, *key)
            self._pending[key] = future
        future.add_done_callback(lambda _f, k=key: self._done(k))

    def _done(self, key):
        with self._lock:
            self._pending.pop(key, None)

    def _read(self, n: int, reduce: int = 1) -> np.ndarray:
        # The JPEG for frame n, decoded as BGR. `reduce` 2 or 4 decodes at
        # 1/2 or 1/4 size, which is a little quicker.
        flag = {2: cv2.IMREAD_REDUCED_COLOR_2, 4: cv2.IMREAD_REDUCED_COLOR_4}.get(reduce, cv2.IMREAD_COLOR)
        buf = np.fromfile(self.info.frame_path(n), dtype=np.uint8)
        bgr = cv2.imdecode(buf, flag)
        if bgr is None:
            raise IOError(f"Could not decode frame {n} of {self.info.name}")
        return bgr

    def _decode(self, n: int, size: Size) -> np.ndarray:
        # Runs on a decode thread (or the caller's): read, shrink, convert, cache.
        reduce = 1
        if size is not None:
            for r in (4, 2):
                if size[0] * r <= self.width and size[1] * r <= self.height:
                    reduce = r
                    break
        bgr = self._read(n, reduce)
        if size is not None and (bgr.shape[1], bgr.shape[0]) != size:
            bgr = cv2.resize(bgr, size, interpolation=cv2.INTER_AREA)
        bgra = cv2.cvtColor(bgr, cv2.COLOR_BGR2BGRA)
        self._store((n, size), bgra)
        return bgra

    def _store(self, key, img: np.ndarray):
        if not self._cache_limit or img.nbytes > self._cache_limit:
            return
        with self._lock:
            if key in self._cache:
                return
            self._cache[key] = img
            self._cached_bytes += img.nbytes
            while self._cached_bytes > self._cache_limit:
                _k, old = self._cache.popitem(last=False)
                self._cached_bytes -= old.nbytes

    def clamp(self, n: int) -> int:
        return max(0, min(int(n), self.frame_count - 1))

    def timestamp(self, n: int) -> float:
        # Seconds from the start of the clip to frame n.
        return timebase.frame_to_seconds(n, self.info.rate)

    def timecode(self, n: int) -> str:
        # mm:ss.ff label, where ff is the frame number within the second.
        return timebase.timecode(n, self.info.rate)
