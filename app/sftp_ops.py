"""SFTP helpers: listing, recursive transfer, and privileged fallbacks."""
from __future__ import annotations

import os
import posixpath
import stat as st
import threading
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

import paramiko

from .ssh_client import Cancelled, SSHError, SSHSession, q

ProgressCb = Callable[[int, str], None]
LogCb = Callable[[str], None]

DEFAULT_EXCLUDES = {".git", "node_modules", "__pycache__", "venv", ".venv", ".idea", ".vscode", ".DS_Store"}


@dataclass
class RemoteEntry:
    name: str
    is_dir: bool
    size: int
    mode: int
    mtime: int
    is_link: bool = False

    @property
    def perms(self) -> str:
        return st.filemode(self.mode)

    @property
    def modified(self) -> str:
        return datetime.fromtimestamp(self.mtime).strftime("%Y-%m-%d %H:%M") if self.mtime else ""


def list_dir(session: SSHSession, path: str) -> tuple[str, list[RemoteEntry]]:
    with session.sftp() as sftp:
        path = sftp.normalize(path)
        entries: list[RemoteEntry] = []
        for a in sftp.listdir_attr(path):
            mode = a.st_mode or 0
            is_link = st.S_ISLNK(mode)
            is_dir = st.S_ISDIR(mode)
            if is_link:  # resolve to find out whether it points to a directory
                try:
                    is_dir = st.S_ISDIR(sftp.stat(posixpath.join(path, a.filename)).st_mode or 0)
                except IOError:
                    pass
            entries.append(RemoteEntry(a.filename, is_dir, a.st_size or 0, mode, a.st_mtime or 0, is_link))
    entries.sort(key=lambda e: (not e.is_dir, e.name.lower()))
    return path, entries


def mkdir_p(sftp: paramiko.SFTPClient, path: str) -> None:
    if path in ("", "/"):
        return
    try:
        sftp.stat(path)
        return
    except IOError:
        pass
    mkdir_p(sftp, posixpath.dirname(path.rstrip("/")))
    try:
        sftp.mkdir(path)
    except IOError:
        sftp.stat(path)  # raced / already exists


def _is_denied(exc: Exception) -> bool:
    return isinstance(exc, PermissionError) or "ermission" in str(exc) or getattr(exc, "errno", None) == 13


def _priv(session: SSHSession, command: str) -> None:
    res = session.run(command, sudo=True)
    if not res.ok:
        raise SSHError(res.stderr.strip() or f"Command failed: {command}")


def make_dir(session: SSHSession, path: str) -> None:
    try:
        with session.sftp() as sftp:
            sftp.mkdir(path)
    except IOError as exc:
        if not _is_denied(exc):
            raise
        _priv(session, f"mkdir -p {q(path)}")


def rename(session: SSHSession, old: str, new: str) -> None:
    try:
        with session.sftp() as sftp:
            sftp.rename(old, new)
    except IOError as exc:
        if not _is_denied(exc):
            raise
        _priv(session, f"mv {q(old)} {q(new)}")


def chmod(session: SSHSession, path: str, mode: int, recursive: bool = False) -> None:
    if not recursive:
        try:
            with session.sftp() as sftp:
                sftp.chmod(path, mode)
            return
        except IOError as exc:
            if not _is_denied(exc):
                raise
    flag = "-R " if recursive else ""
    _priv(session, f"chmod {flag}{mode:o} {q(path)}")


def _rm_recursive(sftp: paramiko.SFTPClient, path: str) -> None:
    for a in sftp.listdir_attr(path):
        child = posixpath.join(path, a.filename)
        if st.S_ISDIR(a.st_mode or 0):
            _rm_recursive(sftp, child)
        else:
            sftp.remove(child)
    sftp.rmdir(path)


def delete(session: SSHSession, path: str, is_dir: bool) -> None:
    if path in ("", "/"):
        raise SSHError("Refusing to delete the root directory.")
    try:
        with session.sftp() as sftp:
            if is_dir:
                _rm_recursive(sftp, path)
            else:
                sftp.remove(path)
    except IOError as exc:
        if not _is_denied(exc):
            raise
        _priv(session, f"rm -rf -- {q(path)}")


# ------------------------------------------------------------------ transfer --
def _walk_local(root: str, excludes: set[str]):
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in excludes]
        yield base, dirs, [f for f in files if f not in excludes]


