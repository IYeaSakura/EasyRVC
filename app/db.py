"""SQLite persistence for conversion jobs and research metrics."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import DB_PATH, ensure_directories

JSON_FIELDS = {"params", "metrics", "runs", "logs"}
# Get-song jobs are downloads, not conversions. They keep their own record but
# stay out of the research console, its charts and its statistics.
FETCH_TASK = "song_fetch"
_FETCH_MARK = '"task": "song_fetch"'
ALLOWED_FIELDS = {
    "updated_at",
    "status",
    "stage",
    "progress",
    "device",
    "f0_device",
    "model_id",
    "model_label",
    "input_name",
    "input_path",
    "input_duration",
    "output_path",
    "mp3_path",
    "params",
    "metrics",
    "runs",
    "logs",
    "error",
    "elapsed",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id             TEXT PRIMARY KEY,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'queued',
    stage          TEXT NOT NULL DEFAULT '等待中',
    progress       REAL NOT NULL DEFAULT 0,
    device         TEXT NOT NULL DEFAULT 'gpu',
    f0_device      TEXT NOT NULL DEFAULT 'cpu',
    model_id       TEXT NOT NULL DEFAULT 'feiyu',
    model_label    TEXT NOT NULL DEFAULT '',
    input_name     TEXT NOT NULL DEFAULT '',
    input_path     TEXT NOT NULL DEFAULT '',
    input_duration REAL NOT NULL DEFAULT 0,
    output_path    TEXT NOT NULL DEFAULT '',
    mp3_path       TEXT NOT NULL DEFAULT '',
    params         TEXT NOT NULL DEFAULT '{}',
    metrics        TEXT NOT NULL DEFAULT '{}',
    runs           TEXT NOT NULL DEFAULT '[]',
    logs           TEXT NOT NULL DEFAULT '[]',
    error          TEXT NOT NULL DEFAULT '',
    elapsed        REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _decode(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    for field in JSON_FIELDS:
        raw = data.get(field)
        if isinstance(raw, str):
            try:
                data[field] = json.loads(raw)
            except Exception:
                data[field] = {} if field != "runs" else []
    data.setdefault("metrics", {})
    data.setdefault("params", {})
    data.setdefault("runs", [])
    data.setdefault("logs", [])
    return data


class Database:
    def __init__(self, path: Path = DB_PATH):
        ensure_directories()
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(SCHEMA)
            columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(jobs)").fetchall()}
            if "logs" not in columns:
                self._conn.execute("ALTER TABLE jobs ADD COLUMN logs TEXT NOT NULL DEFAULT '[]'")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def create(self, job: dict[str, Any]) -> dict[str, Any]:
        now = utcnow()
        values = {
            "id": job["id"],
            "created_at": job.get("created_at") or now,
            "updated_at": now,
            "status": job.get("status", "queued"),
            "stage": job.get("stage", "排队中"),
            "progress": float(job.get("progress", 0)),
            "device": job.get("device", "gpu"),
            "f0_device": job.get("f0_device", "cpu"),
            "model_id": job.get("model_id", "feiyu"),
            "model_label": job.get("model_label", ""),
            "input_name": job.get("input_name", ""),
            "input_path": job.get("input_path", ""),
            "input_duration": float(job.get("input_duration", 0)),
            "output_path": "",
            "mp3_path": "",
            "params": json.dumps(job.get("params", {}), ensure_ascii=False),
            "metrics": json.dumps(job.get("metrics", {}), ensure_ascii=False),
            "runs": json.dumps(job.get("runs", []), ensure_ascii=False),
            "logs": json.dumps(job.get("logs", []), ensure_ascii=False),
            "error": "",
            "elapsed": 0.0,
        }
        columns = ", ".join(values)
        placeholders = ", ".join("?" for _ in values)
        with self._lock:
            self._conn.execute(
                f"INSERT INTO jobs ({columns}) VALUES ({placeholders})",
                tuple(values.values()),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM jobs WHERE id=?", (values["id"],)).fetchone()
        return _decode(row)

    def update(self, job_id: str, **fields: Any) -> dict[str, Any] | None:
        clean: dict[str, Any] = {}
        for field, value in fields.items():
            if field not in ALLOWED_FIELDS:
                continue
            if field in JSON_FIELDS:
                clean[field] = json.dumps(value, ensure_ascii=False)
            elif field == "progress":
                clean[field] = max(0.0, min(1.0, float(value)))
            elif field == "elapsed":
                clean[field] = round(float(value), 3)
            elif field == "input_duration":
                clean[field] = round(float(value), 3)
            else:
                clean[field] = value
        clean["updated_at"] = utcnow()
        assignments = ", ".join(f"{field}=?" for field in clean)
        with self._lock:
            self._conn.execute(
                f"UPDATE jobs SET {assignments} WHERE id=?",
                (*clean.values(), job_id),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return _decode(row) if row else None

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return _decode(row) if row else None

    def list(
        self,
        limit: int = 50,
        offset: int = 0,
        device: str | None = None,
        status: str | None = None,
        task: str | None = None,
        exclude_fetch: bool = True,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        args: list[Any] = []
        if device in ("gpu", "cpu"):
            clauses.append("device=?")
            args.append(device)
        if status:
            clauses.append("status=?")
            args.append(status)
        if task:
            clauses.append("params LIKE ?")
            args.append(f'%"task": "{task}"%')
        elif exclude_fetch:
            clauses.append("params NOT LIKE ?")
            args.append(f"%{_FETCH_MARK}%")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        args.extend([max(1, min(500, int(limit))), max(0, int(offset))])
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM jobs {where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
                args,
            ).fetchall()
        return [_decode(row) for row in rows]

    def recent_done(self, limit: int = 200, exclude_fetch: bool = True) -> list[dict[str, Any]]:
        clause = "" if not exclude_fetch else f" AND params NOT LIKE '%{_FETCH_MARK}%'"
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM jobs WHERE status='done'" + clause
                + " ORDER BY created_at DESC LIMIT ?",
                (max(1, min(2000, int(limit))),),
            ).fetchall()
        return [_decode(row) for row in rows]

    def stats(self) -> dict[str, Any]:
        skip = f" AND params NOT LIKE '%{_FETCH_MARK}%'"
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) FROM jobs WHERE 1=1" + skip).fetchone()[0]
            done = self._conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE status='done'" + skip
            ).fetchone()[0]
            failed = self._conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE status='failed'" + skip
            ).fetchone()[0]
            cancelled = self._conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE status='cancelled'" + skip
            ).fetchone()[0]
        rows = self.recent_done(2000)

        def aggregate(device: str) -> dict[str, Any]:
            subset = [r for r in rows if r.get("device") == device]
            rtfs = [float(r.get("metrics", {}).get("rtf", 0)) for r in subset if r.get("metrics", {}).get("rtf")]
            elapsed = [float(r.get("elapsed", 0)) for r in subset if r.get("elapsed")]
            return {
                "count": len(subset),
                "avg_rtf": round(sum(rtfs) / len(rtfs), 4) if rtfs else None,
                "best_rtf": round(min(rtfs), 4) if rtfs else None,
                "avg_elapsed": round(sum(elapsed) / len(elapsed), 2) if elapsed else None,
            }

        gpu = aggregate("gpu")
        cpu = aggregate("cpu")
        speedup = None
        if gpu["avg_rtf"] and cpu["avg_rtf"] and gpu["avg_rtf"] > 0:
            speedup = round(cpu["avg_rtf"] / gpu["avg_rtf"], 2)
        recent = []
        for row in rows[:30]:
            item = dict(row)
            for private in ("input_path", "output_path", "mp3_path"):
                item.pop(private, None)
            recent.append(item)
        return {
            "total": total,
            "done": done,
            "failed": failed,
            "cancelled": cancelled,
            "gpu": gpu,
            "cpu": cpu,
            "gpu_speedup": speedup,
            "recent": recent,
        }

    def mark_unfinished(self) -> int:
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE jobs SET status='interrupted', stage='服务重启，任务已中断', "
                "error='服务重启导致任务中断', updated_at=? "
                "WHERE status IN ('queued','running')",
                (utcnow(),),
            )
            self._conn.commit()
            return cursor.rowcount

    def delete(self, job_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute("DELETE FROM jobs WHERE id=?", (job_id,))
            self._conn.commit()
            return cursor.rowcount > 0

    def delete_all(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM jobs")
            self._conn.commit()
