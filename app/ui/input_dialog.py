"""Dialog input generik: borang ringkas untuk operasi satu-klik yang memerlukan maklumat (domain, e-mel, ...)."""
from __future__ import annotations

from typing import Sequence

from PySide6.QtWidgets import QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QVBoxLayout, QWidget

from ..services.server_tasks import Field
from . import theme
from .widgets import button, label


class InputDialog(QDialog):
    def __init__(self, parent: QWidget | None, title: str, intro: str, fields: Sequence[Field], ok_text: str) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(480)
        self._fields = list(fields)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        if intro:
            lay.addWidget(label(intro, wrap=True))
        form = QFormLayout()
        form.setSpacing(8)
        self.edits: dict[str, QLineEdit] = {}
        for f in self._fields:
            edit = QLineEdit()
            edit.setPlaceholderText(f.placeholder)
            self.edits[f.key] = edit
            form.addRow(f.label + (" *" if f.required else ""), edit)
            if f.hint:
                form.addRow("", label(f.hint, "Muted", True))
        lay.addLayout(form)
        self.error = QLabel("")
        self.error.setWordWrap(True)
        self.error.setStyleSheet(f"color: {theme.pal()['bad']};")
        lay.addWidget(self.error)
        row = QHBoxLayout()
        row.addStretch()
        cancel = button("Batal", handler=self.reject)
        cancel.setAutoDefault(False)
        ok = button(ok_text, "primary", self._submit)
        ok.setDefault(True)  # Enter dalam medan = butang utama (bukan Batal)
        row.addWidget(cancel)
        row.addWidget(ok)
        lay.addLayout(row)
        if self._fields:
            self.edits[self._fields[0].key].setFocus()

    def _submit(self) -> None:
        for f in self._fields:
            value = self.edits[f.key].text().strip()
            msg = ""
            if f.required and not value:
                msg = f"{f.label} diperlukan."
            elif value and f.validate:
                msg = f.validate(value)
            if msg:
                self.error.setText(msg)
                self.edits[f.key].setFocus()
                return
        self.accept()

    def values(self) -> dict[str, str]:
        return {k: e.text().strip() for k, e in self.edits.items()}


def ask_inputs(parent: QWidget | None, title: str, intro: str, fields: Sequence[Field],
               ok_text: str = "Teruskan") -> dict[str, str] | None:
    """Papar dialog; pulangkan nilai medan, atau ``None`` jika dibatalkan."""
    dlg = InputDialog(parent, title, intro, fields, ok_text)
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return None
    return dlg.values()
