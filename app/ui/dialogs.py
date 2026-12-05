"""Modal dialogs."""
from __future__ import annotations

import os
from typing import Callable

from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QSpinBox,
                               QStackedWidget, QVBoxLayout, QWidget)

from .. import security
from ..config import APP_TYPES, DEPLOY_METHODS
from ..context import AppContext
from ..models import AUTH_KEY, AUTH_PASSWORD, Credentials, DeploymentProfile, Server
from ..services import nginx_conf
from .widgets import button, label, warn


def _pw(placeholder: str = "") -> QLineEdit:
    e = QLineEdit()
    e.setEchoMode(QLineEdit.EchoMode.Password)
    e.setPlaceholderText(placeholder)
    return e


def _file_row(edit: QLineEdit, directory: bool = False, filt: str = "") -> QHBoxLayout:
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.addWidget(edit, 1)

    def browse() -> None:
        start = edit.text() or os.path.expanduser("~")
        if directory:
            path = QFileDialog.getExistingDirectory(edit, "Select folder", start)
        else:
            path, _ = QFileDialog.getOpenFileName(edit, "Select file", start, filt)
        if path:
            edit.setText(path)

    row.addWidget(button("Browse…", handler=browse))
    return row


# --------------------------------------------------------------------------- #
class CredentialPrompt(QDialog):
    """Asks for a password / key passphrase when none is stored."""

    def __init__(self, parent: QWidget | None, server: Server, need_password: bool) -> None:
        super().__init__(parent)
        self.setWindowTitle("Credentials required")
        self.setMinimumWidth(400)
        lay = QVBoxLayout(self)
        lay.addWidget(label(f"Connect to <b>{server.name}</b><br>{server.username}@{server.host}:{server.port}", wrap=True))
        form = QFormLayout()
        self.secret = _pw()
        self.sudo = _pw("optional – defaults to the SSH password")
        form.addRow("SSH password" if need_password else "Key passphrase", self.secret)
        form.addRow("Sudo password", self.sudo)
        lay.addLayout(form)
        self.remember = QCheckBox("Remember in the secure OS keyring")
        self.remember.setChecked(server.remember)
        lay.addWidget(self.remember)
        self.need_password = need_password
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.secret.setFocus()

    @staticmethod
    def ask(parent: QWidget | None, server: Server, need_password: bool):
        dlg = CredentialPrompt(parent, server, need_password)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        c = Credentials(sudo_password=dlg.sudo.text())
        if need_password:
            c.password = dlg.secret.text()
        else:
            c.passphrase = dlg.secret.text()
        return c, dlg.remember.isChecked()


