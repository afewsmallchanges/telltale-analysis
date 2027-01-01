# src/telltale/ui/player.py
# The player screen:
#
#   +---------+---------------------------+--------------+
#   | Tools   |  video area: 1-4 views    | Clip Library |
#   | jog     | [crop][sound]     [split] |              |
#   +---------+---------------------------+              |
#   |transport|  main timeline            |      +       |
#   +---------+---------------------------+--------------+
#
# In split view every clip moves together (main timeline, jog wheel, arrow
# keys, play); each clip's own coloured bar sets its sync point. The maths
# is in core/sync.py. A board takes no part in the timeline, but can be zoomed and drawn on.

from __future__ import annotations

import time
from fractions import Fraction
from typing import Iterable, Optional

from PySide6.QtCore import QEvent, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QToolButton,
    QWidget,
    QWidgetAction,
)

from .. import settings
from . import theme
from ..core.boards import BoardInfo
from ..core.clip import ClipInfo
from ..core.frames import FrameSource
from ..core.projects import DEFAULT_LAYOUTS, Scene, SceneSlot, valid_layout
from ..core import loop as loop_mod
from ..core import timer as timer_mod
from ..core.sync import SyncGroup
from .dialogs import menu_action
from .icons import ICON_PX, icon, set_icon
from .layout_picker import LayoutPicker
from .side_panels import PANEL_WIDTH, ScenesPanel, ToolsPanel
from .video_pane import VideoPane, video_button
from .wheel import TimelineSlider

MAX_VIEWS = 4
LOOP_FILL = QColor("#14b8c4")      # loop start / end tabs (teal: not the timer's orange)
LOOP_EDGE = QColor("#0b7680")
LOOP_BAND = QColor(20, 184, 196, 90)   # the looped stretch, shaded on the timeline
SPEEDS = [("1×", 1.0), ("½×", 0.5), ("¼×", 0.25), ("⅒×", 0.1)]
SAVE_DELAY_MS = 800    # scene changes are saved this long after the last change
# Frames to decode in the background, counted from the one on screen
PREFETCH_PLAYING = (1, 2, 3, 4)
PREFETCH_PAUSED = (1, -1, 2, -2)    # either side, for stepping


def box_style(t: theme.Theme) -> str:
    return f"QFrame#box {{ border: 1px solid {t.border}; border-radius: 5px; }}"


