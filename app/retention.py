"""How long results stay on disk, and the sweep that enforces it.

Two limits, whichever comes first: age and total size. Both live in
``<data>/retention.json`` so the WebUI can change them while the server runs.
``0`` turns a limit off — e.g. ``days=0`` keeps everything until the size cap.

Cleanup always walks oldest-first, so the most recent takes survive.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import DATA_DIR, JOB_DIR
from .logging_setup import LOGGER

FILENAME = "retention.json"
DEFAULT_DAYS = 7.0
DEFAULT_MAX_MB = 1024.0
#: Jobs that are still moving bytes around must not be deleted under the worker.
LIVE_STATES = ("queued", "running")

_LOCK = threading.Lock()


@dataclass(frozen=True)
class Policy:
    days: float = DEFAULT_DAYS
    max_mb: float = DEFAULT_MAX_MB

    @property
    def max_bytes(self) -> int:
        return int(self.max_mb * 1024 * 1024)

    def as_dict(self) -> dict[str, float]:
        return {"days": self.days, "max_mb": self.max_mb}


def path() -> Path:
    return Path(DATA_DIR) / FILENAME


def _env_number(name: str, fallback: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return fallback
    try:
        return max(0.0, float(raw))
    except ValueError:
        return fallback


def load() -> Policy:
    """Saved policy first, env vars second, defaults last."""
    default = Policy(
        days=_env_number("EASYRVC_RETENTION_DAYS", DEFAULT_DAYS),
        max_mb=_env_number("EASYRVC_RETENTION_MB", DEFAULT_MAX_MB),
    )
    try:
        raw = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    if not isinstance(raw, dict):
        return default
    return Policy(
        days=max(0.0, float(raw.get("days", default.days) or 0.0)),
        max_mb=max(0.0, float(raw.get("max_mb", default.max_mb) or 0.0)),
    )


def save(policy: Policy) -> Policy:
    target = path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(policy.as_dict(), ensure_ascii=False, indent=2, sort_keys=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(payload + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return policy


# ------------------------------------------------------------------ 文件统计
def _job_dir(job_id: str, job_dir: Path) -> Path:
    return Path(job_dir) / job_id


def job_bytes(job: dict[str, Any], job_dir: Path) -> int:
    """Everything a record owns: its folder, or the loose paths if it has none."""
    directory = _job_dir(job["id"], job_dir)
    if directory.is_dir():
        total = 0
        for item in directory.rglob("*"):
            try:
                if item.is_file():
                    total += item.stat().st_size
            except OSError:
                continue
        return total
    total = 0
    for key in ("input_path", "output_path", "mp3_path"):
        raw = job.get(key)
        if not raw:
            continue
        try:
            total += Path(raw).stat().st_size
        except OSError:
            continue
    return total


def usage(store, job_dir: Path | None = None) -> dict[str, Any]:
    jobs = _all_jobs(store)
    total = sum(job_bytes(job, Path(job_dir or JOB_DIR)) for job in jobs)
    return {"jobs": len(jobs), "bytes": total}


def delete_job(store, job: dict[str, Any], job_dir: Path | None = None) -> int:
    """Remove the folder, the loose files and the row. Returns bytes freed."""
    directory = Path(job_dir or JOB_DIR)
    freed = job_bytes(job, directory)
    shutil.rmtree(_job_dir(job["id"], directory), ignore_errors=True)
    for key in ("input_path", "output_path", "mp3_path"):
        raw = job.get(key)
        if raw:
            try:
                Path(raw).unlink(missing_ok=True)
            except OSError:
                LOGGER.debug("could not remove %s", raw, exc_info=True)
    store.delete(job["id"])
    return freed


def sweep(store, job_dir: Path | None = None, policy: Policy | None = None) -> dict[str, Any]:
    """Delete oldest-first until both limits hold. Never raises at the caller."""
    with _LOCK:
        current = policy or load()
        directory = Path(job_dir or JOB_DIR)
        jobs = _all_jobs(store)
        jobs.sort(key=lambda job: (job.get("created_at") or "", job.get("id") or ""))
        total = sum(job_bytes(job, directory) for job in jobs)
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=current.days)
            if current.days > 0
            else None
        )
        removed = 0
        freed = 0
        for job in jobs:
            if job.get("status") in LIVE_STATES:
                continue
            too_old = cutoff is not None and _before(job.get("created_at"), cutoff)
            too_big = current.max_bytes > 0 and total > current.max_bytes
            if not (too_old or too_big):
                break
            size = job_bytes(job, directory)
            freed += delete_job(store, job, directory)
            total -= size
            removed += 1
        if removed:
            LOGGER.info(
                "retention sweep removed=%s freed_mb=%.1f kept=%s",
                removed,
                freed / (1024 * 1024),
                len(jobs) - removed,
            )
        return {
            "removed": removed,
            "freed_bytes": freed,
            "kept": len(jobs) - removed,
            "total_bytes": total,
            "policy": current.as_dict(),
        }


# ------------------------------------------------------------------ internals
def _all_jobs(store) -> list[dict[str, Any]]:
    """Paginate the whole table, including get-song rows."""
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        page = store.list(limit=200, offset=offset, exclude_fetch=False)
        rows.extend(page)
        if len(page) < 200:
            return rows
        offset += len(page)


def _before(stamp: Any, cutoff: datetime) -> bool:
    if not stamp:
        return False
    text = str(stamp)
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return False
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment < cutoff


__all__ = [
    "DEFAULT_DAYS",
    "DEFAULT_MAX_MB",
    "Policy",
    "delete_job",
    "job_bytes",
    "load",
    "save",
    "sweep",
    "usage",
]