def _local_size(path: str, excludes: set[str]) -> int:
    if os.path.isfile(path):
        return os.path.getsize(path)
    total = 0
    for base, _dirs, files in _walk_local(path, excludes):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(base, f))
            except OSError:
                pass
    return total


def upload_path(session: SSHSession, local: str, remote_dir: str, *, progress: ProgressCb | None = None,
                log: LogCb | None = None, cancel: threading.Event | None = None,
                excludes: set[str] | None = None, contents_only: bool = False,
                skip_unchanged: bool = True) -> tuple[int, int]:
    """Upload a file or folder into ``remote_dir``. Returns (uploaded, skipped)."""
    excludes = DEFAULT_EXCLUDES if excludes is None else excludes
    local = os.path.abspath(local)
    total = max(_local_size(local, excludes), 1)
    done = 0
    uploaded = skipped = 0
    log = log or (lambda _m: None)
    progress = progress or (lambda _p, _m: None)

    with session.sftp() as sftp:
        ch = sftp.get_channel()
        if ch:
            ch.settimeout(60)

        def put(lp: str, rp: str) -> None:
            nonlocal done, uploaded, skipped
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            size = os.path.getsize(lp)
            mtime = int(os.path.getmtime(lp))
            if skip_unchanged:
                try:
                    ra = sftp.stat(rp)
                    if ra.st_size == size and int(ra.st_mtime or 0) == mtime:
                        skipped += 1
                        done += size
                        progress(int(done * 100 / total), "")
                        return
                except IOError:
                    pass
            base_done = done

            def cb(sent: int, _total: int) -> None:
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                progress(int((base_done + sent) * 100 / total), os.path.basename(lp))

            sftp.put(lp, rp, callback=cb)
            try:
                sftp.utime(rp, (mtime, mtime))
            except IOError:
                pass
            done = base_done + size
            uploaded += 1
            log(f"uploaded {rp}")

        if os.path.isfile(local):
            mkdir_p(sftp, remote_dir)
            put(local, posixpath.join(remote_dir, os.path.basename(local)))
        else:
            target = remote_dir if contents_only else posixpath.join(remote_dir, os.path.basename(local))
            mkdir_p(sftp, target)
            for base, _dirs, files in _walk_local(local, excludes):
                rel = os.path.relpath(base, local)
                rbase = target if rel == "." else posixpath.join(target, *rel.split(os.sep))
                mkdir_p(sftp, rbase)
                for f in files:
                    put(os.path.join(base, f), posixpath.join(rbase, f))
    progress(100, "")
    return uploaded, skipped


def download_path(session: SSHSession, remote: str, local_dir: str, *, progress: ProgressCb | None = None,
                  log: LogCb | None = None, cancel: threading.Event | None = None) -> int:
    log = log or (lambda _m: None)
    progress = progress or (lambda _p, _m: None)
    count = 0
    with session.sftp() as sftp:
        def remote_size(path: str) -> int:
            a = sftp.stat(path)
            if st.S_ISDIR(a.st_mode or 0):
                return sum(remote_size(posixpath.join(path, x.filename))
                           for x in sftp.listdir_attr(path))
            return a.st_size or 0

        total = max(remote_size(remote), 1)
        done = 0

        def get_file(rp: str, lp: str) -> None:
            nonlocal done, count
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            base = done

            def cb(sent: int, _t: int) -> None:
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                progress(int((base + sent) * 100 / total), posixpath.basename(rp))

            sftp.get(rp, lp, callback=cb)
            done = base + (sftp.stat(rp).st_size or 0)
            count += 1
            log(f"downloaded {rp}")

        def get_any(rp: str, ld: str) -> None:
            a = sftp.stat(rp)
            name = posixpath.basename(rp.rstrip("/"))
            if st.S_ISDIR(a.st_mode or 0):
                dest = os.path.join(ld, name)
                os.makedirs(dest, exist_ok=True)
                for x in sftp.listdir_attr(rp):
                    get_any(posixpath.join(rp, x.filename), dest)
            else:
                os.makedirs(ld, exist_ok=True)
                get_file(rp, os.path.join(ld, name))

        get_any(remote, local_dir)
    progress(100, "")
    return count
