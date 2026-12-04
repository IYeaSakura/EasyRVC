"""SQLite task store for the relay service."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import AGENT_STALE_SECONDS, DB_PATH, ensure_directories


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id            TEXT PRIMARY KEY,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    kind          TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'queued',
    stage         TEXT NOT NULL DEFAULT '排队中',
    progress      REAL NOT NULL DEFAULT 0,
    device        TEXT NOT NULL DEFAULT 'gpu',
    f0_device     TEXT NOT NULL DEFAULT 'cpu',
    model_id      TEXT NOT NULL DEFAULT 'feiyu',
    model_label   TEXT NOT NULL DEFAULT '',
    input_name    TEXT NOT NULL DEFAULT '',
    input_path    TEXT NOT NULL DEFAULT '',
    input_duration REAL NOT NULL DEFAULT 0,
    output_path   TEXT NOT NULL DEFAULT '',
    mp3_path      TEXT NOT NULL DEFAULT '',
    segments      TEXT NOT NULL DEFAULT '[]',
    stems         TEXT NOT NULL DEFAULT '[]',
    params        TEXT NOT NULL DEFAULT '{}',
    metrics       TEXT NOT NULL DEFAULT '{}',
    elapsed       REAL NOT NULL DEFAULT 0,
    error         TEXT NOT NULL DEFAULT '',
    agent_id      TEXT NOT NULL DEFAULT '',
    claimed_at    REAL NOT NULL DEFAULT 0,
    heartbeat_at  REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_relay_jobs_status ON jobs(status, created_at);
CREATE TABLE IF NOT EXISTS agents (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    models     TEXT NOT NULL DEFAULT '[]',
    last_seen  REAL NOT NULL,
    created_at TEXT NOT NULL
);
"""

JSON_FIELDS = {"params", "metrics", "segments", "stems"}

# A job is abandoned when its agent stopped heartbeating. ``claimed_at`` is the
# initial heartbeat so a freshly claimed job is never reclaimed immediately.
_REQUEUE_STALE_SQL = (
    "UPDATE jobs SET status='queued', claimed_at=0, heartbeat_at=0,"
    " stage='重新排队', updated_at=?"
    " WHERE status IN ('claimed','running')"
    " AND COALESCE(NULLIF(heartbeat_at, 0), claimed_at) < ?"
)


