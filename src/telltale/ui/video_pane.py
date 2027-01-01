# src/telltale/ui/video_pane.py
# One view in the player: a video clip, or a board (a still picture or
# diagram). Up to four sit side by side in split view.
#
# PaneView shows the frame using QGraphicsView: the picture lives in "scene"
# coordinates (video pixels), and the view maps them to the screen. Zooming
# (crop) is just a different view of the same scene, and drawings sit in the
# same video-pixel coordinates, so they stay attached to the picture when
# zooming or resizing.

from __future__ import annotations

from typing import Iterable, Optional

import numpy as np
from PySide6.QtCore import QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QImage, QPainter, QPen, QPixmap, QTransform
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QLayout,
    QRubberBand,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import settings
from ..core import drawings
from ..core.boards import BoardInfo, load_image
from ..core.clip import ClipInfo
from ..core.frames import FrameSource
from .drawing_layer import Z_DRAWINGS, DrawingLayer, make_item
from . import theme
from .icons import icon, set_icon
from .laser import Laser
from .sound import Sound
from .wheel import TimelineSlider, WheelStepper

# One colour per pane, used for its border and its sync bar (red, blue, green, amber).
PANE_COLOURS = ["#e5322d", "#1e9be0", "#3fb950", "#f0a020"]
ERASER_PX = 24    # the eraser's width on screen (so zooming in makes it finer)


def eraser_cursor() -> QCursor:
    # A ring showing what the eraser covers.
    picture = QPixmap(ERASER_PX + 4, ERASER_PX + 4)
    picture.fill(Qt.GlobalColor.transparent)
    p = QPainter(picture)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    for colour, width in (("#000000", 3), ("#ffffff", 1.4)):  # shows up on any background
        p.setPen(QPen(QColor(colour), width))
        p.drawEllipse(2, 2, ERASER_PX, ERASER_PX)
    p.end()
    return QCursor(picture)


def video_button(box: QFrame, icon_name: str, px: int) -> QToolButton:
    # A button on top of the video, in `box`: an empty frame, which this makes
    # see-through dark. It's dark in both colour schemes.
    box.setObjectName("videoButton")
    box.setStyleSheet("QFrame#videoButton { background: rgba(0, 0, 0, 150); border-radius: 5px; }")
    b = QToolButton()
    b.setIcon(icon(icon_name, on_video=True))
    b.setAutoRaise(True)
    b.setIconSize(QSize(px, px))
    b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    layout = QVBoxLayout(box)
    layout.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)  # the box fits what's in it
    layout.setContentsMargins(3, 3, 3, 3)
    layout.addWidget(b)
    theme.keep_dark(box, b)
    return b


class SoundButton(QFrame):
    # A clip's sound: click to mute or unmute, hover for the volume.
    changed = Signal()

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.button = video_button(self, "sound", 20)
        self.button.clicked.connect(lambda: self.set(self.volume or 100, not self.muted))
        self.slider = QSlider(Qt.Orientation.Vertical)
        self.slider.setRange(0, 100)
        self.slider.setFixedHeight(90)
        self.slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.slider.valueChanged.connect(lambda v: self.set(v, v == 0))
        theme.keep_dark(self.slider)
        self.layout().addWidget(self.slider, 0, Qt.AlignmentFlag.AlignHCenter)
        self.slider.hide()
        self.set(100, False)

    def set(self, volume: int, muted: bool):
        self.volume, self.muted = volume, muted
        self.slider.blockSignals(True)
        self.slider.setValue(volume)
        self.slider.blockSignals(False)
        self.button.setIcon(icon("sound_off" if muted else "sound", on_video=True))
        self.changed.emit()

    def enterEvent(self, event):
        self.slider.setVisible(self.button.isEnabled())
        super().enterEvent(event)

    def leaveEvent(self, event):
        # (Not sent when moving onto the slider, or while it's being dragged.)
        self.slider.hide()
        super().leaveEvent(event)


