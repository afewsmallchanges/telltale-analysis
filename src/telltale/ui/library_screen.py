# src/telltale/ui/library_screen.py
# The start screen. Left: "Library", "Clips", "Boards", then each project.
# Right: for a project, its Scenes and Clips tabs; for Library, every video;
# for Clips, those imported for frame stepping; for Boards, every imported
# picture or diagram.
#
# Clips live once in the shared library; projects only list clip ids, so a
# clip can be in several projects. Removing a clip from a project keeps it in
# the library; deleting it from the library removes it everywhere.
#
# Each project shows whether it's loaded or unloaded (its clips' frames
# deleted to save space, core/storage.py). Unloading and loading are done by
# the main window, as loading needs a background job.

from __future__ import annotations

from datetime import datetime
from typing import Optional

from PySide6.QtCore import QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QStyledItemDelegate,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import settings
from ..core import timebase
from ..core.boards import BLANKS, BoardInfo, BoardLibrary
from ..core.clip import ClipInfo
from ..core.labels import matches
from ..core.library import Library
from ..core.projects import MAX_CLIPS_PER_SCENE, Project, ProjectStore, Scene
from . import theme
from .dialogs import ask_name, confirm, menu_action
from .icons import icon
from .label_dialog import LabelDialog

ALL_CLIPS = "__all__"           # sidebar entry id for "Clips"
VIDEOS = "__videos__"           # sidebar entry id for "Library": every video
BOARDS = "__boards__"           # sidebar entry id for "Boards"
LIBRARY_ENTRIES = (VIDEOS, ALL_CLIPS, BOARDS)
ROLE_ID = Qt.ItemDataRole.UserRole
DIVIDER = "divider"             # the ROLE_ID of a divider between tiles

THUMB_SIZE = QSize(192, 108)    # 16:9 thumbnails
GRID_SIZE = QSize(216, 172)     # thumbnail + two lines of text


# --- formatting -------------------------------------------------------------

def format_bytes(n: float) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1000:
            return f"{n:.0f} {unit}" if unit in ("bytes", "KB") else f"{n:.1f} {unit}"
        n /= 1000
    return f"{n:.1f} TB"


def format_duration(seconds: float) -> str:
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def scene_summary(scene: Scene) -> str:
    # "2 clips", "1 clip · 1 board", "1 board"…
    n_clips, n_boards = len(scene.clip_ids()), len(scene.board_ids())
    parts = [plural(n_clips, "clip")] if (n_clips or not n_boards) else []
    if n_boards:
        parts.append(plural(n_boards, "board"))
    return " · ".join(parts)


def scene_items(scene: Scene, items: dict[str, ClipInfo | BoardInfo]) -> list:
    # What each of the scene's views shows: ClipInfo, BoardInfo or None.
    return [items.get(item_id) for item_id in scene.item_ids()]


# --- thumbnails -------------------------------------------------------------

_thumb_cache: dict[tuple[str, float], QIcon] = {}


def thumb_icon(clip) -> QIcon:
    # A clip's or board's thumbnail (both have .thumb_path).
    path = clip.thumb_path
    try:
        key = (str(path), path.stat().st_mtime)
    except OSError:
        return QIcon()
    icon = _thumb_cache.get(key)
    if icon is None:
        icon = QIcon(QPixmap(str(path)))
        _thumb_cache[key] = icon
    return icon


def scene_icon(scene: Scene, items: dict[str, ClipInfo | BoardInfo]) -> QIcon:
    # A scene's thumbnail: its clips' (or boards') pictures laid out like its
    # views (rows × cols), with "+" for empty views.
    rows, cols = scene.rows, scene.cols
    w, h = THUMB_SIZE.width() * 2, THUMB_SIZE.height() * 2  # drawn at 2x for sharpness
    t = theme.current()
    pm = QPixmap(w, h)
    pm.fill(QColor(t.video_bg))  # like the views in the player
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    for i, item in enumerate(scene_items(scene, items)):
        r, c = divmod(i, cols)
        cell = QRectF(c * w / cols + 2, r * h / rows + 2, w / cols - 4, h / rows - 4)
        thumb = QPixmap(str(item.thumb_path)) if item else QPixmap()
        if not thumb.isNull():
            scaled = thumb.scaled(int(cell.width()), int(cell.height()),
                                  Qt.AspectRatioMode.KeepAspectRatio,
                                  Qt.TransformationMode.SmoothTransformation)
            p.drawPixmap(int(cell.x() + (cell.width() - scaled.width()) / 2),
                         int(cell.y() + (cell.height() - scaled.height()) / 2), scaled)
        else:
            p.setPen(QPen(QColor(t.add), 2, Qt.PenStyle.DashLine))  # like an empty view's "+"
            p.drawRect(cell.adjusted(6, 6, -6, -6))
            f = p.font()
            f.setPixelSize(int(min(cell.width(), cell.height()) * 0.35))
            p.setFont(f)
            p.drawText(cell, Qt.AlignmentFlag.AlignCenter, "+")
    p.end()
    return QIcon(pm)


def blank_boards(library: BoardLibrary) -> list[BoardInfo]:
    # The built-in blank boards, the current colour scheme's first. Both look
    # like the current scheme unless they're set to keep their own colour.
    now = theme.current().name
    follow = settings.appearance.blank_boards_follow
    return [library.blank(added, now if follow else added)
            for added in sorted(BLANKS, key=lambda name: name != now)]


# --- sorting clips ------------------------------------------------------------

SORTS = {"all": "All", "name": "File name", "taken": "Date taken",
         "imported": "Date imported", "folder": "Source folder"}


def sort_clips(clips: list[ClipInfo], by: str) -> list[ClipInfo]:
    # "all" keeps the page's own order. Dates go newest first.
    if by == "name":
        return sorted(clips, key=lambda c: c.name.casefold())
    if by == "folder":
        return sorted(clips, key=lambda c: (c.source_folder.casefold(), c.source_folder,
                                             c.name.casefold()))
    if by == "taken":
        return sorted(clips, key=lambda c: c.taken_at, reverse=True)
    if by == "imported":
        return sorted(clips, key=lambda c: c.imported_at, reverse=True)
    return clips


def sort_heading(c: ClipInfo, by: str) -> str:
    # What the divider above this clip says ("": this sort has no dividers).
    if by == "folder":
        return c.source_folder
    if by not in ("taken", "imported"):
        return ""
    iso = c.taken_at if by == "taken" else c.imported_at
    if not iso:
        return "Date unknown"
    day = datetime.fromisoformat(iso)
    return f"{day:%A} {day.day} {day:%B %Y}"


