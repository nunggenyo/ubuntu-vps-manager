"""Automated deployment workflows (React, Node.js, Python, Django, Flask, Static)."""
from __future__ import annotations

import os
import posixpath
import re
import shlex
import subprocess
import sys
import threading
import time

from ..models import DeploymentProfile, Server
from ..sftp_ops import upload_path
from ..ssh_client import Cancelled
from ..workers import Step, StepContext
from . import nginx_conf
from .server_tasks import NODE_INSTALL

PROTECTED_DIRS = {"/", "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/opt", "/proc", "/root",
                  "/run", "/sbin", "/srv", "/sys", "/tmp", "/usr", "/var", "/var/www", "/var/lib"}

DEFAULT_BUILD = "npm install && npm run build"


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "app"


def validate(profile: DeploymentProfile) -> list[str]:
    """Return a list of configuration problems (empty = OK)."""
    problems: list[str] = []
    rd = posixpath.normpath(profile.remote_dir.strip() or "/")
    if not profile.remote_dir.strip().startswith("/"):
        problems.append("Remote directory must be an absolute path (e.g. /var/www/mysite).")
    elif rd in PROTECTED_DIRS:
        problems.append(f"Remote directory '{rd}' is a protected system path. Use a sub-folder such as /var/www/mysite.")
    if profile.method == "SFTP Upload":
        if not profile.local_dir or not os.path.isdir(profile.local_dir):
            problems.append("Local project directory does not exist.")
    elif not profile.options.get("git_url"):
        problems.append("A Git repository URL is required for the Git deployment method.")
    if profile.domain and not nginx_conf.valid_domain(profile.domain):
        problems.append("Domain name contains invalid characters.")
    if profile.app_type in ("Node.js", "Python", "Django", "Flask"):
        try:
            port = int(profile.options.get("port", 0))
            if not 1 <= port <= 65535:
                raise ValueError
        except (TypeError, ValueError):
            problems.append("A valid application port (1-65535) is required.")
    return problems


