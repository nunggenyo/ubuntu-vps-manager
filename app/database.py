"""SQLite persistence. Contains NO secrets – only profile metadata."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime

from .config import DB_PATH, ensure_dirs
from .models import DeploymentProfile, Server

SCHEMA = """
CREATE TABLE IF NOT EXISTS servers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    host TEXT NOT NULL,
    port INTEGER NOT NULL DEFAULT 22,
    username TEXT NOT NULL,
    auth_method TEXT NOT NULL DEFAULT 'password',
    key_path TEXT NOT NULL DEFAULT '',
    remember INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS deployment_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    server_id INTEGER,
    local_dir TEXT NOT NULL DEFAULT '',
    remote_dir TEXT NOT NULL DEFAULT '',
    domain TEXT NOT NULL DEFAULT '',
    app_type TEXT NOT NULL DEFAULT 'Static Website',
    method TEXT NOT NULL DEFAULT 'SFTP Upload',
    options TEXT NOT NULL DEFAULT '{}',
    last_deployed TEXT
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS exec_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    server_name TEXT,
    operation TEXT NOT NULL,
    status TEXT NOT NULL,
    stdout TEXT,
    stderr TEXT
);
"""

_MAX_LOG_CHARS = 200_000


class Database:
    def __init__(self, path=DB_PATH) -> None:
        ensure_dirs()
        self._path = str(path)
        self._lock = threading.RLock()
        with self._conn() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def _conn(self):
        with self._lock:
            conn = sqlite3.connect(self._path)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
                conn.commit()
            finally:
                conn.close()

    # ------------------------------------------------------------- servers --
    @staticmethod
    def _server(r: sqlite3.Row) -> Server:
        return Server(id=r["id"], name=r["name"], host=r["host"], port=r["port"],
                      username=r["username"], auth_method=r["auth_method"],
                      key_path=r["key_path"], remember=bool(r["remember"]))

    def list_servers(self) -> list[Server]:
        with self._conn() as c:
            return [self._server(r) for r in c.execute("SELECT * FROM servers ORDER BY name COLLATE NOCASE")]

    def get_server(self, server_id: int | None) -> Server | None:
        if server_id is None:
            return None
        with self._conn() as c:
            r = c.execute("SELECT * FROM servers WHERE id=?", (server_id,)).fetchone()
            return self._server(r) if r else None

    def save_server(self, s: Server) -> int:
        with self._conn() as c:
            if s.id is None:
                cur = c.execute(
                    "INSERT INTO servers(name,host,port,username,auth_method,key_path,remember,created_at)"
                    " VALUES(?,?,?,?,?,?,?,?)",
                    (s.name, s.host, s.port, s.username, s.auth_method, s.key_path,
                     int(s.remember), datetime.now().isoformat(timespec="seconds")))
                s.id = cur.lastrowid
            else:
                c.execute(
                    "UPDATE servers SET name=?,host=?,port=?,username=?,auth_method=?,key_path=?,remember=? WHERE id=?",
                    (s.name, s.host, s.port, s.username, s.auth_method, s.key_path, int(s.remember), s.id))
            return int(s.id)

    def delete_server(self, server_id: int) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM servers WHERE id=?", (server_id,))
            c.execute("UPDATE deployment_profiles SET server_id=NULL WHERE server_id=?", (server_id,))

    # ------------------------------------------------------------ profiles --
    @staticmethod
    def _profile(r: sqlite3.Row) -> DeploymentProfile:
        try:
            opts = json.loads(r["options"] or "{}")
        except json.JSONDecodeError:
            opts = {}
        return DeploymentProfile(id=r["id"], name=r["name"], server_id=r["server_id"],
                                 local_dir=r["local_dir"], remote_dir=r["remote_dir"],
                                 domain=r["domain"], app_type=r["app_type"],
                                 method=r["method"], options=opts)

    def list_profiles(self) -> list[DeploymentProfile]:
        with self._conn() as c:
            return [self._profile(r) for r in c.execute("SELECT * FROM deployment_profiles ORDER BY name COLLATE NOCASE")]

    def get_profile(self, pid: int) -> DeploymentProfile | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM deployment_profiles WHERE id=?", (pid,)).fetchone()
            return self._profile(r) if r else None

    def last_deployed(self, pid: int) -> str:
        with self._conn() as c:
            r = c.execute("SELECT last_deployed FROM deployment_profiles WHERE id=?", (pid,)).fetchone()
            return (r["last_deployed"] or "") if r else ""

    def mark_deployed(self, pid: int) -> None:
        with self._conn() as c:
            c.execute("UPDATE deployment_profiles SET last_deployed=? WHERE id=?",
                      (datetime.now().isoformat(sep=" ", timespec="seconds"), pid))

    def save_profile(self, p: DeploymentProfile) -> int:
        vals = (p.name, p.server_id, p.local_dir, p.remote_dir, p.domain, p.app_type, p.method,
                json.dumps(p.options))
        with self._conn() as c:
            if p.id is None:
                cur = c.execute(
                    "INSERT INTO deployment_profiles(name,server_id,local_dir,remote_dir,domain,app_type,method,options)"
                    " VALUES(?,?,?,?,?,?,?,?)", vals)
                p.id = cur.lastrowid
            else:
                c.execute(
                    "UPDATE deployment_profiles SET name=?,server_id=?,local_dir=?,remote_dir=?,domain=?,"
                    "app_type=?,method=?,options=? WHERE id=?", (*vals, p.id))
            return int(p.id)

    def delete_profile(self, pid: int) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM deployment_profiles WHERE id=?", (pid,))

    # ------------------------------------------------------------ settings --
    def get_setting(self, key: str, default: str = "") -> str:
        with self._conn() as c:
            r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return r["value"] if r else default

    def set_setting(self, key: str, value: str) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO settings(key,value) VALUES(?,?) "
                      "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    # ---------------------------------------------------------------- logs --
    def add_log(self, started: str, finished: str, server: str, operation: str,
                status: str, stdout: str, stderr: str) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO exec_logs(started_at,finished_at,server_name,operation,status,stdout,stderr)"
                " VALUES(?,?,?,?,?,?,?)",
                (started, finished, server, operation, status,
                 stdout[-_MAX_LOG_CHARS:], stderr[-_MAX_LOG_CHARS:]))

    def list_logs(self, limit: int = 100) -> list[sqlite3.Row]:
        with self._conn() as c:
            return list(c.execute("SELECT * FROM exec_logs ORDER BY id DESC LIMIT ?", (limit,)))

    def clear_logs(self) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM exec_logs")
