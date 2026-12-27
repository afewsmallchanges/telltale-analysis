# src/telltale/core/record.py
# What clips, boards and projects have in common: each is a dataclass saved as
# one JSON file (META_FILE) in a folder of its own, named by its id, and the
# folders of one kind sit together in a Store.

from __future__ import annotations

import json
import shutil
from dataclasses import asdict, fields
from pathlib import Path
from typing import Any, Callable, ClassVar, Optional

from . import paths


def from_known(cls, data: dict[str, Any]):
    # Make a dataclass from saved data, ignoring anything it doesn't know.
    known = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in data.items() if k in known})


def folder_bytes(folder: Path) -> int:
    return sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())


def clean_name(name: str) -> str:
    name = " ".join(name.split())  # trim, and no line breaks or double spaces
    if not name:
        raise ValueError("A name can't be empty.")
    return name[:120]


class Record:
    META_FILE: ClassVar[str]

    @property
    def path(self) -> Path:
        return Path(self.folder)    # `folder` is a field of every record; it isn't saved

    def save(self):
        data = {k: v for k, v in asdict(self).items() if k != "folder"}
        tmp = self.path / (self.META_FILE + ".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        tmp.replace(self.path / self.META_FILE)  # never leaves a half-written file

    def check(self):
        # Called after loading: raise ValueError if the record can't be used.
        pass

    @classmethod
    def load(cls, folder: Path):
        # None if the folder doesn't hold a complete, usable record.
        try:
            record = from_known(cls, json.loads((Path(folder) / cls.META_FILE).read_text()))
            record.folder = str(folder)
            record.check()
        except (OSError, ValueError, TypeError, AttributeError):
            return None
        return record


class Store:
    FOLDER: ClassVar[str]                     # its folder in the app's data folder
    RECORD: ClassVar[type[Record]]
    file_id: ClassVar[Callable[[Path], str]]  # imported files: the id for a file's contents

    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root or paths.data_dir() / self.FOLDER)
        self.root.mkdir(parents=True, exist_ok=True)

    def get(self, rid: str):
        return self.RECORD.load(self.root / rid)

    def load_all(self) -> list:
        found = (self.RECORD.load(f) for f in self.root.iterdir() if not f.name.endswith(".part"))
        return [r for r in found if r is not None]

    def find(self, src: Path | str):
        # The imported copy of `src`, if there is one.
        src = Path(src).resolve()
        info = self.get(self.file_id(src))
        if info and info.source != str(src):
            info.source = str(src)  # the original was moved or renamed
            info.save()
        return info

    def remove(self, rid: str):
        shutil.rmtree(self.root / rid, ignore_errors=True)
