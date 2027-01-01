# src/telltale/core/projects.py
# Projects, scenes and clips:
#
#   Project  a piece of work, e.g. "Race day 3"
#     clips    the project's clips (ids of clips in the shared library)
#     scenes   saved views of 1-4 of clips or boards.
#
#   <data>/projects/<project id>/project.json
#
# A project only stores clip ids, so the same clip can be in many projects
# without copying any footage, and deleting a project never deletes clips.
# Each project has its own folder so later per-project data (drawings,
# markers, timers) can sit beside project.json.
#
# An "unloaded" project keeps its scenes, but its clips' frames have been
# deleted to save disk space (see core/storage.py).

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable, Optional

from . import loop as loop_mod
from . import timer as timer_mod
from .drawings import Drawing
from .record import Record, Store, clean_name, from_known

# 1: clips only.  2: + scenes (version-1 files load fine, with no scenes).
FORMAT_VERSION = 2
MAX_CLIPS_PER_SCENE = 4
# Default (rows, columns) for each number of views
DEFAULT_LAYOUTS = {1: (1, 1), 2: (1, 2), 3: (1, 3), 4: (2, 2)}


def valid_layout(rows: int, cols: int) -> bool:
    return rows >= 1 and cols >= 1 and rows * cols <= MAX_CLIPS_PER_SCENE


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass
class SceneSlot:
    # One view in a scene: a clip, or a board (then clip_id is "").
    clip_id: str = ""
    offset: str = "0"                    # sync: seconds added to the scene clock (exact fraction)
    crop: Optional[list[float]] = None   # zoomed area [x, y, width, height] in video pixels
    drawings: list[Drawing] = field(default_factory=list)  # "Hold" drawings on this view
    board_id: str = field(default="", kw_only=True)        # set instead of clip_id for a board
    volume: int = field(default=100, kw_only=True)         # the clip's sound here, 0-100
    muted: bool = field(default=False, kw_only=True)

    @property
    def is_board(self) -> bool:
        return bool(self.board_id) and not self.clip_id

    @property
    def item_id(self) -> str:
        return self.clip_id or self.board_id

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "SceneSlot":
        slot = from_known(cls, d)
        loaded = (Drawing.from_dict(x) for x in slot.drawings if isinstance(x, dict))
        slot.drawings = [x for x in loaded if x is not None]
        return slot


@dataclass
class Scene:
    id: str
    name: str
    views: int = 1                                           # 1-4 views on screen (= rows × cols)
    rows: int = 0                                            # layout: 0 = default for `views`
    cols: int = 0
    slots: list[Optional[SceneSlot]] = field(default_factory=list)  # one per view; None = empty (+)
    time: str = "0"                                          # where the scene clock was left
    active: int = 0                                          # selected view
    timer: Optional[dict] = None                             # {"mode": "dn"|"up"|"du", "zero": scene time}
    loop: Optional[dict] = None                              # {"start", "end": scene times, "on": bool}
    created_at: str = ""
    modified_at: str = ""

    def clip_ids(self) -> list[str]:
        return [s.clip_id for s in self.slots if s is not None and s.clip_id]

    def board_ids(self) -> list[str]:
        return [s.board_id for s in self.slots if s is not None and s.is_board]

    def item_ids(self) -> list[Optional[str]]:
        # The clip or board in each view (None: empty).
        return [s.item_id if s else None for s in self.slots]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Scene":
        scene = from_known(cls, d)
        slots = [SceneSlot.from_dict(s) if isinstance(s, dict) else None for s in scene.slots]
        scene.slots = [s if s and s.item_id else None for s in slots]
        rows, cols = int(scene.rows or 0), int(scene.cols or 0)
        views = max(1, min(MAX_CLIPS_PER_SCENE, int(scene.views)))
        if not valid_layout(rows, cols) or rows * cols != views:
            rows, cols = DEFAULT_LAYOUTS[views]  # older file, or the two disagree
        scene.rows, scene.cols, scene.views = rows, cols, rows * cols
        scene.slots = (scene.slots + [None] * scene.views)[:scene.views]
        scene.active = max(0, min(int(scene.active), scene.views - 1))
        parsed = timer_mod.parse(scene.timer)
        scene.timer = {"mode": parsed[0], "zero": str(parsed[1])} if parsed else None
        looped = loop_mod.parse(scene.loop)
        scene.loop = looped.to_dict() if looped else None
        return scene


