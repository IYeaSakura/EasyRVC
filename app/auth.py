"""Small authentication layer for public EasyRVC deployments.

Local use stays password-free. With ``EASYRVC_PUBLIC=1`` every ``/api`` route
requires either an authenticated browser session or a generated API key.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import DATA_DIR

SESSION_COOKIE = "easyrvc_session"
SESSION_HOURS = float(os.environ.get("EASYRVC_SESSION_HOURS", "24"))
PUBLIC_MODE = os.environ.get("EASYRVC_PUBLIC", "0").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
ADMIN_PASSWORD = os.environ.get("EASYRVC_ADMIN_PASSWORD", "")
COOKIE_SECURE = os.environ.get("EASYRVC_COOKIE_SECURE", "auto").strip().lower()
AUTH_DB = DATA_DIR / "auth.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS api_keys (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    prefix      TEXT NOT NULL,
    key_hash    TEXT NOT NULL UNIQUE,
    scopes      TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    last_used   TEXT NOT NULL DEFAULT '',
    revoked_at  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_keys_revoked ON api_keys(revoked_at);
"""


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class Principal:
    id: str
    kind: str  # admin, session, key
    name: str
    scopes: frozenset[str]

    def allows(self, scope: str) -> bool:
        return "*" in self.scopes or "admin" in self.scopes or scope in self.scopes


class AuthStore:
    def __init__(self, path: Path = AUTH_DB):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, timeout=20)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    @property
    def enabled(self) -> bool:
        return PUBLIC_MODE

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------- password
    def check_password(self, password: str) -> bool:
        if not ADMIN_PASSWORD:
            return False
        return hmac.compare_digest(password or "", ADMIN_PASSWORD)

    def create_session(self) -> tuple[str, float]:
        token = secrets.token_urlsafe(32)
        expires = time.time() + SESSION_HOURS * 3600
        with self._lock:
            self._conn.execute("DELETE FROM sessions WHERE expires_at < ?", (time.time(),))
            self._conn.execute(
                "INSERT INTO sessions(token_hash, created_at, expires_at) VALUES (?, ?, ?)",
                (_hash(token), time.time(), expires),
            )
            self._conn.commit()
        return token, expires

    def delete_session(self, token: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM sessions WHERE token_hash=?", (_hash(token),))
            self._conn.commit()

    # ------------------------------------------------------------- API keys
    def create_key(self, name: str, scopes: list[str]) -> dict[str, Any]:
        clean_scopes = sorted({s for s in scopes if s in {"read", "convert", "admin"}})
        if not clean_scopes:
            clean_scopes = ["read", "convert"]
        raw = "ezrvc_" + secrets.token_urlsafe(24)
        key_id = uuid.uuid4().hex[:12]
        prefix = raw[:14]
        with self._lock:
            self._conn.execute(
                "INSERT INTO api_keys(id, name, prefix, key_hash, scopes, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (key_id, (name or "api").strip()[:80], prefix, _hash(raw), ",".join(clean_scopes), _now_iso()),
            )
            self._conn.commit()
        return {
            "id": key_id,
            "name": name,
            "prefix": prefix,
            "scopes": clean_scopes,
            "created_at": _now_iso(),
            "key": raw,
        }

    def list_keys(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, name, prefix, scopes, created_at, last_used, revoked_at"
                " FROM api_keys ORDER BY created_at DESC"
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["scopes"] = [s for s in (item["scopes"] or "").split(",") if s]
            result.append(item)
        return result

    def revoke_key(self, key_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE api_keys SET revoked_at=? WHERE id=? AND revoked_at=''",
                (_now_iso(), key_id),
            )
            self._conn.commit()
            return cursor.rowcount > 0

    # ------------------------------------------------------------- lookup
    def authenticate(self, token: str) -> Principal | None:
        if not token:
            return None
        if token.startswith("ezrvc_"):
            with self._lock:
                row = self._conn.execute(
                    "SELECT id, name, scopes FROM api_keys WHERE key_hash=? AND revoked_at=''",
                    (_hash(token),),
                ).fetchone()
                if row:
                    self._conn.execute(
                        "UPDATE api_keys SET last_used=? WHERE id=?", (_now_iso(), row["id"])
                    )
                    self._conn.commit()
            if not row:
                return None
            return Principal(
                id=row["id"],
                kind="key",
                name=row["name"],
                scopes=frozenset((row["scopes"] or "").split(",")),
            )
        with self._lock:
            row = self._conn.execute(
                "SELECT token_hash, expires_at FROM sessions WHERE token_hash=?",
                (_hash(token),),
            ).fetchone()
            if not row:
                return None
            if float(row["expires_at"]) < time.time():
                self._conn.execute("DELETE FROM sessions WHERE token_hash=?", (row["token_hash"],))
                self._conn.commit()
                return None
        return Principal(id="session", kind="session", name="web", scopes=frozenset({"*"}))

    def status(self, token: str = "") -> dict[str, Any]:
        principal = self.authenticate(token) if token else None
        return {
            "enabled": self.enabled,
            "authenticated": bool(principal) or not self.enabled,
            "kind": principal.kind if principal else ("local" if not self.enabled else ""),
            "name": principal.name if principal else "",
            "scopes": sorted(principal.scopes) if principal else [],
        }
