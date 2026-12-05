"""Credential storage (OS keyring) and output redaction.

Passwords / passphrases are NEVER written to SQLite or to any log. They live in
the operating system keyring (Windows Credential Manager, macOS Keychain,
Secret Service / KWallet on Linux) under the service name ``UbuntuVPSManager``.
"""
from __future__ import annotations

import re
import threading

import keyring
from keyring.errors import KeyringError, PasswordDeleteError

from .config import KEYRING_SERVICE

KIND_PASSWORD = "password"      # SSH password
KIND_SUDO = "sudo"              # sudo password
KIND_PASSPHRASE = "passphrase"  # private key passphrase
ALL_KINDS = (KIND_PASSWORD, KIND_SUDO, KIND_PASSPHRASE)


def _entry(server_id: int, kind: str) -> str:
    return f"server:{server_id}:{kind}"


def keyring_available() -> bool:
    try:
        backend = keyring.get_keyring()
        return getattr(backend, "priority", 1) > 0
    except Exception:  # pragma: no cover - defensive
        return False


def save_secret(server_id: int, kind: str, value: str | None) -> None:
    if not value:
        delete_secret(server_id, kind)
        return
    try:
        keyring.set_password(KEYRING_SERVICE, _entry(server_id, kind), value)
    except KeyringError as exc:
        raise RuntimeError(
            "Could not store the credential in the OS keyring. "
            "Install/unlock a keyring backend or disable 'Remember credentials'."
        ) from exc


def get_secret(server_id: int, kind: str) -> str | None:
    try:
        return keyring.get_password(KEYRING_SERVICE, _entry(server_id, kind))
    except KeyringError:
        return None


def delete_secret(server_id: int, kind: str) -> None:
    try:
        keyring.delete_password(KEYRING_SERVICE, _entry(server_id, kind))
    except (PasswordDeleteError, KeyringError):
        pass


def delete_all_secrets(server_id: int) -> None:
    for kind in ALL_KINDS:
        delete_secret(server_id, kind)


def has_saved_credentials(server_id: int) -> bool:
    return any(get_secret(server_id, k) for k in ALL_KINDS)


# --------------------------------------------------------------------------- #
# Redaction
# --------------------------------------------------------------------------- #
_MASK = "********"
_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S
)
_KV_RE = re.compile(r"(?i)\b(password|passwd|passphrase|secret|api[_-]?key|token)(\s*[=:]\s*)(\S+)")


class _Redactor:
    def __init__(self) -> None:
        self._secrets: set[str] = set()
        self._lock = threading.Lock()

    def register(self, *values: str | None) -> None:
        with self._lock:
            for v in values:
                if v:
                    self._secrets.add(v)

    def redact(self, text: str) -> str:
        if not text:
            return text
        with self._lock:
            secrets = sorted(self._secrets, key=len, reverse=True)
        for s in secrets:
            text = text.replace(s, _MASK)
        text = _PRIVATE_KEY_RE.sub("[PRIVATE KEY REDACTED]", text)
        text = _KV_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{_MASK}", text)
        return text


redactor = _Redactor()


def redact(text: str) -> str:
    return redactor.redact(text)
