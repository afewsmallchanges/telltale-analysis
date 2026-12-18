# wheel.py
# Turning mouse-wheel / touchpad scrolling into frame steps, and the
# timeline slider that uses it.

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF, QWheelEvent
from PySide6.QtWidgets import QSlider

from .. import settings
from . import theme

NOTCH = 120  # Qt reports one mouse-wheel click as 120 units (fixed by Qt)


class WheelStepper:
    # Mouse wheels send 120 units per click; touchpads send many small pixel
    # deltas. Leftovers are kept so slow touchpad swipes still step.

    def __init__(self):
        self._acc = 0.0

    def steps(self, event: QWheelEvent) -> int:
        s = settings.wheel  # read every time, so changes apply immediately
        pixel = event.pixelDelta()
        angle = event.angleDelta()
        if not pixel.isNull():
            delta = (pixel.y() or pixel.x()) / s.touchpad_px_per_frame
        else:
            # Some systems turn Shift+wheel into horizontal scrolling.
            delta = (angle.y() or angle.x()) / NOTCH * s.frames_per_click
        if not s.up_is_forward:
            delta = -delta
        if self._acc and (delta > 0) != (self._acc > 0):
            self._acc = 0.0  # direction changed: drop the leftover
        self._acc += delta
        whole = int(self._acc)
        self._acc -= whole
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            whole *= s.shift_multiplier
        return whole


def slider_style(colour: str, thick: bool = False) -> str:
    # Coloured progress bar look: filled in `colour` up to the handle, in
    # the current colour scheme (TimelineSlider.set_colour keeps it current).
    t = theme.current()
    groove = 10 if thick else 6
    handle = 22 if thick else 14
    margin = (handle - groove) // 2
    return f"""
        QSlider::groove:horizontal {{
            height: {groove}px; background: {t.groove}; border-radius: {groove // 2}px; }}
        QSlider::sub-page:horizontal {{
            background: {colour}; border-radius: {groove // 2}px; }}
        QSlider::handle:horizontal {{
            background: {t.handle}; border: 1px solid {t.handle_border};
            width: {handle}px; margin: -{margin}px 0; border-radius: {handle // 2}px; }}
        QSlider::sub-page:horizontal:disabled {{ background: {t.groove_disabled}; }}
    """


MARKER_FILL = QColor("#ff6a00")    # the timer's zero flag (orange)
MARKER_EDGE = QColor("#b34700")
FLAG_W, FLAG_H = 14, 14   # a marker's tab, above the bar


@dataclass
class Marker:
    value: int                 # position on the bar
    fill: QColor
    edge: QColor
    shape: str = "flag"        # "flag" (centred on its line), "start" (tab to the
                               # right of its line) or "end" (tab to the left)
    tip: str = ""


