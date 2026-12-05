from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QHBoxLayout, QListWidget, QListWidgetItem, QPlainTextEdit, QSplitter, QVBoxLayout,
                               QWidget)

from ..context import AppContext
from ..services import nginx_conf
from ..ssh_client import q
from ..workers import STATUS_OK, Step, StepContext, Task, error_text, run_async
from .common import require_session, run_task
from .dialogs import SiteDialog, TextDialog
from .widgets import Card, PageHeader, button, confirm, label, warn

AVAIL, ENABLED = nginx_conf.SITES_AVAILABLE, nginx_conf.SITES_ENABLED


class NginxPage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self.sites: dict[str, bool] = {}
        self.current: str | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)
        lay.addWidget(PageHeader("Nginx Manager", "Create server blocks, reverse proxies and control Nginx graphically"))

        bar = QHBoxLayout()
        bar.addWidget(button("＋ Add Domain", "primary", self.add_site))
        bar.addStretch()
        bar.addWidget(button("Test Config", handler=lambda: self.nginx_cmd("Test Nginx configuration", ["nginx -t"])))
        bar.addWidget(button("Reload", handler=lambda: self.nginx_cmd("Reload Nginx", ["nginx -t", "systemctl reload nginx"])))
        bar.addWidget(button("Restart", "danger", self.restart))
        bar.addWidget(button("nginx.conf", handler=self.view_main))
        lay.addLayout(bar)

        split = QSplitter(Qt.Orientation.Horizontal)
        left = Card("Sites")
        self.list = QListWidget()
        self.list.currentItemChanged.connect(self._select)
        left.body.addWidget(self.list, 1)
        row = QHBoxLayout()
        self.en_btn = button("Enable", handler=lambda: self.toggle(True))
        self.dis_btn = button("Disable", handler=lambda: self.toggle(False))
        self.del_btn = button("Delete", "danger", self.delete_site)
        for b in (self.en_btn, self.dis_btn, self.del_btn):
            row.addWidget(b)
        left.body.addLayout(row)
        left.body.addWidget(button("⟳ Refresh", handler=self.load))
        split.addWidget(left)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        self.title = label("Select a site to view its configuration", "SectionTitle")
        rl.addWidget(self.title)
        self.editor = QPlainTextEdit()
        self.editor.setObjectName("Console")
        self.editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        rl.addWidget(self.editor, 3)
        srow = QHBoxLayout()
        self.save_btn = button("Save changes", "primary", self.save)
        self.save_btn.setEnabled(False)
        srow.addStretch()
        srow.addWidget(self.save_btn)
        rl.addLayout(srow)
        rl.addWidget(label("Command output", "SectionTitle"))
        self.output = QPlainTextEdit()
        self.output.setObjectName("Console")
        self.output.setReadOnly(True)
        self.output.setMaximumHeight(150)
        rl.addWidget(self.output, 1)
        split.addWidget(right)
        split.setSizes([300, 760])
        lay.addWidget(split, 1)
        self.status = label("", "Muted", True)
        lay.addWidget(self.status)
        ctx.active_changed.connect(lambda _s: self.load() if self.isVisible() else None)
        self._buttons()

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        if self.ctx.active_session() and not self.sites:
            self.load()
        elif not self.ctx.active_session():
            self.status.setText("Not connected – connect to a VPS in VPS Manager.")

    def _buttons(self) -> None:
        has = self.current is not None
        en = self.sites.get(self.current or "", False)
        self.en_btn.setEnabled(has and not en)
        self.dis_btn.setEnabled(has and en)
        self.del_btn.setEnabled(has)
        self.save_btn.setEnabled(has)

    # ------------------------------------------------------------ loading --
    def load(self) -> None:
        sess = self.ctx.active_session()
        if not sess:
            self.list.clear()
            self.sites = {}
            return
        self.status.setText("Loading sites…")

        def ok(res) -> None:
            avail, _, enabled = res.stdout.partition("##ENABLED")
            if "##NONGINX" in avail:
                self.status.setText("Nginx is not installed on this server – use Dashboard → Install Nginx.")
                self.list.clear()
                self.sites = {}
                return
            en = {x.strip() for x in enabled.splitlines() if x.strip()}
            names = [x.strip() for x in avail.splitlines() if x.strip()]
            self.sites = {n: n in en for n in names}
            keep = self.current
            self.list.blockSignals(True)
            self.list.clear()
            for n in names:
                it = QListWidgetItem(("● " if self.sites[n] else "○ ") + n)
                it.setData(Qt.ItemDataRole.UserRole, n)
                it.setToolTip("Enabled" if self.sites[n] else "Disabled")
                self.list.addItem(it)
                if n == keep:
                    self.list.setCurrentItem(it)
            self.list.blockSignals(False)
            if keep not in self.sites:
                self.current = None
                self.editor.clear()
                self.title.setText("Select a site to view its configuration")
            self._buttons()
            self.status.setText(f"{len(names)} site(s) – ● enabled, ○ disabled")

        cmd = (f"command -v nginx >/dev/null 2>&1 || echo '##NONGINX'; ls -1 {AVAIL} 2>/dev/null; "
               f"echo '##ENABLED'; ls -1 {ENABLED} 2>/dev/null")
        run_async(lambda: sess.run(cmd), ok, lambda e: self.status.setText(f"✖ {error_text(e)}"))

    def _select(self, item: QListWidgetItem | None) -> None:
        if item is None:
            return
        name = item.data(Qt.ItemDataRole.UserRole)
        sess = self.ctx.active_session()
        if not sess:
            return
        self.current = name
        self.title.setText(f"{AVAIL}/{name}")
        self.editor.setPlainText("Loading…")
        self._buttons()

        def ok(text) -> None:
            if self.current == name:
                self.editor.setPlainText(str(text))

        run_async(lambda: sess.read_text(f"{AVAIL}/{name}"), ok, lambda e: self.editor.setPlainText(f"# {error_text(e)}"))

    # ------------------------------------------------------------ actions --
    def _show_output(self, task: Task) -> None:
        self.output.setPlainText("\n".join(l for l in task.stdout if not l.startswith("━━")) +
                                 ("\n" + "\n".join(task.stderr) if task.stderr else ""))
        sb = self.output.verticalScrollBar()
        sb.setValue(sb.maximum())
        ok = task.status == STATUS_OK
        self.status.setText(("✔ " if ok else "✖ ") + task.name + (" – success" if ok else f" – {task.status.lower()}"))

    def nginx_cmd(self, name: str, cmds: list[str], after_load: bool = False) -> None:
        sess = require_session(self.ctx, self)
        if not sess:
            return
        steps = [Step(c, c, sudo=True) for c in cmds]
        self.status.setText(f"{name}…")

        def done(t: Task) -> None:
            self._show_output(t)
            if after_load:
                self.load()

        run_task(self.ctx, self, name, steps, sess, done, show_logs=False)

    def restart(self) -> None:
        if confirm(self, "Restart Nginx", "Restart Nginx? Active connections will be briefly interrupted.\n"
                   "A configuration test runs first.", danger=False, yes="Restart"):
            self.nginx_cmd("Restart Nginx", ["nginx -t", "systemctl restart nginx"])

    def toggle(self, enable: bool) -> None:
        name = self.current
        if not name:
            return
        if enable:
            cmds = [f"ln -sf {q(AVAIL + '/' + name)} {q(ENABLED + '/' + name)}", "nginx -t", "systemctl reload nginx"]
        else:
            cmds = [f"rm -f {q(ENABLED + '/' + name)}", "nginx -t", "systemctl reload nginx"]
        self.nginx_cmd(f"{'Enable' if enable else 'Disable'} site {name}", cmds, after_load=True)

    def delete_site(self) -> None:
        name = self.current
        if name and confirm(self, "Delete site", f"Delete the Nginx configuration '{name}' from the server?", yes="Delete"):
            self.current = None
            self.nginx_cmd(f"Delete site {name}",
                           [f"rm -f {q(ENABLED + '/' + name)} {q(AVAIL + '/' + name)}", "nginx -t", "systemctl reload nginx"],
                           after_load=True)

    def save(self) -> None:
        name, sess = self.current, require_session(self.ctx, self)
        if not name or not sess:
            return
        text = self.editor.toPlainText()
        if not text.endswith("\n"):
            text += "\n"
        self.status.setText("Saving…")

        def work() -> None:
            sess.write_text(f"{AVAIL}/{name}", text)

        def ok(_r) -> None:
            self.status.setText("✔ Saved – testing configuration…")
            self.nginx_cmd("Test Nginx configuration", ["nginx -t"])

        run_async(work, ok, lambda e: warn(self, "Save failed", error_text(e)))

    def view_main(self) -> None:
        sess = require_session(self.ctx, self)
        if not sess:
            return

        def save(text: str, done) -> None:
            run_async(lambda: sess.write_text("/etc/nginx/nginx.conf", text),
                      lambda _r: done(True, "Saved – run 'Test Config' before reloading"), lambda e: done(False, error_text(e)))

        def opened(text) -> None:
            TextDialog(self, "/etc/nginx/nginx.conf", str(text), True, on_save=save).exec()

        run_async(lambda: sess.read_text("/etc/nginx/nginx.conf"), opened, lambda e: warn(self, "Cannot read file", error_text(e)))

    def add_site(self) -> None:
        sess = require_session(self.ctx, self)
        if not sess:
            return
        dlg = SiteDialog(self)
        if not dlg.exec():
            return
        domain = dlg.domain.text().strip()
        name = nginx_conf.site_filename(domain)
        if name in self.sites and not confirm(self, "Site exists", f"'{name}' already exists. Overwrite it?", yes="Overwrite"):
            return
        content, enable = dlg.content(), dlg.enable.isChecked()
        steps = [Step("Ensure Nginx is installed", "command -v nginx >/dev/null 2>&1 || { apt-get update && apt-get install -y nginx; }", sudo=True)]
        if not dlg.kind.currentText().startswith("Reverse"):
            root = dlg.root.text().strip()
            steps.append(Step("Create web root", f"mkdir -p {q(root)} && chown -R {q(sess.server.username + ':')} {q(root)}", sudo=True))

        def write(ctx: StepContext) -> None:
            ctx.session.write_text(f"{AVAIL}/{name}", content)
            ctx.log(f"wrote {AVAIL}/{name}")

        steps.append(Step("Write server block", func=write))
        if enable:
            steps += [Step("Enable site", f"ln -sf {q(AVAIL + '/' + name)} {q(ENABLED + '/' + name)}", sudo=True),
                      Step("Test configuration", "nginx -t", sudo=True),
                      Step("Reload Nginx", "systemctl reload nginx", sudo=True)]
        self.status.setText(f"Creating {name}…")
        self.current = name

        def done(t: Task) -> None:
            self._show_output(t)
            self.load()

        run_task(self.ctx, self, f"Add domain {domain}", steps, sess, done, show_logs=False)
