# src/telltale/ui/laser.py
# The laser pointer: for pointing something out, not a drawing. It's never
# saved, selected or undone, and it can be used while the video plays.
#
#   dot    shows under the pointer while the mouse button is down
#   draw   leaves a trail while the button is down, which fades out when it's
#          let go; pressing again before it's gone brings all of it back

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPointF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainterPath, QPen
from PySide6.QtWidgets import QGraphicsPathItem, QGraphicsScene

from .. import settings
from .drawing_layer import Z_DRAWINGS


class Laser:
    def __init__(self, scene: QGraphicsScene):
        self.mode = "dot"
        self.on = False     # the button is down
        self._path = QPainterPath()
        # A white core on a line of the chosen colour, above any drawings
        self._line = QGraphicsPathItem()
        self._line.setZValue(Z_DRAWINGS + 3)
        self._core = QGraphicsPathItem(self._line)
        scene.addItem(self._line)

        self._fade = QVariantAnimation(scene)
        self._fade.setStartValue(1.0)
        self._fade.setEndValue(0.0)
        self._fade.setEasingCurve(QEasingCurve.Type.InQuad)  # slowly at first
        self._fade.valueChanged.connect(lambda v: self._line.setOpacity(v))
        self._fade.finished.connect(self.clear)

    def press(self, point: list, colour: str, width: float):
        self.on = True
        self._fade.stop()
        self._line.setOpacity(1.0)
        if self.mode == "dot":
            width *= 2.5
        for item, c, w in ((self._line, colour, width), (self._core, "#ffffff", width * 0.4)):
            item.setPen(QPen(QColor(c), w, Qt.PenStyle.SolidLine,
                             Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        self._add(point, start=True)

    def move(self, point: list):
        self._add(point, start=self.mode == "dot")

    def release(self):
        self.on = False
        if self.mode == "dot":
            self.clear()
        else:
            self._fade.setDuration(round(settings.drawing.laser_fade_seconds * 1000))
            self._fade.start()

    def clear(self):
        self.on = False
        self._fade.stop()
        self._show(QPainterPath())

    def _add(self, point: list, start: bool):
        p = QPointF(*point)
        path = QPainterPath() if self.mode == "dot" else self._path
        if start:
            path.moveTo(p)
            p = p + QPointF(0.1, 0)  # Qt skips a line of no length, so a dot needs a little
        path.lineTo(p)
        self._show(path)

    def _show(self, path: QPainterPath):
        self._path = path
        self._line.setPath(path)
        self._core.setPath(path)
