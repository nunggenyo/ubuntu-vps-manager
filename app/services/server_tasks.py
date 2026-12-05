"""Predefined Ubuntu administration operations (no typing required)."""
from __future__ import annotations

from dataclasses import dataclass

from ..workers import Step

APT_OPTS = '-o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold"'

NODE_INSTALL = ("curl -fsSL https://deb.nodesource.com/setup_lts.x | bash - && "
                "apt-get install -y nodejs")


@dataclass(frozen=True)
class Operation:
    key: str
    label: str
    description: str
    steps: tuple[Step, ...]
    critical: bool = False
    confirm: str = ""
    disconnects: bool = False  # session will be lost afterwards


def _s(title: str, cmd: str, **kw) -> Step:
    return Step(title, cmd, sudo=True, **kw)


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
               Step("Verify", "git --version")), ),
    Operation("python", "Install Python", "Python 3, pip and venv",
              (_s("Install Python", "apt-get update && apt-get install -y python3 python3-pip python3-venv"),
               Step("Verify", "python3 --version && pip3 --version"))),
    Operation("node", "Install Node.js", "Node.js LTS from NodeSource",
              (_s("Install Node.js LTS", "apt-get update && apt-get install -y curl ca-certificates && " + NODE_INSTALL),
               Step("Verify", "node -v && npm -v"))),
    Operation("nginx", "Install Nginx", "Nginx web server (enabled at boot)",
              (_s("Install Nginx", "apt-get update && apt-get install -y nginx"),
               _s("Enable & start Nginx", "systemctl enable --now nginx"),
               Step("Verify", "nginx -v 2>&1"))),
    Operation("pm2", "Install PM2", "Node process manager (requires Node.js)",
              (_s("Check Node.js", "command -v npm >/dev/null || { echo 'npm not found - install Node.js first' >&2; exit 1; }"),
               _s("Install PM2", "npm install -g pm2"),
               Step("Verify", "pm2 -v"))),
    Operation("docker", "Install Docker", "Docker Engine via the official script",
              (_s("Install prerequisites", "apt-get update && apt-get install -y curl ca-certificates"),
               _s("Install Docker Engine", "curl -fsSL https://get.docker.com | sh"),
               _s("Enable Docker", "systemctl enable --now docker"),
               _s("Add user to docker group",
                  '[ -n "$SUDO_USER" ] && usermod -aG docker "$SUDO_USER" || true', ignore_error=True),
               Step("Verify", "docker --version", ignore_error=True))),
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
