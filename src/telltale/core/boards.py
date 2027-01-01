# src/telltale/core/boards.py
# Boards: still images or diagrams (course maps, start-line plans, rule
# diagrams…) that can go in a scene's view and be drawn on, like a clip.
#
#   <data>/boards/<board id>/
#       board.json       this record
#       image.png        the picture, cleaned up (see below)
#       thumb.jpg        small preview for the library
#
# On import every picture is stored as a PNG: transparent areas become white
# (diagrams are usually drawn on white), and very large pictures are scaled
# down so they stay quick to draw. The original file is never changed.
#
# Like clips, a board's id comes from the file's contents, so a renamed or
# moved file is recognised instead of being imported twice.
#
# There are also two built-in blank boards, "blank-light" (white) and
# "blank-dark" (black). They're made when first needed and aren't listed with
# the imported ones.
#
# No Qt in here. OpenCV reads PNG, JPEG, BMP, WebP, TIFF and (OpenCV 4.11+)
# GIF; for anything else, such as SVG, the app passes a `fallback` reader
# that uses Qt.

from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import cv2
import numpy as np

from .clip import THUMB_FILE
from .ingest import ImportFailed, write_image, write_thumbnail
from .record import Record, Store, clean_name, folder_bytes

__all__ = ["BoardInfo", "BoardLibrary", "board_id", "load_image", "IMAGE_EXTENSIONS",
           "ImportFailed"]

# Bump when the folder layout or import settings change (re-import needed).
FORMAT_VERSION = 1
IMAGE_FILE = "image.png"
MAX_SIDE = 4096          # longer side, in pixels, after import
BLANKS = {"light": 255, "dark": 0}   # colour scheme: grey level

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff", ".gif", ".svg"}

# A reader for formats OpenCV can't open: path -> RGBA picture (H × W × 4,
# uint8), or None if it can't read it either.
Fallback = Callable[[Path], Optional[np.ndarray]]


@dataclass
class BoardInfo(Record):
    META_FILE = "board.json"

    id: str
    name: str               # shown in the library; starts as the file name without extension
    source: str             # where the original was last seen
    width: int
    height: int
    imported_at: str = ""
    version: int = FORMAT_VERSION
    # Not saved: where this board's folder is right now.
    folder: str = field(default="", compare=False)

    @property
    def is_blank(self) -> bool:
        return self.id.startswith("blank-")

    @property
    def image_path(self) -> Path:
        return self.path / IMAGE_FILE

    @property
    def thumb_path(self) -> Path:
        return self.path / THUMB_FILE

    def check(self):
        if self.version != FORMAT_VERSION or not self.image_path.is_file():
            raise ValueError("not a complete, current-version board")


def board_id(src: Path) -> str:
    # Hash of the whole file (pictures are small enough to read in full).
    return hashlib.sha1(Path(src).read_bytes()).hexdigest()[:16]


def load_image(board: BoardInfo) -> np.ndarray:
    # The board's picture as an RGB array (H × W × 3), ready to show.
    bgr = cv2.imdecode(np.fromfile(board.image_path, dtype=np.uint8), cv2.IMREAD_COLOR)
    if bgr is None:
        raise IOError(f"Could not read the picture for board “{board.name}”")
    return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)


