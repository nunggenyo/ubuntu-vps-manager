from __future__ import annotations

from dataclasses import dataclass, field

AUTH_PASSWORD = "password"
AUTH_KEY = "key"


@dataclass
class Server:
    name: str
    host: str
    username: str
    port: int = 22
    auth_method: str = AUTH_PASSWORD
    key_path: str = ""
    remember: bool = True
    id: int | None = None

    @property
    def label(self) -> str:
        return f"{self.name} ({self.username}@{self.host}:{self.port})"


@dataclass
class Credentials:
    """In-memory only. Never persisted outside the keyring."""
    password: str = ""
    passphrase: str = ""
    sudo_password: str = ""

    def __repr__(self) -> str:  # never leak through repr()/logging
        return "Credentials(<hidden>)"


@dataclass
class DeploymentProfile:
    name: str
    server_id: int | None
    local_dir: str = ""
    remote_dir: str = ""
    domain: str = ""
    app_type: str = "Static Website"
    method: str = "SFTP Upload"
    options: dict = field(default_factory=dict)
    id: int | None = None