class PaneView(QGraphicsView):
    stepRequested = Signal(int)
    clicked = Signal()
    cropClicked = Signal()             # its crop / zoom button (top left)
    cropChanged = Signal()
    drawingStarted = Signal()
    drawingFinished = Signal(object)   # a finished Drawing (the player decides Quick / Hold)
    clearRequested = Signal()          # its "Clear Drawings" button
    contextRequested = Signal(object)  # right-click (global position)
    selectionChanged = Signal()        # a drawing was selected / deselected here
    editStarted = Signal()             # about to move a drawing, or rub something out
    editFinished = Signal()            # done
    resized = Signal()                 # its size on screen changed

    def __init__(self, parent=None):
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self._frame_item = QGraphicsPixmapItem()
        self._frame_item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self._scene.addItem(self._frame_item)

        # A blank board's colour, else None. It fills the whole view, and can
        # be drawn on everywhere: it has no edges like a video or picture does.
        self.paper: Optional[str] = None
        theme.on_change(self, lambda _t: self._update_background())
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(160, 90)
        # Let dropped files fall through to the main window (which imports them).
        self.setAcceptDrops(False)
        self.viewport().setAcceptDrops(False)

        self._wheel = WheelStepper()
        self._size: Optional[tuple[int, int]] = None   # video width, height
        self.crop: Optional[QRectF] = None              # zoomed area, in video pixels
        self.crop_mode = False
        self._band = QRubberBand(QRubberBand.Shape.Rectangle, self.viewport())
        self._band_origin = None

        # Drawing
        self.layer = DrawingLayer(self._scene)
        self.laser = Laser(self._scene)
        self.tool: Optional[str] = None   # "arrow", "line", "ellipse", "pen", "eraser", "laser"… or None
        self.colour = "#ff3b30"
        self.line_style = "solid"
        self.frame: Optional[int] = None  # clip frame on show (drawings are pinned to it)
        self._stroke: Optional[list] = None
        self._preview = None
        self._drag: Optional[tuple] = None   # a drawing pressed: (start point, its original points)
        self._moving = False                 # ...and dragged since
        self.eraser_mode = "line"            # "line": whole pen drawings, "exact": what it passes over
        self._eraser: Optional[list] = None  # where it is, while the button is down
        self._erased = False                 # ...and has rubbed something out since
        self.setMouseTracking(True)          # hover: show a move cursor over drawings

        # Floating "Clear Drawings" button, shown by the pane when there's
        # something to clear. Away from the tools so it isn't hit by accident.
        # (These buttons belong to the view, not its viewport: Qt scrolls the
        # viewport's children along with the picture.)
        self.clear_btn = QToolButton(self)
        self.clear_btn.setText("Clear Drawings")
        self.clear_btn.setIcon(icon("clear", on_video=True))  # on the video, fixed colours
        self.clear_btn.setIconSize(QSize(18, 18))
        self.clear_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.clear_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_btn.setToolTip("Remove the drawings on screen in this view "
                                  "(Edit → Clear All for the whole scene)")
        self.clear_btn.setStyleSheet(
            "QToolButton { background: #f8d0d0; color: #1a1a1a; border: 1px solid #c0504d;"
            " border-radius: 7px; padding: 4px 10px 4px 6px; font-weight: 600; }"
            "QToolButton:hover { background: #ffb3b3; }"
            "QToolButton:pressed { background: #f08080; }")
        self.clear_btn.clicked.connect(lambda: self.clearRequested.emit())
        self.clear_btn.hide()

        # Crop / zoom button, top left of the picture, and the sound next to it
        crop_box = QFrame(self)
        self.crop_btn = video_button(crop_box, "crop", 20)
        crop_box.move(8, 8)
        self.crop_btn.setCheckable(True)
        self.crop_btn.setToolTip("Crop / zoom: drag a box over the picture to zoom in.\n"
                                 "Click again to show the whole picture.")
        self.crop_btn.clicked.connect(lambda: self.cropClicked.emit())
        self.sound_btn = SoundButton(self)
        self.sound_btn.move(8 + crop_box.sizeHint().width() + 4, 8)

    # --- picture ------------------------------------------------------------
    def reset(self, size: Optional[tuple[int, int]] = None):
        # Empty the view, ready for a clip or board of this full size (width,
        # height). The scene, and drawings, are in its pixels whatever size
        # the shown picture was decoded at.
        self._size = size
        self.paper = None
        self._update_background()
        self._frame_item.setPixmap(QPixmap())
        self.frame = None
        self._cancel_stroke()
        if size:
            self._scene.setSceneRect(0, 0, *size)
        self.set_crop(None)

    def set_frame(self, img: np.ndarray):
        # Show a picture: BGRA (H × W × 4, from FrameSource.picture) or RGB
        # (H × W × 3, a board), at any size: it's stretched over the video's
        # full size, so a frame decoded at screen size lines up exactly.
        h, w = img.shape[:2]
        fmt = QImage.Format.Format_RGB32 if img.shape[2] == 4 else QImage.Format.Format_RGB888
        image = QImage(img.data, w, h, img.strides[0], fmt)
        self._frame_item.setPixmap(QPixmap.fromImage(image))  # copies the pixels
        full_w, full_h = self._size
        self._frame_item.setTransform(QTransform.fromScale(full_w / w, full_h / h))

    def picture_size(self) -> Optional[tuple[int, int]]:
        # The size to decode frames at: the picture's size on screen (in
        # device pixels), or None for full size: when zoomed in, when it's
        # shown at (nearly) full size anyway, or before the view is laid out.
        if self._size is None or self.crop is not None:
            return None
        vw, vh = self.viewport().width(), self.viewport().height()
        if vw < 32 or vh < 32:
            return None
        w, h = self._size
        scale = min(vw / w, vh / h) * self.devicePixelRatioF()
        if scale >= 0.9:
            return None
        return max(1, round(w * scale)), max(1, round(h * scale))

    def set_paper(self, colour: str):
        self.paper = colour
        self._update_background()
        self.fit()

    def _update_background(self):
        self.setBackgroundBrush(QColor(self.paper or theme.current().video_bg))

    def fit(self):
        if self._size:
            area = self.crop or self._whole()
            if self.paper:
                self._scene.setSceneRect(area)
            self.fitInView(area, Qt.AspectRatioMode.KeepAspectRatio)

    def _whole(self) -> QRectF:
        # The whole picture. On a blank board, with room for every drawing, so
        # none is out of sight if it was drawn in a view of another shape. It
        # grows evenly around the middle, so drawings don't shift about.
        w, h = self._size
        dx, dy = w / 2, h / 2
        if self.paper:
            for d in self.layer.hold + self.layer.quick:
                for x, y in d.points:
                    dx, dy = max(dx, abs(x - w / 2)), max(dy, abs(y - h / 2))
        return QRectF(w / 2 - dx, h / 2 - dy, 2 * dx, 2 * dy)

    def _drawing_area(self) -> QRectF:
        # Where you can draw, in video pixels: the picture, or everything in
        # view on a blank board.
        if self.paper:
            return self.mapToScene(self.viewport().rect()).boundingRect()
        return QRectF(0, 0, *self._size)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()
        self.place_clear_button()
        self.resized.emit()

    def place_clear_button(self):
        # "Clear Drawings" sits at the top middle of the picture area.
        self.clear_btn.adjustSize()
        self.clear_btn.move(max(0, (self.width() - self.clear_btn.width()) // 2), 8)

    def contextMenuEvent(self, event):
        # Right-clicking a drawing selects it, so the menu can offer "Delete drawing".
        if self._size is not None and self.tool is None:
            d = self.layer.at(self._scene_xy(event.pos()), self._tolerance())
            if d is not None:
                self.select(d.id)
        self.contextRequested.emit(event.globalPos())
        event.accept()

    def showEvent(self, event):
        super().showEvent(event)
        self.fit()

    # --- crop / zoom --------------------------------------------------------
    def set_crop(self, crop: Optional[QRectF]):
        # Zoom in on `crop` (in video pixels), or show the whole picture (None).
        self.crop = crop
        self.fit()
        self.set_crop_mode(False)
        self.cropChanged.emit()

    def set_crop_mode(self, on: bool):
        # Crop mode: the next drag over the picture picks the area to zoom into.
        self.crop_mode = on and self._size is not None
        self.crop_btn.setChecked(self.crop_mode or self.crop is not None)
        self._update_cursor()

    def set_tool(self, tool: Optional[str]):
        self.tool = tool
        self._cancel_stroke()
        if tool is not None:
            self.select(None)  # drawing, not editing
        self._update_cursor()

    def _update_cursor(self):
        drawing = self.crop_mode or self.tool is not None
        self.viewport().setCursor(eraser_cursor() if self.tool == "eraser" and not self.crop_mode else
                                  Qt.CursorShape.CrossCursor if drawing else Qt.CursorShape.ArrowCursor)

    # --- drawing ------------------------------------------------------------
    def _scene_xy(self, pos) -> list:
        # A point on the widget, in video pixels.
        p = self.mapToScene(pos)
        return [p.x(), p.y()]

    def _video_point(self, event) -> list:
        # Where the pointer is, in video pixels (kept inside the drawing area).
        x, y = self._scene_xy(event.position().toPoint())
        a = self._drawing_area()
        return [min(max(x, a.left()), a.right()), min(max(y, a.top()), a.bottom())]

    def _tolerance(self) -> float:
        # How close (in video pixels) a click must be to grab a drawing:
        # 8 pixels on screen, whatever the zoom.
        scale = self.transform().m11() or 1.0
        return 8.0 / scale

    # --- selecting and moving drawings --------------------------------------
    def select(self, did: Optional[str]):
        if did != self.layer.selected:
            self.layer.select(did)
            self.selectionChanged.emit()

    def _pointer_cursor(self, event):
        if self.tool or self.crop_mode or self._size is None or self._drag:
            return
        over = self.layer.at(self._scene_xy(event.position().toPoint()), self._tolerance())
        self.viewport().setCursor(Qt.CursorShape.SizeAllCursor if over else Qt.CursorShape.ArrowCursor)

    def _video_width(self) -> float:
        # The chosen on-screen thickness, in video pixels at the current zoom.
        scale = self.transform().m11() or 1.0
        return round(settings.drawing.line_width / scale, 2)

    def _current_drawing(self, event=None):
        shift = bool(event and event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        return drawings.build(self.tool, self._stroke, self.frame or 0, self.colour,
                              self._video_width(), circle=shift, style=self.line_style)

    def _show_preview(self, d):
        if self._preview is not None:
            self._scene.removeItem(self._preview)
            self._preview = None
        if d is not None:
            self._preview = make_item(d)
            self._preview.setZValue(Z_DRAWINGS + 1)
            self._scene.addItem(self._preview)

    def _erase(self, event):
        # Rub out everything from where the eraser was to where it is now.
        before, self._eraser = self._eraser, self._video_point(event)
        radius = ERASER_PX / 2 / (self.transform().m11() or 1.0)
        for point in drawings.steps(before, self._eraser, radius / 2):
            touched = self.layer.pens_at(point, radius)
            if touched:
                if not self._erased:
                    self._erased = True
                    self.editStarted.emit()
                self.layer.erase(touched, point, radius, whole=self.eraser_mode == "line")

    def _cancel_stroke(self):
        self._stroke = self._eraser = None
        self._show_preview(None)
        self.laser.clear()

    # --- mouse --------------------------------------------------------------
    def wheelEvent(self, event):
        n = self._wheel.steps(event)
        if n:
            self.stepRequested.emit(n)
        event.accept()

    def mousePressEvent(self, event):
        self.clicked.emit()
        left = event.button() == Qt.MouseButton.LeftButton
        if self.crop_mode and left:
            self._band_origin = event.position().toPoint()
            self._band.setGeometry(QRect(self._band_origin, QSize()))
            self._band.show()
            event.accept()
            return
        if self.tool == "laser" and left and self._size is not None:
            self.laser.press(self._video_point(event), self.colour, self._video_width())
            event.accept()
            return
        if self.tool and left and self._size is not None:
            self.drawingStarted.emit()
            if self.tool == "eraser":
                self._eraser, self._erased = self._video_point(event), False
                self._erase(event)
            else:
                self._stroke = [self._video_point(event)]
            event.accept()
            return
        if left and self._size is not None:
            # No tool: click a drawing to select it (and drag to move it);
            # click anywhere else to deselect.
            point = self._scene_xy(event.position().toPoint())
            d = self.layer.at(point, self._tolerance())
            self.select(d.id if d else None)
            if d is not None:
                self._drag, self._moving = (point, d.points), False
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        # Qt sends this instead of a press for the second of two quick clicks.
        self.mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.laser.on:
            self.laser.move(self._video_point(event))
            event.accept()
            return
        if self._band_origin is not None:
            self._band.setGeometry(QRect(self._band_origin, event.position().toPoint()).normalized())
            event.accept()
            return
        if self._eraser is not None:
            self._erase(event)
            event.accept()
            return
        if self._stroke is not None:
            self._stroke.append(self._video_point(event))
            self._show_preview(self._current_drawing(event))
            event.accept()
            return
        if self._drag is not None:
            start, original = self._drag
            x, y = self._scene_xy(event.position().toPoint())
            d = self.layer.selected_drawing()
            if d is not None and (self._moving or [x, y] != start):
                if not self._moving:
                    self._moving = True
                    self.editStarted.emit()
                d.points = original
                drawings.move(d, x - start[0], y - start[1])  # (makes new points)
                self.layer.redraw(d.id)
            event.accept()
            return
        self._pointer_cursor(event)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.laser.on:
            self.laser.release()
            event.accept()
            return
        if self._drag is not None:
            self._drag = None
            if self._moving:
                self.editFinished.emit()
            event.accept()
            return
        if self._eraser is not None:
            self._eraser = None
            if self._erased:
                self.editFinished.emit()
            event.accept()
            return
        if self._stroke is not None:
            self._stroke.append(self._video_point(event))
            d = self._current_drawing(event)
            self._cancel_stroke()
            if d is not None:
                self.drawingFinished.emit(d)
            event.accept()
            return
        if self._band_origin is None:
            super().mouseReleaseEvent(event)
            return
        box = self._band.geometry()
        self._band.hide()
        self._band_origin = None
        self.set_crop_mode(False)
        area = self.mapToScene(box).boundingRect().intersected(self._drawing_area())
        if min(box.width(), box.height()) > 8 and min(area.width(), area.height()) > 4:
            self.set_crop(area)
        event.accept()


class VideoPane(QFrame):
    # A PaneView plus, in split view, a header (✕ and name) and, for a clip,
    # its own coloured sync bar for lining it up with the other clips.
    # A board has no timeline: it shows the same picture whatever the frame,
    # so its drawings (Quick and Hold) stay until they're cleared.

    activated = Signal()      # clicked: make this the selected pane
    addRequested = Signal()   # its "+" was clicked: choose a clip or board
    closeClicked = Signal()   # its ✕: empty the view, or close it if it's empty

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("pane")
        self.item: Optional[ClipInfo | BoardInfo] = None   # what it shows
        self.source: Optional[FrameSource] = None          # a clip's frames (None for a board)
        self._shown: Optional[tuple] = None   # (frame, size) on show
        self._active = False
        self._split = False
        self.colour = PANE_COLOURS[0]

        self.view = PaneView()
        self.view.clicked.connect(self.activated.emit)
        self.view.layer.changed = self.update_clear_button
        self.sound = Sound(self)
        self.view.sound_btn.changed.connect(
            lambda: self.sound.set_volume(self.view.sound_btn.volume, self.view.sound_btn.muted))
        # When the picture's size on screen changes (window resized, zoomed
        # in or out), show the frame again at the new size, once it settles.
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(120)
        self._resize_timer.timeout.connect(self._redraw)
        self.view.resized.connect(self._resize_timer.start)
        self.view.cropChanged.connect(self._redraw)

        # Empty view: a big "+" to add a clip
        self.add_btn = QToolButton()
        self.add_btn.setText("+")
        self.add_btn.setFixedSize(110, 110)
        self.add_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.add_btn.setToolTip("Add a clip from this project or the full library, or a board")
        theme.styled(self.add_btn, lambda t: (
            f"QToolButton {{ color: {t.add}; background: transparent; font-size: 48pt;"
            f" border: 2px dashed {t.border}; border-radius: 10px; }}"
            f"QToolButton:hover {{ color: {t.add_hover}; border-color: {t.add}; }}"))
        self.add_btn.clicked.connect(lambda: self.addRequested.emit())
        add_label = QLabel("Add a clip or board")
        theme.styled(add_label, lambda t: f"color: {t.add};")
        add_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.placeholder = QFrame()
        theme.styled(self.placeholder, lambda t: f"QFrame {{ background: {t.empty_view}; }}")
        pl = QVBoxLayout(self.placeholder)
        pl.addStretch()
        pl.addWidget(self.add_btn, 0, Qt.AlignmentFlag.AlignHCenter)
        pl.addWidget(add_label)
        pl.addStretch()

        self.stack = QStackedWidget()
        self.stack.addWidget(self.view)
        self.stack.addWidget(self.placeholder)

        # Header (split view only)
        self.close_btn = QToolButton()
        set_icon(self.close_btn, "close")
        self.close_btn.setIconSize(QSize(12, 12))
        self.close_btn.setAutoRaise(True)
        self.close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.close_btn.clicked.connect(lambda: self.closeClicked.emit())
        self.name = QLabel()
        self.header = QFrame()
        hl = QHBoxLayout(self.header)
        hl.setContentsMargins(2, 0, 4, 0)
        hl.addWidget(self.close_btn)
        hl.addWidget(self.name, 1)

        # Sync bar (split view only)
        self.sync_bar = TimelineSlider("Drag to line this clip up with the others.\n"
                                       "Scroll over the bar to nudge it a frame at a time.")
        self.sync_label = QLabel()
        self.sync_label.setFont(theme.mono_font())
        theme.styled(self.sync_label, lambda t: f"color: {t.muted};")
        self.sync_row = QFrame()
        sl = QHBoxLayout(self.sync_row)
        sl.setContentsMargins(6, 4, 6, 2)
        sl.addWidget(self.sync_bar, 1)
        sl.addWidget(self.sync_label)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)
        layout.addWidget(self.header)
        layout.addWidget(self.stack, 1)
        layout.addWidget(self.sync_row)

        self.load()

    # --- appearance ---------------------------------------------------------
    def arrange(self, index: int, split: bool):
        # Its place among the views (which sets its colour), and whether
        # there's more than one.
        self.colour = PANE_COLOURS[index]
        self.sync_bar.set_colour(self.colour)
        self._split = split
        self._update_rows()

    def _update_rows(self):
        self.header.setVisible(self._split)
        self.sync_row.setVisible(self._split and self.board is None)  # boards have no timeline

    @property
    def clip(self) -> Optional[ClipInfo]:
        return self.item if self.source is not None else None

    @property
    def board(self) -> Optional[BoardInfo]:
        return self.item if self.source is None else None

    def set_active(self, on: bool):
        self._active = on
        self._update_border()
        self.update_clear_button()

    def update_clear_button(self):
        # Only on the selected view, and only when it has drawings showing.
        show = self._active and bool(self.view.layer.visible())
        if show != self.view.clear_btn.isVisible():
            self.view.clear_btn.setVisible(show)
            if show:
                self.view.place_clear_button()

    def _update_border(self):
        colour = self.colour if (self._split and self._active) else "transparent"
        self.setStyleSheet(f"QFrame#pane {{ border: 2px solid {colour}; border-radius: 3px; }}")

    # --- clip ---------------------------------------------------------------
    def load(self, item: Optional[ClipInfo | BoardInfo] = None,
             source: Optional[FrameSource] = None, crop: Optional[list] = None,
             saved_drawings: Iterable[drawings.Drawing] = (),
             volume: int = 100, muted: bool = False):
        # Show a clip (with its frames, `source`), a board, or nothing (the "+").
        if self.source is not None:
            self.source.close()  # stop decoding the clip shown before
        self.item, self.source = item, source
        self._shown = None
        self.view.reset((item.width, item.height) if item else None)
        self.view.layer.load(saved_drawings)
        if crop:
            self.view.set_crop(QRectF(*crop))
        if self.board:
            self.show_board(item)
        self.stack.setCurrentWidget(self.view if item else self.placeholder)

        audio = self.clip.audio_path if self.clip else None
        self.sound.load(audio)
        sound_btn = self.view.sound_btn
        sound_btn.setVisible(self.clip is not None)
        sound_btn.set(volume, muted or audio is None)
        sound_btn.button.setEnabled(audio is not None)
        sound_btn.button.setToolTip("" if audio else "This clip has no sound")

        self.name.setText(f"{item.name}  (board)" if self.board else item.name if item else "")
        self.name.setToolTip(item.name if item else "")
        what = "board" if self.board else "clip"
        self.close_btn.setToolTip(f"Remove this {what} from the view" if item else "Close this view")
        self.sync_bar.setEnabled(source is not None)
        self.sync_bar.show_value(0, 0, 0)
        self.sync_label.setText("—")
        self._update_rows()

    def show_board(self, board: BoardInfo):
        # A board is one picture: everything on it lives on "frame 0".
        self.item = board
        img = load_image(board)
        self.view.set_frame(img)
        if board.is_blank:
            self.view.set_paper("#%02x%02x%02x" % tuple(img[0, 0]))
        self.view.frame = 0
        self.view.layer.set_frame(0, 0)

    def request(self, n: Optional[int]):
        # Start decoding frame n now (on a background thread), so all views
        # decode at once before each is shown.
        if self.source is not None and n is not None:
            self.source.request(n, self.view.picture_size())

    def prefetch(self, frames: list[int]):
        # Decode the frames likely to be shown next, in the background.
        if self.source is not None:
            self.source.prefetch(frames, self.view.picture_size())

    def _redraw(self):
        # Show the current frame again (at the picture's new size on screen).
        if self.source is not None and self.view.frame is not None:
            self.show_frame(self.view.frame)

    def show_frame(self, n: Optional[int]):
        if self.source is None or n is None:
            return
        n = self.source.clamp(n)
        size = self.view.picture_size()
        if (n, size) != self._shown:
            self._shown = (n, size)
            self.view.set_frame(self.source.picture(n, size))
        self.view.frame = n
        self.view.layer.set_frame(n, drawings.hold_frames(settings.drawing.hold_seconds,
                                                          self.source.fps))
        self.sync_bar.show_value(0, self.source.frame_count - 1, n)
        self.sync_label.setText(f"{self.source.timecode(n)}  {n + 1}")

    def mousePressEvent(self, event):
        self.activated.emit()
        super().mousePressEvent(event)

    def crop_list(self) -> Optional[list]:
        # Current zoom as [x, y, width, height] in video pixels, for saving.
        c = self.view.crop
        return None if c is None else [round(c.x(), 1), round(c.y(), 1),
                                       round(c.width(), 1), round(c.height(), 1)]
