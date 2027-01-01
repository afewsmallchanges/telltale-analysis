# src/telltale/ui/main_window.py
# The main window: the start screen (library) and the player, the menus
# (File | Edit | View | Help), importing clips, keyboard shortcuts, which
# scene (or quick view) the player is showing, and unloading / loading
# projects (deleting and re-making their frames, core/storage.py).

from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QAction, QActionGroup, QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QMainWindow,
    QMenu,
    QProgressDialog,
    QStackedWidget,
)

from .. import settings
from ..core import paths, storage, timebase
from ..core.boards import IMAGE_EXTENSIONS, BoardInfo, BoardLibrary, ImportFailed
from ..core.clip import ClipInfo
from ..core.library import Library, clip_id
from ..core.projects import MAX_CLIPS_PER_SCENE, ProjectStore
from . import help_dialogs, theme
from .import_worker import ImportWorker
from .dialogs import ask_choice, ask_name, confirm, show_errors
from .library_screen import (
    BoardGrid,
    ClipGrid,
    LibraryScreen,
    PickerDialog,
    blank_boards,
    format_bytes,
    plural,
)
from .picture_reader import read_picture
from .player import PlayerScreen
from .settings_dialog import SettingsDialog

APP_TITLE = "Telltale Analysis"
MACOS = sys.platform == "darwin"
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".mts", ".m2ts", ".ts", ".webm", ".mxf", ".m4v", ".lrv", ".insv", ".wmv"}
VIDEO_FILTER = ("Video files (" + " ".join(f"*{e}" for e in sorted(VIDEO_EXTENSIONS)) + ");;All files (*)")
PICTURE_FILTER = ("Pictures and diagrams (" + " ".join(f"*{e}" for e in sorted(IMAGE_EXTENSIONS)) + ");;All files (*)")


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.resize(1280, 800)
        self.setAcceptDrops(True)

        self.library = Library()
        self.projects = ProjectStore()
        self.boards = BoardLibrary()

        # What the player is showing: a saved scene, or an unsaved quick view.
        self.scene_pid: Optional[str] = None
        self.scene_id: Optional[str] = None
        self.quick = False

        h = self.home = LibraryScreen(self.library, self.projects, self.boards)
        h.openClip.connect(self._ask_open_clip)
        h.quickView.connect(self.quick_view)
        h.newProjectFromClips.connect(self.new_project_from_clips)
        h.newSceneFromClips.connect(self.new_scene)
        h.openScene.connect(self.open_scene)
        h.newSceneRequested.connect(self.new_scene)
        h.importRequested.connect(self.import_dialog)
        h.importBoardsRequested.connect(self.import_boards_dialog)
        h.addVideosRequested.connect(self.add_videos_dialog)
        h.importVideosRequested.connect(self.import_videos)
        h.itemsDeleted.connect(self._items_deleted)
        h.entryChanged.connect(self._update_state)
        h.loadProjectRequested.connect(self.load_project)
        h.unloadProjectRequested.connect(self.unload_project)

        self.player = PlayerScreen()
        self.player.activeClipChanged.connect(self._active_clip_changed)
        self.player.addClipRequested.connect(self._add_clip_to_view)
        self.player.saveRequested.connect(self._save_scene)
        self.player.drawingSelectionChanged.connect(self._update_state)
        self.player.historyChanged.connect(self._update_state)
        panel = self.player.scenes_panel
        panel.sceneChosen.connect(self._scene_chosen)
        panel.newSceneRequested.connect(lambda: self.scene_pid and self.new_scene(self.scene_pid))
        panel.renameSceneRequested.connect(self._rename_scene)
        panel.deleteSceneRequested.connect(self._delete_scene)
        panel.list.moved.connect(self._scenes_moved)
        self.player.labelRequested.connect(self._edit_labels)
        panel.saveQuickViewRequested.connect(self.save_quick_view)

        self.stack = QStackedWidget()
        self.stack.addWidget(self.home)
        self.stack.addWidget(self.player)
        self.setCentralWidget(self.stack)

        # The import that's running, if any
        self._worker: Optional[ImportWorker] = None

        self._build_menus()
        self._build_player_shortcuts()
        # Connected after the menus exist, as it updates them.
        self.stack.currentChanged.connect(lambda _i: self._update_state())
        # The player's Scenes panel thumbnails, redrawn in a new colour scheme
        theme.on_change(self, lambda _t: self._scheme_changed(), now=False)
        self.show_library()

    @property
    def on_player(self) -> bool:
        return self.stack.currentWidget() is self.player

    def _status(self, text: str, ms: int = 0):
        self.statusBar().showMessage(text, ms)

    def _refresh_home(self):
        if not self.on_player:
            self.home.refresh()

    def _items(self) -> dict[str, ClipInfo | BoardInfo]:
        # Every clip and board, by id.
        return {x.id: x for x in self.library.videos() + self.boards.boards() + blank_boards(self.boards)}

    # --- menus --------------------------------------------------------------
    def _action(self, menu: QMenu, text: str, slot: Callable[[], object],
                shortcut: Optional[str | QKeySequence] = None) -> QAction:
        a = QAction(text, self)
        if shortcut is not None:
            a.setShortcut(QKeySequence(shortcut))
        a.triggered.connect(lambda _checked=False: slot())
        menu.addAction(a)
        return a

    def _build_menus(self):
        mb = self.menuBar()
        Std = QKeySequence.StandardKey

        file_menu = mb.addMenu("&File")
        self._action(file_menu, "&New project…", self.new_project, "Ctrl+N")
        self._action(file_menu, "New &scene", self._new_scene_here, "Ctrl+Shift+N")
        self._action(file_menu, "&Import clips…", self.import_dialog, "Ctrl+I")
        self._action(file_menu, "Add &videos…", self.add_videos_dialog, "Ctrl+Shift+I")
        self._action(file_menu, "Import &boards…", self.import_boards_dialog, "Ctrl+B")
        self._action(file_menu, "&Open clip…", self.open_dialog, Std.Open)
        file_menu.addSeparator()
        self._action(file_menu, "&Settings…", self.open_settings, "Ctrl+,")
        file_menu.addSeparator()
        # Only shown while the player is showing.
        self.act_return = self._action(file_menu, "&Return to Projects", self.show_library)
        self.act_return.setToolTip("Leave this project and go back to the start screen")
        self.act_return_sep = file_menu.addSeparator()
        self._action(file_menu, "&Quit", self.close, Std.Quit)
        file_menu.setToolTipsVisible(True)

        edit_menu = mb.addMenu("&Edit")
        self.act_rename = self._action(edit_menu, "&Rename…", self.home.rename_selected, "F2")
        self.act_label = self._action(edit_menu, "&Tags and details…", self._edit_labels, "Ctrl+T")
        self.act_delete = self._action(edit_menu, "&Delete", self._delete, "Delete")
        if MACOS:  # a Mac's "delete" key is Backspace
            self.act_delete.setShortcuts([QKeySequence("Delete"), QKeySequence("Backspace")])
        self.act_delete.setToolTip("Player: delete the selected drawing. "
                                   "Scenes tab: delete the selected scenes. "
                                   "A project's Clips tab: remove the selected clips from the project. "
                                   "Library and Clips: delete them from the library.")
        edit_menu.addSeparator()
        self.act_select_all = self._action(edit_menu, "Select &all", self.home.select_all, "Ctrl+A")
        edit_menu.addSeparator()
        self.act_undo_drawing = self._action(edit_menu, "&Undo drawing", self._undo_drawing, "Ctrl+Z")
        self.act_redo_drawing = self._action(edit_menu, "R&edo drawing", self._redo_drawing)
        self.act_redo_drawing.setShortcuts([QKeySequence("Ctrl+Shift+Z"), QKeySequence("Ctrl+Y")])
        self.act_clear_all = self._action(edit_menu, "&Clear All", self._clear_all_drawings)
        self.act_clear_all.setToolTip("Remove every drawing in this scene, on every frame")
        edit_menu.setToolTipsVisible(True)

        view_menu = mb.addMenu("&View")
        self.act_library = self._action(view_menu, "&Library", self.show_library, "Ctrl+1")
        self.act_player = self._action(view_menu, "&Player", self.show_player, "Ctrl+2")
        view_menu.addSeparator()
        act_full = self._action(view_menu, "&Full screen", self.toggle_fullscreen, "F11")
        if MACOS:  # F11 shows the desktop on a Mac: use its usual ⌃⌘F
            act_full.setShortcuts([QKeySequence(QKeySequence.StandardKey.FullScreen)])
        scheme_menu = view_menu.addMenu("&Colour scheme")
        scheme_group = QActionGroup(self)
        scheme_group.setExclusive(True)
        self.scheme_actions: dict[str, QAction] = {}
        for value, label in theme.MODES.items():
            a = QAction(label, self)
            a.setCheckable(True)
            a.triggered.connect(lambda _c=False, v=value: self.set_colour_scheme(v))
            scheme_group.addAction(a)
            scheme_menu.addAction(a)
            self.scheme_actions[value] = a
        self._sync_scheme_actions()

        help_menu = mb.addMenu("&Help")
        self._action(help_menu, "&Tutorial", lambda: help_dialogs.show_tutorial(self))
        self._action(help_menu, "&Keyboard shortcuts", lambda: help_dialogs.show_shortcuts(self), "F1")
        self._action(help_menu, "Open &data folder", self.open_data_folder)
        help_menu.addSeparator()
        self._action(help_menu, f"&About {APP_TITLE}", lambda: help_dialogs.show_about(self, APP_TITLE))

        QShortcut(QKeySequence("Escape"), self, activated=self._escape)

    def _build_player_shortcuts(self):
        # Parented to the player screen, so they only work while it's showing
        # (arrow keys etc. stay free for the library's grids).
        p = self.player
        keys = {
            "Space": p.toggle_play,
            "Left": lambda: p.step(-1),
            "Right": lambda: p.step(1),
            ",": lambda: p.step(-1),
            ".": lambda: p.step(1),
            "Shift+Left": lambda: p.step(-10),
            "Shift+Right": lambda: p.step(10),
            # Selected view only (fine-tuning sync in split view)
            "Alt+Left": lambda: p.nudge_active(-1),
            "Alt+Right": lambda: p.nudge_active(1),
            "Alt+Shift+Left": lambda: p.nudge_active(-10),
            "Alt+Shift+Right": lambda: p.nudge_active(10),
            "Home": p.to_start,
            "End": p.to_end,
            "F": self.toggle_fullscreen,
            "T": p.set_timer_zero_here,
            "L": p.toggle_loop,
            "I": p.set_loop_start_here,
            "O": p.set_loop_end_here,
        }
        if not MACOS:  # on a Mac, Backspace is Edit → Delete's key (the same thing here)
            keys["Backspace"] = p.delete_selected_drawing
        for n in range(1, 5):  # Ctrl+Shift+1..4: number of views
            keys[f"Ctrl+Shift+{n}"] = lambda n=n: p.set_view_count(n)
        for seq, slot in keys.items():
            QShortcut(QKeySequence(seq), self.player, activated=slot)

    def _update_state(self):
        on_library = not self.on_player
        self.act_rename.setEnabled(on_library and (self.home.current_project_id() is not None
                                                   or self.home.on_boards()))
        self.act_delete.setEnabled(on_library or self.player.selected_drawing() is not None)
        self.act_select_all.setEnabled(on_library)
        self.act_label.setEnabled(on_library or isinstance(self.player.active_item(), ClipInfo))
        self.act_library.setEnabled(not on_library)
        self.act_undo_drawing.setEnabled(not on_library and self.player.can_undo())
        self.act_redo_drawing.setEnabled(not on_library and self.player.can_redo())
        self.act_clear_all.setEnabled(not on_library)
        # Shown whenever the player is showing (a project scene or a quick view).
        self.act_return.setVisible(not on_library)
        self.act_return_sep.setVisible(not on_library)
        self.act_player.setEnabled(on_library and (self.quick or self.scene_id is not None))
        if on_library:
            title = self.home.entry_title()
        elif self.quick:
            item = self.player.active_item()
            title = f"Quick view — {item.name}" if item else "Quick view"
        else:
            project = self.projects.get(self.scene_pid) if self.scene_pid else None
            scene = project.scene(self.scene_id) if project else None
            title = f"{scene.name} — {project.name}" if scene else ""
        self.setWindowTitle(f"{title} — {APP_TITLE}" if title else APP_TITLE)

    # --- switching screens --------------------------------------------------
    def show_library(self):
        self.player.pause()
        self.player.flush_save()
        # While you're in the library, scenes can change there; the player
        # reloads its scene when you come back, so it mustn't save meanwhile.
        self.player.saving = False
        self.stack.setCurrentWidget(self.home)
        if self.scene_pid and self.projects.get(self.scene_pid):
            self.home.select_project(self.scene_pid)  # back to this project's scenes
        else:
            self.home.refresh()
        self.home.grid.setFocus()

    def show_player(self):
        if self.quick:
            self._show_player_screen()
        elif self.scene_pid and self.scene_id:
            self.open_scene(self.scene_pid, self.scene_id)

    def _show_player_screen(self):
        self.stack.setCurrentWidget(self.player)
        self.player.setFocus()
        self._update_state()

    # --- scenes -------------------------------------------------------------
    def open_scene(self, pid: str, sid: str):
        self.player.flush_save()
        project = self.projects.get(pid)
        scene = project.scene(sid) if project else None
        if scene is None:
            self._status("That scene no longer exists.")
            if (pid, sid) == (self.scene_pid, self.scene_id):
                self._close_scene()
            return
        items = self._items()
        # Its clips' frames must be there first: load the project if it's
        # unloaded, or any clip that isn't loaded (opened again afterwards).
        if project.unloaded:
            self.load_project(pid, then=lambda: self.open_scene(pid, sid),
                              asking=f"open “{scene.name}”")
            return
        needed = [items[cid] for cid in scene.clip_ids() if cid in items and not items[cid].has_frames]
        if needed:
            self.ensure_frames(needed, lambda: self.open_scene(pid, sid))
            return
        self.scene_pid, self.scene_id, self.quick = pid, sid, False
        self.player.load_scene(scene, items)
        self._refresh_scenes_panel()
        self._show_player_screen()

    def new_scene(self, pid: str, clips: list[ClipInfo] = ()):
        # A new scene in project `pid`, opened straight away. With no clips
        # it shows one empty view with "+".
        self.player.flush_save()
        try:
            scene = self.projects.create_scene(pid, [c.id for c in clips])
        except KeyError:
            return
        self.open_scene(pid, scene.id)

    def _current_project(self) -> Optional[str]:
        # The project being worked in, if any.
        return self.scene_pid if self.on_player else self.home.current_project_id()

    def _new_scene_here(self):
        pid = self._current_project()
        if pid:
            self.new_scene(pid)
        else:
            self._status("Open or create a project first, then add scenes to it.")

    def _close_scene(self):
        self.scene_pid = self.scene_id = None
        self.quick = False
        self.player.clear()
        self._update_state()

    def _scene_chosen(self, sid: str):
        if self.scene_pid and sid != self.scene_id:
            self.open_scene(self.scene_pid, sid)

    def _rename_scene(self, sid: str):
        self.player.flush_save()
        self.home.rename_scene(self.scene_pid, sid)
        self._refresh_scenes_panel()
        self._update_state()

    def _scenes_moved(self, sids: list[str], before: Optional[str]):
        self.projects.move_scenes(self.scene_pid, sids, before)
        self._refresh_scenes_panel()

    def _delete_scene(self, sid: str):
        self.player.flush_save()
        self.home.delete_scenes(self.scene_pid, [sid])
        left = self.projects.get(self.scene_pid).scenes
        if any(s.id == self.scene_id for s in left):
            self._refresh_scenes_panel()
        elif left:  # the open scene was deleted
            self.open_scene(self.scene_pid, left[0].id)
        else:
            self._close_scene()
            self.show_library()

    def _save_scene(self):
        # Store what's on screen in the open scene (called shortly after changes).
        if not (self.scene_pid and self.scene_id):
            return
        scene = self.projects.get_scene(self.scene_pid, self.scene_id)
        if scene is None:
            return
        shown = scene.rows, scene.cols, scene.item_ids()
        self.player.fill_scene(scene)
        self.projects.save_scene(self.scene_pid, scene)
        if (scene.rows, scene.cols, scene.item_ids()) != shown:
            self._refresh_scenes_panel()  # its thumbnail changed

    def _refresh_scenes_panel(self):
        panel = self.player.scenes_panel
        if self.quick or not self.scene_pid:
            panel.set_quick_view(True)
            return
        project = self.projects.get(self.scene_pid)
        if not project:
            return
        panel.set_scenes(project.name, project.scenes, self.scene_id, self._items())

    # --- clips into scenes, projects, quick view ----------------------------
    def _ask_open_clip(self, info: ClipInfo):
        # A clip was opened (double-click / Open / Open clip…): ask what to do.
        pid = self._current_project()
        first = "" if info.frame_count else "\n\nIt's imported for frame stepping first."
        choice = ask_choice(self, "Open clip", f"What would you like to do with “{info.name}”?{first}",
                            ["New scene with this clip" if pid else "Start a new project", "Quick view"])
        if choice == 1:
            self.quick_view(info)
        elif choice == 0 and pid:
            self.new_scene(pid, [info])
        elif choice == 0:
            self.new_project_from_clips([info])

    def new_project_from_clips(self, clips: list[ClipInfo]):
        # New project containing `clips`, with a first scene showing up to 4 of them.
        p = ask_name(self, "New project", "Project name:", self.projects.unique_name(),
                     lambda name: self.projects.create(name, [c.id for c in clips]))
        if p:
            self.home.select_project(p.id)
            self.new_scene(p.id, clips[:MAX_CLIPS_PER_SCENE])

    def quick_view(self, info: ClipInfo | BoardInfo):
        # Look at a clip or board without a project. Nothing is saved.
        if isinstance(info, ClipInfo) and not info.has_frames:
            if not info.frame_count or confirm(self, "Clip not loaded",
                       f"“{info.name}” isn't loaded: its frames were deleted when its project was "
                       "unloaded.\n\nRe-import it from the original video?", default_yes=True):
                self.ensure_frames([info], lambda: self.quick_view(self.library.get(info.id)),
                                   "Loading clip")
            return
        self.player.flush_save()
        self.scene_pid = self.scene_id = None
        self.quick = True
        self.player.clear()
        self.player.load(info, 0)
        self._refresh_scenes_panel()
        self._show_player_screen()

    def save_quick_view(self):
        # Turn the quick view into a project with one scene (keeping sync,
        # zoom, boards and drawings).
        if not self.player.has_content():
            return
        p = ask_name(self, "Save as project", "Project name:", self.projects.unique_name(),
                     self.projects.create)
        if not p:
            return
        scene = self.projects.create_scene(p.id)
        self.player.fill_scene(scene)
        self.projects.save_scene(p.id, scene)
        self.home.select_project(p.id)
        self.open_scene(p.id, scene.id)

    def _add_clip_to_view(self, i: int):
        # A view's "+": pick a clip from this project or the full library, or a board.
        all_clips = self.library.videos()[::-1]  # newest first
        project = self.projects.get(self.scene_pid) if self.scene_pid else None
        pages = [("Full library", ClipGrid(), all_clips,
                  "The library is empty.\nImport clips first (File → Import clips)."),
                 ("Boards", BoardGrid(), blank_boards(self.boards)[:1] + self.boards.boards()[::-1], "")]
        if project:
            by_id = {c.id: c for c in all_clips}
            pages.insert(0, (f"This project ({project.name})", ClipGrid(),
                             [by_id[cid] for cid in project.clip_ids if cid in by_id],
                             "This project has no clips yet.\nPick one from the Full library tab."))
        dialog = PickerDialog(self.library, "Add a clip or board",
                              "Choose a clip or board to show in this view.", pages, parent=self)
        if not dialog.exec():
            return
        chosen = dialog.chosen[0]
        if isinstance(chosen, BoardInfo):
            self.player.load(chosen, i)  # boards aren't added to the project's clips
            return

        def place():
            if project:
                self.projects.add_clips(project.id, [chosen.id])
            self.player.load(self.library.get(chosen.id), i)
        self.ensure_frames([chosen], place, "Loading clip")  # if it's unloaded or not imported

    def _edit_labels(self):
        # Edit → Tags and details…: the selected clips, or the one in the
        # player's selected view.
        item = self.player.active_item()
        if not self.on_player:
            self.home.label_selected()
        elif isinstance(item, ClipInfo):
            self.home.edit_labels([self.library.get(item.id)])

    def _active_clip_changed(self):
        self._update_state()
        item = self.player.active_item()
        if isinstance(item, BoardInfo):
            self._status(f"{item.name}   {item.width}×{item.height}   board")
        elif item:
            sound = "" if item.has_audio else "   no audio"
            self._status(f"{item.name}   {item.width}×{item.height}   "
                         f"{timebase.format_rate(item.rate)} fps   {item.frame_count} frames{sound}")
        else:
            self.statusBar().clearMessage()

    def _items_deleted(self, ids: list):
        self.player.unload_items(ids)
        self.player.save_timer.stop()  # the library removes them from the scenes itself
        self._update_state()

    # --- unloading / loading projects --------------------------------------
    def unload_project(self, pid: str):
        # Delete the frames of the project's clips to free disk space, after
        # saying how much it frees. Everything else is kept.
        project = self.projects.get(pid)
        if project is None:
            return
        if self._busy():
            return
        self.player.flush_save()
        plan = storage.plan_unload(self.projects, self.library, pid)
        if plan.free:
            text = (f"Unload “{project.name}”?\n\n"
                    f"This deletes the imported frames of {plural(len(plan.free), 'clip')}, "
                    f"freeing {format_bytes(plan.bytes)}. The project, its scenes, sync, zoom, "
                    "drawings and thumbnails are all kept, and Load re-imports the frames from "
                    "the original videos.")
            if plan.kept:
                n = len(plan.kept)
                text += (f"\n\n{plural(n, 'clip')} {'is' if n == 1 else 'are'} also used by "
                         f"other loaded projects, so {'its' if n == 1 else 'their'} frames are kept.")
        else:
            text = (f"Unload “{project.name}”?\n\nNo space is freed yet: its clips are also "
                    "used by other loaded projects, so their frames are kept until those "
                    "projects are unloaded too.")
        if plan.no_original:
            names = ", ".join(c.name for c in plan.no_original[:5])
            more = "…" if len(plan.no_original) > 5 else ""
            text += (f"\n\nThe original video can't be found for: {names}{more}. "
                     "To load the project again you'll need to find "
                     f"{'it' if len(plan.no_original) == 1 else 'them'}.")
        if not confirm(self, "Unload project", text):
            return
        # The player lets go of this project's scene, or any clip about to go.
        freeing = {c.id for c in plan.free}
        if self.scene_pid == pid or any(p.clip and p.clip.id in freeing for p in self.player.panes):
            self._close_scene()
        freed = storage.unload(self.projects, self.library, plan)
        self.home.refresh()
        self._update_state()
        self._status(f"Unloaded “{project.name}”: freed {format_bytes(freed)}.", 8000)

    def load_project(self, pid: str, then: Optional[Callable[[], object]] = None,
                     asking: Optional[str] = None):
        # Re-import an unloaded project's frames, then call `then`. With
        # `asking` (e.g. "open “Start”"), first asks whether to.
        project = self.projects.get(pid)
        if project is None:
            return
        todo = storage.clips_to_load(self.projects, self.library, pid)
        if asking and todo and not confirm(
                self, "Load project",
                f"“{project.name}” is unloaded. Load it to {asking}?\n\n"
                f"This re-imports {plural(len(todo), 'clip')} from the original videos, "
                "which takes about as long as importing them did.", default_yes=True):
            return

        def loaded():
            self.projects.set_unloaded(pid, False)
            self._refresh_home()
            self._status(f"Loaded “{project.name}”.", 5000)
            if then is not None:
                then()
        self.ensure_frames(todo, loaded, f"Loading “{project.name}”")

    def ensure_frames(self, clips: list[ClipInfo], then: Callable[[], object],
                      title: str = "Loading clips"):
        # Make sure these clips' frames exist, importing any that were unloaded
        # or never imported (in the background, with a progress dialog), then call
        # `then`. Nothing happens if it's cancelled or a clip can't be loaded.
        files = []
        for c in clips:
            if not c.has_frames:
                src = self._find_original(c)
                if src is None:
                    self._status(f"Not loaded: the original video for “{c.name}” is needed.", 8000)
                    return
                files.append(src)
        if files:
            # Importing an unloaded clip's original again makes its frames.
            self._import(files, title, "Preparing {} for frame stepping…",
                         lambda loaded: len(loaded) == len(files) and then())
        else:
            then()

    def _find_original(self, clip: ClipInfo) -> Optional[Path]:
        # The clip's original video: where it was last seen, or (if it's gone)
        # wherever the user finds it. The file's contents must match the clip.
        def same(path: Path) -> bool:
            try:
                return path.is_file() and clip_id(path) == clip.id
            except OSError:
                return False

        path = Path(clip.source)
        if same(path):
            return path
        folder = path.parent if path.parent.is_dir() else Path.home()
        text = (f"The original video for “{clip.name}” isn't where it was imported from:\n"
                f"{clip.source}\n\nIt's needed to re-import the clip's frames. Find it?")
        while confirm(self, "Find the original video", text, default_yes=True):
            file, _ = QFileDialog.getOpenFileName(self, f"Find “{clip.name}”", str(folder),
                                                  VIDEO_FILTER)
            if not file:
                break
            if same(Path(file)):
                return Path(file)
            folder = Path(file).parent
            text = (f"{Path(file).name} isn't the same video as “{clip.name}” (its contents "
                    "are different).\n\nFind the original?")
        return None

    # --- background imports ---------------------------------------------------
    def _busy(self) -> bool:
        if self._worker is None:
            return False
        self._status("Busy importing — try again when it has finished.")
        return True

    def _import(self, files: list[Path], title: str, label: str,
                then: Callable[[list[ClipInfo]], object], add_only: bool = False):
        # Import `files` in the background with a progress dialog (`label`
        # says what's being done to "{}"), then call `then` with the clips
        # imported: fewer than `files` if some failed or it was cancelled.
        # `add_only`: just add them to the Library page.
        if self._busy():
            return
        self.player.pause()
        self._import_label, self._after_import = label, then
        p = self._progress = QProgressDialog("Preparing…", "Cancel", 0, 1000, self)
        p.setWindowTitle(title)
        p.setWindowModality(Qt.WindowModality.WindowModal)
        p.setMinimumDuration(400)  # already-imported clips finish instantly
        p.setAutoClose(False)
        p.setAutoReset(False)
        p.setValue(0)

        worker = self._worker = ImportWorker(self.library, files, add_only, self)
        worker.progress.connect(self._import_progress)
        worker.finished.connect(self._import_finished)
        p.canceled.connect(worker.cancel_event.set)
        worker.start()

    def _import_progress(self, fraction: float, name: str):
        self._progress.setLabelText(self._import_label.format(name))
        self._progress.setValue(int(fraction * 1000))

    def _import_finished(self):
        worker, self._worker = self._worker, None
        self._progress.reset()
        self._progress.deleteLater()
        if worker.cancel_event.is_set():
            self._status("Cancelled.", 5000)
        self._refresh_home()
        show_errors(self, "Could not import", worker.errors)
        self._after_import(worker.imported)
        worker.deleteLater()

    # --- importing ----------------------------------------------------------
    def new_project(self):
        self.show_library()
        self.home.new_project()

    def import_dialog(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Import clips", str(Path.home()), VIDEO_FILTER)
        if files:
            self.import_paths([Path(f) for f in files])

    def add_videos_dialog(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Add videos", str(Path.home()), VIDEO_FILTER)
        if files:
            self.show_library()
            self.home.show_videos()
            self.import_paths([Path(f) for f in files], add_only=True)

    def import_videos(self, videos: list[ClipInfo]):
        # Library page: make the selected videos into clips.
        videos = [v for v in videos if not v.has_frames]

        def done():
            self._status(f"Imported {plural(len(videos), 'clip')}.")
        self.ensure_frames(videos, done, "Importing clips")

    def open_dialog(self):
        file, _ = QFileDialog.getOpenFileName(self, "Open clip", str(Path.home()), VIDEO_FILTER)
        if file:
            self.import_paths([Path(file)], play_after=True)

    def import_paths(self, paths_in: list[Path], play_after: bool = False, add_only: bool = False):
        # Import videos into the library (and into the project being viewed, if
        # any), and pictures as boards. `add_only`: just add the videos to
        # the Library page, without importing them as clips. Folders are
        # expanded to the videos and pictures directly inside them.
        found: list[Path] = []
        for p in paths_in:
            if p.is_dir():
                found += sorted(f for f in p.iterdir() if f.is_file()
                                and f.suffix.lower() in VIDEO_EXTENSIONS | IMAGE_EXTENSIONS)
            else:
                found.append(p)
        pictures = [f for f in found if f.suffix.lower() in IMAGE_EXTENSIONS]
        files = [f for f in found if f.suffix.lower() not in IMAGE_EXTENSIONS]
        if pictures:
            self.import_boards(pictures, place=play_after)
        if not files:
            if not pictures:
                self._status("No video or picture files found to import.")
            return
        # New clips also go into the project you're working in, if any.
        pid = self._current_project()

        def done(clips: list[ClipInfo]):
            if not clips:
                return
            project = self.projects.get(pid) if pid else None
            if project:
                self.projects.add_clips(pid, [c.id for c in clips])
                self._refresh_home()
            if play_after:
                self._show_opened(clips)
            else:
                where = f" into “{project.name}”" if project else ""
                self._status(f"Added {plural(len(clips), 'video')}." if add_only else
                             f"Imported {plural(len(clips), 'clip')}{where}.")
        if add_only:
            self._import(files, "Adding videos", "Adding {}…", done, add_only=True)
        else:
            self._import(files, "Importing clips", "Preparing {} for frame stepping…", done)

    # --- boards ---------------------------------------------------------------
    def import_boards_dialog(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Import boards", str(Path.home()),
                                                PICTURE_FILTER)
        if not files:
            return
        imported = self.import_boards([Path(f) for f in files])
        if imported and not self.on_player:
            self.home.show_boards()  # show what was just imported

    def import_boards(self, files: list[Path], place: bool = False) -> list[BoardInfo]:
        # Import pictures as boards. `place`: also put them in the player's
        # empty views (e.g. pictures dropped on the player).
        imported: list[BoardInfo] = []
        errors: list[tuple[str, str]] = []
        progress = QProgressDialog("Importing boards…", "Cancel", 0, len(files), self)
        progress.setWindowTitle("Importing boards")
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(300)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            for k, path in enumerate(files):
                if progress.wasCanceled():
                    break
                progress.setLabelText(f"Importing {path.name}…")
                progress.setValue(k)
                try:
                    imported.append(self.boards.import_board(path, fallback=read_picture))
                except (ImportFailed, OSError) as e:
                    errors.append((path.name, str(e)))
        finally:
            QApplication.restoreOverrideCursor()
            progress.reset()
            progress.deleteLater()
        self._refresh_home()
        show_errors(self, "Could not import", errors)

        if place and self._scene_showing():
            left = [b for b in imported if not self.player.load_in_empty(b)]
        else:
            left = imported
        if left:
            self._status(f"Imported {plural(len(imported), 'board')}. Add one to a scene with a "
                         "view's + (Boards tab).", 8000)
        return imported

    def _scene_showing(self) -> bool:
        return self.on_player and (self.quick or self.scene_id is not None)

    def _show_opened(self, clips: list[ClipInfo]):
        # After Open clip… or a drop on the player: fill the scene's empty
        # views if there are any, otherwise ask what to do with the clip.
        if self._scene_showing():
            left = [c for c in clips if not self.player.load_in_empty(c)]
            if len(left) < len(clips):
                if left and self.scene_pid:
                    self._status(f"{plural(len(left), 'clip')} added to the project's clips "
                                 "(no empty views left in this scene).")
                return
        self._ask_open_clip(clips[0])

    # --- drag and drop ------------------------------------------------------
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        dropped = [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()]
        if dropped:
            # Dropped on the player: show it. On Library: add it. Elsewhere: import it.
            self.import_paths(dropped, play_after=self.on_player,
                              add_only=not self.on_player and self.home.on_videos())

    # --- drawings -----------------------------------------------------------
    def _undo_drawing(self):
        if not self.player.undo_drawing():
            self._status("Nothing to undo.", 3000)

    def _redo_drawing(self):
        if not self.player.redo_drawing():
            self._status("Nothing to redo.", 3000)

    def _clear_all_drawings(self):
        saved = self.player.saved_drawing_count()
        if not saved or confirm(self, "Clear All",
                                f"Remove all {plural(saved, 'drawing')} in this scene, on every frame?"):
            self.player.clear_all_drawings()

    def _escape(self):
        # Esc: leave full screen; otherwise deselect the drawing, or put down the tool.
        if self.isFullScreen():
            self.leave_fullscreen()
        elif not self.player.deselect_drawing():
            self.player.put_down_tool()

    def _delete(self):
        # Edit > Delete (Delete key): the selected drawing in the player,
        # or the selection on the start screen.
        if self.on_player:
            self.player.delete_selected_drawing()
        else:
            self.home.delete_selected()

    # --- settings, help, window ---------------------------------------------
    def open_settings(self):
        self.player.pause()
        dialog = SettingsDialog(self)
        dialog.exec()
        if dialog.renamed_details:
            self.library.rename_details(dialog.renamed_details)
        self._sync_scheme_actions()  # the colour scheme may have changed there
        self._scheme_changed()       # ...or whether blank boards follow it
        self._refresh_home()
        self.player.update_counter()

    def _scheme_changed(self):
        # Show blank boards in their colour now, in the views and thumbnails.
        blanks = {b.id: b for b in blank_boards(self.boards)}
        for pane in self.player.panes:
            if pane.board and pane.board.id in blanks:
                pane.show_board(blanks[pane.board.id])
        self._refresh_scenes_panel()

    def set_colour_scheme(self, mode: str):
        # View → Colour scheme: System / Light / Dark, applied straight away and kept.
        settings.appearance.colour_scheme = mode
        settings.appearance.save()
        theme.apply()
        self._sync_scheme_actions()

    def _sync_scheme_actions(self):
        for value, a in self.scheme_actions.items():
            a.setChecked(value == theme.mode())

    def open_data_folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(paths.data_dir())))

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.leave_fullscreen()
        else:
            for w in (self.menuBar(), self.statusBar()):
                w.hide()
            self.showFullScreen()

    def leave_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
            for w in (self.menuBar(), self.statusBar()):
                w.show()

    def closeEvent(self, event):
        self.player.flush_save()
        if self._worker is not None:
            self._worker.cancel_event.set()
            self._worker.wait(5000)
        super().closeEvent(event)