class SortBox(QComboBox):
    # Picks one of SORTS. The choice is remembered, under `key`.
    changed = Signal()

    def __init__(self, library: Library, key: str):
        super().__init__()
        for value, label in SORTS.items():
            self.addItem(label, value)
        self.setCurrentIndex(max(0, self.findData(settings.ui_value(key, "all"))))
        self.currentIndexChanged.connect(lambda _i: self._picked(library, key))

    def _picked(self, library: Library, key: str):
        settings.set_ui_value(key, self.currentData())
        if self.currentData() == "taken":
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                library.fill_dates()
            finally:
                QApplication.restoreOverrideCursor()
        self.changed.emit()


# --- grids, with a "+" tile ---------------------------------------------------

def add_tile_icon(size: QSize) -> QIcon:
    # A dashed box with a "+", like an empty view in the player.
    t = theme.current()
    w, h = size.width(), size.height()
    pm = QPixmap(w * 2, h * 2)
    pm.setDevicePixelRatio(2)  # sharp on high-DPI screens
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor(t.border), 2, Qt.PenStyle.DashLine))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(2, 2, w - 4, h - 4), 10, 10)
    pen = QPen(QColor(t.add), 4)
    pen.setCapStyle(Qt.PenCapStyle.FlatCap)
    p.setPen(pen)
    arm = min(w, h) * 0.2
    p.drawLine(QPointF(w / 2 - arm, h / 2), QPointF(w / 2 + arm, h / 2))
    p.drawLine(QPointF(w / 2, h / 2 - arm), QPointF(w / 2, h / 2 + arm))
    p.end()
    return QIcon(pm)


def add_tile_item(icon_size: QSize, text: str, tip: str = "") -> QListWidgetItem:
    # The "+" tile: last in a grid, can't be selected; clicking it adds. It
    # has no ROLE_ID.
    item = QListWidgetItem(add_tile_icon(icon_size), text)
    item.setFlags(Qt.ItemFlag.ItemIsEnabled)
    item.setForeground(QColor(theme.current().add))
    item.setToolTip(tip)
    return item


