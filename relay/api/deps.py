"""Shared plumbing for the relay HTTP layer: auth, store access, serialization."""

from __future__ import annotations

import hmac
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request, UploadFile

from ..config import AGENT_TOKEN, API_KEYS, MAX_RESULT_BYTES
from ..store import FETCH_KIND, SEARCH_KIND, RelayStore

APP_VERSION = "1.0.0"

# Jobs a node can be asked to run. ``song_search`` never produces files: the
# answer travels back as JSON instead of an uploaded artifact.
JOB_KINDS = ("convert", "separate", "tts", FETCH_KIND, SEARCH_KIND)
RESULT_KINDS = ("convert", "separate", "tts", FETCH_KIND)

_store: RelayStore | None = None


def bind(store: RelayStore) -> None:
    global _store
    _store = store


def unbind() -> None:
    global _store
    _store = None


def store() -> RelayStore:
    if _store is None:
        raise RuntimeError("relay store is not initialized")
    return _store


# ------------------------------------------------------------------ auth
def _client_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.headers.get("x-api-key", "").strip()


def require_client(request: Request) -> None:
    token = _client_token(request)
    if not token or not any(hmac.compare_digest(token, key) for key in API_KEYS):
        raise HTTPException(status_code=401, detail="需要有效的 Relay API 密钥")


def require_agent(request: Request) -> str:
    token = request.headers.get("x-agent-token", "")
    if not token or not AGENT_TOKEN or not hmac.compare_digest(token, AGENT_TOKEN):
        raise HTTPException(status_code=401, detail="Agent token 无效")
    return request.headers.get("x-agent-id", "").strip() or "default"


# ------------------------------------------------------------------ lookups
def job_or_404(job_id: str) -> dict[str, Any]:
    job = store().get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    return job


def agent_job(job_id: str, agent_id: str) -> dict[str, Any]:
    """Load a job and make sure it still belongs to the calling agent."""
    job = job_or_404(job_id)
    owner = str(job.get("agent_id") or "")
    if owner and owner != agent_id:
        raise HTTPException(status_code=409, detail="任务已重新分配给其他 Agent")
    return job


def require_kind(job: dict[str, Any], *kinds: str) -> None:
    if job.get("kind") not in kinds:
        raise HTTPException(
            status_code=409, detail=f"任务类型 {job.get('kind')} 不支持该操作"
        )


# ---------------------------------------------------------- serialization
def public_job(job: dict[str, Any]) -> dict[str, Any]:
    """Strip server-side paths and add the URLs a browser can call."""
    data = dict(job)
    data["params"] = job.get("params") or {}
    data["metrics"] = job.get("metrics") or {}
    data["result"] = job.get("result") or {}
    data["runs"] = []
    data["input_url"] = f"/api/jobs/{job['id']}/input" if job.get("input_path") else ""
    data["output_url"] = f"/api/jobs/{job['id']}/audio" if job.get("output_path") else ""
    data["mp3_url"] = f"/api/jobs/{job['id']}/audio?format=mp3" if job.get("mp3_path") else ""
    segments = []
    for item in job.get("segments") or []:
        index = int(item.get("index", 0))
        segments.append(
            {
                "index": index,
                "url": f"/api/jobs/{job['id']}/segments/{index}",
                "name": item.get("name", f"segment-{index}"),
            }
        )
    data["segments"] = segments
    data["stems"] = [
        {"name": item.get("name"), "url": f"/api/jobs/{job['id']}/stems/{item.get('name')}"}
        for item in (job.get("stems") or [])
    ]
    data["elapsed"] = float(job.get("elapsed", 0) or 0)
    for key in ("input_path", "output_path", "mp3_path", "heartbeat_at"):
        data.pop(key, None)
    return data


def public_search(job: dict[str, Any]) -> dict[str, Any]:
    """Search jobs are not jobs from the caller's point of view: just a result."""
    payload = job.get("result") or {}
    return {
        "id": job["id"],
        "status": job.get("status"),
        "stage": job.get("stage") or "",
        "query": str((job.get("params") or {}).get("query") or payload.get("query") or ""),
        "error": job.get("error") or "",
        "results": list(payload.get("results") or []),
        "errors": dict(payload.get("errors") or {}),
        "sources": list(payload.get("sources") or []),
    }


# -------------------------------------------------------------------- uploads
async def save_upload(upload: UploadFile, target: Path, budget: dict[str, int]) -> int:
    """Stream an agent upload to disk, enforcing the per-job result budget."""
    target.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    try:
        with target.open("wb") as handle:
            while True:
                block = await upload.read(1024 * 1024)
                if not block:
                    break
                total += len(block)
                budget["used"] += len(block)
                if total > MAX_RESULT_BYTES or budget["used"] > MAX_RESULT_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=f"结果文件超过 {MAX_RESULT_BYTES // (1024 * 1024)}MB 上限",
                    )
                handle.write(block)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return total
