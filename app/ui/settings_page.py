from __future__ import annotations

from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QSpinBox, QVBoxLayout, QWidget)

from .. import security
from ..config import APP_NAME, APP_VERSION, DATA_DIR, KNOWN_HOSTS
from ..context import AppContext
from .widgets import Card, PageHeader, button, confirm, info, label


class SettingsPage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        db = ctx.db
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(14)
        lay.addWidget(PageHeader("Settings", "Appearance, behaviour and security"))

        card = Card("General")
        form = QFormLayout()
        form.setVerticalSpacing(12)
        self.theme = QComboBox()
        self.theme.addItem("Dark", "dark")
        self.theme.addItem("Light", "light")
        self.theme.setCurrentIndex(0 if db.get_setting("theme", "dark") == "dark" else 1)
        self.theme.currentIndexChanged.connect(self._save)
        self.interval = QSpinBox()
        self.interval.setRange(2, 120)
        self.interval.setSuffix(" s")
        self.interval.setValue(int(db.get_setting("refresh_seconds", "5") or 5))
        self.interval.valueChanged.connect(self._save)
        self.advanced = QCheckBox("Show the advanced custom command box in Execution Logs")
        self.advanced.setChecked(db.get_setting("advanced_commands", "1") == "1")
        self.advanced.toggled.connect(self._save)
        form.addRow("Theme", self.theme)
        form.addRow("Dashboard refresh", self.interval)
        form.addRow("", self.advanced)
        card.body.addLayout(form)
        lay.addWidget(card)

        sec = Card("Security")
        ok = security.keyring_available()
        sec.body.addWidget(label(("✔ Secure keyring backend available – passwords are stored in your operating system's credential store."
                                  if ok else "⚠ No secure keyring backend found. Credentials cannot be remembered; you will be asked each time."),
                                 "Muted", True))
        sec.body.addWidget(label("Passwords, key passphrases and sudo passwords are never written to SQLite or log files, "
                                 "and known secrets are masked in all command output.", "Muted", True))
        row = QHBoxLayout()
        row.addWidget(button("Remove ALL saved credentials", "danger", self.wipe_credentials))
        row.addWidget(button("Forget known host keys", "danger", self.forget_hosts))
        row.addStretch()
        sec.body.addLayout(row)
        lay.addWidget(sec)

        about = Card("About")
        about.body.addWidget(label(f"{APP_NAME} {APP_VERSION}"))
        about.body.addWidget(label(f"Data folder: {DATA_DIR}", "Muted"))
        lay.addWidget(about)
        lay.addStretch()

    def _save(self, *_a) -> None:
        db = self.ctx.db
        db.set_setting("theme", self.theme.currentData())
        db.set_setting("refresh_seconds", str(self.interval.value()))
        db.set_setting("advanced_commands", "1" if self.advanced.isChecked() else "0")
        self.ctx.settings_changed.emit()

    def wipe_credentials(self) -> None:
        if confirm(self, "Remove credentials", "Remove every saved password / passphrase for all servers?\n"
                   "You will be prompted the next time you connect.", yes="Remove all"):
            for s in self.ctx.db.list_servers():
                if s.id is not None:
                    security.delete_all_secrets(s.id)
            self.ctx.sessions.changed.emit(-1)
            info(self, "Done", "Saved credentials were removed.")

    def forget_hosts(self) -> None:
        if confirm(self, "Forget host keys", "Delete stored SSH host keys? They will be re-learned on next connect.", yes="Forget"):
            try:
                KNOWN_HOSTS.unlink(missing_ok=True)
            except OSError:
                pass
            info(self, "Done", "Known host keys were cleared.")