@dataclass
class Project(Record):
    META_FILE = "project.json"

    id: str
    name: str
    clip_ids: list[str] = field(default_factory=list)   # in the order added
    scenes: list[Scene] = field(default_factory=list)   # in the order created
    created_at: str = ""
    modified_at: str = ""
    unloaded: bool = False                              # frames deleted to save space
    version: int = FORMAT_VERSION
    # Not saved: where this project's folder is right now.
    folder: str = field(default="", compare=False)

    def scene(self, sid: str) -> Optional[Scene]:
        return next((s for s in self.scenes if s.id == sid), None)

    def all_clip_ids(self) -> list[str]:
        # The project's clips plus any in its scenes (normally the same).
        return list(dict.fromkeys(self.clip_ids + [c for s in self.scenes for c in s.clip_ids()]))

    def add_clips(self, clip_ids: Iterable[str]):
        self.clip_ids = list(dict.fromkeys([*self.clip_ids, *clip_ids]))

    def check(self):
        if self.version > FORMAT_VERSION:
            raise ValueError("made by a newer version of the app: leave it alone")
        self.version = FORMAT_VERSION  # what it's saved as from now on
        self.scenes = [Scene.from_dict(s) for s in self.scenes]


class ProjectStore(Store):
    FOLDER = "projects"
    RECORD = Project

    # --- reading ------------------------------------------------------------
    def all(self) -> list[Project]:
        # Every project, sorted by name.
        return sorted(self.load_all(), key=lambda p: (p.name.casefold(), p.created_at))

    def get_scene(self, pid: str, sid: str) -> Optional[Scene]:
        p = self.get(pid)
        return p.scene(sid) if p else None

    def projects_using(self, clip_id: str) -> list[Project]:
        return [p for p in self.all() if clip_id in p.clip_ids]

    def scenes_using_board(self, board_id: str) -> list[tuple[Project, Scene]]:
        return [(p, s) for p in self.all() for s in p.scenes if board_id in s.board_ids()]

    def scenes_using(self, pid: str, clip_ids: Iterable[str]) -> list[Scene]:
        ids = set(clip_ids)
        p = self.get(pid)
        return [s for s in p.scenes if ids & set(s.clip_ids())] if p else []

    def unique_name(self, base: str = "New project") -> str:
        taken = {p.name.casefold() for p in self.all()}
        return _unique(base, taken)

    # --- projects -----------------------------------------------------------
    def create(self, name: str, clip_ids: Iterable[str] = ()) -> Project:
        name = clean_name(name)
        pid = uuid.uuid4().hex[:12]
        now = _now()
        p = Project(id=pid, name=name, clip_ids=list(dict.fromkeys(clip_ids)),
                    created_at=now, modified_at=now, folder=str(self.root / pid))
        p.path.mkdir()
        p.save()
        return p

    def rename(self, pid: str, name: str) -> Project:
        return self._change(pid, lambda p: setattr(p, "name", clean_name(name)))

    def delete(self, pid: str):
        # Removes the project only; its clips stay in the library.
        self.remove(pid)

    def set_unloaded(self, pid: str, unloaded: bool) -> Project:
        return self._change(pid, lambda p: setattr(p, "unloaded", bool(unloaded)))

    def loaded_clip_ids(self, except_pid: Optional[str] = None) -> set[str]:
        return {cid for p in self.all() if not p.unloaded and p.id != except_pid
                for cid in p.all_clip_ids()}

    # --- the project's clips ------------------------------------------------
    def add_clips(self, pid: str, clip_ids: Iterable[str]) -> Project:
        return self._change(pid, lambda p: p.add_clips(clip_ids))

    def remove_clips(self, pid: str, clip_ids: Iterable[str]) -> Project:
        # Also takes them out of the project's scenes (their views become empty).
        drop = set(clip_ids)

        def remove(p: Project):
            p.clip_ids = [c for c in p.clip_ids if c not in drop]
            for scene in p.scenes:
                scene.slots = [None if (s and s.clip_id in drop) else s for s in scene.slots]
        return self._change(pid, remove)

    def forget_clip(self, clip_id: str):
        # Call when a clip is deleted from the library.
        for p in self.projects_using(clip_id):
            self.remove_clips(p.id, [clip_id])

    def forget_board(self, board_id: str):
        # Call when a board is deleted: views showing it become empty ("+").
        def remove(p: Project):
            for scene in p.scenes:
                scene.slots = [None if (s and s.is_board and s.board_id == board_id) else s
                               for s in scene.slots]
        for pid in {p.id for p, _s in self.scenes_using_board(board_id)}:
            self._change(pid, remove)

    # --- scenes -------------------------------------------------------------
    def create_scene(self, pid: str, clip_ids: Iterable[str] = (),
                     name: Optional[str] = None) -> Scene:
        # New scene, named "Scene N" unless a name is given. Its clips are
        # added to the project too.
        ids = list(dict.fromkeys(clip_ids))[:MAX_CLIPS_PER_SCENE]

        def add(p: Project):
            p.add_clips(ids)
            now = _now()
            rows, cols = DEFAULT_LAYOUTS[max(1, len(ids))]
            p.scenes.append(Scene(
                id=uuid.uuid4().hex[:12],
                name=clean_name(name) if name else _unique(
                    "Scene", {s.name.casefold() for s in p.scenes}, start_with_number=True),
                views=rows * cols,
                rows=rows,
                cols=cols,
                slots=[SceneSlot(cid) for cid in ids] or [None],
                created_at=now,
                modified_at=now,
            ))
        return self._change(pid, add).scenes[-1]

    def save_scene(self, pid: str, scene: Scene) -> Project:
        # Store the scene's current state (clips, sync, zoom, position).
        def put(p: Project):
            for i, s in enumerate(p.scenes):
                if s.id == scene.id:
                    scene.modified_at = _now()
                    p.scenes[i] = scene
                    p.add_clips(scene.clip_ids())
                    return
            raise KeyError(f"No scene with id {scene.id}")
        return self._change(pid, put)

    def rename_scene(self, pid: str, sid: str, name: str) -> Project:
        def rename(p: Project):
            s = p.scene(sid)
            if s is None:
                raise KeyError(f"No scene with id {sid}")
            s.name = clean_name(name)
        return self._change(pid, rename)

    def move_scenes(self, pid: str, sids: list[str], before: Optional[str] = None) -> Project:
        # Put scenes `sids` (in the order they're already in) in front of
        # scene `before`, or last.
        def move(p: Project):
            rest = [s for s in p.scenes if s.id not in sids]
            i = next((i for i, s in enumerate(rest) if s.id == before), len(rest))
            rest[i:i] = [s for s in p.scenes if s.id in sids]
            p.scenes = rest
        return self._change(pid, move)

    def delete_scene(self, pid: str, sid: str) -> Project:
        # The scene's clips stay in the project.
        return self._change(pid, lambda p: setattr(
            p, "scenes", [s for s in p.scenes if s.id != sid]))

    def _change(self, pid: str, edit) -> Project:
        p = self.get(pid)
        if p is None:
            raise KeyError(f"No project with id {pid}")
        edit(p)
        p.modified_at = _now()
        p.save()
        return p


def _unique(base: str, taken: set[str], start_with_number: bool = False) -> str:
    # "New project", "New project 2"...  or "Scene 1", "Scene 2"...
    if not start_with_number and base.casefold() not in taken:
        return base
    n = 1 if start_with_number else 2
    while f"{base} {n}".casefold() in taken:
        n += 1
    return f"{base} {n}"
