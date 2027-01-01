# src/telltale/ui/side_panels.py
# The player's side panels: Tools (left) and Scenes (right).

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListView,
    QMenu,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .dialogs import menu_action
from .icons import set_icon
from .jog_wheel import JogWheel
from .library_screen import ROLE_ID, SceneGrid

PANEL_WIDTH = 190
TOOL_SIZE = 64


def _panel_title(text: str) -> QLabel:
    label = QLabel(text)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    f = label.font()
    f.setPointSize(f.pointSize() + 1)
    f.setBold(True)
    label.setFont(f)
    return label


DRAW_COLOURS = [  # swatches under the tools
    ("#ff3b30", "Red"), ("#ffd60a", "Yellow"), ("#34c759", "Green"),
    ("#0a84ff", "Blue"), ("#ffffff", "White"), ("#111111", "Black"),
]
TOOLS = [  # (tool id = icon name, tooltip)
    ("line", "Line — drag from one end to the other (laylines, start lines…)"),
    ("arrow", "Straight arrow — drag from the tail to the point"),
    ("bendy", "Bendy arrow — draw the path, as many bends as you like"),
    ("ellipse", "Circle / ellipse — drag across it; hold Shift for a circle"),
    ("pen", "Pen — draw freehand"),
    ("laser", "Laser pointer — hold the mouse button down to point something out"),
    ("eraser", "Eraser — drag over pen drawings to rub them out"),
]


def segment_style(t: theme.Theme) -> str:
    return f"""
    QToolButton {{ border: 1px solid {t.border}; padding: 4px 0; background: {t.control}; }}
    QToolButton:checked {{ background: #7a2cf0; color: white; border-color: #7a2cf0; }}
    QToolButton:hover:!checked {{ background: {t.control_hover}; }}
    QToolButton:disabled {{ color: {t.muted}; background: {t.control}; border-color: {t.border}; }}
"""


def swatch_style(colour: str, t: theme.Theme) -> str:
    return (f"QToolButton {{ background: {colour}; border: 2px solid {t.border}; border-radius: 12px; }}"
            f"QToolButton:checked {{ border: 3px solid {t.strong}; }}")


def muted_style(t: theme.Theme) -> str:
    return f"color: {t.muted};"


def _segmented(parent: QWidget, options: list[tuple[str, str, str]], on_pick) -> tuple[QHBoxLayout, dict]:
    # A row of joined buttons where exactly one is chosen. Each row gets its
    # own QButtonGroup, so choosing in one row never clears another row.
    row = QHBoxLayout()
    row.setSpacing(0)
    group = QButtonGroup(parent)
    group.setExclusive(True)
    buttons = {}
    for value, text, tip in options:
        b = QToolButton()
        b.setText(text)
        b.setToolTip(tip)
        b.setCheckable(True)
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        theme.styled(b, segment_style)
        b.clicked.connect(lambda _c=False, v=value: on_pick(v))
        group.addButton(b)
        row.addWidget(b)
        buttons[value] = b
    return row, buttons