def _decode(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    for field in JSON_FIELDS:
        if isinstance(data.get(field), str):
            try:
                data[field] = json.loads(data[field])
            except Exception:
                data[field] = {} if field != "segments" else []
    return data


class RelayStore:
    def __init__(self, path: Path = DB_PATH):
        ensure_directories()
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, timeout=20)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)
            columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(jobs)").fetchall()
            }
            if "elapsed" not in columns:
                self._conn.execute("ALTER TABLE jobs ADD COLUMN elapsed REAL NOT NULL DEFAULT 0")
            if "stems" not in columns:
                self._conn.execute("ALTER TABLE jobs ADD COLUMN stems TEXT NOT NULL DEFAULT '[]'")
            if "heartbeat_at" not in columns:
                self._conn.execute("ALTER TABLE jobs ADD COLUMN heartbeat_at REAL NOT NULL DEFAULT 0")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------ jobs
    def create(self, job: dict[str, Any]) -> dict[str, Any]:
        job_id = job.get("id") or uuid.uuid4().hex[:12]
        now = utcnow()
        values = {
            "id": job_id,
            "created_at": now,
            "updated_at": now,
            "kind": job["kind"],
            "status": "queued",
            "stage": "排队中",
            "device": job.get("device", "gpu"),
            "f0_device": job.get("f0_device", "cpu"),
            "model_id": job.get("model_id", "feiyu"),
            "model_label": job.get("model_label", ""),
            "input_name": job.get("input_name", ""),
            "input_path": job.get("input_path", ""),
            "input_duration": float(job.get("input_duration", 0)),
            "output_path": "",
            "mp3_path": "",
            "segments": "[]",
            "stems": "[]",
            "params": json.dumps(job.get("params", {}), ensure_ascii=False),
            "metrics": "{}",
            "elapsed": 0.0,
            "error": "",
            "agent_id": "",
            "claimed_at": 0.0,
        }
        with self._lock:
            self._conn.execute(
                f"INSERT INTO jobs ({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})",
                tuple(values.values()),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return _decode(row)

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return _decode(row) if row else None

    def update(self, job_id: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {
            "status", "stage", "progress", "input_name", "input_path", "input_duration",
            "output_path", "mp3_path", "segments", "stems", "params", "metrics", "elapsed", "error",
            "agent_id", "claimed_at", "heartbeat_at", "model_id", "model_label", "device", "f0_device",
        }
        clean: dict[str, Any] = {}
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key in JSON_FIELDS and not isinstance(value, str):
                clean[key] = json.dumps(value, ensure_ascii=False)
            elif key == "progress":
                clean[key] = max(0.0, min(1.0, float(value)))
            elif key in ("input_duration", "elapsed"):
                clean[key] = float(value)
            elif key == "claimed_at":
                clean[key] = float(value)
            elif key == "heartbeat_at":
                clean[key] = float(value)
            else:
                clean[key] = value
        clean["updated_at"] = utcnow()
        if not clean:
            return self.get(job_id)
        with self._lock:
            self._conn.execute(
                f"UPDATE jobs SET {', '.join(f'{k}=?' for k in clean)} WHERE id=?",
                (*clean.values(), job_id),
            )
            self._conn.commit()
        return self.get(job_id)

    def requeue_stale(self, now: float | None = None) -> int:
        """Return jobs of vanished agents to the queue; used by the janitor."""
        cutoff = (time.time() if now is None else now) - AGENT_STALE_SECONDS
        with self._lock:
            cursor = self._conn.execute(_REQUEUE_STALE_SQL, (utcnow(), cutoff))
            self._conn.commit()
            return cursor.rowcount

    def claim(self, agent_id: str) -> dict[str, Any] | None:
        now = time.time()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            # Requeue jobs whose agent disappeared mid-task before handing out
            # new work; the background janitor does the same while idle.
            self._conn.execute(
                _REQUEUE_STALE_SQL, (utcnow(), now - AGENT_STALE_SECONDS)
            )
            row = self._conn.execute(
                "SELECT * FROM jobs WHERE status='queued' ORDER BY created_at LIMIT 1"
            ).fetchone()
            if row:
                self._conn.execute(
                    "UPDATE jobs SET status='claimed', stage='已领取', agent_id=?,"
                    " claimed_at=?, heartbeat_at=?, updated_at=? WHERE id=?",
                    (agent_id, now, now, utcnow(), row["id"]),
                )
                self._conn.commit()
                return self.get(row["id"])
            self._conn.commit()
        return None

    def list(self, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (max(1, min(limit, 500)), max(0, offset)),
            ).fetchall()
        return [_decode(row) for row in rows]

    def stats(self) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) total, SUM(status='done') done, SUM(status='failed') failed,"
                " SUM(status='queued') queued, SUM(status='running') running FROM jobs"
            ).fetchone()
        return {key: int(row[key] or 0) for key in ("total", "done", "failed", "queued", "running")}

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE jobs SET status='cancelled', stage='已取消', updated_at=?"
                " WHERE id=? AND status IN ('queued','claimed','running')",
                (utcnow(), job_id),
            )
            self._conn.commit()
            return cursor.rowcount > 0

    def delete_all(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM jobs")
            self._conn.commit()

    # ----------------------------------------------------------------- agents
    def register_agent(self, agent_id: str, name: str, models: list[dict[str, Any]]) -> None:
        now = utcnow()
        with self._lock:
            self._conn.execute(
                "INSERT INTO agents(id,name,models,last_seen,created_at) VALUES(?,?,?,?,?)"
                " ON CONFLICT(id) DO UPDATE SET name=excluded.name, models=excluded.models, last_seen=excluded.last_seen",
                (agent_id, name, json.dumps(models, ensure_ascii=False), time.time(), now),
            )
            self._conn.commit()

    def agents(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM agents ORDER BY last_seen DESC").fetchall()
        result = []
        for row in rows:
            item = dict(row)
            try:
                item["models"] = json.loads(item["models"])
            except Exception:
                item["models"] = []
            item["online"] = time.time() - float(item["last_seen"]) < 45
            result.append(item)
        return result

    def models(self) -> list[dict[str, Any]]:
        merged: dict[str, dict[str, Any]] = {}
        for agent in self.agents():
            for model in agent.get("models", []):
                if isinstance(model, dict) and model.get("id"):
                    merged[model["id"]] = {**model, "agent": agent["id"], "online": agent["online"]}
        return list(merged.values())