# ----------------------------------------------------------------- local --
def _run_local(ctx: StepContext, command: str, cwd: str) -> None:
    ctx.log(f"$ {command}   (in {cwd})")
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    proc = subprocess.Popen(command, cwd=cwd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace", **kwargs)

    def pump(stream, cb) -> None:
        for line in stream:
            cb(line.rstrip())

    threads = [threading.Thread(target=pump, args=(proc.stdout, ctx.log), daemon=True),
               threading.Thread(target=pump, args=(proc.stderr, ctx.err), daemon=True)]
    for t in threads:
        t.start()
    while proc.poll() is None:
        if ctx.cancelled():
            proc.terminate()
            raise Cancelled()
        time.sleep(0.2)
    for t in threads:
        t.join(timeout=2)
    if proc.returncode != 0:
        raise RuntimeError(f"Local command failed with exit code {proc.returncode}")


def _upload_step(title: str, local: str, remote: str, contents_only: bool, excludes: set[str] | None = None) -> Step:
    def run(ctx: StepContext) -> None:
        up, skipped = upload_path(ctx.session, local, remote, progress=ctx.progress, log=ctx.log,
                                  cancel=ctx.cancel_event, contents_only=contents_only, excludes=excludes)
        ctx.log(f"Upload finished: {up} file(s) transferred, {skipped} unchanged.")

    return Step(title, func=run)


def _write_remote(title: str, path: str, content: str) -> Step:
    def run(ctx: StepContext) -> None:
        ctx.session.write_text(path, content)
        ctx.log(f"wrote {path}")

    return Step(title, func=run)


# ------------------------------------------------------------- building --
def _nginx_steps(profile: DeploymentProfile, content: str) -> list[Step]:
    name = nginx_conf.site_filename(profile.domain or slug(profile.name))
    avail = f"{nginx_conf.SITES_AVAILABLE}/{name}"
    enabled = f"{nginx_conf.SITES_ENABLED}/{name}"
    steps = [
        Step("Ensure Nginx is installed", "command -v nginx >/dev/null 2>&1 || apt-get update && "
             "command -v nginx >/dev/null 2>&1 || apt-get install -y nginx", sudo=True),
        _write_remote("Write Nginx server block", avail, content),
        Step("Enable site", f"ln -sf {shlex.quote(avail)} {shlex.quote(enabled)}", sudo=True),
        Step("Test Nginx configuration", "nginx -t", sudo=True),
        Step("Reload Nginx", "systemctl reload nginx || systemctl restart nginx", sudo=True),
    ]
    if profile.options.get("ssl") and profile.domain and profile.options.get("ssl_email"):
        d = profile.domain.strip()
        domains = f"-d {shlex.quote(d)}"
        if d.count(".") == 1:
            domains += f" -d {shlex.quote('www.' + d)}"
        steps.append(Step(
            "Issue Let's Encrypt certificate",
            "apt-get install -y certbot python3-certbot-nginx && "
            f"certbot --nginx {domains} --non-interactive --agree-tos "
            f"-m {shlex.quote(profile.options['ssl_email'])} --redirect",
            sudo=True, ignore_error=True))
    return steps


def _ensure_node() -> Step:
    return Step("Ensure Node.js & PM2",
                "command -v node >/dev/null 2>&1 || { apt-get update && apt-get install -y curl ca-certificates && "
                f"{NODE_INSTALL}; }}; command -v pm2 >/dev/null 2>&1 || npm install -g pm2; node -v; pm2 -v",
                sudo=True)


def _ensure_python() -> Step:
    return Step("Ensure Python toolchain",
                "apt-get update && apt-get install -y python3 python3-pip python3-venv", sudo=True)


def _sync_steps(profile: DeploymentProfile, rd: str, user: str, contents_only: bool,
                local_override: str | None = None) -> list[Step]:
    steps = [Step("Prepare remote directory",
                  f"mkdir -p {shlex.quote(rd)} && chown -R {shlex.quote(user + ':')} {shlex.quote(rd)}", sudo=True)]
    if profile.method == "SFTP Upload":
        steps.append(_upload_step("Upload project files via SFTP", local_override or profile.local_dir, rd,
                                  contents_only=contents_only or bool(local_override)))
    else:
        url = profile.options.get("git_url", "")
        branch = profile.options.get("git_branch") or "main"
        q_rd, q_url, q_br = (shlex.quote(x) for x in (rd, url, branch))
        steps.append(Step("Sync Git repository",
                          f"if [ -d {q_rd}/.git ]; then cd {q_rd} && git fetch --all --prune && "
                          f"git checkout {q_br} && git reset --hard {shlex.quote('origin/' + branch)}; "
                          f"else git clone --branch {q_br} {q_url} {q_rd}; fi"))
        steps.insert(1, Step("Ensure Git", "command -v git >/dev/null 2>&1 || apt-get install -y git", sudo=True))
    return steps


def _detect_build_dir(local: str, preferred: str) -> str | None:
    for name in ([preferred] if preferred else []) + ["dist", "build", "out"]:
        path = os.path.join(local, name)
        if os.path.isdir(path):
            return path
    return None


def build_steps(profile: DeploymentProfile, server: Server) -> list[Step]:
    """Create the ordered list of steps for a deployment profile."""
    rd = posixpath.normpath(profile.remote_dir.strip())
    q_rd = shlex.quote(rd)
    opts = profile.options
    user = server.username
    t = profile.app_type
    name = slug(profile.name)
    port = int(opts.get("port") or 3000)
    steps: list[Step] = []

    # ------------------------------------------------------ static / React --
    if t in ("Static Website", "React"):
        if t == "React" and profile.method == "SFTP Upload":
            build_cmd = opts.get("build_command") or DEFAULT_BUILD
            if opts.get("build_local", True):
                steps.append(Step("Build React app locally", func=lambda ctx: _run_local(ctx, build_cmd, profile.local_dir)))
            holder: dict[str, str] = {}

            def locate(ctx: StepContext) -> None:
                found = _detect_build_dir(profile.local_dir, opts.get("build_dir", ""))
                if not found:
                    raise RuntimeError("Build output folder (dist/build/out) not found in the project.")
                holder["dir"] = found
                ctx.log(f"Build output: {found}")

            def upload(ctx: StepContext) -> None:
                up, sk = upload_path(ctx.session, holder["dir"], rd, progress=ctx.progress, log=ctx.log,
                                     cancel=ctx.cancel_event, contents_only=True, excludes=set())
                ctx.log(f"Upload finished: {up} file(s) transferred, {sk} unchanged.")

            steps.append(Step("Locate build output", func=locate))
            steps.append(Step("Prepare remote directory",
                              f"mkdir -p {q_rd} && chown -R {shlex.quote(user + ':')} {q_rd}", sudo=True))
            steps.append(Step("Upload build output via SFTP", func=upload))
            web_root = rd
        elif t == "React":  # Git: build on the server
            steps += _sync_steps(profile, rd, user, True)
            steps.append(_ensure_node())
            build_cmd = opts.get("build_command") or DEFAULT_BUILD
            steps.append(Step("Build React app on server", f"cd {q_rd} && {build_cmd}"))
            bd = opts.get("build_dir") or "dist"
            web_root = f"{rd}/{bd}"
        else:
            steps += _sync_steps(profile, rd, user, True)
            web_root = rd
        steps.append(Step("Set read permissions", f"chmod -R a+rX {q_rd}", sudo=True))
        steps += _nginx_steps(profile, nginx_conf.static_block(profile.domain, web_root, spa=(t == "React")))

    # ----------------------------------------------------------- Node.js --
    elif t == "Node.js":
        steps += _sync_steps(profile, rd, user, True)
        steps.append(_ensure_node())
        steps.append(Step("Install dependencies", f"cd {q_rd} && npm install --omit=dev"))
        if opts.get("build_command"):
            steps.append(Step("Build application", f"cd {q_rd} && {opts['build_command']}"))
        start = opts.get("start_command") or "npm start"
        steps.append(Step("Start application with PM2",
                          f"cd {q_rd} && pm2 delete {shlex.quote(name)} >/dev/null 2>&1 || true; "
                          f"PORT={port} pm2 start {shlex.quote(start)} --name {shlex.quote(name)} && pm2 save"))
        steps.append(Step("Enable PM2 on boot",
                          f"pm2 startup systemd -u {shlex.quote(user)} --hp \"$(eval echo ~{shlex.quote(user)})\" "
                          ">/dev/null 2>&1 || true", sudo=True, ignore_error=True))
        steps.append(Step("Check application", f"sleep 2; pm2 describe {shlex.quote(name)} | grep -E 'status|restarts' || true"))
        steps += _nginx_steps(profile, nginx_conf.proxy_block(profile.domain, port))

    # --------------------------------------------- Python / Django / Flask --
    else:
        steps += _sync_steps(profile, rd, user, True)
        steps.append(_ensure_python())
        steps.append(Step("Create virtual environment & install dependencies",
                          f"cd {q_rd} && [ -d venv ] || python3 -m venv venv; "
                          "./venv/bin/pip install --upgrade pip && "
                          "{ [ -f requirements.txt ] && ./venv/bin/pip install -r requirements.txt || "
                          "echo 'No requirements.txt found - skipping'; }"
                          + ("" if t == "Python" else " && ./venv/bin/pip install gunicorn")))
        svc = f"uvm-{name}"
        alias = None
        if t == "Django":
            steps.append(Step("Run database migrations", f"cd {q_rd} && ./venv/bin/python manage.py migrate --noinput",
                              ignore_error=True))
            steps.append(Step("Collect static files",
                              f"cd {q_rd} && ./venv/bin/python manage.py collectstatic --noinput", ignore_error=True))
            alias = ("/static/", f"{rd}/staticfiles/")

        def unit(ctx: StepContext) -> None:
            if t == "Python":
                cmd = opts.get("start_command") or "./venv/bin/python app.py"
            else:
                entry = opts.get("entry") or ("app:app" if t == "Flask" else "")
                if not entry:  # Django: discover <project>.wsgi
                    res = ctx.session.run(f"find {q_rd} -maxdepth 2 -name wsgi.py -not -path '*/venv/*' | head -1")
                    path = res.stdout.strip()
                    if not path:
                        raise RuntimeError("Could not find wsgi.py – set the WSGI entry (e.g. mysite.wsgi:application).")
                    entry = f"{posixpath.basename(posixpath.dirname(path))}.wsgi:application"
                    ctx.log(f"Detected WSGI entry: {entry}")
                cmd = f"./venv/bin/gunicorn --workers 3 --bind 127.0.0.1:{port} {entry}"
            exec_line = "/bin/bash -c " + shlex.quote("exec " + cmd)
            exec_line = exec_line.replace("%", "%%").replace("$", "$$")
            content = (f"[Unit]\nDescription={profile.name} ({t}) - managed by Ubuntu VPS Manager\n"
                       f"After=network.target\n\n[Service]\nUser={user}\nWorkingDirectory={rd}\n"
                       f"Environment=PORT={port}\nEnvironment=PYTHONUNBUFFERED=1\n"
                       f"ExecStart={exec_line}\nRestart=always\nRestartSec=3\n\n[Install]\nWantedBy=multi-user.target\n")
            ctx.session.write_text(f"/etc/systemd/system/{svc}.service", content)
            ctx.log(f"wrote /etc/systemd/system/{svc}.service")

        steps.append(Step("Create systemd service", func=unit))
        steps.append(Step("Start service",
                          f"systemctl daemon-reload && systemctl enable {svc} && systemctl restart {svc}", sudo=True))
        steps.append(Step("Check service", f"sleep 3; systemctl is-active --quiet {svc} || "
                          f"{{ journalctl -u {svc} -n 40 --no-pager; echo 'Service failed to start' >&2; exit 1; }}; "
                          f"echo '{svc} is active'", sudo=True))
        steps += _nginx_steps(profile, nginx_conf.proxy_block(profile.domain, port, alias))

    host = profile.domain or server.host
    steps.append(Step("Finish", func=lambda ctx: ctx.log(f"✔ Deployment complete → http://{host}/")))
    return steps


# =========================================================================== #
# Mod UPDATE: segerak kod terkini & mulakan semula aplikasi sahaja.
# TIDAK menyentuh Nginx, SSL/certbot, unit systemd, PM2 startup atau pemasangan apt.
# =========================================================================== #
INFRA_LABELS = {
    "name": "Nama profil (menentukan nama PM2/servis)", "server_id": "VPS sasaran", "app_type": "Jenis aplikasi",
    "remote_dir": "Direktori remote", "domain": "Domain", "port": "Port", "start_command": "Start command",
    "entry": "Entry WSGI", "build_dir": "Build dir", "ssl": "SSL", "ssl_email": "E-mel SSL",
}


def infra_snapshot(profile: DeploymentProfile) -> dict:
    """Tetapan yang hanya diterapkan oleh Deploy PENUH (Nginx/SSL/PM2/systemd). Update tidak menerapkannya."""
    o, t = profile.options, profile.app_type
    snap: dict = {"name": slug(profile.name), "server_id": profile.server_id, "app_type": t,
                  "remote_dir": posixpath.normpath(profile.remote_dir.strip() or "/"),
                  "domain": profile.domain.strip().lower(), "ssl": bool(o.get("ssl")),
                  "ssl_email": (o.get("ssl_email") or "").strip()}
    if t in ("Node.js", "Python", "Django", "Flask"):
        snap.update(port=int(o.get("port") or 0), start_command=(o.get("start_command") or "").strip(),
                    entry=(o.get("entry") or "").strip())
    else:
        snap["build_dir"] = (o.get("build_dir") or "").strip()  # menentukan root Nginx untuk React (Git)
    return snap


def infra_changes(profile: DeploymentProfile, baseline: dict) -> list[str]:
    """Senarai perubahan konfigurasi infrastruktur berbanding semasa Deploy penuh terakhir."""
    cur = infra_snapshot(profile)
    out = []
    for k in sorted(set(cur) | set(baseline)):
        if cur.get(k) != baseline.get(k):
            out.append(f"{INFRA_LABELS.get(k, k)}: {baseline.get(k, '—')!s} → {cur.get(k, '—')!s}")
    return out


def _update_guard(profile: DeploymentProfile, rd: str, name: str) -> Step:
    """Pastikan aplikasi benar-benar sudah ada di server sebelum menyentuh apa-apa."""
    t, q_rd = profile.app_type, shlex.quote(rd)
    checks = [f"[ -d {q_rd} ]"]
    if t == "Node.js":
        checks.append(f"command -v pm2 >/dev/null 2>&1 && pm2 describe {shlex.quote(name)} >/dev/null 2>&1")
    elif t in ("Python", "Django", "Flask"):
        checks.append(f"systemctl cat uvm-{name} >/dev/null 2>&1")
    else:
        site = f"{nginx_conf.SITES_AVAILABLE}/{nginx_conf.site_filename(profile.domain or name)}"
        checks.append(f"[ -f {shlex.quote(site)} ]")
    msg = "Aplikasi belum ada di server (atau telah dibuang). Jalankan Deploy penuh dahulu (klik kanan profil)."
    return Step("Semak aplikasi di server", " && ".join(checks) + f" || {{ echo {shlex.quote(msg)} >&2; exit 1; }}")


def _update_sync(profile: DeploymentProfile, rd: str) -> list[Step]:
    """Segerak kod sahaja (tanpa mkdir/chown rekursif, tanpa apt)."""
    if profile.method == "SFTP Upload":
        return [_upload_step("Upload project files via SFTP", profile.local_dir, rd, contents_only=True)]
    url = profile.options.get("git_url", "")
    branch = profile.options.get("git_branch") or "main"
    q_rd, q_url, q_br = (shlex.quote(x) for x in (rd, url, branch))
    return [Step("Sync Git repository",
                 f"if [ -d {q_rd}/.git ]; then cd {q_rd} && git fetch --all --prune && "
                 f"git checkout {q_br} && git reset --hard {shlex.quote('origin/' + branch)}; "
                 f"else git clone --branch {q_br} {q_url} {q_rd}; fi")]


def build_update_steps(profile: DeploymentProfile, server: Server) -> list[Step]:
    """Langkah untuk mengemas kini aplikasi yang SUDAH di-deploy supaya server ikut kod terkini."""
    rd = posixpath.normpath(profile.remote_dir.strip())
    q_rd = shlex.quote(rd)
    opts, t = profile.options, profile.app_type
    name = slug(profile.name)
    sftp = profile.method == "SFTP Upload"
    steps: list[Step] = [_update_guard(profile, rd, name)]

    if t in ("Static Website", "React"):
        build_cmd = opts.get("build_command") or DEFAULT_BUILD
        if t == "React" and sftp:
            if opts.get("build_local", True):
                steps.append(Step("Build React app locally", func=lambda ctx: _run_local(ctx, build_cmd, profile.local_dir)))
            holder: dict[str, str] = {}

            def locate(ctx: StepContext) -> None:
                found = _detect_build_dir(profile.local_dir, opts.get("build_dir", ""))
                if not found:
                    raise RuntimeError("Build output folder (dist/build/out) not found in the project.")
                holder["dir"] = found
                ctx.log(f"Build output: {found}")

            def upload(ctx: StepContext) -> None:
                up, sk = upload_path(ctx.session, holder["dir"], rd, progress=ctx.progress, log=ctx.log,
                                     cancel=ctx.cancel_event, contents_only=True, excludes=set())
                ctx.log(f"Upload finished: {up} file(s) transferred, {sk} unchanged.")

            steps += [Step("Locate build output", func=locate), Step("Upload build output via SFTP", func=upload)]
        else:
            steps += _update_sync(profile, rd)
            if t == "React":
                steps.append(Step("Build React app on server", f"cd {q_rd} && {build_cmd}"))
        steps.append(Step("Set read permissions", f"chmod -R a+rX {q_rd}", sudo=True))

    elif t == "Node.js":
        steps += _update_sync(profile, rd)
        steps.append(Step("Install dependencies", f"cd {q_rd} && npm install --omit=dev"))
        if opts.get("build_command"):
            steps.append(Step("Build application", f"cd {q_rd} && {opts['build_command']}"))
        q_name = shlex.quote(name)
        # reload/restart (bukan delete + start): PORT dan tetapan PM2 sedia ada kekal
        steps.append(Step("Reload application (PM2)", f"pm2 reload {q_name} || pm2 restart {q_name}"))
        steps.append(Step("Save PM2 process list", "pm2 save", ignore_error=True))
        steps.append(Step("Check application", f"sleep 2; pm2 describe {q_name} | grep -E 'status|restarts' || true"))

    else:  # Python / Django / Flask
        steps += _update_sync(profile, rd)
        steps.append(Step("Update dependencies",
                          f"cd {q_rd} || exit 1; [ -d venv ] || python3 -m venv venv; "
                          "if [ -f requirements.txt ]; then ./venv/bin/pip install -r requirements.txt; "
                          "else echo 'No requirements.txt found - skipping'; fi"))
        if t == "Django":  # migrasi gagal = berhenti SEBELUM restart, supaya versi lama terus berjalan
            steps.append(Step("Run database migrations", f"cd {q_rd} && ./venv/bin/python manage.py migrate --noinput"))
            steps.append(Step("Collect static files",
                              f"cd {q_rd} && ./venv/bin/python manage.py collectstatic --noinput", ignore_error=True))
        svc = f"uvm-{name}"
        steps.append(Step("Restart service", f"systemctl restart {svc}", sudo=True))
        steps.append(Step("Check service", f"sleep 3; systemctl is-active --quiet {svc} || "
                          f"{{ journalctl -u {svc} -n 40 --no-pager; echo 'Service failed to start' >&2; exit 1; }}; "
                          f"echo '{svc} is active'", sudo=True))

    scheme = "https" if opts.get("ssl") and profile.domain else "http"
    host = profile.domain or server.host
    steps.append(Step("Finish", func=lambda ctx: ctx.log(f"✔ Update selesai → {scheme}://{host}/")))
    return steps
