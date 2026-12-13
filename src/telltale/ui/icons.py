# icons.py
# Loads the SVG icons in ui/icons/. Edit the SVGs to restyle buttons.
#
# The plain one-colour icons are drawn in INK (#e1e1e6, light grey, for the
# dark scheme). For the light scheme a copy of each icon is made with INK
# swapped for the scheme's icon colour, in the app's data folder
# (cache/icons/<scheme>/). Coloured icons (arrow, bendy…) aren't changed.
# Icons on top of the video (crop, split) always use the dark-scheme copy.

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QAbstractButton

from ..core import paths
from . import theme

ICON_DIR = Path(__file__).parent / "icons"
ICON_PX = 24
INK = "#e1e1e6"


def icon_path(name: str, on_video: bool = False) -> Path:
    t = theme.DARK if on_video else theme.current()
    original = ICON_DIR / f"{name}.svg"
    if t.icon.lower() == INK:
        return original
    folder = paths.data_dir() / "cache" / "icons" / t.name
    copy = folder / f"{name}.svg"
    text = original.read_text(encoding="utf-8")
    recoloured = text.replace(INK, t.icon).replace(INK.upper(), t.icon)
    try:
        if not copy.is_file() or copy.read_text(encoding="utf-8") != recoloured:
            folder.mkdir(parents=True, exist_ok=True)
            copy.write_text(recoloured, encoding="utf-8")
    except OSError:
        return original  # can't write the copy: the dark-scheme icon still works
    return copy


def icon(name: str, on_video: bool = False) -> QIcon:
    # The icon for the current colour scheme (it doesn't change by itself:
    # use set_icon to keep a button's icon matching the scheme).
    return QIcon(str(icon_path(name, on_video)))


def set_icon(button: QAbstractButton, name: str, on_video: bool = False):
    # Give `button` this icon, and swap it when the colour scheme changes.
    theme.on_change(button, lambda _t: button.setIcon(icon(name, on_video)))