class PlayerScreen(QWidget):
    activeClipChanged = Signal()   # the selected view now shows a different clip (or none)
    labelRequested = Signal()           # edit the selected view's clip's tags and details
    drawingSelectionChanged = Signal()  # a drawing was selected / deselected
    addClipRequested = Signal(int) # a view's "+" was clicked
    saveRequested = Signal()       # the scene changed (sent after a short pause)
    historyChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.sync = SyncGroup(MAX_VIEWS)
        self.rows, self.cols = 1, 1     # layout of the views
        self.active = 0
        self.speed = 1.0
        self._due = 0.0                 # playing: when the next frame is due (time.perf_counter)
        self._jog_last: Optional[tuple[int, int]] = None   # (lead view, its position) last shown
        # Timer: mode ("dn" / "up" / "du") and its zero on the scene clock
        self.timer_mode: Optional[str] = None
        self.timer_zero = Fraction(0)
        # Loop playback: start / end on the scene clock (core/loop.py)
        self.loop: Optional[loop_mod.Loop] = None

        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)

        # Saving: a scene is saved shortly after it stops changing.
        self.saving = False            # True while a scene (not a quick view) is open
        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.timeout.connect(lambda: self.saveRequested.emit())

        # --- side panels ----------------------------------------------------
        self.tools = ToolsPanel()
        self.tools.jog.stepRequested.connect(self.step)
        self.tools.jog.pressed.connect(self.pause)
        self.tools.toolChanged.connect(self._tool_changed)
        self.tools.modeChanged.connect(lambda m: settings.set_ui_value("draw/mode", m))
        self.tools.laserModeChanged.connect(self._laser_mode_changed)
        self.tools.eraserModeChanged.connect(self._eraser_mode_changed)
        self.tools.colourChanged.connect(self._colour_changed)
        self.tools.styleChanged.connect(self._style_changed)
        self.tools.undoRequested.connect(self.undo_drawing)
        self.tools.redoRequested.connect(self.redo_drawing)
        # Undo for drawings: each entry holds how the affected views' drawings
        # looked just before a change (add, move, delete, restyle, clear).
        # Undoing moves an entry to _redo (holding how they looked before the
        # undo); any new change clears _redo.
        self._undo: list[list[tuple[VideoPane, object]]] = []
        self._redo: list[list[tuple[VideoPane, object]]] = []
        self.scenes_panel = ScenesPanel()

        # --- video area -----------------------------------------------------
        self.video_area = QWidget()
        self.grid = QGridLayout(self.video_area)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(6)
        self.panes: list[VideoPane] = []
        for _ in range(MAX_VIEWS):
            pane = VideoPane()
            view = pane.view
            # Panes can change position when one is closed, so look them up.
            pane.activated.connect(lambda p=pane: self.set_active(self.panes.index(p)))
            pane.addRequested.connect(lambda p=pane: self._add_clicked(self.panes.index(p)))
            pane.closeClicked.connect(lambda p=pane: self._close_clicked(self.panes.index(p)))
            pane.sync_bar.valueChanged.connect(lambda f, p=pane: self.scrub_view(self.panes.index(p), f))
            pane.sync_bar.stepRequested.connect(lambda n, p=pane: self.nudge_view(self.panes.index(p), n))
            view.stepRequested.connect(self.step)
            view.cropClicked.connect(lambda p=pane: self._crop_clicked(p))
            view.cropChanged.connect(self._changed)
            view.sound_btn.changed.connect(self._changed)
            view.clearRequested.connect(lambda p=pane: self.clear_view_drawings(p))
            view.contextRequested.connect(lambda pos, p=pane: self._view_menu(p, pos))
            view.selectionChanged.connect(lambda p=pane: self._selection_changed(p))
            view.editStarted.connect(lambda p=pane: self._push_undo([p]))
            view.editFinished.connect(self._changed)
            view.drawingStarted.connect(self.pause)
            view.drawingFinished.connect(lambda d, p=pane: self._drawing_finished(p, d))
            self.panes.append(pane)

        # Timer readout on the video (optional), top left
        self.timer_badge = QLabel(self.video_area)
        self.timer_badge.setObjectName("timerBadge")
        self.timer_badge.setFont(theme.mono_font(18, bold=True))
        self.timer_badge.setStyleSheet(
            "QLabel#timerBadge { color: white; background: rgba(0, 0, 0, 160);"
            " border-left: 4px solid #ff6a00; border-radius: 5px; padding: 3px 10px; }")
        self.timer_badge.hide()

        # Split button, top right (each view has its own crop button). The
        # layout picker it opens is a window, so it keeps the app's scheme.
        self.overlay = QFrame(self.video_area)
        split_btn = video_button(self.overlay, "split", 18)
        split_btn.setToolTip("Split view: compare up to 4 clips")
        split_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.split_menu = QMenu(split_btn)
        self.layout_picker = LayoutPicker()
        self.layout_picker.chosen.connect(self._layout_chosen)
        picker_action = QWidgetAction(self.split_menu)
        picker_action.setDefaultWidget(self.layout_picker)
        self.split_menu.addAction(picker_action)
        split_btn.setMenu(self.split_menu)
        self.video_area.installEventFilter(self)

        # --- transport (bottom left) ----------------------------------------
        def button(name, tip, slot):
            b = QToolButton()
            set_icon(b, name)
            b.setToolTip(tip)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setAutoRaise(True)
            b.clicked.connect(lambda: slot())
            b.setIconSize(QSize(ICON_PX, ICON_PX))
            b.setFixedSize(ICON_PX + 10, ICON_PX + 10)
            return b

        self.btn_start = button("first", "Start (Home)", self.to_start)
        self.btn_back = button("step_back", "Back one frame (←, scroll, jog wheel)", lambda: self.step(-1))
        self.btn_play = button("play", "Play / pause (Space)", self.toggle_play)
        theme.on_change(self.btn_play, lambda _t: self._update_play_icon())
        self.btn_fwd = button("step_fwd", "Forward one frame (→, scroll, jog wheel)", lambda: self.step(1))
        # Loop (where "End" was; the End key still goes to the end). Click to
        # turn looping on / off; press and hold, or right-click, for the options.
        self.loop_btn = button("loop", "Loop playback (L) — hold or right-click for loop options.\n"
                               "Set its start and end with I and O, or drag the teal tabs "
                               "on the timeline", self.toggle_loop)
        self.loop_btn.setCheckable(True)
        self.loop_btn.setPopupMode(QToolButton.ToolButtonPopupMode.DelayedPopup)
        loop_menu = QMenu(self.loop_btn)
        menu_action(loop_menu, "Set loop start here  (I)", self.set_loop_start_here)
        menu_action(loop_menu, "Set loop end here  (O)", self.set_loop_end_here)
        menu_action(loop_menu, "Loop the whole timeline", self.loop_everything)
        loop_menu.addSeparator()
        self.act_loop_clear = menu_action(loop_menu, "Clear loop", self.clear_loop)
        self.loop_btn.setMenu(loop_menu)
        self.loop_btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.loop_btn.customContextMenuRequested.connect(
            lambda pos: loop_menu.exec(self.loop_btn.mapToGlobal(pos)))
        self.transport_buttons = [self.btn_start, self.btn_back, self.btn_play, self.btn_fwd, self.loop_btn]

        transport = QFrame()
        transport.setObjectName("box")
        theme.styled(transport, box_style)
        transport.setFixedWidth(PANEL_WIDTH)
        tl = QHBoxLayout(transport)
        tl.setContentsMargins(4, 6, 4, 6)
        tl.setSpacing(0)
        tl.addStretch()
        for b in self.transport_buttons:
            tl.addWidget(b)
        tl.addStretch()

        # --- main timeline (bottom centre) ----------------------------------
        self.main_bar = TimelineSlider("Main timeline: moves every clip together", thick=True)
        self.main_bar.stepRequested.connect(self.step)
        self.main_bar.markerMoved.connect(self._marker_moved)
        self.main_bar.valueChanged.connect(self._main_bar_moved)

        self.speed_box = QComboBox()
        self.speed_box.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.speed_box.setToolTip("Playback speed")
        for label, value in SPEEDS:
            self.speed_box.addItem(label, value)
        self.speed_box.currentIndexChanged.connect(self._speed_changed)

        self.readout = QLabel("—")
        self.readout.setFont(theme.mono_font())
        self.readout.setMinimumWidth(230)
        self.readout.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.update_counter()  # time and frame counter: off unless chosen in Settings

        bar_box = QFrame()
        bar_box.setObjectName("box")
        theme.styled(bar_box, box_style)
        bl = QHBoxLayout(bar_box)
        bl.setContentsMargins(12, 6, 10, 6)
        bl.addWidget(self.main_bar, 1)
        bl.addSpacing(8)
        bl.addWidget(self.speed_box)
        bl.addWidget(self.readout)

        # --- put it together ------------------------------------------------
        g = QGridLayout(self)
        g.setContentsMargins(8, 8, 8, 8)
        g.setHorizontalSpacing(10)
        g.setVerticalSpacing(8)
        g.addWidget(self.tools, 0, 0)
        g.addWidget(transport, 1, 0)
        g.addWidget(self.video_area, 0, 1)
        g.addWidget(bar_box, 1, 1)
        g.addWidget(self.scenes_panel, 0, 2, 2, 1)
        g.setColumnStretch(1, 1)
        g.setRowStretch(0, 1)

        self._build_timer_menu()
        self._relayout()
        self.tools.set_mode(settings.ui_value("draw/mode", "quick"))
        self.tools.set_laser_mode(settings.ui_value("draw/laser", "dot"))
        self.tools.set_eraser_mode(settings.ui_value("draw/eraser", "line"))
        self.tools.set_style(settings.ui_value("draw/style", "solid"))
        self.tools.set_colour(settings.ui_value("draw/colour", "#ff3b30"))
        self.refresh()

    # --- what's showing -----------------------------------------------------
    @property
    def views_shown(self) -> int:
        return self.rows * self.cols

    def lead(self) -> Optional[int]:
        # The clip the timeline counts in: the selected view, else the first loaded.
        if self.sync.tracks[self.active] is not None:
            return self.active
        loaded = [i for i in self.sync.loaded() if i < self.views_shown]
        return loaded[0] if loaded else None

    def has_content(self) -> bool:
        return any(p.item for p in self.panes[:self.views_shown])

    def active_item(self) -> Optional[ClipInfo | BoardInfo]:
        return self.panes[self.active].item

    # --- scenes -------------------------------------------------------------
    def clear(self):
        # Empty everything: one empty view.
        self.pause()
        self.save_timer.stop()
        self.saving = False
        for pane in self.panes:
            pane.load()
        self.sync.clear()
        self._undo.clear()
        self._redo.clear()
        self._history_changed()
        self.rows, self.cols = 1, 1
        self.active = 0
        self._jog_last = None
        self.timer_mode = None
        self.loop = None
        self._relayout()
        self.refresh()
        self.activeClipChanged.emit()

    def load_scene(self, scene: Scene, items: dict[str, ClipInfo | BoardInfo]):
        # Show a saved scene: its views, clips, boards, sync, zoom and position.
        # `items`: the libraries by id (missing ones show as empty views).
        self.clear()
        self.rows, self.cols = scene.rows, scene.cols
        for i, slot in enumerate(scene.slots):
            item = items.get(slot.item_id) if slot else None
            if item is not None:
                self._show(i, item, Fraction(slot.offset), slot.crop, slot.drawings,
                           slot.volume, slot.muted)
        self.sync.seek(Fraction(scene.time))
        self.active = scene.active
        saved_timer = timer_mod.parse(scene.timer)
        self.timer_mode, self.timer_zero = saved_timer if saved_timer else (None, Fraction(0))
        self.loop = loop_mod.parse(scene.loop)
        self._relayout()
        self.refresh()
        self.saving = True
        self.activeClipChanged.emit()

    def fill_scene(self, scene: Scene):
        # Copy what's on screen into `scene` (for saving).
        scene.rows, scene.cols, scene.views = self.rows, self.cols, self.views_shown
        scene.slots = []
        for i, pane in enumerate(self.panes[:self.views_shown]):
            slot = SceneSlot(crop=pane.crop_list(), drawings=list(pane.view.layer.hold))
            if pane.board:
                slot.board_id = pane.board.id
            elif pane.clip:
                slot.clip_id, slot.offset = pane.clip.id, str(self.sync.offset(i))
                slot.volume, slot.muted = pane.view.sound_btn.volume, pane.view.sound_btn.muted
            scene.slots.append(slot if pane.item else None)
        scene.time = str(self.sync.time)
        scene.active = self.active
        scene.timer = ({"mode": self.timer_mode, "zero": str(self.timer_zero)} if self.timer_mode else None)
        scene.loop = self.loop.to_dict() if self.loop else None

    def _changed(self):
        if self.saving:
            self.save_timer.start(SAVE_DELAY_MS)

    def flush_save(self):
        # Save now if a save is waiting (e.g. before leaving the scene).
        if self.save_timer.isActive():
            self.save_timer.stop()
            self.saveRequested.emit()

    # --- loading clips and boards --------------------------------------------
    def load(self, item: ClipInfo | BoardInfo, i: int):
        # Show `item` in view i.
        if i >= self.views_shown:
            return
        self.set_active(i)
        pane = self.panes[i]
        if pane.item and pane.item.id == item.id:
            return
        self.pause()
        self._forget_undo(pane)
        self._show(i, item)
        self.refresh()
        self.activeClipChanged.emit()

    def load_in_empty(self, item: ClipInfo | BoardInfo) -> bool:
        # Show `item` in an empty view (the selected one, if it's empty).
        # False if there isn't one.
        empty = [i for i in range(self.views_shown) if not self.panes[i].item]
        if not empty:
            return False
        self.load(item, self.active if self.active in empty else empty[0])
        return True

    def _show(self, i: int, item: ClipInfo | BoardInfo, offset: Optional[Fraction] = None,
              crop: Optional[list] = None, saved_drawings: Iterable = (),
              volume: int = 100, muted: bool = False):
        if isinstance(item, ClipInfo):
            self.sync.load(i, item.rate, item.frame_count, offset)
            self.panes[i].load(item, FrameSource(item), crop, saved_drawings, volume, muted)
            return
        self.sync.unload(i)  # a board has no place on the timeline
        try:
            self.panes[i].load(item, None, crop, saved_drawings)
        except OSError:  # its picture can't be read
            self.panes[i].load()

    def _add_clicked(self, i: int):
        self.set_active(i)
        self.addClipRequested.emit(i)

    def _unload(self, i: int):
        self.panes[i].load()
        self.sync.unload(i)

    def unload_items(self, ids: list[str]):
        # Clips or boards deleted from the library: stop showing them.
        for i, pane in enumerate(self.panes):
            if pane.item and pane.item.id in ids:
                self.remove_item(i)

    # --- views --------------------------------------------------------------
    def set_view_count(self, n: int):
        # 1-4 views in their usual layout (Ctrl+Shift+1…4).
        n = max(1, min(MAX_VIEWS, n))
        self.set_layout(*DEFAULT_LAYOUTS[n])

    def _layout_chosen(self, rows: int, cols: int):
        self.split_menu.close()
        self.set_layout(rows, cols)

    def set_layout(self, rows: int, cols: int):
        # Arrange the views in rows × columns (up to 4 views). Clips in views
        # that no longer fit are taken out; the others stay as they were.
        if not valid_layout(rows, cols) or (rows, cols) == (self.rows, self.cols):
            return
        self.pause()
        old = self.views_shown
        n = rows * cols
        for i in range(n, MAX_VIEWS):
            self._unload(i)
        self.rows, self.cols = rows, cols
        # Adding views: select the first new (empty) one, ready for a clip.
        self.active = old if n > old else min(self.active, n - 1)
        self._relayout()
        self.refresh()
        self.activeClipChanged.emit()

    def _close_clicked(self, i: int):
        # First ✕ empties the view; ✕ on an empty view closes it.
        if self.panes[i].item:
            self.remove_item(i)
        else:
            self.close_view(i)

    def remove_item(self, i: int):
        # Empty view i (it shows "+" again). Its drawings go with the clip or board.
        self.pause()
        self._unload(i)
        self._forget_undo(self.panes[i])
        self.refresh()
        self.activeClipChanged.emit()

    def close_view(self, i: int):
        if self.views_shown == 1:
            self.remove_item(0)
            return
        self.pause()
        pane = self.panes.pop(i)
        self._forget_undo(pane)
        pane.load()
        self.panes.append(pane)
        self.sync.remove_slot(i)
        n = self.views_shown - 1
        # Keep a single row / single column shape; otherwise the usual layout.
        if self.rows == 1:
            self.rows, self.cols = 1, n
        elif self.cols == 1:
            self.rows, self.cols = n, 1
        else:
            self.rows, self.cols = DEFAULT_LAYOUTS[n]
        if self.active > i or self.active >= n:
            self.active = max(0, self.active - 1)
        self._relayout()
        self.refresh()
        self.activeClipChanged.emit()

    def _view_menu(self, pane: VideoPane, pos):
        # Right-click on a view.
        i = self.panes.index(pane)
        self.set_active(i)
        menu = QMenu(self)
        if pane.item:
            menu_action(menu, "Replace…", lambda: self._add_clicked(i))
            menu_action(menu, "Remove board" if pane.board else "Remove clip",
                        lambda: self.remove_item(i))
            if pane.clip:
                menu_action(menu, "Tags and details…", self.labelRequested.emit)
        else:
            menu_action(menu, "Add clip or board…", lambda: self._add_clicked(i))
        if self.views_shown > 1:
            menu.addSeparator()
            menu_action(menu, "Close view", lambda: self.close_view(i))
        if pane.view.layer.visible():
            menu.addSeparator()
            if pane.view.layer.selected_drawing() is not None:
                menu_action(menu, "Delete drawing", self.delete_selected_drawing)
            menu_action(menu, "Clear drawings here", lambda: self.clear_view_drawings(pane))
        menu.exec(pos)

    def set_active(self, i: int):
        if i >= self.views_shown or i == self.active:
            return
        self.panes[self.active].view.set_crop_mode(False)
        self.active = i
        for j, pane in enumerate(self.panes):
            pane.set_active(j == i)
        self.refresh()
        self.activeClipChanged.emit()

    def _relayout(self):
        for pane in self.panes:
            self.grid.removeWidget(pane)
            pane.hide()
        for k in range(MAX_VIEWS):
            self.grid.setRowStretch(k, 0)
            self.grid.setColumnStretch(k, 0)
        split = self.views_shown > 1
        for i in range(self.views_shown):
            r, c = divmod(i, self.cols)
            pane = self.panes[i]
            pane.arrange(i, split)
            pane.set_active(i == self.active)
            self.grid.addWidget(pane, r, c)
            self.grid.setRowStretch(r, 1)
            self.grid.setColumnStretch(c, 1)
            pane.show()
        self.layout_picker.set_current(self.rows, self.cols)
        self._place_overlay()

    def eventFilter(self, obj, event):
        if obj is self.video_area and event.type() == QEvent.Type.Resize:
            self._place_overlay()
        return super().eventFilter(obj, event)

    def _place_overlay(self):
        self.overlay.adjustSize()
        self.overlay.move(self.video_area.width() - self.overlay.width() - 6, 6)
        self.overlay.raise_()
        self.timer_badge.adjustSize()
        sound_btn = self.panes[0].view.sound_btn  # clear of the top left view's buttons
        self.timer_badge.move(sound_btn.x() + sound_btn.sizeHint().width() + 10, 6)
        self.timer_badge.raise_()

    # --- drawing ------------------------------------------------------------
    def _tool_changed(self, tool: Optional[str]):
        for pane in self.panes:
            pane.view.set_crop_mode(False)
            pane.view.set_tool(tool)

    def put_down_tool(self):
        if self.tools.tool is not None:
            self.tools.set_tool(None)

    def _laser_mode_changed(self, mode: str):
        settings.set_ui_value("draw/laser", mode)
        for pane in self.panes:
            pane.view.laser.mode = mode

    def _eraser_mode_changed(self, mode: str):
        settings.set_ui_value("draw/eraser", mode)
        for pane in self.panes:
            pane.view.eraser_mode = mode

    def _colour_changed(self, colour: str):
        settings.set_ui_value("draw/colour", colour)
        for pane in self.panes:
            pane.view.colour = colour
        self._restyle_selected(colour=colour)

    def _style_changed(self, style: str):
        settings.set_ui_value("draw/style", style)
        for pane in self.panes:
            pane.view.line_style = style
        self._restyle_selected(style=style)

    def _restyle_selected(self, colour: Optional[str] = None, style: Optional[str] = None):
        # Picking a colour or line style while a drawing is selected changes it.
        found = self.selected_drawing()
        if found is None:
            return
        pane, d = found
        if (colour is None or colour == d.colour) and (style is None or style == d.style):
            return
        self._push_undo([pane])
        if colour is not None:
            d.colour = colour
        if style is not None:
            d.style = style
        pane.view.layer.redraw(d.id)

    def _drawing_finished(self, pane: VideoPane, d):
        self._push_undo([pane])
        pane.view.layer.add(d, quick=self.tools.mode == "quick")

    def clear_view_drawings(self, pane: VideoPane):
        # "Clear Drawings": remove the drawings on screen now in this view.
        if not pane.view.layer.visible():
            return
        self._push_undo([pane])
        pane.view.layer.clear_visible()

    # --- selected drawing ---------------------------------------------------
    def selected_drawing(self):
        # (view, drawing) of the selected drawing, if any.
        for pane in self.panes[:self.views_shown]:
            d = pane.view.layer.selected_drawing()
            if d is not None:
                return pane, d
        return None

    def _selection_changed(self, pane: VideoPane):
        # One selected drawing at a time, across all views.
        d = pane.view.layer.selected_drawing()
        if d is not None:
            for other in self.panes:
                if other is not pane:
                    other.view.select(None)
            self.set_active(self.panes.index(pane))
            # Show its colour and style on the panel (picking another changes it).
            self.tools.set_colour(d.colour)
            self.tools.set_style(d.style)
        self.drawingSelectionChanged.emit()

    def deselect_drawing(self) -> bool:
        found = self.selected_drawing()
        if found:
            found[0].view.select(None)
        return found is not None

    def delete_selected_drawing(self):
        found = self.selected_drawing()
        if found is None:
            return
        pane, d = found
        self._push_undo([pane])
        pane.view.layer.remove(d.id)
        self.drawingSelectionChanged.emit()

    # --- undo ---------------------------------------------------------------
    def _push_undo(self, panes: list[VideoPane]):
        # Call just before changing these views' drawings.
        self._undo.append([(p, p.view.layer.snapshot()) for p in panes])
        del self._undo[:-50]  # keep the last 50 steps
        self._redo.clear()  # a new change: what was undone can't be redone
        self._history_changed()
        self._changed()

    def _forget_undo(self, pane: VideoPane):
        # The view's clip changed: its old drawings can't come back.
        self._undo = [e for e in self._undo if all(p is not pane for p, _snap in e)]
        self._redo = [e for e in self._redo if all(p is not pane for p, _snap in e)]
        self._history_changed()

    def can_undo(self) -> bool:
        return bool(self._undo)

    def can_redo(self) -> bool:
        return bool(self._redo)

    def _history_changed(self):
        self.tools.set_history(self.can_undo(), self.can_redo())
        self.historyChanged.emit()

    # --- timer --------------------------------------------------------------
    def _build_timer_menu(self):
        menu = QMenu(self.tools.timer_tool)
        self.timer_actions = {}
        for mode, name in timer_mod.MODE_NAMES.items():
            a = menu_action(menu, f"{name}  ({timer_mod.MODES[mode]})",
                            lambda m=mode: self.start_timer(m))
            a.setCheckable(True)
            self.timer_actions[mode] = a
        menu.addSeparator()
        menu_action(menu, "Set zero to this frame  (T)", self.set_timer_zero_here)
        self.timer_on_video = settings.ui_value("timer/on_video", True)
        badge = menu_action(menu, "Show timer on the video", self._toggle_timer_badge)
        badge.setCheckable(True)
        badge.setChecked(self.timer_on_video)
        menu.addSeparator()
        self.act_timer_off = menu_action(menu, "Turn timer off", self.timer_off)
        self.tools.timer_tool.setMenu(menu)

    def start_timer(self, mode: str):
        # Choose DN / UP / D/U. Starting the timer puts its zero at this frame;
        # switching mode keeps the zero where it is.
        if self.lead() is None or mode not in timer_mod.MODES:
            return
        if self.timer_mode is None:
            self.timer_zero = self.sync.time
        self.timer_mode = mode
        settings.set_ui_value("timer/mode", mode)
        self.refresh()

    def set_timer_zero_here(self):
        # T key / menu: zero at the current frame (starts the timer if it's off).
        if self.lead() is None:
            return
        if self.timer_mode is None:
            self.start_timer(settings.ui_value("timer/mode", "du"))
        self.timer_zero = self.sync.time
        self.refresh()

    def timer_off(self):
        self.timer_mode = None
        self.refresh()

    def _marker_moved(self, key: str, position: int):
        # A tab on the main timeline was dragged to `position` (in the lead
        # clip's frames): the timer's zero, or the loop's start or end.
        lead = self.lead()
        if lead is None:
            return
        t = self.sync.lead_time(lead, position)
        gap = 1 / self.sync.tracks[lead].rate  # the loop is at least one frame long
        if key == "timer" and self.timer_mode is not None:
            self.timer_zero = t
        elif key == "loop_start" and self.loop is not None:
            self.loop = loop_mod.move_start(self.loop, t, gap)
        elif key == "loop_end" and self.loop is not None:
            self.loop = loop_mod.move_end(self.loop, t, gap)
        else:
            return
        self.refresh()

    def _toggle_timer_badge(self):
        self.timer_on_video = not self.timer_on_video
        settings.set_ui_value("timer/on_video", self.timer_on_video)
        self.refresh()

    def _update_timer(self, lead: Optional[int]):
        button = self.tools.timer_tool
        active = self.timer_mode is not None and lead is not None
        button.setEnabled(lead is not None)
        button.setChecked(active)
        for mode, a in self.timer_actions.items():
            a.setChecked(mode == self.timer_mode)
        self.act_timer_off.setEnabled(self.timer_mode is not None)
        if not active:
            button.setText("Timer\n—")
            self.main_bar.set_marker("timer", None)
            self.timer_badge.hide()
            return
        label = timer_mod.MODES[self.timer_mode]
        text = timer_mod.display(self.timer_mode, self.timer_zero, self.sync.time)
        button.setText(f"{label}\n{text}")
        zero_at = self.sync.tracks[lead].position(self.timer_zero)
        self.main_bar.set_marker("timer", zero_at, f"Timer zero ({label}) — drag to move it")
        if self.timer_on_video:
            self.timer_badge.setText(f"{label}  {text}")
            self.timer_badge.adjustSize()
            self.timer_badge.show()
            self.timer_badge.raise_()
        else:
            self.timer_badge.hide()

    # --- loop -------------------------------------------------------------
    def toggle_loop(self):
        # L / the loop button: looping on or off. Turned on with no loop set,
        # it loops the whole timeline (then drag the tabs, or use I and O).
        if self.lead() is None:
            return
        if self.loop is None:
            self.loop = loop_mod.whole(*self.sync.range())
        else:
            self.loop.on = not self.loop.on
        self.refresh()

    def set_loop_start_here(self):
        # I: the loop starts at this frame (and looping turns on).
        if self.lead() is not None:
            self.loop = loop_mod.set_start(self.loop, self.sync.time, *self.sync.range()) or self.loop
            self.refresh()

    def set_loop_end_here(self):
        # O: the loop ends at this frame (and looping turns on).
        if self.lead() is not None:
            self.loop = loop_mod.set_end(self.loop, self.sync.time, *self.sync.range()) or self.loop
            self.refresh()

    def loop_everything(self):
        if self.lead() is not None:
            self.loop = loop_mod.whole(*self.sync.range())
            self.refresh()

    def clear_loop(self):
        self.loop = None
        self.refresh()

    def looping(self) -> bool:
        return self.loop is not None and self.loop.on

    def _update_loop(self, lead: Optional[int]):
        # The loop button, and the loop's tabs and shading on the main timeline.
        self.loop_btn.setChecked(self.looping())
        self.act_loop_clear.setEnabled(self.loop is not None)
        bar = self.main_bar
        if lead is None or not self.looping():
            bar.set_marker("loop_start", None)
            bar.set_marker("loop_end", None)
            bar.set_band(None)
            return
        track = self.sync.tracks[lead]
        start, end = track.position(self.loop.start), track.position(self.loop.end)
        bar.set_marker("loop_start", start, "Loop start (I) — drag to move it",
                       LOOP_FILL, LOOP_EDGE, shape="start")
        bar.set_marker("loop_end", end, "Loop end (O) — drag to move it",
                       LOOP_FILL, LOOP_EDGE, shape="end")
        bar.set_band(start, end, LOOP_BAND)

    # --- jog wheel ----------------------------------------------------------
    def _spin_jog(self, lead: Optional[int]):
        # Turn the jog wheel along with stepping, playback and scrubbing.
        now = (lead, self.sync.lead_position(lead)) if lead is not None else None
        last, self._jog_last = self._jog_last, now
        if now and last and now[0] == last[0]:
            self.tools.jog.spin(now[1] - last[1])

    def saved_drawing_count(self) -> int:
        return sum(len(self.panes[i].view.layer.hold) for i in range(self.views_shown))

    def clear_all_drawings(self):
        # Edit > Clear All: every drawing in the scene, on every frame (undoable).
        shown = self.panes[:self.views_shown]
        self._push_undo(shown)
        for pane in shown:
            pane.view.layer.clear_all()

    def undo_drawing(self) -> bool:
        # Put the drawings back how they were before the last change.
        return self._step_history(self._undo, self._redo)

    def redo_drawing(self) -> bool:
        # Put back a change that was undone.
        return self._step_history(self._redo, self._undo)

    def _step_history(self, source: list, target: list) -> bool:
        # Take the last entry from `source` (undo or redo), first saving how
        # those views look now on `target`, so the step can be reversed.
        if not source:
            return False
        entry = source.pop()
        target.append([(pane, pane.view.layer.snapshot()) for pane, _snap in entry])
        for pane, snap in entry:
            pane.view.layer.restore(snap)
        self._changed()
        self._history_changed()
        self.drawingSelectionChanged.emit()
        return True

    # --- crop / zoom --------------------------------------------------------
    def _crop_clicked(self, pane: VideoPane):
        # A view's crop button: zoom in (drag a box), or back out.
        self.set_active(self.panes.index(pane))
        view = pane.view
        if view.crop is not None:
            view.set_crop(None)
        elif view.crop_mode:
            view.set_crop_mode(False)
        else:
            self.pause()
            self.put_down_tool()  # cropping and drawing both use the mouse
            view.set_crop_mode(True)

    def update_counter(self):
        # The time and frame counter by the timeline (File → Settings → Player).
        self.readout.setVisible(settings.player.show_counter)

    # --- moving -------------------------------------------------------------
    def refresh(self):
        # Show the right frame in every view and update the controls.
        # Every view starts decoding first, so they decode at the same time
        # (on separate cores); then each is shown as its frame is ready.
        for i in range(self.views_shown):
            self.panes[i].request(self.sync.frame(i))
        for i in range(self.views_shown):
            self.panes[i].show_frame(self.sync.frame(i))
        lead = self.lead()
        has = lead is not None

        if has:
            self.main_bar.show_value(*self.sync.lead_bounds(lead), self.sync.lead_position(lead))
        else:
            self.main_bar.show_value(0, 0, 0)
        for w in self.transport_buttons + [self.main_bar, self.speed_box, self.tools.jog]:
            w.setEnabled(has)
        if has:
            s = self.panes[lead].source
            n = self.sync.frame(lead)
            width = len(str(s.frame_count))
            self.readout.setText(f"{s.timecode(n)}   frame {n + 1:>{width}}/{s.frame_count}")
        else:
            self.readout.setText("—")
        self._spin_jog(lead)
        self._update_timer(lead)
        self._update_loop(lead)
        self._prefetch(lead)
        self._update_sound()
        self._changed()

    def _prefetch(self, lead: Optional[int]):
        # Decode the frames likely to come next, in the background: while
        # playing, the next few (following the loop back to its start);
        # when paused, a couple either side, for stepping.
        if lead is None:
            return
        playing = self.timer.isActive()
        times = [self._time_after(lead, k, playing)
                 for k in (PREFETCH_PLAYING if playing else PREFETCH_PAUSED)]
        for i in range(self.views_shown):
            track = self.sync.tracks[i]
            if track is not None:
                self.panes[i].prefetch([track.frame_at(t) for t in times])

    def _time_after(self, lead: int, k: int, playing: bool) -> Fraction:
        # The scene time k frames (of the lead clip) from now; while playing a
        # loop, wrapping from its end back to its start like playback does.
        pos = self.sync.lead_position(lead) + k
        if playing and self.looping():
            track = self.sync.tracks[lead]
            start, end = track.position(self.loop.start), track.position(self.loop.end)
            if start <= pos - k <= end < pos:
                pos = start + (pos - end - 1) % (end - start + 1)
        return self.sync.lead_time(lead, pos)

    def step(self, n: int):
        # Move every clip n frames (of the selected clip).
        self.pause()
        lead = self.lead()
        if lead is not None:
            self.sync.step(n, lead)
            self.refresh()

    def nudge_view(self, i: int, n: int):
        # Move one clip only, changing its sync with the others.
        self.pause()
        if self.sync.tracks[i] is not None:
            self.sync.step_one(i, n)
            self.refresh()

    def nudge_active(self, n: int):
        self.nudge_view(self.active, n)

    def scrub_view(self, i: int, frame: int):
        self.pause()
        if self.sync.tracks[i] is not None:
            self.sync.set_frame(i, frame)
            self.refresh()

    def _main_bar_moved(self, value: int):
        self.pause()
        lead = self.lead()
        if lead is not None:
            self.sync.seek_lead(lead, value)
            self.refresh()

    def to_start(self):
        self.pause()
        self.sync.to_start()
        self.refresh()

    def to_end(self):
        self.pause()
        self.sync.to_end()
        self.refresh()

    # --- playback -----------------------------------------------------------
    def toggle_play(self):
        if self.timer.isActive():
            self.pause()
        else:
            self.play()

    def play(self):
        lead = self.lead()
        if lead is None:
            return
        if self.looping():
            self.sync.seek(loop_mod.play_from(self.loop, self.sync.time))
            if loop_mod.wraps(self.loop, self.sync.time, self.sync.at_end()):
                self.sync.seek(self.loop.start)  # parked on the loop's end
        elif self.sync.at_end():
            self.sync.to_start()
        self._due = time.perf_counter()
        self._wait_for_next_frame(lead)
        self._update_play_icon()
        self.refresh()  # after starting, so it decodes ahead for playing

    def pause(self):
        if self.timer.isActive():
            self.timer.stop()
            self._update_play_icon()
            self._update_sound()

    def _wait_for_next_frame(self, lead: int):
        # Frames are due at exact times, so waiting a whole number of
        # milliseconds doesn't add up to playing too fast or slow (which the
        # sound would show). If the computer can't keep up, playback slows
        # down: no frames are skipped.
        now = time.perf_counter()
        self._due = max(now, self._due + 1 / (float(self.sync.tracks[lead].rate) * self.speed))
        self.timer.start(round((self._due - now) * 1000))

    def _update_sound(self):
        # Each clip's sound plays at normal speed only.
        on = self.timer.isActive() and self.speed == 1
        for pane, track in zip(self.panes, self.sync.tracks, strict=True):
            pane.sound.follow(float(self.sync.time + track.offset) if on and track else None)

    def _update_play_icon(self):
        self.btn_play.setIcon(icon("pause" if self.timer.isActive() else "play"))

    def _tick(self):
        lead = self.lead()
        if lead is None:
            self.pause()
            return
        if loop_mod.wraps(self.loop, self.sync.time, self.sync.at_end()):
            self.sync.seek(self.loop.start)  # back to the start of the loop
        elif self.sync.at_end():
            self.pause()
            return
        else:
            self.sync.step(1, lead)
        self._wait_for_next_frame(lead)
        self.refresh()

    def _speed_changed(self, _index):
        self.speed = float(self.speed_box.currentData())
        if self.timer.isActive():
            self.play()  # restart with the new interval