class ToolsPanel(QWidget):
    # Drawing tools, Quick | Hold (Dot | Draw for the laser pointer, Line |
    # Exact for the eraser), Solid | Dashed, colours and the jog wheel.
    # Click a tool to draw with it; click it again to put it down.

    toolChanged = Signal(object)    # tool id, or None
    modeChanged = Signal(str)       # "quick" or "hold"
    laserModeChanged = Signal(str)  # "dot" or "draw"
    eraserModeChanged = Signal(str) # "line" or "exact"
    styleChanged = Signal(str)      # "solid" or "dashed"
    colourChanged = Signal(str)
    undoRequested = Signal()
    redoRequested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(PANEL_WIDTH)
        self.tool: Optional[str] = None

        def square(tip: str) -> QToolButton:
            b = QToolButton()
            b.setFixedSize(TOOL_SIZE, TOOL_SIZE)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setToolTip(tip)
            return b

        # Timer: click for DN / UP / D/U; shows the mode and the time.
        self.timer_tool = square("Timer: count down to / up from a frame — click for options. "
                                 "Drag the orange flag on the timeline to move its zero.")
        self.timer_tool.setText("Timer\n—")
        self.timer_tool.setCheckable(True)
        self.timer_tool.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.timer_tool.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0; }")
        self.timer_tool.setFont(theme.mono_font(9, bold=True))

        self.tool_buttons: dict[str, QToolButton] = {}
        for tool_id, tip in TOOLS:
            b = square(tip)
            b.setCheckable(True)
            set_icon(b, tool_id)
            b.setIconSize(QSize(40, 40))
            b.clicked.connect(lambda checked, t=tool_id: self.set_tool(t if checked else None))
            self.tool_buttons[tool_id] = b

        grid = QGridLayout()
        grid.setSpacing(10)
        for i, b in enumerate([self.timer_tool, *self.tool_buttons.values()]):
            grid.addWidget(b, i // 2, i % 2, Qt.AlignmentFlag.AlignCenter)

        modes, self.mode_buttons = _segmented(self, [
            ("quick", "Quick", "Quick: temporary drawings — they vanish when the frame changes "
                               "and aren't saved"),
            ("hold", "Hold", "Hold: saved with the scene and shown on their frame, with a short "
                             "hold either side (File → Settings → Drawing)"),
        ], self.set_mode)
        laser_modes, self.laser_buttons = _segmented(self, [
            ("dot", "Dot", "Dot: shows only while the mouse button is down"),
            ("draw", "Draw", "Draw: leaves a trail that fades out when you let go.\n"
                             "Press again before it's gone to bring it back and add to it."),
        ], self.set_laser_mode)
        eraser_modes, self.eraser_buttons = _segmented(self, [
            ("line", "Line", "Line: removes the whole of any pen line it touches"),
            ("exact", "Exact", "Exact: removes only what it passes over.\n"
                               "Zoom in (crop) for finer work."),
        ], self.set_eraser_mode)
        styles, self.style_buttons = _segmented(self, [
            ("solid", "Solid", "Solid lines"),
            ("dashed", "Dashed", "Dashed lines"),
        ], self.set_style)

        # Colours
        self.colour_buttons: dict[str, QToolButton] = {}
        colour_group = QButtonGroup(self)
        colour_group.setExclusive(True)
        colours = QHBoxLayout()
        colours.setSpacing(4)
        for value, name in DRAW_COLOURS:
            b = QToolButton()
            b.setFixedSize(24, 24)
            b.setCheckable(True)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setToolTip(name)
            theme.styled(b, lambda t, v=value: swatch_style(v, t))
            b.clicked.connect(lambda _c=False, v=value: self.set_colour(v))
            colour_group.addButton(b)
            self.colour_buttons[value] = b
            colours.addWidget(b)

        # Undo | Redo (drawings), side by side
        def history_button(text: str, icon_name: str, tip: str) -> QToolButton:
            # Icon only, and big enough to hit with a finger on a touchscreen.
            b = QToolButton()
            b.setAccessibleName(text)
            set_icon(b, icon_name)
            b.setIconSize(QSize(30, 30))
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
            b.setMinimumHeight(52)
            b.setToolTip(tip)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.setEnabled(False)  # until there's something to undo / redo
            return b

        self.undo_btn = history_button("Undo", "undo", "Undo the last drawing change (Ctrl+Z)")
        self.redo_btn = history_button("Redo", "redo", "Redo what was undone (Ctrl+Shift+Z)")
        self.undo_btn.clicked.connect(lambda: self.undoRequested.emit())
        self.redo_btn.clicked.connect(lambda: self.redoRequested.emit())
        history = QHBoxLayout()
        history.setSpacing(6)
        history.addWidget(self.undo_btn)
        history.addWidget(self.redo_btn)

        # Jog wheel
        self.jog = JogWheel()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 4)
        layout.setSpacing(8)
        layout.addWidget(_panel_title("Tools"))
        layout.addLayout(grid)
        layout.addSpacing(2)
        layout.addLayout(modes)
        layout.addLayout(laser_modes)
        layout.addLayout(eraser_modes)
        layout.addLayout(styles)
        layout.addLayout(colours)
        layout.addLayout(history)
        layout.addSpacing(2)
        layout.addWidget(self.jog, 1)

        self.mode = "quick"
        self.style = "solid"
        self.colour = DRAW_COLOURS[0][0]
        self.set_tool(None)

    def set_tool(self, tool: Optional[str]):
        self.tool = tool
        for t, b in self.tool_buttons.items():
            b.setChecked(t == tool)
        # The laser and the eraser have their own modes in place of Quick |
        # Hold, and no Solid | Dashed.
        own_modes = {"laser": self.laser_buttons, "eraser": self.eraser_buttons}
        for name, buttons in [(None, self.mode_buttons), *own_modes.items()]:
            for b in buttons.values():
                b.setVisible(name == (tool if tool in own_modes else None))
        for b in self.style_buttons.values():
            b.setEnabled(tool not in own_modes)
        self.toolChanged.emit(tool)

    def set_mode(self, mode: str):
        self.mode = mode if mode in self.mode_buttons else "quick"
        self.mode_buttons[self.mode].setChecked(True)
        self.modeChanged.emit(self.mode)

    def set_laser_mode(self, mode: str):
        mode = mode if mode in self.laser_buttons else "dot"
        self.laser_buttons[mode].setChecked(True)
        self.laserModeChanged.emit(mode)

    def set_eraser_mode(self, mode: str):
        mode = mode if mode in self.eraser_buttons else "line"
        self.eraser_buttons[mode].setChecked(True)
        self.eraserModeChanged.emit(mode)

    def set_style(self, style: str):
        self.style = style if style in self.style_buttons else "solid"
        self.style_buttons[self.style].setChecked(True)
        self.styleChanged.emit(self.style)

    def set_colour(self, colour: str):
        if colour not in self.colour_buttons:
            colour = DRAW_COLOURS[0][0]
        self.colour = colour
        self.colour_buttons[colour].setChecked(True)
        self.colourChanged.emit(colour)

    def set_history(self, can_undo: bool, can_redo: bool):
        self.undo_btn.setEnabled(can_undo)
        self.redo_btn.setEnabled(can_redo)


