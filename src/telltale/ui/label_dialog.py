# src/telltale/ui/label_dialog.py
# "Tags and details": set them on one clip, or on several at once.

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QVBoxLayout,
)

from .. import settings
from ..core.clip import ClipInfo
from ..core.labels import Detail, load_details
from ..core.library import Library

Check = Qt.CheckState


class LabelDialog(QDialog):
    def __init__(self, library: Library, clips: list[ClipInfo], parent=None):
        super().__init__(parent)
        self.library = library
        self.clips = clips
        what = clips[0].name if len(clips) == 1 else f"{len(clips)} clips"
        self.setWindowTitle(f"Tags and details — {what}")
        self.resize(420, 520)

        # Every tag in use, ticked if the clips have it (half ticked: some do)
        self.tags = QListWidget()
        for tag in library.tags():
            n = sum(tag in c.tags for c in clips)
            self._add_tag(tag, Check.Checked if n == len(clips) else
                          Check.PartiallyChecked if n else Check.Unchecked)
        self.new_tag = QLineEdit()
        self.new_tag.setPlaceholderText("New tag, e.g. tacking — then press Enter")

        # The details set up in the settings, and any others these clips have
        details = load_details(settings.library.details)
        known = {d.name for d in details}
        details += [Detail(name, "custom", "") for name in
                    dict.fromkeys(name for c in clips for name in c.details) if name not in known]
        form = QFormLayout()
        self.values: list[tuple[Detail, QLineEdit, str]] = []   # detail, its box, text it started with
        for d in details:
            values = {c.details.get(d.name, "") for c in clips}
            text = values.pop() if len(values) == 1 else ""
            box = QLineEdit()
            box.setText(text)
            box.setPlaceholderText("Different values" if values else
                                   f"A number or range, in {d.unit}" if d.unit else "")
            form.addRow(f"{d.name}:", box)
            self.values.append((d, box, text))
        note = QLabel("Set up the details you can fill in here in File → Settings → Library.")
        note.setWordWrap(True)
        note.setStyleSheet("color: gray;")

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Tags"))
        layout.addWidget(self.tags, 1)
        layout.addWidget(self.new_tag)
        layout.addSpacing(8)
        layout.addLayout(form)
        layout.addWidget(note)
        layout.addWidget(buttons)
        self.new_tag.setFocus()

    def _add_tag(self, tag: str, state: Qt.CheckState):
        item = QListWidgetItem(tag)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(state)
        self.tags.addItem(item)
        self.tags.scrollToItem(item)

    def _items(self) -> list[QListWidgetItem]:
        return [self.tags.item(i) for i in range(self.tags.count())]

    def _take_new_tags(self) -> bool:
        # Move what's typed (commas between tags) into the list, ticked.
        typed = [" ".join(t.split()) for t in self.new_tag.text().split(",")]
        self.new_tag.clear()
        for tag in filter(None, typed):
            same = [it for it in self._items() if it.text().casefold() == tag.casefold()]
            if same:
                same[0].setCheckState(Check.Checked)
            else:
                self._add_tag(tag, Check.Checked)
        return any(typed)

    def accept(self):
        if self._take_new_tags() and self.new_tag.hasFocus():
            return  # Enter in the tag box adds the tag; the next one closes
        try:
            details = {d.name: d.tidy(box.text()) for d, box, before in self.values
                       if box.text() != before}
        except ValueError as e:
            QMessageBox.warning(self, "Tags and details", str(e))
            return
        self.library.label([c.id for c in self.clips],
                           [it.text() for it in self._items() if it.checkState() == Check.Checked],
                           [it.text() for it in self._items() if it.checkState() == Check.Unchecked],
                           details)
        super().accept()
