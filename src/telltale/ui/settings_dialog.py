# src/telltale/ui/settings_dialog.py

"""Settings dialog for scroll wheel and touchpad frame stepping."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import settings
from ..core.labels import KINDS, UNITS, Detail, dump_details, load_details
from . import theme
from .wheel import WheelStepper


class ScrollTestPad(QWidget):
    """Scroll or swipe here to try the current settings."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.frame = 0
        self._wheel = WheelStepper()
        self.setMinimumHeight(110)

    def wheelEvent(self, event):
        self.frame += self._wheel.steps(event)
        self.update()
        event.accept()

    def mouseDoubleClickEvent(self, _event):
        self.frame = 0
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        t = theme.current()
        p.fillRect(self.rect(), QColor(t.base))
        p.setPen(QColor(t.border))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        p.setPen(QColor(t.muted))
        p.drawText(self.rect().adjusted(0, 8, 0, 0),
                   Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                   "Scroll or swipe here to try it  (double-click to reset)")
        f = QFont(self.font())
        f.setPointSize(f.pointSize() + 14)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(t.text))
        p.drawText(self.rect().adjusted(0, 20, 0, 0), Qt.AlignmentFlag.AlignCenter,
                   f"frame {self.frame:+d}")


class DetailRow(QWidget):
    # One of the details clips can be given: its name, kind and unit.

    def __init__(self, detail: Detail):
        super().__init__()
        self.was = detail.name
        self.name = QLineEdit()
        self.name.setText(detail.name)
        self.name.setPlaceholderText("Name, e.g. Wind strength")
        self.kind = QComboBox()
        for kind, label in KINDS.items():
            self.kind.addItem(label, kind)
        self.unit = QComboBox()
        self.unit.setToolTip("Used for a number typed without a unit. Values already\n"
                             "saved keep theirs.")
        remove = QToolButton()
        remove.setText("✕")
        remove.setToolTip("Remove this detail. Clips that have it keep it.")
        remove.clicked.connect(lambda: self.hide())
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.name, 1)
        layout.addWidget(self.kind)
        layout.addWidget(self.unit)
        layout.addWidget(remove)
        self.kind.setCurrentIndex(self.kind.findData(detail.kind))
        self._kind_changed()
        self.unit.setCurrentIndex(max(0, self.unit.findData(detail.unit)))
        self.kind.currentIndexChanged.connect(lambda _i: self._kind_changed())

    def _kind_changed(self):
        units = UNITS.get(self.kind.currentData(), {})
        self.unit.clear()
        for unit in units:
            self.unit.addItem(unit, unit)
        self.unit.setVisible(bool(units))

    def detail(self) -> Detail:
        return Detail(" ".join(self.name.text().split()), self.kind.currentData(),
                      self.unit.currentData() or "")


