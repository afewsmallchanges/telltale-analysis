# theme.py
# Colour schemes: Light, Dark, or System (follows the computer's setting,
# and changes along with it). Chosen in File → Settings → Appearance or
# View → Colour scheme, and applied straight away without a restart.
#
# How a widget follows the scheme:
#   - Most widgets just use the palette, which apply() sets.
#   - Widgets with a style sheet, or an icon, register a hook with
#     on_change() / styled(): it runs now and again after every change.
#   - Widgets that paint themselves read current() in paintEvent; every
#     widget is repainted after a change.
# The bars around the picture follow the scheme (black / white), but the
# controls drawn on top of the video (timer badge, crop and split buttons)
# stay dark in both, so they look the same over any footage.

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QWidget

from .. import settings

MODES = {"system": "System", "light": "Light", "dark": "Dark"}


@dataclass(frozen=True)
class Theme:
    name: str            # "dark" or "light"
    # Palette
    window: str          # backgrounds of screens and panels
    base: str            # lists, text boxes, grids
    alt_base: str
    button: str
    text: str
    muted: str           # secondary text (subtitles, sync readout)
    disabled: str        # disabled text
    accent: str          # selection highlight
    # Icons: the colour of the plain (one-colour) icons
    icon: str
    # Borders and controls in style sheets
    border: str          # box outlines, swatch rings
    control: str         # segmented buttons (Quick | Hold …)
    control_hover: str
    strong: str          # the most contrasting colour: chosen swatch ring, current layout
    groove: str          # timeline bar background
    groove_disabled: str
    handle: str          # timeline handle
    handle_border: str
    empty_view: str      # an empty view (the "+")
    video_bg: str        # around the picture in a view (letterbox bars)
    add: str             # the "+" and its label
    add_hover: str
    card: str            # notice bars (e.g. unloaded project)
    card_border: str
    # Painted widgets
    jog_face: str
    jog_rim: str
    jog_knob: str
    jog_arrows: str
    picker_free: str     # layout picker cells
    picker_blocked: str

    @property
    def is_dark(self) -> bool:
        return self.name == "dark"

    def qcolor(self, field: str) -> QColor:
        return QColor(getattr(self, field))


DARK = Theme(
    name="dark",
    window="#202024", base="#121214", alt_base="#202024", button="#202024",
    text="#e1e1e6", muted="#a0a0a8", disabled="#6e6e73", accent="#e1283c",
    icon="#e1e1e6",
    border="#4a4a52", control="#2a2a2f", control_hover="#36363c", strong="#f2f2f5",
    groove="#3a3a40", groove_disabled="#55555c", handle="#f2f2f5", handle_border="#55555c",
    empty_view="#101012", video_bg="#000000", add="#8a8a92", add_hover="#f2f2f5",
    card="#2a2a30", card_border="#44444c",
    jog_face="#3a3a40", jog_rim="#6e6e76", jog_knob="#96969e", jog_arrows="#a0a0a8",
    picker_free="#3a3a40", picker_blocked="#242428",
)

LIGHT = Theme(
    name="light",
    window="#ececf0", base="#ffffff", alt_base="#f5f5f7", button="#e4e4e9",
    text="#1c1c20", muted="#62626a", disabled="#a8a8ae", accent="#e1283c",
    icon="#2c2c32",
    border="#b8b8c0", control="#e4e4e9", control_hover="#d6d6dc", strong="#1c1c20",
    groove="#cdcdd4", groove_disabled="#b4b4bc", handle="#ffffff", handle_border="#8a8a92",
    empty_view="#dcdce2", video_bg="#ffffff", add="#74747e", add_hover="#1c1c20",
    card="#f6f6f8", card_border="#c4c4cc",
    jog_face="#d9d9df", jog_rim="#8a8a94", jog_knob="#5e5e68", jog_arrows="#6a6a74",
    picker_free="#c6c6ce", picker_blocked="#e4e4e9",
)

_current: Theme = DARK
_hooked_system = False
_applying = False


def current() -> Theme:
    return _current


def mode() -> str:
    m = str(settings.appearance.colour_scheme)
    return m if m in MODES else "system"


def system_is_dark() -> bool:
    # The computer's own setting; dark if it can't be told (the app's
    # original look). Qt 6.5+ knows it on Windows, macOS, KDE and GNOME.
    app = QApplication.instance()
    hints = app.styleHints() if app else None
    scheme = getattr(hints, "colorScheme", lambda: None)()
    if scheme == Qt.ColorScheme.Light:
        return False
    return True


