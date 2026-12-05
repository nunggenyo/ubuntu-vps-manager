"""Application-wide constants and filesystem locations."""
from __future__ import annotations

from pathlib import Path

APP_NAME = "Ubuntu VPS Manager"
APP_VERSION = "1.0.0"

# Service name used for every entry stored in the OS keyring.
KEYRING_SERVICE = "UbuntuVPSManager"

DATA_DIR = Path.home() / ".ubuntu_vps_manager"
DB_PATH = DATA_DIR / "vps_manager.db"
KNOWN_HOSTS = DATA_DIR / "known_hosts"

APP_TYPES = ["React", "Node.js", "Python", "Django", "Flask", "Static Website"]
DEPLOY_METHODS = ["SFTP Upload", "Git Pull (on server)"]


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        DATA_DIR.chmod(0o700)
    except OSError:
        pass