class SettingsDialog(QDialog):
    """Changes apply live (so the test pad uses them); Cancel puts them back."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(460)
        self._original = settings.wheel.copy()

        self.direction = QComboBox()
        self.direction.addItem("Next frame", True)
        self.direction.addItem("Previous frame", False)

        self.per_click = QSpinBox()
        self.per_click.setRange(1, 50)
        self.per_click.setSuffix(" frame(s)")

        self.touchpad = QSpinBox()
        self.touchpad.setRange(1, 200)
        self.touchpad.setSuffix(" px per frame")
        self.touchpad.setToolTip("Higher = slower, finer control on a touchpad")

        self.shift = QSpinBox()
        self.shift.setRange(1, 250)
        self.shift.setPrefix("× ")

        self.jog = QSpinBox()
        self.jog.setRange(2, 90)
        self.jog.setSuffix("° per frame")
        self.jog.setToolTip("How far to turn the on-screen jog wheel for one frame. "
                            "Smaller = faster.")

        form = QFormLayout()
        form.addRow("Scroll up goes to:", self.direction)
        form.addRow("Mouse wheel, one click:", self.per_click)
        form.addRow("Touchpad sensitivity:", self.touchpad)
        form.addRow("Holding Shift multiplies by:", self.shift)
        form.addRow("Jog wheel:", self.jog)

        note = QLabel("If the touchpad setting has no effect, your system is reporting the "
                      "touchpad as a mouse wheel (common on X11). Use the mouse wheel "
                      "setting instead.")
        note.setWordWrap(True)
        note.setStyleSheet("color: gray;")

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
            | QDialogButtonBox.StandardButton.RestoreDefaults
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).clicked.connect(
            self._restore_defaults)

        # One tab per group of settings; add new tabs here as the app grows.
        scroll_tab = QWidget()
        scroll_layout = QVBoxLayout(scroll_tab)
        scroll_layout.addLayout(form)
        scroll_layout.addWidget(ScrollTestPad())
        scroll_layout.addWidget(note)

        # Drawing tab
        self.hold = QDoubleSpinBox()
        self.hold.setRange(0.0, 10.0)
        self.hold.setSingleStep(0.1)
        self.hold.setDecimals(1)
        self.hold.setSuffix(" s either side")
        self.hold.setToolTip("How long a Hold drawing stays on screen before and after "
                             "the frame it was drawn on. 0 = that frame only.")
        self.thickness = QSpinBox()
        self.thickness.setRange(2, 30)
        self.thickness.setSuffix(" px")
        self.thickness.setToolTip("Line thickness for new drawings, as it looks when you draw")
        self.laser_fade = QDoubleSpinBox()
        self.laser_fade.setRange(0.1, 10.0)
        self.laser_fade.setSingleStep(0.1)
        self.laser_fade.setDecimals(1)
        self.laser_fade.setSuffix(" s")
        self.laser_fade.setToolTip("Laser pointer in Draw mode: how long the trail takes to "
                                   "fade out after you let go")
        draw_form = QFormLayout()
        draw_form.addRow("Hold drawings for:", self.hold)
        draw_form.addRow("Line thickness:", self.thickness)
        draw_form.addRow("Laser trail fade time:", self.laser_fade)
        draw_tab = QWidget()
        draw_layout = QVBoxLayout(draw_tab)
        draw_layout.addLayout(draw_form)
        draw_layout.addStretch()

        # Appearance tab: colour scheme, shown straight away (Cancel puts it back)
        self._original_scheme = theme.mode()
        self.scheme = QComboBox()
        for value, label in theme.MODES.items():
            self.scheme.addItem(label, value)
        scheme_note = QLabel("System follows your computer's light / dark setting, and "
                             "changes when it does.")
        scheme_note.setWordWrap(True)
        scheme_note.setStyleSheet("color: gray;")
        self.blank_follow = QCheckBox("Blank boards change with the colour scheme")
        self.blank_follow.setToolTip("On: every blank board is white in the light scheme and "
                                     "black in the dark one.\nOff: each keeps the colour it "
                                     "was added in.")
        look_form = QFormLayout()
        look_form.addRow("Colour scheme:", self.scheme)
        look_tab = QWidget()
        look_layout = QVBoxLayout(look_tab)
        look_layout.addLayout(look_form)
        look_layout.addWidget(scheme_note)
        look_layout.addWidget(self.blank_follow)
        look_layout.addStretch()

        # Player tab
        self.show_counter = QCheckBox("Show the time and frame number by the timeline")
        player_tab = QWidget()
        player_layout = QVBoxLayout(player_tab)
        player_layout.addWidget(self.show_counter)
        player_layout.addStretch()

        # Library tab: the details clips can be given
        self.renamed_details: dict[str, str] = {}   # old name -> new name, once accepted
        self.detail_rows: list[DetailRow] = []
        self._details_layout = QVBoxLayout()
        for detail in load_details(settings.library.details):
            self._add_detail(detail)
        add_detail = QPushButton("Add detail")
        add_detail.setAutoDefault(False)
        add_detail.clicked.connect(lambda: self._add_detail(Detail("")).name.setFocus())
        details_note = QLabel("Details describe a clip with a value, like a wind strength of 15 kts. "
                              "Fill them in with Edit → Tags and details…, then search for “15kts”. "
                              "A custom detail can be any text, such as a sailor or a venue.")
        details_note.setWordWrap(True)
        details_note.setStyleSheet("color: gray;")
        library_tab = QWidget()
        library_layout = QVBoxLayout(library_tab)
        library_layout.addWidget(details_note)
        library_layout.addLayout(self._details_layout)
        library_layout.addWidget(add_detail)
        library_layout.addStretch()

        tabs = QTabWidget()
        tabs.addTab(scroll_tab, "Scroll && jog wheel")
        tabs.addTab(draw_tab, "Drawing")
        tabs.addTab(player_tab, "Player")
        tabs.addTab(library_tab, "Library")
        tabs.addTab(look_tab, "Appearance")

        layout = QVBoxLayout(self)
        layout.addWidget(tabs)
        layout.addWidget(buttons)

        self._show(settings.wheel, settings.drawing, settings.appearance, settings.player)
        self.scheme.currentIndexChanged.connect(lambda _i: theme.apply(self.scheme.currentData()))
        self.direction.currentIndexChanged.connect(self._apply_live)
        for box in (self.per_click, self.touchpad, self.shift, self.jog):
            box.valueChanged.connect(self._apply_live)

    def _show(self, wheel: settings.WheelSettings, drawing: settings.DrawingSettings,
              appearance: settings.AppearanceSettings, player: settings.PlayerSettings):
        self.direction.setCurrentIndex(0 if wheel.up_is_forward else 1)
        self.per_click.setValue(wheel.frames_per_click)
        self.touchpad.setValue(wheel.touchpad_px_per_frame)
        self.shift.setValue(wheel.shift_multiplier)
        self.jog.setValue(wheel.jog_degrees_per_frame)
        self.hold.setValue(drawing.hold_seconds)
        self.thickness.setValue(drawing.line_width)
        self.laser_fade.setValue(drawing.laser_fade_seconds)
        self.scheme.setCurrentIndex(max(0, self.scheme.findData(appearance.colour_scheme)))
        self.blank_follow.setChecked(appearance.blank_boards_follow)
        self.show_counter.setChecked(player.show_counter)

    def _add_detail(self, detail: Detail) -> DetailRow:
        row = DetailRow(detail)
        self.detail_rows.append(row)
        self._details_layout.addWidget(row)
        return row

    def _save_details(self) -> bool:
        rows = [(row.was, row.detail()) for row in self.detail_rows if not row.isHidden()]
        rows = [(was, d) for was, d in rows if d.name]
        if len({d.name.casefold() for _was, d in rows}) < len(rows):
            QMessageBox.warning(self, "Settings", "Two details have the same name.")
            return False
        self.renamed_details = {was: d.name for was, d in rows if was and was != d.name}
        settings.library.details = dump_details([d for _was, d in rows])
        settings.library.save()
        return True

    def _restore_defaults(self):
        # (Not the Library tab: it holds the user's own list.)
        self._show(settings.WheelSettings(), settings.DrawingSettings(),
                   settings.AppearanceSettings(), settings.PlayerSettings())

    def _apply_live(self, *_):
        w = settings.wheel
        w.up_is_forward = self.direction.currentData()
        w.frames_per_click = self.per_click.value()
        w.touchpad_px_per_frame = self.touchpad.value()
        w.shift_multiplier = self.shift.value()
        w.jog_degrees_per_frame = self.jog.value()

    def accept(self):
        if not self._save_details():
            return
        self._apply_live()
        settings.wheel.save()
        settings.drawing.hold_seconds = round(self.hold.value(), 1)
        settings.drawing.line_width = self.thickness.value()
        settings.drawing.laser_fade_seconds = round(self.laser_fade.value(), 1)
        settings.drawing.save()
        settings.appearance.colour_scheme = self.scheme.currentData()
        settings.appearance.blank_boards_follow = self.blank_follow.isChecked()
        settings.appearance.save()
        settings.player.show_counter = self.show_counter.isChecked()
        settings.player.save()
        super().accept()

    def reject(self):
        settings.wheel.update_from(self._original)
        if self.scheme.currentData() != self._original_scheme:
            theme.apply(self._original_scheme)  # undo the preview
        super().reject()