def resolve(m: Optional[str] = None) -> Theme:
    m = m or mode()
    if m == "system":
        return DARK if system_is_dark() else LIGHT
    return LIGHT if m == "light" else DARK


def apply(m: Optional[str] = None):
    # Use colour scheme `m` (default: the saved setting) everywhere, now.
    global _current, _applying
    app = QApplication.instance()
    if app is None or _applying:
        return
    _applying = True
    try:
        m = m or mode()
        _follow_system(app)
        _tell_qt(app, m)  # native parts (e.g. the Windows title bar) follow too
        _current = resolve(m)
        if app.style().name().lower() != "fusion":  # set once: changing it re-styles everything
            app.setStyle("Fusion")
        app.setPalette(_palette(_current))
        widgets = app.allWidgets()
        for w in widgets:
            for hook in getattr(w, "_theme_hooks", ()):
                hook(_current)
        for w in widgets:
            # A widget with a style sheet keeps the palette it had when the
            # sheet was applied, so it would stay in the old scheme (e.g. the
            # Timer button). Re-applying the sheet, changed by a marker
            # comment naming the scheme, makes Qt style it afresh.
            sheet = w.styleSheet()
            if sheet:
                w.setStyleSheet(_marked(sheet, _current.name))
            w.update()
    finally:
        _applying = False


def on_change(widget: QWidget, hook: Callable[[Theme], object], now: bool = True):
    # Run hook(theme) now (unless now=False), and again whenever the colour
    # scheme changes (for as long as `widget` exists).
    hooks = getattr(widget, "_theme_hooks", None)
    if hooks is None:
        hooks = []
        widget._theme_hooks = hooks
    hooks.append(hook)
    if now:
        hook(_current)


def keep_dark(*widgets: QWidget):
    # These widgets stay in the dark scheme whatever the app uses: for
    # controls that sit on top of the video. A palette set on a widget
    # itself isn't replaced when the app's palette changes. (Pop-up menus
    # they open don't take it on: menus are windows of their own.)
    for w in widgets:
        w.setPalette(_palette(DARK))


def styled(widget: QWidget, make: Callable[[Theme], str]):
    # Give `widget` the style sheet make(theme), kept up to date.
    on_change(widget, lambda t: widget.setStyleSheet(make(t)))


# --- details ------------------------------------------------------------------
_MARK = re.compile(r"\s*/\* scheme: \w+ \*/\s*$")


def _marked(sheet: str, name: str) -> str:
    return f"{_MARK.sub('', sheet)}\n/* scheme: {name} */"

def _palette(t: Theme) -> QPalette:
    R, G = QPalette.ColorRole, QPalette.ColorGroup
    pal = QPalette()
    pal.setColor(R.Window, QColor(t.window))
    pal.setColor(R.WindowText, QColor(t.text))
    pal.setColor(R.Base, QColor(t.base))
    pal.setColor(R.AlternateBase, QColor(t.alt_base))
    pal.setColor(R.Text, QColor(t.text))
    pal.setColor(R.Button, QColor(t.button))
    pal.setColor(R.ButtonText, QColor(t.text))
    pal.setColor(R.ToolTipBase, QColor(t.alt_base))
    pal.setColor(R.ToolTipText, QColor(t.text))
    pal.setColor(R.PlaceholderText, QColor(t.muted))
    pal.setColor(R.Highlight, QColor(t.accent))
    pal.setColor(R.HighlightedText, QColor("#ffffff"))
    pal.setColor(R.Link, QColor(t.accent))
    for role in (R.Text, R.ButtonText, R.WindowText):
        pal.setColor(G.Disabled, role, QColor(t.disabled))
    return pal


def _follow_system(app: QApplication):
    # Once: when the computer switches light/dark, follow it in System mode.
    global _hooked_system
    if _hooked_system:
        return
    hints = app.styleHints()
    signal = getattr(hints, "colorSchemeChanged", None)
    if signal is not None:
        signal.connect(lambda *_: mode() == "system" and apply())
    _hooked_system = True


def _tell_qt(app: QApplication, m: str):
    # Qt 6.8+ can be told the scheme, so native parts match. Older Qt: skip.
    hints = app.styleHints()
    if m == "system":
        unset = getattr(hints, "unsetColorScheme", None)
        if unset is not None:
            unset()
    else:
        set_scheme = getattr(hints, "setColorScheme", None)
        if set_scheme is not None:
            set_scheme(Qt.ColorScheme.Light if m == "light" else Qt.ColorScheme.Dark)
