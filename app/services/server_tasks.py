"""Predefined Ubuntu administration operations (no typing required).

Operasi yang boleh dipasang (``check`` + ``uninstall_steps``) dipaparkan di Dashboard sebagai satu butang
yang bertukar antara "Install X" dan "Uninstall X" mengikut status sebenar pada pelayan. Operasi yang
memerlukan maklumat daripada pengguna mempunyai ``fields`` + ``build`` (dialog input dipaparkan dahulu).
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from typing import Callable

from ..workers import Step

APT_OPTS = '-o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold"'

NODE_INSTALL = ("curl -fsSL https://deb.nodesource.com/setup_lts.x | bash - && "
                "apt-get install -y nodejs")


@dataclass(frozen=True)
class Field:
    """Satu medan input untuk operasi yang memerlukan maklumat."""
    key: str
    label: str
    placeholder: str = ""
    hint: str = ""
    required: bool = True
    validate: Callable[[str], str] | None = None  # pulangkan "" jika sah, atau mesej ralat


@dataclass(frozen=True)
class Operation:
    key: str
    label: str
    description: str
    steps: tuple[Step, ...]
    critical: bool = False
    confirm: str = ""
    disconnects: bool = False  # session will be lost afterwards
    # --- pasang / buang -------------------------------------------------------------------
    check: str = ""                    # arahan shell: keluar 0 jika sudah dipasang
    uninstall_label: str = ""
    uninstall_description: str = ""
    uninstall_steps: tuple[Step, ...] = ()
    uninstall_confirm: str = ""
    # --- input ----------------------------------------------------------------------------
    fields: tuple[Field, ...] = ()
    build: Callable[[dict[str, str]], tuple[Step, ...]] | None = None
    prompt: str = ""                   # teks pengenalan dalam dialog input
    prompt_ok: str = "Teruskan"
    requires: str = ""                 # kunci operasi lain yang mesti sudah dipasang

    @property
    def installable(self) -> bool:
        return bool(self.check and self.uninstall_steps)


def _s(title: str, cmd: str, **kw) -> Step:
    return Step(title, cmd, sudo=True, **kw)


def _remove_pkgs(*patterns: str) -> str:
    """Buang hanya pakej yang BENAR-BENAR terpasang (apt ralat jika nama pakej tiada).

    ``remove`` (bukan ``purge``) dengan sengaja: fail konfigurasi dan data (/etc/nginx, /var/lib/postgresql,
    /var/lib/docker, /etc/letsencrypt) dikekalkan supaya pemasangan semula tidak kehilangan apa-apa.
    """
    pats = " ".join(shlex.quote(p) for p in patterns)
    return ("pkgs=$(dpkg-query -W -f='${Package} ${Status}\\n' " + pats + " 2>/dev/null"
            " | awk '/install ok installed/{print $1}'); "
            'if [ -n "$pkgs" ]; then apt-get remove -y $pkgs; else echo "Tiada pakej untuk dibuang."; fi')


def _gone(cmd: str, name: str) -> Step:
    return Step("Semak", f"command -v {cmd} >/dev/null 2>&1 && echo '{cmd} masih ada di PATH' "
                         f"|| echo '{name} telah dibuang'", ignore_error=True)


# --------------------------------------------------------------------------- #
# Sijil SSL (certbot): input dari pengguna
# --------------------------------------------------------------------------- #
_DOMAIN = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$")
_EMAIL = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$")


def parse_domains(text: str) -> list[str]:
    parts = [p for p in re.split(r"[,\s]+", text.strip()) if p]
    if not parts:
        raise ValueError("Masukkan sekurang-kurangnya satu domain.")
    if len(parts) > 10:
        raise ValueError("Maksimum 10 domain bagi satu sijil.")
    out: list[str] = []
    for d in parts:
        if not _DOMAIN.match(d):
            raise ValueError(f"Domain tidak sah: {d}  (wildcard '*.' tidak disokong di sini)")
        if d.lower() not in out:
            out.append(d.lower())
    return out


def _validate_domains(text: str) -> str:
    try:
        parse_domains(text)
        return ""
    except ValueError as exc:
        return str(exc)


def _validate_email(text: str) -> str:
    return "" if _EMAIL.match(text.strip()) else "Alamat e-mel tidak sah."


def _cert_steps(values: dict[str, str]) -> tuple[Step, ...]:
    domains = parse_domains(values["domains"])  # sahkan semula di sini; setiap nilai di-quote untuk shell
    dflags = " ".join(f"-d {shlex.quote(d)}" for d in domains)
    email = values.get("email", "").strip()
    if email and _validate_email(email):
        raise ValueError("Alamat e-mel tidak sah.")
    reg = f"-m {shlex.quote(email)}" if email else "--register-unsafely-without-email"
    return (
        _s("Semak Nginx & plugin certbot",
           "command -v nginx >/dev/null 2>&1 || { echo 'Nginx belum dipasang. Pasang Nginx dahulu.' >&2; exit 1; }; "
           "apt-get update && apt-get install -y python3-certbot-nginx"),
        _s("Dapatkan & pasang sijil SSL",
           f"certbot --nginx {dflags} {reg} --agree-tos --no-eff-email --redirect --non-interactive"),
        _s("Uji pembaharuan automatik (dry-run)", "certbot renew --dry-run", ignore_error=True),
    )


OPERATIONS: list[Operation] = [
    Operation("update", "Update Ubuntu", "Refresh package lists (apt update)",
              (_s("Refresh package lists", "apt-get update"),)),
    Operation("upgrade", "Upgrade Packages", "Install available package upgrades",
              (_s("Refresh package lists", "apt-get update"),
               _s("Upgrade packages", f"apt-get upgrade -y {APT_OPTS}")),
              critical=True,
              confirm="Upgrade all installed packages? This can take several minutes and may restart services."),
    Operation("git", "Install Git", "Install the Git version control system",
              (_s("Install Git", "apt-get update && apt-get install -y git"),
               Step("Verify", "git --version")),
              check="command -v git",
              uninstall_label="Uninstall Git", uninstall_description="Buang Git daripada pelayan",
              uninstall_steps=(_s("Buang Git", _remove_pkgs("git")), _gone("git", "Git")),
              uninstall_confirm="Buang Git daripada pelayan? Repositori anda tidak dipadam, tetapi arahan git "
                                "(termasuk deploy 'Git Pull') tidak akan berfungsi sehingga dipasang semula."),
    Operation("python", "Install Python", "Python 3, pip and venv",
              (_s("Install Python", "apt-get update && apt-get install -y python3 python3-pip python3-venv"),
               Step("Verify", "python3 --version && pip3 --version")),
              check="command -v pip3",
              uninstall_label="Uninstall Python", uninstall_description="Buang pip dan venv (Python 3 sistem dikekalkan)",
              uninstall_steps=(_s("Buang pip & venv", _remove_pkgs("python3-pip", "python3-venv")),
                               _gone("pip3", "pip")),
              uninstall_confirm="Hanya pip dan venv akan dibuang. Python 3 itu sendiri TIDAK dibuang kerana "
                                "Ubuntu bergantung padanya. Persekitaran virtual sedia ada mungkin tidak berfungsi. Teruskan?"),
    Operation("node", "Install Node.js", "Node.js LTS from NodeSource",
              (_s("Install Node.js LTS", "apt-get update && apt-get install -y curl ca-certificates && " + NODE_INSTALL),
               Step("Verify", "node -v && npm -v")),
              check="command -v node",
              uninstall_label="Uninstall Node.js", uninstall_description="Buang Node.js dan repositori NodeSource",
              uninstall_steps=(_s("Buang Node.js", _remove_pkgs("nodejs")),
                               _s("Buang repositori NodeSource",
                                  "rm -f /etc/apt/sources.list.d/nodesource.list /etc/apt/sources.list.d/nodesource.sources "
                                  "/etc/apt/keyrings/nodesource.gpg /usr/share/keyrings/nodesource.gpg", ignore_error=True),
                               _gone("node", "Node.js")),
              uninstall_confirm="Buang Node.js? PM2 dan semua aplikasi Node.js (termasuk yang diurus PM2) akan "
                                "berhenti berfungsi. Teruskan?"),
    Operation("nginx", "Install Nginx", "Nginx web server (enabled at boot)",
              (_s("Install Nginx", "apt-get update && apt-get install -y nginx"),
               _s("Enable & start Nginx", "systemctl enable --now nginx"),
               Step("Verify", "nginx -v 2>&1")),
              check="command -v nginx",
              uninstall_label="Uninstall Nginx", uninstall_description="Hentikan dan buang Nginx (konfigurasi dikekalkan)",
              uninstall_steps=(_s("Hentikan Nginx", "systemctl stop nginx || true", ignore_error=True),
                               _s("Buang Nginx", _remove_pkgs("nginx", "nginx-*", "libnginx-mod-*")),
                               _gone("nginx", "Nginx")),
              uninstall_confirm="Hentikan dan buang Nginx? SEMUA laman web yang dilayan Nginx akan luput dari "
                                "talian. Fail konfigurasi di /etc/nginx dikekalkan. Teruskan?"),
    Operation("pm2", "Install PM2", "Node process manager (requires Node.js)",
              (_s("Check Node.js", "command -v npm >/dev/null || { echo 'npm not found - install Node.js first' >&2; exit 1; }"),
               _s("Install PM2", "npm install -g pm2"),
               Step("Verify", "pm2 -v")),
              check="command -v pm2",
              uninstall_label="Uninstall PM2", uninstall_description="Hentikan semua proses PM2 dan buang PM2",
              uninstall_steps=(_s("Hentikan semua proses PM2", "pm2 kill || true", ignore_error=True),
                               _s("Buang PM2", "if command -v npm >/dev/null 2>&1; then npm uninstall -g pm2; "
                                               "else echo 'npm tiada - PM2 perlu dibuang secara manual' >&2; exit 1; fi"),
                               _gone("pm2", "PM2")),
              uninstall_confirm="Buang PM2? SEMUA aplikasi yang diurus PM2 akan dihentikan. Jika anda pernah "
                                "menjalankan 'pm2 startup', perkhidmatan systemd pm2-* perlu dibuang secara manual."),
    Operation("docker", "Install Docker", "Docker Engine via the official script",
              (_s("Install prerequisites", "apt-get update && apt-get install -y curl ca-certificates"),
               _s("Install Docker Engine", "curl -fsSL https://get.docker.com | sh"),
               _s("Enable Docker", "systemctl enable --now docker"),
               _s("Add user to docker group",
                  '[ -n "$SUDO_USER" ] && usermod -aG docker "$SUDO_USER" || true', ignore_error=True),
               Step("Verify", "docker --version", ignore_error=True)),
              check="command -v docker",
              uninstall_label="Uninstall Docker", uninstall_description="Hentikan semua kontena dan buang Docker Engine",
              uninstall_steps=(_s("Hentikan Docker", "systemctl stop docker.socket docker containerd || true", ignore_error=True),
                               _s("Buang Docker Engine",
                                  _remove_pkgs("docker-ce", "docker-ce-cli", "containerd.io", "docker-buildx-plugin",
                                               "docker-compose-plugin", "docker-ce-rootless-extras", "docker.io")),
                               _gone("docker", "Docker")),
              uninstall_confirm="Hentikan dan buang Docker? SEMUA kontena akan dihentikan. Imej, volume dan rangkaian "
                                "di /var/lib/docker TIDAK dipadam. Teruskan?"),
    Operation("postgresql", "Install PostgreSQL",
              "Pelayan pangkalan data PostgreSQL daripada repositori Ubuntu (aktif semasa boot, dengar pada localhost sahaja)",
              (_s("Pasang PostgreSQL", f"apt-get update && apt-get install -y {APT_OPTS} postgresql postgresql-contrib"),
               _s("Aktif & mulakan PostgreSQL", "systemctl enable --now postgresql"),
               _s("Semak versi & kluster", 'pg_lsclusters && runuser -u postgres -- psql -tAc "SELECT version();"'),
               _s("Semak alamat dengar (listen_addresses)",
                  'runuser -u postgres -- psql -tAc "SHOW listen_addresses;"', ignore_error=True)),
              check="dpkg-query -W -f='${Status}' postgresql 2>/dev/null | grep -q 'install ok installed'",
              uninstall_label="Uninstall PostgreSQL", uninstall_description="Hentikan dan buang PostgreSQL (data dikekalkan)",
              uninstall_steps=(_s("Hentikan PostgreSQL", "systemctl stop postgresql || true", ignore_error=True),
                               _s("Buang PostgreSQL", _remove_pkgs("postgresql*")),
                               Step("Semak", "dpkg-query -W -f='${Status}' postgresql 2>/dev/null | grep -q 'install ok installed' "
                                             "&& echo 'PostgreSQL masih terpasang' || echo 'PostgreSQL telah dibuang'",
                                    ignore_error=True)),
              uninstall_confirm="Hentikan dan buang PostgreSQL? Aplikasi yang bergantung pada pangkalan data ini akan "
                                "terputus. Data pangkalan data TIDAK dipadam (kekal di /var/lib/postgresql). Teruskan?"),
    Operation("certbot", "Install Certbot",
              "Certbot (Let's Encrypt) untuk sijil SSL percuma. Pembaharuan automatik diaktifkan",
              (_s("Pasang Certbot", "apt-get update && apt-get install -y certbot"),
               _s("Aktifkan pembaharuan automatik", "systemctl enable --now certbot.timer || true", ignore_error=True),
               Step("Semak versi", "certbot --version 2>&1")),
              check="command -v certbot",
              uninstall_label="Uninstall Certbot", uninstall_description="Buang Certbot (sijil sedia ada dikekalkan)",
              uninstall_steps=(_s("Hentikan pembaharuan automatik", "systemctl disable --now certbot.timer || true", ignore_error=True),
                               _s("Buang Certbot (snap, jika ada)",
                                  "if command -v snap >/dev/null 2>&1 && snap list certbot >/dev/null 2>&1; "
                                  "then snap remove certbot; fi", ignore_error=True),
                               _s("Buang Certbot", _remove_pkgs("certbot", "python3-certbot*")),
                               _gone("certbot", "Certbot")),
              uninstall_confirm="Buang Certbot? Sijil sedia ada di /etc/letsencrypt TIDAK dipadam, tetapi pembaharuan "
                                "automatik berhenti dan sijil akan luput dalam masa 90 hari jika tidak diperbaharui. Teruskan?"),
    Operation("certbot_cert", "Get SSL Certificate",
              "Dapatkan & pasang sijil SSL percuma untuk laman Nginx anda (perlukan Certbot dan Nginx)",
              (),
              fields=(Field("domains", "Domain", "contoh.com, www.contoh.com",
                            "Pisahkan dengan koma. Rekod DNS (A) setiap domain mesti sudah menunjuk ke VPS ini "
                            "dan port 80 mesti boleh dicapai.", True, _validate_domains),
                      Field("email", "E-mel (pilihan)", "anda@contoh.com",
                            "Disyorkan: Let's Encrypt menghantar notis jika sijil hampir luput.", False, _validate_email)),
              build=_cert_steps, requires="certbot", prompt_ok="Dapatkan Sijil",
              prompt="Sijil dipasang pada konfigurasi Nginx yang sepadan dan trafik HTTP dialihkan ke HTTPS."),
    Operation("restart", "Restart VPS", "Graceful restart scheduled in one minute",
              (_s("Schedule restart (1 min)", "shutdown -r +1 'Restart requested by Ubuntu VPS Manager'"),),
              critical=True, disconnects=True,
              confirm="The server will RESTART in about one minute and the SSH connection will drop. Continue?"),
    Operation("reboot", "Reboot VPS", "Immediate reboot",
              (_s("Reboot now", "(sleep 2; systemctl reboot) >/dev/null 2>&1 &", ignore_error=True),),
              critical=True, disconnects=True,
              confirm="The server will REBOOT IMMEDIATELY. Running applications will be interrupted. Continue?"),
    Operation("shutdown", "Shutdown VPS", "Power off the server",
              (_s("Power off", "(sleep 2; systemctl poweroff) >/dev/null 2>&1 &", ignore_error=True),),
              critical=True, disconnects=True,
              confirm="The server will POWER OFF. You may need your hosting panel to start it again. Continue?"),
    Operation("cancel", "Cancel Scheduled Shutdown", "Cancel a pending restart/shutdown",
              (_s("Cancel pending shutdown", "shutdown -c || true", ignore_error=True),)),
]

OPERATIONS_BY_KEY = {o.key: o for o in OPERATIONS}


# --------------------------------------------------------------------------- #
# Pengesanan status pasang (satu sambungan SSH untuk semua alat)
# --------------------------------------------------------------------------- #
def detect_script() -> str:
    return "\n".join(f'( {op.check} ) >/dev/null 2>&1 && echo "uvm:{op.key}=1" || echo "uvm:{op.key}=0"'
                     for op in OPERATIONS if op.check)


def parse_detect(output: str) -> dict[str, bool]:
    return {m.group(1): m.group(2) == "1"
            for m in re.finditer(r"^uvm:([a-z0-9_]+)=([01])\s*$", output, re.M)}


def detect_installed(session) -> dict[str, bool]:
    """Jalankan di thread latar. ``session`` ialah SSHSession yang aktif."""
    return parse_detect(session.run(detect_script(), timeout=25).stdout)
