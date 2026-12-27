# src/telltale/ui/dialogs.py
# Small reusable dialogs (yes / no, several answers, a name, a list of
# errors), and adding an action to a menu.

from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtWidgets import QInputDialog, QLineEdit, QMenu, QMessageBox


def confirm(parent, title: str, text: str, default_yes: bool = False) -> bool:
    Button = QMessageBox.StandardButton
    return QMessageBox.question(parent, title, text, Button.Yes | Button.Cancel,
                                Button.Yes if default_yes else Button.Cancel) == Button.Yes


def ask_choice(parent, title: str, text: str, choices: list[str]) -> Optional[int]:
    # Returns the index of the chosen answer, or None for Cancel.
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setText(text)
    box.setIcon(QMessageBox.Icon.Question)
    buttons = [box.addButton(label, QMessageBox.ButtonRole.AcceptRole) for label in choices]
    box.setDefaultButton(buttons[0])
    box.addButton(QMessageBox.StandardButton.Cancel)
    box.exec()
    clicked = box.clickedButton()
    return buttons.index(clicked) if clicked in buttons else None


def ask_name(parent, title: str, label: str, default: str, save: Callable[[str], object]):
    # Ask for a name and hand it to `save`. Returns what `save` returns, or
    # None if cancelled or the name can't be used.
    name, ok = QInputDialog.getText(parent, title, label, QLineEdit.EchoMode.Normal, default)
    if not ok:
        return None
    try:
        return save(name)
    except ValueError as e:
        QMessageBox.warning(parent, title, str(e))
        return None


def show_errors(parent, title: str, errors: list[tuple[str, str]]):
    # errors: (file name, message). Nothing happens if there are none.
    if errors:
        text = "\n\n".join(f"{name}:\n{msg}" for name, msg in errors[:5])
        if len(errors) > 5:
            text += f"\n\n…and {len(errors) - 5} more."
        QMessageBox.warning(parent, title, text)


def menu_action(menu: QMenu, text: str, slot: Callable[[], object], enabled: bool = True):
    a = menu.addAction(text)
    a.setEnabled(enabled)
    a.triggered.connect(lambda _checked=False: slot())
    return a