def to_bgr(img: np.ndarray, rgba_order: bool = False) -> np.ndarray:
    # Any decoded picture -> 3-channel BGR. Grey stays grey; transparent
    # areas are laid over white. `rgba_order`: channels are R,G,B(,A).
    if img.dtype == np.uint16:          # 16-bit PNG / TIFF
        img = (img // 257).astype(np.uint8)
    elif img.dtype != np.uint8:         # floating-point TIFF
        scale = 255.0 if float(img.max()) <= 1.0 else 1.0
        img = np.clip(img * scale, 0, 255).astype(np.uint8)
    if img.ndim == 2:
        return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    channels = img.shape[2]
    if channels == 1:
        return cv2.cvtColor(img[:, :, 0], cv2.COLOR_GRAY2BGR)
    if channels == 2:                   # grey + transparency
        img = np.dstack([img[:, :, 0]] * 3 + [img[:, :, 1]])
        channels = 4
    if channels == 4:
        colour = img[:, :, :3].astype(np.float32)
        alpha = img[:, :, 3:4].astype(np.float32) / 255.0
        img = (colour * alpha + 255.0 * (1.0 - alpha)).round().astype(np.uint8)
    else:
        img = img[:, :, :3]
    return cv2.cvtColor(img, cv2.COLOR_RGB2BGR) if rgba_order else np.ascontiguousarray(img)


class BoardLibrary(Store):
    FOLDER = "boards"
    RECORD = BoardInfo
    file_id = staticmethod(board_id)

    def boards(self) -> list[BoardInfo]:
        # Every imported board, oldest first.
        return sorted((b for b in self.load_all() if not b.is_blank),
                      key=lambda b: b.imported_at)

    def blank(self, added: str, shown: str) -> BoardInfo:
        # The blank board added in the `added` colour scheme ("light" or
        # "dark"), looking like the `shown` one. Scenes save its id, so they
        # always know the colour it was added in.
        info = self.get(f"blank-{shown}") or self._store(
            f"blank-{shown}", "Blank", "", np.full((1080, 1920, 3), BLANKS[shown], np.uint8))
        info.id = f"blank-{added}"
        return info

    def total_size(self, boards: Optional[list[BoardInfo]] = None) -> int:
        return sum(folder_bytes(b.path) for b in (self.boards() if boards is None else boards))

    def rename(self, bid: str, name: str) -> BoardInfo:
        info = self.get(bid)
        if info is None:
            raise KeyError(f"No board with id {bid}")
        info.name = clean_name(name)
        info.save()
        return info

    # --- importing --------------------------------------------------------------
    def import_board(self, src: Path | str, fallback: Optional[Fallback] = None) -> BoardInfo:
        # Import a picture (or return the existing import). Quick, so the app
        # calls it directly rather than from a background thread.
        src = Path(src).resolve()
        if not src.is_file():
            raise ImportFailed(f"File not found: {src}")
        existing = self.find(src)
        if existing:
            return existing

        bgr = _decode(src, fallback)
        h, w = bgr.shape[:2]
        if max(w, h) > MAX_SIDE:
            scale = MAX_SIDE / max(w, h)
            bgr = cv2.resize(bgr, (max(1, round(w * scale)), max(1, round(h * scale))),
                             interpolation=cv2.INTER_AREA)
        return self._store(board_id(src), src.stem, str(src), bgr)

    def _store(self, bid: str, name: str, source: str, bgr: np.ndarray) -> BoardInfo:
        final = self.root / bid
        work = self.root / f"{bid}.part"
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(final, ignore_errors=True)  # an old-format import
        try:
            work.mkdir(parents=True)
            write_image(work / IMAGE_FILE, bgr)
            write_thumbnail(bgr, work / THUMB_FILE)
            info = BoardInfo(
                id=bid,
                name=name,
                source=source,
                width=bgr.shape[1],
                height=bgr.shape[0],
                imported_at=datetime.now().isoformat(timespec="microseconds"),
                folder=str(work),
            )
            info.save()
            work.rename(final)
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise
        info.folder = str(final)
        return info


def _decode(src: Path, fallback: Optional[Fallback]) -> np.ndarray:
    img = None
    if src.suffix.lower() != ".svg":
        img = cv2.imdecode(np.fromfile(src, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
        if img is not None:
            return to_bgr(img)
    if fallback is not None:
        rgba = fallback(src)
        if rgba is not None and rgba.size:
            return to_bgr(rgba, rgba_order=True)
    raise ImportFailed(f"{src.name} isn't a picture that can be opened "
                       "(PNG, JPEG, BMP, WebP, TIFF, GIF or SVG).")
