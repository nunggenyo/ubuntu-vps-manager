"""Paramiko based SSH session wrapper.

* Commands run on their own channel so many can run concurrently.
* sudo passwords are delivered through stdin (``sudo -S``) and never appear in
  the command line, process list or logs.
* Everything that leaves this module is passed through the redactor.
"""
from __future__ import annotations

import codecs
import os
import posixpath
import shlex
import socket
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable

import paramiko

from .config import KNOWN_HOSTS, ensure_dirs
from .models import AUTH_KEY, Credentials, Server
from .security import redact, redactor


class SSHError(Exception):
    """User-presentable SSH failure."""


class NeedPassphrase(SSHError):
    """The private key is encrypted and no passphrase was supplied."""


class Cancelled(Exception):
    """Operation cancelled by the user."""


@dataclass
class CommandResult:
    code: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.code == 0


LineCb = Callable[[str], None]


class SSHSession:
    def __init__(self, server: Server, creds: Credentials) -> None:
        self.server = server
        self.creds = creds
        self.client: paramiko.SSHClient | None = None
        self.connected_at: float | None = None
        redactor.register(creds.password, creds.sudo_password, creds.passphrase)

    # ------------------------------------------------------------ lifecycle --
    def connect(self, timeout: float = 15) -> None:
        ensure_dirs()
        s = self.server
        client = paramiko.SSHClient()
        if KNOWN_HOSTS.exists():
            try:
                client.load_host_keys(str(KNOWN_HOSTS))
            except OSError:
                pass
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())  # trust on first use
        kwargs: dict = dict(hostname=s.host, port=s.port, username=s.username, timeout=timeout,
                            banner_timeout=timeout, auth_timeout=timeout,
                            allow_agent=False, look_for_keys=False)
        if s.auth_method == AUTH_KEY:
            if not s.key_path or not os.path.isfile(s.key_path):
                raise SSHError(f"Private key file not found: {s.key_path or '(not set)'}")
            kwargs["key_filename"] = s.key_path
            if self.creds.passphrase:
                kwargs["passphrase"] = self.creds.passphrase
        else:
            kwargs["password"] = self.creds.password
        try:
            client.connect(**kwargs)
        except paramiko.PasswordRequiredException as exc:
            client.close()
            raise NeedPassphrase("The private key is encrypted – a passphrase is required.") from exc
        except paramiko.AuthenticationException as exc:
            client.close()
            raise SSHError("Authentication failed. Check the username, password or private key.") from exc
        except paramiko.BadHostKeyException as exc:
            client.close()
            raise SSHError("The server's host key has CHANGED. Possible man-in-the-middle attack – "
                           "remove the entry in Settings → Known hosts if the change is expected.") from exc
        except (socket.timeout, TimeoutError) as exc:
            client.close()
            raise SSHError(f"Connection to {s.host}:{s.port} timed out.") from exc
        except (socket.gaierror,) as exc:
            client.close()
            raise SSHError(f"Cannot resolve host '{s.host}'.") from exc
        except paramiko.ssh_exception.NoValidConnectionsError as exc:
            client.close()
            raise SSHError(f"Cannot reach {s.host}:{s.port} – connection refused or blocked.") from exc
        except paramiko.SSHException as exc:
            client.close()
            msg = str(exc)
            if "encrypted" in msg.lower() or "passphrase" in msg.lower():
                raise NeedPassphrase("The private key is encrypted – a passphrase is required.") from exc
            raise SSHError(f"SSH error: {redact(msg)}") from exc
        except OSError as exc:
            client.close()
            raise SSHError(f"Network error: {redact(str(exc))}") from exc
        try:
            client.save_host_keys(str(KNOWN_HOSTS))
            os.chmod(KNOWN_HOSTS, 0o600)
        except OSError:
            pass
        transport = client.get_transport()
        if transport:
            transport.set_keepalive(30)
        self.client = client
        self.connected_at = time.time()

    @property
    def transport(self) -> paramiko.Transport | None:
        return self.client.get_transport() if self.client else None

    def is_active(self) -> bool:
        t = self.transport
        return bool(t and t.is_active())

    def close(self) -> None:
        if self.client:
            try:
                self.client.close()
            except Exception:
                pass
        self.client = None

    # ------------------------------------------------------------ commands --
    def _build(self, command: str, sudo: bool) -> tuple[str, str | None]:
        script = "export DEBIAN_FRONTEND=noninteractive; " + command
        if sudo and self.server.username != "root":
            pw = self.creds.sudo_password or self.creds.password
            inner = shlex.quote(script)
            if pw:
                return f"sudo -S -p '' bash -c {inner}", pw + "\n"
            return f"sudo -n bash -c {inner}", None
        return f"bash -lc {shlex.quote(script)}", None

    def exec_stream(self, command: str, sudo: bool = False, on_out: LineCb | None = None,
                    on_err: LineCb | None = None, cancel: threading.Event | None = None,
                    timeout: float | None = None) -> int:
        """Run a command, streaming complete lines. Returns the exit code."""
        transport = self.transport
        if not transport or not transport.is_active():
            raise SSHError("Not connected to the server.")
        full, stdin_data = self._build(command, sudo)
        chan = transport.open_session(timeout=15)
        chan.exec_command(full)
        if stdin_data:
            chan.sendall(stdin_data.encode())
        try:
            chan.shutdown_write()
        except Exception:
            pass
        dec = {"o": codecs.getincrementaldecoder("utf-8")("replace"),
               "e": codecs.getincrementaldecoder("utf-8")("replace")}
        buf = {"o": "", "e": ""}
        cbs = {"o": on_out, "e": on_err}

        def feed(kind: str, data: bytes, final: bool = False) -> None:
            buf[kind] += dec[kind].decode(data, final)
            *lines, rest = buf[kind].split("\n")
            buf[kind] = rest
            if final and rest:
                lines.append(rest)
                buf[kind] = ""
            cb = cbs[kind]
            if cb:
                for ln in lines:
                    cb(redact(ln.split("\r")[-1].rstrip()))

        started = time.time()
        try:
            while True:
                if cancel is not None and cancel.is_set():
                    chan.close()
                    raise Cancelled()
                if timeout and time.time() - started > timeout:
                    chan.close()
                    raise SSHError(f"Command timed out after {int(timeout)}s.")
                got = False
                while chan.recv_ready():
                    feed("o", chan.recv(32768))
                    got = True
                while chan.recv_stderr_ready():
                    feed("e", chan.recv_stderr(32768))
                    got = True
                if chan.exit_status_ready() and not chan.recv_ready() and not chan.recv_stderr_ready():
                    break
                if not got:
                    if chan.closed and not chan.recv_ready():
                        break
                    time.sleep(0.04)
            feed("o", b"", True)
            feed("e", b"", True)
            return chan.recv_exit_status()
        finally:
            try:
                chan.close()
            except Exception:
                pass

    def run(self, command: str, sudo: bool = False, timeout: float | None = 60) -> CommandResult:
        out: list[str] = []
        err: list[str] = []
        code = self.exec_stream(command, sudo, out.append, err.append, timeout=timeout)
        return CommandResult(code, "\n".join(out), "\n".join(err))

    # ------------------------------------------------------------ terminal --
    def open_shell(self, cols: int = 120, rows: int = 30, term: str = "xterm-256color") -> paramiko.Channel:
        """Buka shell interaktif (PTY) pada saluran baharu.

        Berbeza dengan ``exec_stream`` (tiada PTY, stdin ditutup), saluran ini menerima input
        papan kekunci sebenar. Pemanggil bertanggungjawab menutup saluran. Operasi ini membuat
        rangkaian, jadi panggil dari thread latar (``run_async``), bukan thread GUI.
        """
        transport = self.transport
        if not transport or not transport.is_active():
            raise SSHError("Tidak bersambung ke pelayan.")
        chan = transport.open_session(timeout=15)
        try:
            chan.get_pty(term=term, width=cols, height=rows)
            chan.invoke_shell()
        except Exception:
            chan.close()
            raise
        return chan

    # ---------------------------------------------------------------- sftp --
    @contextmanager
    def sftp(self):
        if not self.client or not self.is_active():
            raise SSHError("Not connected to the server.")
        sftp = self.client.open_sftp()
        try:
            yield sftp
        finally:
            try:
                sftp.close()
            except Exception:
                pass

    def read_text(self, path: str, max_bytes: int = 2_000_000) -> str:
        try:
            with self.sftp() as sftp:
                size = sftp.stat(path).st_size or 0
                if size > max_bytes:
                    raise SSHError(f"File is too large to edit ({size // 1024} KB).")
                with sftp.open(path, "rb") as fh:
                    return fh.read().decode("utf-8", "replace")
        except (PermissionError, IOError) as exc:
            if isinstance(exc, SSHError):
                raise
            res = self.run(f"cat {shlex.quote(path)}", sudo=True)
            if not res.ok:
                raise SSHError(f"Cannot read {path}: {res.stderr.strip() or exc}") from exc
            return res.stdout + "\n" if res.stdout else ""

    def write_text(self, path: str, text: str) -> None:
        """Write a text file, falling back to sudo when the target is protected."""
        data = text.replace("\r\n", "\n").encode("utf-8")
        try:
            with self.sftp() as sftp:
                with sftp.open(path, "wb") as fh:
                    fh.write(data)
            return
        except (PermissionError, IOError):
            pass
        tmp = f"/tmp/.uvm_{uuid.uuid4().hex}"
        with self.sftp() as sftp:
            with sftp.open(tmp, "wb") as fh:
                fh.write(data)
        try:
            res = self.run(f"cp {shlex.quote(tmp)} {shlex.quote(path)}", sudo=True)
            if not res.ok:
                raise SSHError(f"Cannot write {path}: {res.stderr.strip()}")
        finally:
            self.run(f"rm -f {shlex.quote(tmp)}")

    def home_dir(self) -> str:
        with self.sftp() as sftp:
            return sftp.normalize(".")


def q(value: str) -> str:
    """Shell-quote helper."""
    return shlex.quote(value)


def join(*parts: str) -> str:
    return posixpath.join(*parts)