# --------------------------------------------------------------------------- #
class ServerDialog(QDialog):
    def __init__(self, ctx: AppContext, parent: QWidget | None = None, server: Server | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.server = server or Server(name="", host="", username="root")
        self.editing = server is not None
        self.remove_saved = False
        self.setWindowTitle("Edit VPS" if self.editing else "Add VPS")
        self.setMinimumWidth(500)
        sid = self.server.id
        has_saved = bool(sid and security.has_saved_credentials(sid))

        lay = QVBoxLayout(self)
        form = QFormLayout()
        form.setVerticalSpacing(10)
        self.name = QLineEdit(self.server.name)
        self.name.setPlaceholderText("Ubuntu Production")
        self.host = QLineEdit(self.server.host)
        self.host.setPlaceholderText("203.0.113.10 or server.example.com")
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(self.server.port)
        self.user = QLineEdit(self.server.username)
        self.auth = QComboBox()
        self.auth.addItem("Password", AUTH_PASSWORD)
        self.auth.addItem("SSH Private Key", AUTH_KEY)
        self.auth.setCurrentIndex(1 if self.server.auth_method == AUTH_KEY else 0)
        form.addRow("Server name", self.name)
        form.addRow("IP / Hostname", self.host)
        form.addRow("SSH port", self.port)
        form.addRow("Username", self.user)
        form.addRow("Authentication", self.auth)
        lay.addLayout(form)

        saved_hint = "saved – leave blank to keep" if has_saved else ""
        self.stack = QStackedWidget()
        pw_page, key_page = QWidget(), QWidget()
        f1 = QFormLayout(pw_page)
        f1.setContentsMargins(0, 0, 0, 0)
        self.password = _pw(saved_hint)
        f1.addRow("SSH password", self.password)
        f2 = QFormLayout(key_page)
        f2.setContentsMargins(0, 0, 0, 0)
        self.key_path = QLineEdit(self.server.key_path)
        f2.addRow("Private key file", _file_row(self.key_path))
        self.passphrase = _pw(saved_hint or "only if the key is encrypted")
        f2.addRow("Key passphrase", self.passphrase)
        self.stack.addWidget(pw_page)
        self.stack.addWidget(key_page)
        self.stack.setCurrentIndex(self.auth.currentIndex())
        self.auth.currentIndexChanged.connect(self.stack.setCurrentIndex)
        lay.addWidget(self.stack)

        f3 = QFormLayout()
        self.sudo = _pw(saved_hint or "optional – defaults to the SSH password")
        f3.addRow("Sudo password", self.sudo)
        lay.addLayout(f3)

        self.remember = QCheckBox("Remember credentials (stored in the OS keyring, never in SQLite)")
        self.remember.setChecked(self.server.remember)
        lay.addWidget(self.remember)
        if not security.keyring_available():
            lay.addWidget(label("⚠ No secure keyring backend detected – credentials cannot be remembered.", "Muted", True))
            self.remember.setChecked(False)
            self.remember.setEnabled(False)

        row = QHBoxLayout()
        self.test_btn = button("Test Connection", handler=self._test)
        row.addWidget(self.test_btn)
        if has_saved:
            row.addWidget(button("Remove saved credentials", "danger", self._remove_saved))
        row.addStretch()
        lay.addLayout(row)
        self.result = label("", "Muted", True)
        lay.addWidget(self.result)

        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    # -- helpers
    def _remove_saved(self) -> None:
        self.remove_saved = True
        for e in (self.password, self.passphrase, self.sudo):
            e.clear()
            e.setPlaceholderText("")
        self.result.setText("Saved credentials will be removed when you press Save.")

    def build_server(self) -> Server:
        s = self.server
        return Server(id=s.id, name=self.name.text().strip(), host=self.host.text().strip(),
                      port=self.port.value(), username=self.user.text().strip(),
                      auth_method=self.auth.currentData(), key_path=self.key_path.text().strip(),
                      remember=self.remember.isChecked())

    def form_credentials(self) -> Credentials:
        return Credentials(password=self.password.text(), passphrase=self.passphrase.text(),
                           sudo_password=self.sudo.text())

    def _validate(self) -> str:
        s = self.build_server()
        if not s.name:
            return "Server name is required."
        if not s.host:
            return "IP address / hostname is required."
        if not s.username:
            return "Username is required."
        if s.auth_method == AUTH_KEY and not s.key_path:
            return "Select a private key file."
        return ""

    def _test(self) -> None:
        err = self._validate()
        if err:
            self.result.setText(f"⚠ {err}")
            return
        server = self.build_server()
        creds = self.form_credentials()
        if server.id:  # blank field → fall back to what is saved
            saved = self.ctx.load_credentials(server)
            creds.password = creds.password or saved.password
            creds.passphrase = creds.passphrase or saved.passphrase
            creds.sudo_password = creds.sudo_password or saved.sudo_password
        if server.auth_method == AUTH_PASSWORD and not creds.password:
            self.result.setText("⚠ Enter the SSH password to test the connection.")
            return
        self.test_btn.setEnabled(False)
        self.result.setText("Connecting…")

        def done(ok: bool, msg: str) -> None:
            self.test_btn.setEnabled(True)
            self.result.setText(f"✔ Connection successful – {msg}" if ok else f"✖ {msg}")

        self.ctx.test_connection(server, creds, done)

    def _accept(self) -> None:
        err = self._validate()
        if err:
            warn(self, "Missing information", err)
            return
        self.accept()


# --------------------------------------------------------------------------- #
class TextDialog(QDialog):
    """Editor / viewer for remote files and logs."""

    def __init__(self, parent: QWidget | None, title: str, text: str = "", editable: bool = False,
                 on_save: Callable[[str, Callable[[bool, str], None]], None] | None = None,
                 on_refresh: Callable[[Callable[[str], None]], None] | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(900, 640)
        self._on_save, self._on_refresh = on_save, on_refresh
        lay = QVBoxLayout(self)
        self.edit = QPlainTextEdit()
        self.edit.setObjectName("Console")
        f = QFont("Consolas")
        f.setStyleHint(QFont.StyleHint.Monospace)
        self.edit.setFont(f)
        self.edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.edit.setReadOnly(not editable)
        self.edit.setPlainText(text)
        lay.addWidget(self.edit, 1)
        self.status = label("", "Muted")
        row = QHBoxLayout()
        row.addWidget(self.status, 1)
        if on_refresh:
            row.addWidget(button("Refresh", handler=self.refresh))
        if editable and on_save:
            self.save_btn = button("Save", "primary", self._save)
            row.addWidget(self.save_btn)
        row.addWidget(button("Close", handler=self.accept))
        lay.addLayout(row)

    def set_text(self, text: str) -> None:
        self.edit.setPlainText(text)
        sb = self.edit.verticalScrollBar()
        if self.edit.isReadOnly():
            sb.setValue(sb.maximum())
        self.status.setText("")

    def refresh(self) -> None:
        if self._on_refresh:
            self.status.setText("Loading…")
            self._on_refresh(self.set_text)

    def _save(self) -> None:
        if not self._on_save:
            return
        self.save_btn.setEnabled(False)
        self.status.setText("Saving…")

        def done(ok: bool, msg: str) -> None:
            self.save_btn.setEnabled(True)
            self.status.setText(("✔ " if ok else "✖ ") + msg)

        self._on_save(self.edit.toPlainText(), done)


# --------------------------------------------------------------------------- #
class PermissionsDialog(QDialog):
    def __init__(self, parent: QWidget | None, name: str, mode: int, is_dir: bool) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Permissions – {name}")
        lay = QVBoxLayout(self)
        grid = QGridLayout()
        self.boxes: list[QCheckBox] = []
        for c, head in enumerate(("Owner", "Group", "Others"), start=1):
            grid.addWidget(label(head, "Muted"), 0, c)
        for r, perm in enumerate(("Read", "Write", "Execute"), start=1):
            grid.addWidget(label(perm), r, 0)
            for c in range(3):
                cb = QCheckBox()
                bit = 1 << (8 - (c * 3 + (r - 1)))
                cb.setChecked(bool(mode & bit))
                cb.toggled.connect(self._sync_octal)
                grid.addWidget(cb, r, c + 1)
                self.boxes.append(cb)  # order: c-major? stored row-major below
        lay.addLayout(grid)
        row = QHBoxLayout()
        row.addWidget(label("Octal"))
        self.octal = QLineEdit()
        self.octal.setMaximumWidth(80)
        self.octal.setMaxLength(4)
        self.octal.textEdited.connect(self._sync_boxes)
        row.addWidget(self.octal)
        row.addStretch()
        lay.addLayout(row)
        self.recursive = QCheckBox("Apply recursively")
        self.recursive.setVisible(is_dir)
        lay.addWidget(self.recursive)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._sync_octal()

    def _bits(self) -> int:
        mode = 0
        # boxes were appended in (perm, who) order
        for i, cb in enumerate(self.boxes):
            perm, who = divmod(i, 3)
            if cb.isChecked():
                mode |= 1 << (8 - (who * 3 + perm))
        return mode

    def _sync_octal(self) -> None:
        self.octal.blockSignals(True)
        self.octal.setText(f"{self._bits():03o}")
        self.octal.blockSignals(False)

    def _sync_boxes(self, text: str) -> None:
        try:
            mode = int(text, 8) & 0o777
        except ValueError:
            return
        for i, cb in enumerate(self.boxes):
            perm, who = divmod(i, 3)
            cb.blockSignals(True)
            cb.setChecked(bool(mode & (1 << (8 - (who * 3 + perm)))))
            cb.blockSignals(False)

    def result_mode(self) -> int:
        return self._bits()


# --------------------------------------------------------------------------- #
class ProfileDialog(QDialog):
    def __init__(self, ctx: AppContext, parent: QWidget | None = None,
                 profile: DeploymentProfile | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.profile = profile or DeploymentProfile(name="", server_id=ctx.active_id)
        self.setWindowTitle("Edit deployment profile" if profile else "New deployment profile")
        self.setMinimumWidth(560)
        o = self.profile.options
        lay = QVBoxLayout(self)
        form = QFormLayout()
        form.setVerticalSpacing(9)
        self.name = QLineEdit(self.profile.name)
        self.name.setPlaceholderText("AturSoft Website")
        self.server = QComboBox()
        for s in ctx.db.list_servers():
            self.server.addItem(s.name, s.id)
        idx = self.server.findData(self.profile.server_id)
        self.server.setCurrentIndex(max(idx, 0))
        self.app_type = QComboBox()
        self.app_type.addItems(APP_TYPES)
        self.app_type.setCurrentText(self.profile.app_type)
        self.method = QComboBox()
        self.method.addItems(DEPLOY_METHODS)
        self.method.setCurrentText(self.profile.method)
        self.local = QLineEdit(self.profile.local_dir)
        self.local.setPlaceholderText("D:/Projects/AturSoft")
        self.remote = QLineEdit(self.profile.remote_dir)
        self.remote.setPlaceholderText("/var/www/atursoft")
        self.domain = QLineEdit(self.profile.domain)
        self.domain.setPlaceholderText("atursoft.com")
        form.addRow("Deployment name", self.name)
        form.addRow("Target VPS", self.server)
        form.addRow("Application type", self.app_type)
        form.addRow("Deployment method", self.method)
        self.local_row = QWidget()
        lr = _file_row(self.local, directory=True)
        self.local_row.setLayout(lr)
        form.addRow("Local project directory", self.local_row)
        self.git_url = QLineEdit(o.get("git_url", ""))
        self.git_url.setPlaceholderText("https://github.com/user/repo.git")
        self.git_branch = QLineEdit(o.get("git_branch", "main"))
        form.addRow("Git repository URL", self.git_url)
        form.addRow("Git branch", self.git_branch)
        form.addRow("Remote deployment directory", self.remote)
        form.addRow("Domain name", self.domain)
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(int(o.get("port", 3000)))
        self.start = QLineEdit(o.get("start_command", ""))
        self.entry = QLineEdit(o.get("entry", ""))
        self.build = QLineEdit(o.get("build_command", ""))
        self.build_dir = QLineEdit(o.get("build_dir", ""))
        self.build_dir.setPlaceholderText("auto-detect (dist / build / out)")
        self.port_lbl, self.start_lbl = QLabel("Application port"), QLabel("Start command")
        self.entry_lbl, self.build_lbl, self.bdir_lbl = QLabel("WSGI entry"), QLabel("Build command"), QLabel("Build output folder")
        for lb, w in ((self.port_lbl, self.port), (self.start_lbl, self.start), (self.entry_lbl, self.entry),
                      (self.build_lbl, self.build), (self.bdir_lbl, self.build_dir)):
            form.addRow(lb, w)
        self.ssl = QCheckBox("Issue free SSL certificate (Let's Encrypt)")
        self.ssl.setChecked(bool(o.get("ssl")))
        self.ssl_email = QLineEdit(o.get("ssl_email", ""))
        self.ssl_email.setPlaceholderText("admin@example.com (required for SSL)")
        form.addRow("", self.ssl)
        form.addRow("SSL contact email", self.ssl_email)
        lay.addLayout(form)
        self.hint = label("", "Muted", True)
        lay.addWidget(self.hint)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.app_type.currentTextChanged.connect(self._toggle)
        self.method.currentTextChanged.connect(self._toggle)
        self._toggle()

    def _row_visible(self, label_w: QLabel, field: QWidget, visible: bool) -> None:
        label_w.setVisible(visible)
        field.setVisible(visible)

    def _toggle(self) -> None:
        t, git = self.app_type.currentText(), self.method.currentText().startswith("Git")
        form_layout = self.layout().itemAt(0).layout()
        assert isinstance(form_layout, QFormLayout)

        def show(field: QWidget, vis: bool) -> None:
            field.setVisible(vis)
            lbl = form_layout.labelForField(field)
            if lbl:
                lbl.setVisible(vis)

        show(self.local_row, not git)
        show(self.git_url, git)
        show(self.git_branch, git)
        show(self.port, t in ("Node.js", "Python", "Django", "Flask"))
        show(self.start, t in ("Node.js", "Python"))
        show(self.entry, t in ("Django", "Flask"))
        show(self.build, t in ("React", "Node.js"))
        show(self.build_dir, t == "React")
        self.start.setPlaceholderText("npm start" if t == "Node.js" else "./venv/bin/python app.py")
        self.entry.setPlaceholderText("app:app" if t == "Flask" else "auto-detect (project.wsgi:application)")
        self.build.setPlaceholderText("npm install && npm run build" if t == "React" else "optional, e.g. npm run build")
        hints = {
            "React": "Builds locally (or on the server for Git), uploads the build output and serves it with Nginx.",
            "Static Website": "Uploads the folder and serves it with Nginx.",
            "Node.js": "Uploads, installs dependencies, runs under PM2 and reverse-proxies through Nginx.",
            "Python": "Creates a virtualenv and a systemd service, reverse-proxied through Nginx.",
            "Django": "Virtualenv + Gunicorn systemd service, migrations, collectstatic and Nginx proxy.",
            "Flask": "Virtualenv + Gunicorn systemd service and Nginx proxy.",
        }
        self.hint.setText(hints.get(t, ""))

    def _accept(self) -> None:
        git = self.method.currentText().startswith("Git")
        if not self.name.text().strip():
            warn(self, "Missing information", "Deployment name is required.")
        elif self.server.currentData() is None:
            warn(self, "Missing information", "Add a VPS first, then select it as the target.")
        elif not self.remote.text().strip():
            warn(self, "Missing information", "Remote deployment directory is required.")
        elif not git and not self.local.text().strip():
            warn(self, "Missing information", "Local project directory is required.")
        elif git and not self.git_url.text().strip():
            warn(self, "Missing information", "Git repository URL is required.")
        elif self.ssl.isChecked() and (not self.domain.text().strip() or not self.ssl_email.text().strip()):
            warn(self, "Missing information", "SSL requires a domain name and a contact email.")
        else:
            self.accept()

    def result_profile(self) -> DeploymentProfile:
        p = self.profile
        p.name = self.name.text().strip()
        p.server_id = self.server.currentData()
        p.local_dir = self.local.text().strip()
        p.remote_dir = self.remote.text().strip()
        p.domain = self.domain.text().strip()
        p.app_type = self.app_type.currentText()
        p.method = self.method.currentText()
        p.options = {
            "port": self.port.value(), "start_command": self.start.text().strip(),
            "entry": self.entry.text().strip(), "build_command": self.build.text().strip(),
            "build_dir": self.build_dir.text().strip(), "git_url": self.git_url.text().strip(),
            "git_branch": self.git_branch.text().strip() or "main", "ssl": self.ssl.isChecked(),
            "ssl_email": self.ssl_email.text().strip(),
        }
        return p


# --------------------------------------------------------------------------- #
class SiteDialog(QDialog):
    """Create an Nginx server block (static or reverse proxy)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Add domain configuration")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.domain = QLineEdit()
        self.domain.setPlaceholderText("example.com")
        self.kind = QComboBox()
        self.kind.addItems(nginx_conf.SITE_TYPES)
        self.root = QLineEdit("/var/www/example")
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(3000)
        self.enable = QCheckBox("Enable site and reload Nginx after creating")
        self.enable.setChecked(True)
        form.addRow("Domain name", self.domain)
        form.addRow("Site type", self.kind)
        form.addRow("Web root", self.root)
        form.addRow("Upstream port", self.port)
        lay.addLayout(form)
        lay.addWidget(self.enable)
        lay.addWidget(label("Preview", "Muted"))
        self.preview = QPlainTextEdit()
        self.preview.setObjectName("Console")
        self.preview.setReadOnly(True)
        self.preview.setMinimumHeight(220)
        lay.addWidget(self.preview)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.form = form
        for sig in (self.domain.textChanged, self.root.textChanged, self.port.valueChanged, self.kind.currentTextChanged):
            sig.connect(lambda *_: self._refresh())
        self.kind.currentTextChanged.connect(self._toggle)
        self._toggle()

    def _toggle(self) -> None:
        proxy = self.kind.currentText().startswith("Reverse")
        for w in (self.root, self.port):
            lbl = self.form.labelForField(w)
            vis = (w is self.port) == proxy
            w.setVisible(vis)
            if lbl:
                lbl.setVisible(vis)
        if self.kind.currentText().endswith("Django"):
            self.port.setValue(8000)
        elif self.kind.currentText().endswith("Flask"):
            self.port.setValue(5000)
        elif proxy:
            self.port.setValue(3000)
        self._refresh()

    def content(self) -> str:
        return nginx_conf.render(self.kind.currentText(), self.domain.text().strip() or "example.com",
                                 self.root.text().strip(), self.port.value())

    def _refresh(self) -> None:
        self.preview.setPlainText(self.content())

    def _accept(self) -> None:
        d = self.domain.text().strip()
        if not d or not nginx_conf.valid_domain(d):
            warn(self, "Invalid domain", "Enter a valid domain name, e.g. example.com")
        elif not self.kind.currentText().startswith("Reverse") and not self.root.text().strip().startswith("/"):
            warn(self, "Invalid web root", "The web root must be an absolute path.")
        else:
            self.accept()
