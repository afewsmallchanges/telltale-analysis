# Frames for the screen: decoded at screen size, ahead of time, on threads.

import threading

import cv2
from videogen import make_clip, read_index

from telltale.core import frames as frames_mod
from telltale.core.frames import FrameSource


def rgb(bgra):
    return cv2.cvtColor(bgra, cv2.COLOR_BGRA2RGB)


def test_pictures_full_and_screen_size(library, videos):
    info = library.import_clip(make_clip(videos / "a.mp4", 1280, 720, "25", 40))
    fs = FrameSource(info, cache_mb=64)
    full = fs.picture(7)
    assert full.shape == (720, 1280, 4) and (full[..., 3] == 255).all()   # BGRA, opaque
    assert read_index(rgb(full)) == 7
    # BGRA really is blue-green-red: same pixels as the RGB frame, reordered
    assert (rgb(full) == fs.frame(7)).mean() > 0.99
    small = fs.picture(7, (640, 360))
    assert small.shape == (360, 640, 4)
    assert read_index(cv2.resize(rgb(small), (1280, 720))) == 7
    assert fs.picture(7, (5000, 3000)).shape == full.shape        # never enlarged
    assert fs.picture(7, (1280, 720)) is fs.picture(7)            # full size = None, cached once
    assert fs.picture(10**6).shape == full.shape                  # clamped


def test_prefetch_decodes_ahead_on_other_threads(library, videos):
    info = library.import_clip(make_clip(videos / "a.mp4", 640, 360, "25", 30))
    fs = FrameSource(info, cache_mb=64)
    seen = set()
    real = fs._read

    def spy(n, reduce=1):
        seen.add(threading.current_thread().name)
        return real(n, reduce)
    fs._read = spy
    fs.prefetch(range(5, 10), (320, 180))
    pictures = [fs.picture(n, (320, 180)) for n in range(5, 10)]   # waits for them
    assert [read_index(cv2.resize(rgb(p), (640, 360))) for p in pictures] == list(range(5, 10))
    assert seen and all(name.startswith("frames") for name in seen)
    assert len(fs._pending) == 0

    # A new prefetch drops earlier requests that haven't started
    fs.prefetch(range(20, 30))
    fs.prefetch([1, 2])
    assert all(k[0] in (1, 2) or f.running() or f.done() for k, f in list(fs._pending.items()))
    assert read_index(rgb(fs.picture(2))) == 2
    fs.close()
    assert not fs._pending and not fs._cache


def test_cache_stays_within_its_limit(library, videos):
    info = library.import_clip(make_clip(videos / "a.mp4", 640, 360, "25", 30))
    fs = FrameSource(info, cache_mb=2)        # 640×360 BGRA ≈ 0.9 MB: two fit
    for n in range(10):
        fs.picture(n)
    assert len(fs._cache) == 2 and fs._cached_bytes <= 2 * 1024 * 1024
    assert [k[0] for k in fs._cache] == [8, 9]
    assert FrameSource(info, cache_mb=0).picture(3) is not None   # no cache at all


def test_decode_threads():
    assert 2 <= frames_mod.decode_threads() <= 8