class TimelineSlider(QSlider):
    # Horizontal scrubber. Its scroll wheel steps frames like the picture.
    # Can show draggable markers (the timer's zero, the loop's start and end)
    # and a shaded band (the loop).
    #
    # It paints itself, bottom to top: the grey bar, the band, the markers,
    # then the coloured part up to the playhead and the playhead, so the
    # markers show over the part still to play but never hide the playhead.
    # The style sheet still sets the handle's size, which Qt uses for
    # clicking and dragging it.

    markerMoved = Signal(str, int)     # marker key, new position

    def __init__(self, on_steps: Callable[[int], None], colour: Optional[str] = None,
                 thick: bool = False, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self._on_steps = on_steps
        self._wheel = WheelStepper()
        self._groove_px = 10 if thick else 6    # matches slider_style
        self._handle_px = 22 if thick else 14
        self.markers: dict[str, Marker] = {}
        self.band: Optional[tuple[int, int, QColor]] = None
        self._bar_tip = ""
        self._dragging: Optional[str] = None
        self._colour: Optional[str] = None
        self._thick = thick
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setTracking(True)
        self.setMouseTracking(True)
        theme.on_change(self, lambda _t: self._restyle())
        if colour:
            self.set_colour(colour)
        if thick:
            self.setMinimumHeight(FLAG_H + 30)  # room for marker tabs above the bar

    def set_colour(self, colour: str):
        # The bar's fill colour (it keeps up with the colour scheme).
        self._colour = colour
        self._restyle()

    def _restyle(self):
        if self._colour:
            self.setStyleSheet(slider_style(self._colour, self._thick))

    # --- value <-> position ---------------------------------------------------
    def x_for(self, value: int) -> float:
        lo, hi = self.minimum(), self.maximum()
        half = self._handle_px / 2
        if hi <= lo:
            return half
        return half + (value - lo) * (self.width() - self._handle_px) / (hi - lo)

    def value_at(self, x: float) -> int:
        lo, hi = self.minimum(), self.maximum()
        span = max(1, self.width() - self._handle_px)
        v = lo + (x - self._handle_px / 2) * (hi - lo) / span
        return max(lo, min(hi, round(v)))

    # --- markers and band ---------------------------------------------------------
    def set_marker(self, key: str, value: Optional[int], tip: str = "",
                   fill: QColor = MARKER_FILL, edge: QColor = MARKER_EDGE, shape: str = "flag"):
        # Show marker `key` at `value`; None (or outside the bar) hides it.
        if value is None or not (self.minimum() <= value <= self.maximum()):
            if self.markers.pop(key, None) is not None:
                self.update()
            return
        self.markers[key] = Marker(value, QColor(fill), QColor(edge), shape, tip)
        self.update()

    def set_band(self, lo: Optional[int], hi: Optional[int] = None,
                 colour: Optional[QColor] = None):
        # Shade the bar between two positions (lo None: no band).
        self.band = None if lo is None or hi is None else (lo, hi, QColor(colour))
        self.update()

    def _tab_span(self, m: Marker) -> tuple[float, float]:
        x = self.x_for(m.value)
        if m.shape == "start":
            return x - 1, x + FLAG_W * 0.8
        if m.shape == "end":
            return x - FLAG_W * 0.8, x + 1
        return x - FLAG_W / 2, x + FLAG_W / 2

    def _marker_at(self, x: float, y: float) -> Optional[str]:
        # The marker whose tab is under (x, y); the one drawn last wins.
        if y > FLAG_H + 4:
            return None
        for key in reversed(list(self.markers)):
            left, right = self._tab_span(self.markers[key])
            if left - 3 <= x <= right + 3:
                return key
        return None

    # --- mouse --------------------------------------------------------------------
    def wheelEvent(self, event: QWheelEvent):
        n = self._wheel.steps(event)
        if n:
            self._on_steps(n)
        event.accept()

    def mousePressEvent(self, event):
        x, y = event.position().x(), event.position().y()
        if event.button() == Qt.MouseButton.LeftButton:
            key = self._marker_at(x, y)
            if key is not None:
                self._dragging = key
                event.accept()
                return
            # Jump straight to the clicked point instead of paging.
            if self.maximum() > self.minimum():
                self.setValue(self.value_at(x))
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        x, y = event.position().x(), event.position().y()
        if self._dragging is not None:
            m = self.markers.get(self._dragging)
            v = self.value_at(x)
            if m is not None and v != m.value:
                self.markerMoved.emit(self._dragging, v)  # the owner moves it (it may limit it)
            event.accept()
            return
        key = self._marker_at(x, y)
        tip = self.markers[key].tip if key is not None else self._bar_tip
        if tip != self.toolTip():
            self.setToolTip(tip)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._dragging is not None:
            self._dragging = None
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def set_bar_tip(self, text: str):
        self._bar_tip = text
        self.setToolTip(text)

    # --- drawing --------------------------------------------------------------
    def paintEvent(self, event):
        t = theme.current()
        g = self._groove_px
        cy = self.height() / 2
        bar = QRectF(0, cy - g / 2, self.width(), g)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)

        # 1. The grey bar, and the band on it
        p.setBrush(QColor(t.groove))
        p.drawRoundedRect(bar, g / 2, g / 2)
        if self.band is not None:
            lo, hi, colour = self.band
            x0, x1 = sorted((self.x_for(lo), self.x_for(hi)))
            p.setBrush(colour)
            p.drawRect(QRectF(x0, bar.top(), max(1.0, x1 - x0), g))

        # 2. Markers: a line through the bar and a tab above it
        for m in self.markers.values():
            x = self.x_for(m.value)
            p.setPen(QPen(m.fill, 2))
            p.drawLine(QPointF(x, FLAG_H - 2), QPointF(x, cy + g / 2 + 4))
            p.setPen(QPen(m.edge, 1.5))
            p.setBrush(m.fill)
            w, h = FLAG_W * 0.8, FLAG_H
            if m.shape == "start":      # tab to the right, sloping into the line
                pts = [(x, 1), (x + w, 1), (x + w, h * 0.55), (x, h)]
            elif m.shape == "end":      # tab to the left
                pts = [(x - w, 1), (x, 1), (x, h), (x - w, h * 0.55)]
            else:                       # flag centred on the line
                half = FLAG_W / 2
                pts = [(x - half, 1), (x + half, 1), (x + half, h * 0.55), (x, h), (x - half, h * 0.55)]
            p.drawPolygon(QPolygonF([QPointF(a, b) for a, b in pts]))
            p.setPen(Qt.PenStyle.NoPen)

        # 3. The part already played, in the bar's colour, over the markers
        x = self.x_for(self.value())
        fill = QColor(self._colour or t.accent) if self.isEnabled() else QColor(t.groove_disabled)
        p.setBrush(fill)
        p.drawRoundedRect(QRectF(0, bar.top(), max(g, x), g), g / 2, g / 2)

        # 4. The playhead on top of everything
        r = self._handle_px / 2 - 0.5
        p.setPen(QPen(QColor(t.handle_border), 1))
        p.setBrush(QColor(t.handle))
        p.drawEllipse(QPointF(x, cy), r, r)
        p.end()