class ScenesPanel(QWidget):
    # The project's scenes. Click one to open it, or drag it to move it; the
    # "+" tile at the end starts a new scene.
    # In quick view (no project) it offers to save what's on screen as a project.

    sceneChosen = Signal(str)
    newSceneRequested = Signal()
    renameSceneRequested = Signal(str)
    deleteSceneRequested = Signal(str)
    saveQuickViewRequested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(PANEL_WIDTH + 10)

        self.title = _panel_title("Scenes")
        self.subtitle = QLabel()
        self.subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        theme.styled(self.subtitle, muted_style)
        self.subtitle.setWordWrap(True)

        self.list = SceneGrid("Click to open")
        self.list.setFlow(QListView.Flow.TopToBottom)
        self.list.setWrapping(False)
        self.list.setIconSize(QSize(160, 90))
        self.list.setGridSize(QSize(174, 136))
        self.list.setUniformItemSizes(False)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.picked.connect(lambda scene: self.sceneChosen.emit(scene.id))
        self.list.addClicked.connect(self.newSceneRequested.emit)
        self.list.menuRequested.connect(self._menu)
        self._current: Optional[str] = None    # the open scene

        # Quick view only
        self.quick_note = QLabel("Quick view isn't saved.\nSave it as a project to keep "
                                 "these clips, their sync and zoom.")
        self.quick_note.setWordWrap(True)
        self.quick_note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        theme.styled(self.quick_note, muted_style)
        self.save_btn = QPushButton("Save as project…")
        self.save_btn.clicked.connect(lambda _c=False: self.saveQuickViewRequested.emit())

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 8, 8)
        layout.setSpacing(6)
        layout.addWidget(self.title)
        layout.addWidget(self.subtitle)
        layout.addWidget(self.list, 1)
        layout.addWidget(self.quick_note)
        layout.addWidget(self.save_btn)
        layout.addStretch(0)
        self.set_quick_view(False)

    def set_scenes(self, project_name: str, scenes: list, current: Optional[str], items: dict):
        # scenes: Scene objects; items: the clips and boards by id
        self.set_quick_view(False)
        self.subtitle.setText(project_name)
        self.list.items = items
        self.list.show_records(scenes, add=("New scene", "Start a new scene in this project"),
                               select={current})
        if current != self._current:
            self._current = current
            for item in self.list.selectedItems():
                self.list.scrollToItem(item)

    def set_quick_view(self, on: bool):
        self.title.setText("Quick view" if on else "Scenes")
        if on:
            self.subtitle.setText("")
            self.list.clear()
            self._current = None
        self.list.setVisible(not on)
        self.quick_note.setVisible(on)
        self.save_btn.setVisible(on)

    def _menu(self, pos):
        item = self.list.itemAt(self.list.viewport().mapFromGlobal(pos))
        menu = QMenu(self)
        if item is not None:
            sid = item.data(ROLE_ID)
            menu_action(menu, "Open", lambda: self.sceneChosen.emit(sid))
            menu_action(menu, "Rename…", lambda: self.renameSceneRequested.emit(sid))
            self.list.add_move_actions(menu, sid)
            menu_action(menu, "Delete scene…", lambda: self.deleteSceneRequested.emit(sid))
            menu.addSeparator()
        menu_action(menu, "New scene", self.newSceneRequested.emit)
        menu.exec(pos)
