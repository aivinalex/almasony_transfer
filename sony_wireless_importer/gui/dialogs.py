"""Dialogs for the GUI."""

from __future__ import annotations

from typing import Optional, Tuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QLabel,
                               QLineEdit, QVBoxLayout)


class PasswordDialog(QDialog):
    """Ask for the camera's Wi-Fi password (shown on the camera screen)."""

    def __init__(self, ssid: str, remember: bool = True, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Camera Wi-Fi password")
        self.setModal(True)
        self.setMinimumWidth(420)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 14)
        layout.setSpacing(10)

        title = QLabel(f"Connect to “{ssid}”")
        title.setObjectName("CameraTitle")
        layout.addWidget(title)

        hint = QLabel(
            "Enter the Wi-Fi password displayed on the camera screen while "
            "“Send to Smartphone” is active.\n"
            "The password is stored in the system keyring (Secret Service) — "
            "never in a plain text file.")
        hint.setWordWrap(True)
        hint.setObjectName("HintLabel")
        layout.addWidget(hint)

        self.password_edit = QLineEdit(self)
        self.password_edit.setEchoMode(QLineEdit.Password)
        self.password_edit.setPlaceholderText("Wi-Fi password")
        self.password_edit.setClearButtonEnabled(True)
        layout.addWidget(self.password_edit)

        self.remember_check = QCheckBox("Remember password in the system keyring", self)
        self.remember_check.setChecked(remember)
        layout.addWidget(self.remember_check)

        buttons = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel, Qt.Horizontal, self)
        buttons.button(QDialogButtonBox.Ok).setText("Connect")
        buttons.button(QDialogButtonBox.Ok).setProperty("role", "primary")
        buttons.button(QDialogButtonBox.Cancel).setText("Cancel")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.password_edit.setFocus()

    def values(self) -> Tuple[str, bool]:
        return self.password_edit.text(), self.remember_check.isChecked()


def ask_password(ssid: str, remember: bool = True, parent=None) -> Optional[Tuple[str, bool]]:
    dialog = PasswordDialog(ssid, remember, parent)
    if dialog.exec() == QDialog.Accepted:
        return dialog.values()
    return None