class DividerDelegate(QStyledItemDelegate):
    # Draws a grid's dividers: a heading, then a line to the right-hand edge.
    # Being as wide as the grid, each gets a row to itself.
    def sizeHint(self, option, index):
        if index.data(ROLE_ID) != DIVIDER:
            return super().sizeHint(option, index)
        return QSize(self.parent().maximumViewportSize().width() - 24, 36)  # 24: a scroll bar fits

    def paint(self, p, option, index):
        if index.data(ROLE_ID) != DIVIDER:
            super().paint(p, option, index)
            return
        t = theme.current()
        area = option.rect.adjusted(12, 6, 0, 0)
        p.save()
        font = QFont(option.font)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QColor(t.text))
        text = p.fontMetrics().elidedText(index.data(), Qt.TextElideMode.ElideMiddle, area.width())
        p.drawText(area, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
        x, y = area.left() + p.fontMetrics().horizontalAdvance(text) + 12, area.center().y()
        if x < area.right():
            p.setPen(QColor(t.border))
            p.drawLine(x, y, area.right(), y)
        p.restore()


class TileGrid(QListWidget):
    # Thumbnail grid of records (clips, boards or scenes); a subclass says how
    # each looks. It can end with a "+" tile that does the page's main "add"
    # action (import clips, import boards, new scene), and be split up by
    # dividers (see heading).
    opened = Signal(object)         # a record was double-clicked / Enter
    picked = Signal(object)         # a record was clicked
    addClicked = Signal()           # the "+" tile was clicked
    menuRequested = Signal(object)  # right-click (global position)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setIconSize(THUMB_SIZE)
        self.setGridSize(GRID_SIZE)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setWordWrap(True)
        self.setUniformItemSizes(True)
        self.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._records: dict[str, ClipInfo | BoardInfo | Scene] = {}
        self.itemActivated.connect(
            lambda item: self._is_tile(item) and self.opened.emit(self._records[item.data(ROLE_ID)]))
        self.itemClicked.connect(
            lambda item: self.picked.emit(self._records[item.data(ROLE_ID)]) if self._is_tile(item)
            else item.data(ROLE_ID) != DIVIDER and self.addClicked.emit())

    def tile(self, record) -> tuple[QIcon, str, str]:
        # A record's thumbnail, text and tooltip.
        raise NotImplementedError

    def heading(self, record) -> str:
        # A divider saying this goes in wherever it changes ("": none).
        return ""

    def show_records(self, records: list, add: Optional[tuple[str, str]] = None,
                     select: Optional[set[str]] = None):
        # `add`: the "+" tile's text and tooltip (None: no tile).
        # `select`: ids to select (None: keep what's selected).
        keep = {r.id for r in self.selected()} if select is None else select
        same = self._records.keys() == {r.id for r in records}
        scrolled = self.verticalScrollBar().value() if same else 0
        self.clear()
        self._records = {r.id: r for r in records}
        heading = ""
        for r in records:
            if self.heading(r) != heading:
                heading = self.heading(r)
                divider = QListWidgetItem(heading)
                divider.setData(ROLE_ID, DIVIDER)
                divider.setFlags(Qt.ItemFlag.NoItemFlags)
                self.addItem(divider)
            picture, text, tip = self.tile(r)
            item = QListWidgetItem(picture, text)
            item.setData(ROLE_ID, r.id)
            item.setToolTip(tip)
            self._add_tile(item)
            item.setSelected(r.id in keep)
        if add:
            self._add_tile(add_tile_item(self.iconSize(), *add))
        if scrolled:
            self.doItemsLayout()  # now, so it can go back to where it was scrolled to
            self.verticalScrollBar().setValue(scrolled)

    def _add_tile(self, item: QListWidgetItem):
        if not self.gridSize().isValid():  # the tile has to keep to the grid itself
            item.setSizeHint(GRID_SIZE)
            item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.addItem(item)

    def itemAt(self, pos):
        # Right-click menus treat the "+" tile and dividers as empty space.
        item = super().itemAt(pos)
        return item if self._is_tile(item) else None

    def contextMenuEvent(self, event):
        item = self.itemAt(event.pos())
        if item and not item.isSelected():
            self.clearSelection()
            item.setSelected(True)
        self.menuRequested.emit(event.globalPos())

    def _is_tile(self, item: Optional[QListWidgetItem]) -> bool:
        # A record's tile: not the "+" or a divider.
        return item is not None and item.data(ROLE_ID) in self._records

    def _tiles(self) -> list[QListWidgetItem]:
        return [it for it in map(self.item, range(self.count())) if self._is_tile(it)]

    def selected(self) -> list:
        # The selected records, in grid order (not click order).
        return [self._records[it.data(ROLE_ID)] for it in self._tiles()
                if it.isSelected() and not it.isHidden()]

    def filter(self, text: str):
        divider = None
        for it in map(self.item, range(self.count())):
            if it.data(ROLE_ID) == DIVIDER:
                divider = it
                divider.setHidden(True)  # until something under it is found
            elif self._is_tile(it):
                r = self._records[it.data(ROLE_ID)]
                found = matches(text, getattr(r, "search_text", r.name))
                it.setHidden(not found)
                if found and divider:
                    divider.setHidden(False)


class ClipGrid(TileGrid):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.sort = "all"       # one of SORTS: decides the dividers
        self.setItemDelegate(DividerDelegate(self))

    def set_sort(self, sort: str):
        if sort == self.sort:
            return
        self.sort = sort
        # Qt's grid gives every item the same room, so dividers need it off.
        divided = sort in ("taken", "imported", "folder")
        self.setGridSize(QSize() if divided else GRID_SIZE)
        self.setUniformItemSizes(not divided)

    def heading(self, c: ClipInfo) -> str:
        return sort_heading(c, self.sort)

    def tile(self, c: ClipInfo):
        length = format_duration(c.duration)
        size = f"{c.width}×{c.height} · {timebase.format_rate(c.rate)} fps"
        # Under a date: the time it was taken or imported
        time = {"taken": c.taken_at, "imported": c.imported_at}.get(self.sort, "")[11:16]
        state = "" if c.has_frames else "not loaded" if c.frame_count else "not imported"
        labels = ", ".join([*c.tags, *c.details.values()])
        line = " · ".join(filter(None, [time, length, state, labels or (not state and size)]))
        return thumb_icon(c), f"{c.name}\n{line}", "<br>".join(filter(None, [
            f"<b>{c.name}</b>",
            f"{length} · {size}{'' if c.has_audio else ' · no audio'}",
            c.frame_count and plural(c.frame_count, "frame"),
            c.tags and f"Tags: {', '.join(c.tags)}",
            *(f"{name}: {value}" for name, value in c.details.items()),
            c.taken_at and f"Taken {c.taken_at[:16].replace('T', ' ')}",
            f"{'Imported' if c.frame_count else 'Added'} {c.imported_at[:16].replace('T', ' ')}",
            f"Original: {c.source}",
            {"not loaded": "<i>Not loaded: its frames were deleted when its project was "
                           "unloaded. Opening it re-imports them from the original.</i>",
             "not imported": "<i>Not imported for frame stepping yet. Opening it does that.</i>",
             }.get(state)]))


class BoardGrid(TileGrid):
    def tile(self, b: BoardInfo):
        return thumb_icon(b), f"{b.name}\n{b.width}×{b.height} · board", (
            f"<b>{b.name}</b><br>{b.width}×{b.height} picture<br>"
            f"Imported {b.imported_at[:16].replace('T', ' ')}<br>"
            f"Original: {b.source}" if b.source else
            "<b>Blank board</b><br>White in the light colour scheme, black in the dark one")


class SceneGrid(TileGrid):
    # A project's scenes, which can be dragged into another order. It follows
    # the mouse itself: in an icon view, Qt's own drag and drop only shifts the
    # pictures about, without changing their order.
    moved = Signal(list, object)    # scene ids, and the id they now go before (None: last)

    def __init__(self, hint: str = "Double-click to open", parent=None):
        super().__init__(parent)
        self.hint = hint
        self.items: dict[str, ClipInfo | BoardInfo] = {}   # the libraries, by id
        self._pressed: Optional[QPoint] = None    # where a scene was pressed
        self._pos: Optional[QPoint] = None        # where it has been dragged to
        self._dragged: list[str] = []             # ids of the scenes being dragged
        self._scroll = QTimer(self)               # scrolls while held near the top or bottom
        self._scroll.setInterval(30)
        self._scroll.timeout.connect(self._auto_scroll)

    def tile(self, s: Scene):
        names = ", ".join(x.name for x in scene_items(s, self.items) if x) or "no clips yet"
        return scene_icon(s, self.items), f"{s.name}\n{scene_summary(s)}", (
            f"<b>{s.name}</b><br>{names}<br>{self.hint} · drag to move")

    def add_move_actions(self, menu: QMenu, sid: str):
        ids = list(self._records)
        i = ids.index(sid)
        back, on = ("up", "down") if self._one_column() else ("left", "right")
        menu_action(menu, f"Move {back}", lambda: self.moved.emit([sid], ids[i - 1]), i > 0)
        menu_action(menu, f"Move {on}", lambda: self.moved.emit([sid], (ids + [None])[i + 2]),
                    i < len(ids) - 1)

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        pos = event.position().toPoint()
        item = self.itemAt(pos)
        left = event.button() == Qt.MouseButton.LeftButton
        self._pressed = pos if left and item and item.isSelected() else None

    def mouseMoveEvent(self, event):
        if self._pressed is None:
            super().mouseMoveEvent(event)
            return
        pos = event.position().toPoint()
        if self._pos is None:
            if (pos - self._pressed).manhattanLength() < QApplication.startDragDistance():
                return  # might still be a click
            self._dragged = [s.id for s in self.selected()]
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            self._scroll.start()
        self._pos = pos
        self.viewport().update()

    def mouseReleaseEvent(self, event):
        self._pressed = None
        if self._pos is None:
            super().mouseReleaseEvent(event)
            return
        target = self._drop_target()
        self._pos = None
        self._scroll.stop()
        self.viewport().unsetCursor()
        self.viewport().update()
        self.moved.emit(self._dragged, target and target.data(ROLE_ID))

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._pos is None:
            return
        # A line where the scene would go
        target = self._drop_target()
        r = self.visualItemRect(target or [it for it in self._tiles() if not it.isHidden()][-1])
        p = QPainter(self.viewport())
        p.setPen(QPen(QColor(theme.current().accent), 4))
        if self._one_column():
            y = max(2, r.top() - 2) if target else r.bottom() + 2
            p.drawLine(r.left(), y, r.right(), y)
        else:
            x = max(2, r.left() - 2) if target else r.right() + 2
            p.drawLine(x, r.top(), x, r.bottom())
        p.end()

    def _one_column(self) -> bool:
        return self.flow() == QListView.Flow.TopToBottom

    def _drop_target(self) -> Optional[QListWidgetItem]:
        # The scene that the dragged ones would go in front of (None: last).
        x, y = self._pos.x(), self._pos.y()
        for item in self._tiles():
            r = self.visualItemRect(item)
            if self._one_column():
                passed = r.center().y() < y
            else:
                passed = r.bottom() < y or (r.top() <= y and r.center().x() < x)
            if not (passed or item.isHidden() or item.data(ROLE_ID) in self._dragged):
                return item
        return None

    def _auto_scroll(self):
        y, bar = self._pos.y(), self.verticalScrollBar()
        step = max(1, bar.singleStep() // 10)
        if y < 30:
            bar.setValue(bar.value() - step)
        elif y > self.viewport().height() - 30:
            bar.setValue(bar.value() + step)
        self.viewport().update()


# --- start screen -----------------------------------------------------------

SCENES_TAB, CLIPS_TAB, VIDEOS_TAB, BOARDS_TAB = range(4)


class LibraryScreen(QWidget):
    # What happens when a clip is opened is decided by the main window
    # (new project / new scene / quick view), so most actions are signals.
    openClip = Signal(object)                # ClipInfo double-clicked or Open
    quickView = Signal(object)               # ClipInfo or BoardInfo
    newProjectFromClips = Signal(list)       # [ClipInfo]
    newSceneFromClips = Signal(str, list)    # project id, [ClipInfo]
    openScene = Signal(str, str)             # project id, scene id
    newSceneRequested = Signal(str)          # project id
    importRequested = Signal()
    importBoardsRequested = Signal()
    addVideosRequested = Signal()
    importVideosRequested = Signal(list)     # [ClipInfo] to import as clips
    itemsDeleted = Signal(list)              # clip or board ids about to be deleted
    entryChanged = Signal()                  # a different sidebar entry or tab
    loadProjectRequested = Signal(str)       # project id
    unloadProjectRequested = Signal(str)     # project id

    def __init__(self, library: Library, projects: ProjectStore, boards: BoardLibrary,
                 parent=None):
        super().__init__(parent)
        self.library = library
        self.projects = projects
        self.boards = boards
        self._entry: str = settings.ui_value("library/entry", ALL_CLIPS)
        self._videos: list[ClipInfo] = []        # every video, imported as a clip or not
        self._all: list[ClipInfo] = []           # the clips
        self._boards: list[BoardInfo] = []
        self._project_list: list[Project] = []

        # Left: Library, Clips, Boards + projects
        self.sidebar = QListWidget()
        self.sidebar.setIconSize(QSize(18, 18))
        self.sidebar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.sidebar.customContextMenuRequested.connect(self._sidebar_menu)
        self.sidebar.currentItemChanged.connect(self._sidebar_changed)
        new_btn = QPushButton("+ New project")
        new_btn.clicked.connect(lambda: self.new_project())

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(8, 8, 4, 8)
        left_layout.addWidget(self.sidebar, 1)
        left_layout.addWidget(new_btn)

        # Right: title, search, buttons, then Scenes | Clips tabs
        self.title = QLabel()
        f = self.title.font()
        f.setPointSize(f.pointSize() + 6)
        f.setBold(True)
        self.title.setFont(f)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search")
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(240)
        self.search.setToolTip("Clips: finds names, tags and details, such as “tacking 15kts”.\n"
                               "Also ranges: 12-18kts, >15kts, <10kts.")
        self.search.textChanged.connect(self._filter)

        self.sort_label = QLabel("Sort by:")
        self.sort_box = SortBox(library, "library/sort")
        self.sort_box.changed.connect(self.refresh)

        self.new_scene_btn = QPushButton("New scene")
        self.new_scene_btn.setToolTip("Start a new scene in this project")
        self.new_scene_btn.clicked.connect(lambda: self._new_scene_clicked())
        self.import_btn = QPushButton("Import clips…")
        self.import_btn.setToolTip("Import video files (Ctrl+I). You can also drag them onto the window.")
        self.import_btn.clicked.connect(lambda: self.importRequested.emit())
        self.import_boards_btn = QPushButton("Import boards…")
        self.import_boards_btn.setToolTip("Import pictures or diagrams (PNG, JPEG, SVG…) "
                                          "to show in scenes and draw on (Ctrl+B)")
        self.import_boards_btn.clicked.connect(lambda: self.importBoardsRequested.emit())
        self.add_videos_btn = QPushButton("Add videos…")
        self.add_videos_btn.setToolTip("Add video files without importing them: they take up no\n"
                                       "space, and you can tag and search them. You can also\n"
                                       "drag them onto this page.")
        self.add_videos_btn.clicked.connect(lambda: self.addVideosRequested.emit())
        self.import_videos_btn = QPushButton("Import as clips")
        self.import_videos_btn.setToolTip("Prepare the selected videos for frame stepping")
        self.import_videos_btn.clicked.connect(lambda: self.importVideosRequested.emit(self._selected()))
        self.label_btn = QPushButton("Tags…")
        self.label_btn.setToolTip("Tags and details of the selected clips, so you can search for them (Ctrl+T)")
        self.label_btn.clicked.connect(lambda: self.edit_labels(self._selected()))
        self.add_btn = QPushButton("Add from library…")
        self.add_btn.setToolTip("Add videos from the library to this project")
        self.add_btn.clicked.connect(lambda: self.add_from_library())
        self.open_btn = QPushButton("Open")
        self.open_btn.clicked.connect(lambda: self.open_selected())

        top = QHBoxLayout()
        top.addWidget(self.title, 1)
        top.addWidget(self.sort_label)
        top.addWidget(self.sort_box)
        top.addWidget(self.search)
        for b in (self.new_scene_btn, self.import_btn, self.import_boards_btn, self.add_videos_btn,
                  self.import_videos_btn, self.add_btn, self.label_btn, self.open_btn):
            top.addWidget(b)

        # A project has Scenes | Clips; Library, Clips and Boards show just
        # their own tab, with the tab bar hidden.
        self.scene_grid = SceneGrid()
        self.scene_grid.opened.connect(lambda scene: self.openScene.emit(self._entry, scene.id))
        self.scene_grid.addClicked.connect(self._new_scene_clicked)
        self.scene_grid.menuRequested.connect(self._scene_menu)
        self.scene_grid.moved.connect(self._scenes_moved)
        self.grid = ClipGrid()
        self.grid.opened.connect(self.openClip.emit)
        self.grid.addClicked.connect(self.importRequested.emit)
        self.grid.menuRequested.connect(self._grid_menu)
        self.video_grid = ClipGrid()
        self.video_grid.opened.connect(self.openClip.emit)
        self.video_grid.addClicked.connect(self.addVideosRequested.emit)
        self.video_grid.menuRequested.connect(self._grid_menu)
        self.board_grid = BoardGrid()
        self.board_grid.opened.connect(self.quickView.emit)
        self.board_grid.addClicked.connect(self.importBoardsRequested.emit)
        self.board_grid.menuRequested.connect(self._board_menu)

        self.tabs = QTabWidget()
        for grid, label in ((self.scene_grid, "Scenes"), (self.grid, "Clips"),
                            (self.video_grid, "Library"), (self.board_grid, "Boards")):
            grid.itemSelectionChanged.connect(self._update_buttons)
            self.tabs.addTab(grid, label)
        self.tabs.currentChanged.connect(lambda _i: self._tab_changed())

        # Shown above the tabs for an unloaded project.
        self.unloaded_bar = QWidget()
        self.unloaded_bar.setObjectName("unloadedBar")
        theme.styled(self.unloaded_bar, lambda t: (
            f"#unloadedBar {{ background: {t.card}; border: 1px solid {t.card_border};"
            " border-radius: 6px; }"))
        self.unloaded_icon = QLabel()
        self.unloaded_icon.setPixmap(icon("project_unloaded").pixmap(QSize(22, 22)))
        self.unloaded_text = QLabel()
        self.unloaded_text.setWordWrap(True)
        self.load_btn = QPushButton("Load")
        self.load_btn.setToolTip("Re-import this project's frames from the original videos")
        self.load_btn.clicked.connect(
            lambda: self.current_project_id() and self.loadProjectRequested.emit(
                self.current_project_id()))
        bar_layout = QHBoxLayout(self.unloaded_bar)
        bar_layout.setContentsMargins(10, 6, 10, 6)
        bar_layout.addWidget(self.unloaded_icon)
        bar_layout.addWidget(self.unloaded_text, 1)
        bar_layout.addWidget(self.load_btn)
        self.unloaded_bar.hide()

        self.footer = QLabel()
        self.footer.setStyleSheet("color: gray;")

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(4, 8, 8, 8)
        right_layout.addLayout(top)
        right_layout.addWidget(self.unloaded_bar)
        right_layout.addWidget(self.tabs, 1)
        right_layout.addWidget(self.footer)

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([230, 900])
        split.setChildrenCollapsible(False)

        # Scene thumbnails are pictures drawn in the scheme's colours: redraw
        # them when it changes.
        theme.on_change(self, lambda _t: self._show_entry(), now=False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(split)

    # --- what's selected ----------------------------------------------------
    def current_project_id(self) -> Optional[str]:
        return None if self._entry in LIBRARY_ENTRIES else self._entry

    def on_boards(self) -> bool:
        return self._entry == BOARDS

    def on_videos(self) -> bool:
        return self._entry == VIDEOS

    def current_project(self) -> Optional[Project]:
        pid = self.current_project_id()
        return next((p for p in self._project_list if p.id == pid), None)

    def entry_title(self) -> str:
        if self.on_boards():
            return "Boards"
        if self.on_videos():
            return "Library"
        p = self.current_project()
        return p.name if p else "Clips"

    def on_scenes_tab(self) -> bool:
        return self.tabs.currentIndex() == SCENES_TAB

    def show_boards(self):
        self._set_entry(BOARDS)
        self.refresh()

    def show_videos(self):
        self._set_entry(VIDEOS)
        self.refresh()

    def select_project(self, pid: str):
        self._set_entry(pid)
        self.refresh()
        self.tabs.setCurrentIndex(SCENES_TAB)

    # --- refreshing ---------------------------------------------------------
    def refresh(self):
        # Re-read the library and projects from disk and redraw.
        self._videos = self.library.videos()
        self._all = [c for c in self._videos if c.frame_count]
        self._boards = self.boards.boards()
        self._project_list = self.projects.all()
        if self._entry not in LIBRARY_ENTRIES and not self.current_project():
            self._set_entry(ALL_CLIPS)  # the remembered project was deleted
        self._fill_sidebar()
        self._show_entry()

    def _fill_sidebar(self):
        existing = {c.id for c in self._videos}
        sb = self.sidebar
        sb.blockSignals(True)
        sb.clear()

        videos_item = QListWidgetItem(f"Library  ·  {len(self._videos)}")
        videos_item.setData(ROLE_ID, VIDEOS)
        videos_item.setToolTip("Every video, including ones you've added but not imported as\n"
                               "clips: tag them here first, then import what you need")
        f = videos_item.font()
        f.setBold(True)
        videos_item.setFont(f)
        sb.addItem(videos_item)

        all_item = QListWidgetItem(f"Clips  ·  {len(self._all)}")
        all_item.setData(ROLE_ID, ALL_CLIPS)
        all_item.setToolTip("Every video you've imported for frame stepping")
        all_item.setFont(f)
        sb.addItem(all_item)

        boards_item = QListWidgetItem(f"Boards  ·  {len(self._boards)}")
        boards_item.setData(ROLE_ID, BOARDS)
        boards_item.setToolTip("Pictures and diagrams to show in scenes and draw on.\n"
                               "Import them here (Import boards…)")
        boards_item.setFont(f)
        sb.addItem(boards_item)

        header = QListWidgetItem("PROJECTS")
        header.setFlags(Qt.ItemFlag.NoItemFlags)
        hf = header.font()
        hf.setPointSize(max(7, hf.pointSize() - 2))
        hf.setBold(True)
        header.setFont(hf)
        header.setSizeHint(QSize(0, 34))
        header.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom)
        sb.addItem(header)

        current = {BOARDS: boards_item, VIDEOS: videos_item}.get(self._entry, all_item)
        for p in self._project_list:
            n_clips = sum(1 for cid in p.clip_ids if cid in existing)
            state = ("Unloaded: its frames were deleted to save space.\n"
                     "Right-click → Load to re-import them." if p.unloaded else
                     "Loaded. Right-click → Unload to free disk space.")
            item = QListWidgetItem(icon("project_unloaded" if p.unloaded else "project_loaded"),
                                   f"{p.name}  ·  {len(p.scenes)}")
            item.setData(ROLE_ID, p.id)
            item.setToolTip(f"{p.name}\n{plural(len(p.scenes), 'scene')}, "
                            f"{plural(n_clips, 'clip')}\n{state}")
            if p.unloaded:
                item.setForeground(QColor(150, 150, 158))
            sb.addItem(item)
            if p.id == self._entry:
                current = item
        if not self._project_list:
            hint = QListWidgetItem("No projects yet")
            hint.setFlags(Qt.ItemFlag.NoItemFlags)
            hf = hint.font()
            hf.setItalic(True)
            hint.setFont(hf)
            sb.addItem(hint)

        sb.setCurrentItem(current)
        sb.blockSignals(False)

    def _sidebar_changed(self, item: Optional[QListWidgetItem], _previous=None):
        if item is None or item.data(ROLE_ID) is None:
            return
        self._set_entry(item.data(ROLE_ID))
        self.search.clear()
        self._show_entry()
        if self.current_project():
            self.tabs.setCurrentIndex(SCENES_TAB)

    def _set_entry(self, entry: str):
        # Which collection is shown; remembered for next time.
        self._entry = entry
        settings.set_ui_value("library/entry", entry)

    def _show_entry(self):
        project = self.current_project()
        items = {x.id: x for x in self._videos + self._boards + blank_boards(self.boards)}
        if project:
            tabs = (SCENES_TAB, CLIPS_TAB)
            clips = [items[cid] for cid in project.clip_ids if cid in items]
            tip = (f"Import videos into “{project.name}”. You can also drag videos onto the "
                   "window,\nor use Add from library… for videos that are already in it.")
            footer = (f"{plural(len(project.scenes), 'scene')} · {plural(len(clips), 'clip')} · "
                      f"{format_bytes(self.library.total_size(clips))}"
                      + (" · unloaded" if project.unloaded else ""))
            self.scene_grid.items = items
            self.scene_grid.show_records(project.scenes, add=(
                "New scene", "A scene shows up to 4 clips side by side"))
        else:
            tabs = (BOARDS_TAB if self.on_boards() else VIDEOS_TAB if self.on_videos() else CLIPS_TAB,)
            clips = self._all[::-1]  # newest first
            tip = "You can also drag videos onto the window"
            footer = (f"{plural(len(self._boards), 'board')} · {format_bytes(self.boards.total_size(self._boards))}"
                      if self.on_boards() else
                      f"{plural(len(self._videos), 'video')} · {len(clips)} imported as clips"
                      if self.on_videos() else
                      f"{plural(len(clips), 'clip')} · {format_bytes(self.library.total_size(clips))}")
            self.scene_grid.show_records([])
        sort = self.sort_box.currentData()
        self.grid.set_sort(sort)
        self.video_grid.set_sort(sort)
        self.grid.show_records(sort_clips(clips, sort), add=("Import clips…", tip))
        self.video_grid.show_records(
            sort_clips(self._videos[::-1], sort) if self.on_videos() else [],
            add=("Add videos…", self.add_videos_btn.toolTip()))
        self.board_grid.show_records(self._boards[::-1], add=(
            "Import boards…",
            "Boards are pictures or diagrams — a course map, a start-line plan, a rules\n"
            "diagram — that you can put in a scene and draw on.\n"
            "You can also drag picture files onto the window."))
        self.title.setText(self.entry_title())
        self.footer.setText(footer)

        # Move to a tab of this entry before hiding the others.
        self.tabs.setTabVisible(tabs[0], True)
        if self.tabs.currentIndex() not in tabs:
            self.tabs.setCurrentIndex(tabs[0])
        for i in range(self.tabs.count()):
            self.tabs.setTabVisible(i, i in tabs)
        self.tabs.tabBar().setVisible(project is not None)

        unloaded = project is not None and project.unloaded
        if unloaded:
            missing = sum(1 for c in clips if c.frame_count and not c.has_frames)
            self.unloaded_text.setText(
                "<b>This project is unloaded.</b> Its clips' frames were deleted to save disk "
                "space; scenes, sync and drawings are kept. "
                + (f"Load it to re-import {plural(missing, 'clip')} from the original videos "
                   "before opening its scenes." if missing else
                   "Its clips are all still loaded for other projects, so loading is instant."))
        self.unloaded_bar.setVisible(unloaded)
        self._filter(self.search.text())
        self._tab_changed()

    def _tab_changed(self):
        self._update_buttons()
        self.entryChanged.emit()

    def _filter(self, text: str):
        for grid in (self.scene_grid, self.grid, self.video_grid, self.board_grid):
            grid.filter(text)

    def _update_buttons(self):
        project = self.current_project()
        scenes = self.on_scenes_tab()
        boards = self.on_boards()
        self.new_scene_btn.setVisible(scenes)
        videos = self.on_videos()
        selected = self._selected()
        for w in (self.sort_label, self.sort_box, self.label_btn):
            w.setVisible(not scenes and not boards)
        self.label_btn.setEnabled(bool(selected))
        self.add_videos_btn.setVisible(videos)
        self.import_videos_btn.setVisible(videos)
        self.import_videos_btn.setEnabled(videos and not all(c.has_frames for c in selected))
        self.import_btn.setVisible(not scenes and not boards and not videos)
        self.import_boards_btn.setVisible(boards)
        self.add_btn.setVisible(project is not None and not scenes)
        self.open_btn.setEnabled(bool(selected))
        self.open_btn.setToolTip("Look at the board and draw on it (not saved)" if boards else "")

    # --- opening ------------------------------------------------------------
    def _selected(self) -> list:
        # What's selected on the page being shown.
        return self.tabs.currentWidget().selected()

    def open_selected(self):
        selected = self._selected()
        if selected:
            self.tabs.currentWidget().opened.emit(selected[0])

    def _new_scene_clicked(self):
        self.newSceneRequested.emit(self._entry)

    def select_all(self):
        self.tabs.currentWidget().setFocus()
        self.tabs.currentWidget().selectAll()

    # --- tags and details ---------------------------------------------------
    def edit_labels(self, clips: list[ClipInfo]):
        if clips and LabelDialog(self.library, clips, self).exec():
            self.refresh()

    def label_selected(self):
        if not self.on_scenes_tab() and not self.on_boards():
            self.edit_labels(self._selected())

    # --- clip actions -------------------------------------------------------
    def add_to_project(self, clips: list[ClipInfo], pid: str):
        self.projects.add_clips(pid, [c.id for c in clips])
        self.refresh()

    def add_to_new_project(self, clips: list[ClipInfo]):
        p = self.new_project(select=False)
        if p:
            self.add_to_project(clips, p.id)

    def remove_from_project(self, clips: list[ClipInfo]):
        pid = self.current_project_id()
        if not (pid and clips):
            return
        ids = [c.id for c in clips]
        used = self.projects.scenes_using(pid, ids)
        if used:
            what = f"“{clips[0].name}”" if len(clips) == 1 else plural(len(clips), "clip")
            if not confirm(self, "Remove from project",
                           f"Remove {what} from this project?\n\n"
                           f"It's also taken out of: {', '.join(s.name for s in used)}.\n"
                           "The clip stays in the library."):
                return
        self.projects.remove_clips(pid, ids)
        self.refresh()

    def delete_from_library(self, clips: list[ClipInfo]):
        if not clips:
            return
        used_in = sorted({p.name for c in clips for p in self.projects.projects_using(c.id)})
        what = f"“{clips[0].name}”" if len(clips) == 1 else plural(len(clips), "clip")
        text = (f"Delete {what} from the library?\n\n"
                f"This frees {format_bytes(self.library.total_size(clips))}. "
                "The original video files are not touched, so you can import them again later.")
        if used_in:
            text += "\n\nAlso removes from: " + ", ".join(used_in)
        if not confirm(self, "Delete from library", text):
            return
        ids = [c.id for c in clips]
        self.itemsDeleted.emit(ids)  # lets the player let go of them first
        for cid in ids:
            self.projects.forget_clip(cid)
            self.library.remove(cid)
        self.refresh()

    def add_from_library(self):
        project = self.current_project()
        if not project:
            return
        available = [v for v in reversed(self._videos) if v.id not in project.clip_ids]
        if not available:
            QMessageBox.information(
                self, "Add from library",
                "Everything in the library is already in this project." if self._videos
                else "The library is empty. Add some videos first.")
            return
        dialog = PickerDialog(
            self.library, f"Add to “{project.name}”",
            "Select one or more videos (Ctrl+click or Shift+click for several).\n"
            "Any not imported yet are imported when you first open them.",
            [("Full library", ClipGrid(), available, "")], several=True, parent=self)
        if dialog.exec() and dialog.chosen:
            self.add_to_project(dialog.chosen, project.id)

    # --- Edit menu ----------------------------------------------------------
    def rename_selected(self):
        selected = self._selected()
        if self.on_boards():
            if selected:
                self.rename_board(selected[0])
        elif self.on_scenes_tab() and selected and not self.sidebar.hasFocus():
            self.rename_scene(self._entry, selected[0].id)
        else:
            self.rename_project()

    def delete_selected(self):
        # Edit > Delete: a project if the project list has focus; otherwise
        # the selected scenes, or the selected clips (removed from this
        # project, or deleted from the library when viewing Library or Clips).
        if self.on_boards():
            self.delete_boards(self._selected())
        elif self.sidebar.hasFocus() and self.current_project_id():
            self.delete_project()
        elif self.on_scenes_tab():
            self.delete_scenes(self._entry, [s.id for s in self._selected()])
        elif self.current_project_id():
            self.remove_from_project(self._selected())
        else:
            self.delete_from_library(self._selected())

    # --- boards -------------------------------------------------------------
    def rename_board(self, board: BoardInfo):
        if ask_name(self, "Rename board", "Board name:", board.name,
                    lambda name: self.boards.rename(board.id, name)):
            self.refresh()

    def delete_boards(self, boards: list[BoardInfo]):
        if not boards:
            return
        used = sorted({f"{p.name} › {sc.name}" for b in boards
                       for p, sc in self.projects.scenes_using_board(b.id)})
        what = f"the board “{boards[0].name}”" if len(boards) == 1 else plural(len(boards), "board")
        text = (f"Delete {what}?\n\nThe original picture files are not touched, "
                "so you can import them again later.")
        if used:
            text += ("\n\nIt's also taken out of these scenes, with its drawings:\n"
                     + "\n".join(used[:8]) + ("\n…" if len(used) > 8 else ""))
        if not confirm(self, "Delete board", text):
            return
        ids = [b.id for b in boards]
        self.itemsDeleted.emit(ids)  # lets the player let go of them first
        for bid in ids:
            self.projects.forget_board(bid)
            self.boards.remove(bid)
        self.refresh()

    # --- scenes (also used by the player's Scenes panel) ---------------------
    def rename_scene(self, pid: str, sid: str):
        scene = self.projects.get_scene(pid, sid)
        if scene and ask_name(self, "Rename scene", "Scene name:", scene.name,
                              lambda name: self.projects.rename_scene(pid, sid, name)):
            self.refresh()

    def delete_scenes(self, pid: str, sids: list[str]):
        project = self.projects.get(pid)
        scenes = [s for s in (project.scenes if project else []) if s.id in sids]
        if not scenes:
            return
        what = f"the scene “{scenes[0].name}”" if len(scenes) == 1 else plural(len(scenes), "scene")
        if confirm(self, "Delete scene", f"Delete {what}?\n\nIts clips stay in the project."):
            for s in scenes:
                self.projects.delete_scene(pid, s.id)
            self.refresh()

    def _scenes_moved(self, sids: list[str], before: Optional[str]):
        self.projects.move_scenes(self._entry, sids, before)
        self.refresh()

    # --- projects -----------------------------------------------------------
    def new_project(self, select: bool = True) -> Optional[Project]:
        p = ask_name(self, "New project", "Project name:", self.projects.unique_name(),
                     self.projects.create)
        if p and select:
            self.select_project(p.id)
        return p

    def rename_project(self, pid: Optional[str] = None):
        p = self.projects.get(pid or self.current_project_id() or "")
        if p and ask_name(self, "Rename project", "Project name:", p.name,
                          lambda name: self.projects.rename(p.id, name)):
            self.refresh()

    def delete_project(self, pid: Optional[str] = None):
        p = self.projects.get(pid or self.current_project_id() or "")
        if p and confirm(self, "Delete project",
                         f"Delete the project “{p.name}” and its {plural(len(p.scenes), 'scene')}?"
                         "\n\nIts clips stay in the library."):
            self.projects.delete(p.id)
            self.refresh()

    # --- right-click menus --------------------------------------------------
    def _grid_menu(self, pos):
        # For clips, and for videos that aren't imported yet.
        clips = self._selected()
        here = self.current_project()
        menu = QMenu(self)

        if clips:
            these = "this clip" if len(clips) == 1 else "these clips"
            if not all(c.frame_count for c in clips):
                menu_action(menu, "Import as a clip" if len(clips) == 1 else "Import as clips",
                            lambda: self.importVideosRequested.emit(clips))
            if here:
                menu_action(menu, f"New scene with {these}",
                             lambda: self.newSceneFromClips.emit(here.id, clips),
                             enabled=len(clips) <= MAX_CLIPS_PER_SCENE)
            else:
                menu_action(menu, f"Start a new project with {these}",
                             lambda: self.newProjectFromClips.emit(clips))
            menu_action(menu, "Quick view", lambda: self.quickView.emit(clips[0]))
            menu.addSeparator()
            menu_action(menu, "Tags and details…", lambda: self.edit_labels(clips))
            add_menu = menu.addMenu("Add to project")
            for p in self._project_list:
                if here is None or p.id != here.id:
                    menu_action(add_menu, p.name, lambda pid=p.id: self.add_to_project(clips, pid),
                                 enabled=not all(c.id in p.clip_ids for c in clips))
            if add_menu.actions():
                add_menu.addSeparator()
            menu_action(add_menu, "New project…", lambda: self.add_to_new_project(clips))
            if here:
                menu_action(menu, f"Remove from “{here.name}”", lambda: self.remove_from_project(clips))
            menu.addSeparator()
            menu_action(menu, "Delete from library…", lambda: self.delete_from_library(clips))
        elif self.on_videos():
            menu_action(menu, "Add videos…", lambda: self.addVideosRequested.emit())
        else:
            menu_action(menu, "Import clips…", lambda: self.importRequested.emit())
            if here:
                menu_action(menu, "Add from library…", self.add_from_library)

        menu.exec(pos)

    def _scene_menu(self, pos):
        scenes = self.scene_grid.selected()
        pid = self._entry
        menu = QMenu(self)
        if scenes:
            menu_action(menu, "Open", lambda: self.openScene.emit(pid, scenes[0].id))
            menu_action(menu, "Rename…", lambda: self.rename_scene(pid, scenes[0].id))
            if len(scenes) == 1:
                self.scene_grid.add_move_actions(menu, scenes[0].id)
            menu_action(menu, "Delete scene…" if len(scenes) == 1 else "Delete scenes…",
                         lambda: self.delete_scenes(pid, [s.id for s in scenes]))
            menu.addSeparator()
        menu_action(menu, "New scene", lambda: self.newSceneRequested.emit(pid))
        menu.exec(pos)

    def _board_menu(self, pos):
        boards = self.board_grid.selected()
        menu = QMenu(self)
        if boards:
            menu_action(menu, "Quick view", lambda: self.quickView.emit(boards[0]))
            menu_action(menu, "Rename…", lambda: self.rename_board(boards[0]))
            menu.addSeparator()
            menu_action(menu, "Delete board…" if len(boards) == 1 else "Delete boards…",
                         lambda: self.delete_boards(boards))
        else:
            menu_action(menu, "Import boards…", lambda: self.importBoardsRequested.emit())
        menu.exec(pos)

    def _sidebar_menu(self, pos):
        item = self.sidebar.itemAt(pos)
        pid = item.data(ROLE_ID) if item else None
        menu = QMenu(self)
        if pid == BOARDS:
            menu_action(menu, "Import boards…", lambda: self.importBoardsRequested.emit())
            menu.addSeparator()
        elif pid and pid != ALL_CLIPS:
            project = next((p for p in self._project_list if p.id == pid), None)
            if project is not None and project.unloaded:
                menu_action(menu, "Load", lambda: self.loadProjectRequested.emit(pid))
            else:
                menu_action(menu, "Unload", lambda: self.unloadProjectRequested.emit(pid))
            menu.addSeparator()
            menu_action(menu, "Rename…", lambda: self.rename_project(pid))
            menu_action(menu, "Delete project…", lambda: self.delete_project(pid))
            menu.addSeparator()
        menu_action(menu, "New project…", lambda: self.new_project())
        menu.exec(self.sidebar.viewport().mapToGlobal(pos))


class PickerDialog(QDialog):
    # Choose clips or boards from one or more tabs; `chosen` is the result.

    def __init__(self, library: Library, title: str, hint: str,
                 pages: list[tuple[str, TileGrid, list, str]], several: bool = False, parent=None):
        # pages: (tab label, grid, what to show in it, text if that's nothing)
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(860, 580)
        self.chosen: list = []
        self._library = library
        self._pages = pages
        self.grids = [grid for _label, grid, _records, _empty in pages]

        self.tabs = QTabWidget()
        self.tabs.setTabBarAutoHide(True)  # hidden if there's only one
        for label, grid, records, empty_text in pages:
            if not several:
                grid.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            grid.opened.connect(lambda _record: self.accept())
            grid.itemSelectionChanged.connect(self._update_button)
            empty = QLabel(empty_text)
            empty.setStyleSheet("color: gray; font-size: 12pt;")
            page = QStackedWidget()
            page.addWidget(grid)
            page.addWidget(empty)
            page.setCurrentWidget(grid if records else empty)
            self.tabs.addTab(page, label)
        # Start on the first tab with something in it
        self.tabs.setCurrentIndex(next((i for i, p in enumerate(pages) if p[2]), 0))
        self.tabs.currentChanged.connect(lambda _i: self._tab_changed())

        self.sort_label = QLabel("Sort by:")
        self.sort_box = SortBox(library, "picker/sort")
        self.sort_box.changed.connect(self._show_records)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda t: [g.filter(t) for g in self.grids])

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.add_btn = buttons.addButton("Add", QDialogButtonBox.ButtonRole.AcceptRole)
        self.add_btn.setEnabled(False)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        hint_label = QLabel(hint)
        hint_label.setWordWrap(True)
        top = QHBoxLayout()
        top.addWidget(hint_label, 1)
        top.addWidget(self.sort_label)
        top.addWidget(self.sort_box)
        top.addWidget(self.search)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.tabs, 1)
        layout.addWidget(buttons)
        self._show_records()
        self._tab_changed()

    def _show_records(self):
        sort = self.sort_box.currentData()
        clips = {c.id: c for c in self._library.videos()}  # read again: dates may have been filled in
        for _label, grid, records, _empty in self._pages:
            if isinstance(grid, ClipGrid):
                grid.set_sort(sort)
                records = sort_clips([clips[r.id] for r in records if r.id in clips], sort)
            grid.show_records(records)
            grid.filter(self.search.text())

    def _tab_changed(self):
        clips = isinstance(self.grids[self.tabs.currentIndex()], ClipGrid)
        self.sort_label.setVisible(clips)  # boards aren't sorted
        self.sort_box.setVisible(clips)
        self._update_button()

    def _selected(self) -> list:
        return self.grids[self.tabs.currentIndex()].selected()

    def _update_button(self):
        self.add_btn.setEnabled(bool(self._selected()))

    def accept(self):
        self.chosen = self._selected()
        if self.chosen:
            super().accept()
