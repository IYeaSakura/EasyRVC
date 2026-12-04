"""Agent side of the relay: claim jobs, report progress, push results back."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from ..config import JOB_DIR
from ..logging_setup import LOGGER
from ..store import SEARCH_KIND
from .deps import (
    agent_job,
    job_or_404,
    public_job,
    require_agent,
    require_kind,
    save_upload,
    store,
)

router = APIRouter(tags=["agent"])

# A search answer is a JSON blob, not an artifact: cap it so one agent cannot
# push a multi-megabyte payload into the relay database.
MAX_RESULT_JSON = 512_000


@router.post("/agent/register")
def agent_register(payload: dict[str, Any], request: Request):
    agent_id = require_agent(request)
    models = payload.get("models") if isinstance(payload.get("models"), list) else []
    songs = payload.get("songs") if isinstance(payload.get("songs"), dict) else {}
    store().register_agent(
        agent_id, str(payload.get("name") or agent_id), models, songs
    )
    return {"ok": True, "agent_id": agent_id}


@router.get("/agent/poll")
async def agent_poll(request: Request, wait: int = 20):
    # Async on purpose: a synchronous long-poll occupied a worker thread for the
    # whole wait window and could exhaust the thread pool with a few agents.
    agent_id = require_agent(request)
    deadline = time.monotonic() + max(0, min(wait, 30))
    while True:
        job = await asyncio.to_thread(store().claim, agent_id)
        if job:
            LOGGER.debug(
                "relay claim agent=%s job=%s kind=%s", agent_id, job.get("id"), job.get("kind")
            )
            task = public_job(job)
            task["kind"] = job["kind"]
            task["input_url"] = (
                f"/agent/jobs/{job['id']}/input" if job.get("input_path") else ""
            )
            return {"job": task, "queued": store().stats().get("queued", 0)}
        if time.monotonic() >= deadline:
            return {"job": None, "queued": store().stats().get("queued", 0)}
        await asyncio.sleep(0.8)


@router.post("/agent/jobs/{job_id}/heartbeat")
def agent_heartbeat(request: Request, job_id: str):
    agent_id = require_agent(request)
    job = agent_job(job_id, agent_id)
    if job.get("status") in ("done", "failed", "cancelled"):
        return {"ok": True, "status": job["status"]}
    store().update(job_id, heartbeat_at=time.time())
    return {"ok": True, "status": job.get("status")}


@router.get("/agent/jobs/{job_id}/input")
def agent_job_input(request: Request, job_id: str):
    require_agent(request)
    job = job_or_404(job_id)
    path = Path(job.get("input_path", ""))
    if not path.is_file():
        raise HTTPException(status_code=404, detail="输入文件不存在")
    return FileResponse(path, filename=job.get("input_name") or path.name)


@router.post("/agent/jobs/{job_id}/progress")
def agent_progress(request: Request, job_id: str, payload: dict[str, Any]):
    agent_id = require_agent(request)
    job = agent_job(job_id, agent_id)
    if job.get("status") in ("cancelled", "done", "failed"):
        raise HTTPException(status_code=409, detail="任务已结束")
    updated = store().update(
        job_id,
        status="running" if payload.get("status") == "running" else job.get("status", "claimed"),
        stage=str(payload.get("stage") or "处理中")[:120],
        progress=float(payload.get("progress", 0)),
        heartbeat_at=time.time(),
    )
    return {"ok": True, "job": public_job(updated)}


@router.post("/agent/jobs/{job_id}/result")
def agent_result(request: Request, job_id: str, payload: dict[str, Any]):
    """Finish a job whose answer is JSON instead of files (get-song search)."""
    agent_id = require_agent(request)
    job = agent_job(job_id, agent_id)
    require_kind(job, SEARCH_KIND)
    if job.get("status") == "cancelled":
        raise HTTPException(status_code=409, detail="任务已取消")
    if job.get("status") == "done":
        raise HTTPException(status_code=409, detail="任务已完成，忽略重复上报")
    body = payload.get("result") if isinstance(payload.get("result"), dict) else payload
    encoded = json.dumps(body, ensure_ascii=False)
    if len(encoded) > MAX_RESULT_JSON:
        raise HTTPException(status_code=413, detail="搜索结果过大")
    updated = store().update(
        job_id,
        status="done",
        stage="完成",
        progress=1.0,
        result=body,
        elapsed=float(payload.get("elapsed") or 0),
    )
    return {"ok": True, "job": public_job(updated)}


@router.post("/agent/jobs/{job_id}/complete")
async def agent_complete(
    request: Request,
    job_id: str,
    file: UploadFile | None = File(None),
    mp3: UploadFile | None = File(None),
    segments: list[UploadFile] = File(default=[]),
    stems: list[UploadFile] = File(default=[]),
    metrics: str = Form("{}"),
    elapsed: float = Form(0),
    input_duration: float = Form(0),
):
    agent_id = require_agent(request)
    job = agent_job(job_id, agent_id)
    if job.get("status") == "cancelled":
        raise HTTPException(status_code=409, detail="任务已取消")
    if job.get("status") == "done":
        raise HTTPException(status_code=409, detail="任务已完成，忽略重复上传")
    directory = JOB_DIR / job_id
    directory.mkdir(parents=True, exist_ok=True)
    budget = {"used": 0}

    output = directory / "output.wav"
    output_path = ""
    if file is not None:
        if await save_upload(file, output, budget):
            output_path = str(output)
        else:
            output.unlink(missing_ok=True)

    mp3_path = ""
    if mp3 is not None:
        target = directory / "output.mp3"
        if await save_upload(mp3, target, budget):
            mp3_path = str(target)
        else:
            target.unlink(missing_ok=True)

    segment_info = []
    for index, segment in enumerate(segments):
        target = directory / f"segment-{index:03d}.wav"
        if not await save_upload(segment, target, budget):
            target.unlink(missing_ok=True)
            continue
        segment_info.append(
            {"index": index, "path": str(target), "name": segment.filename or target.name}
        )

    stem_info = []
    for stem in stems:
        name = Path(stem.filename or "stem.wav").stem.replace(" ", "-")[:40] or "stem"
        target = directory / f"stem-{name}.wav"
        if not await save_upload(stem, target, budget):
            target.unlink(missing_ok=True)
            continue
        stem_info.append({"name": name, "path": str(target)})
        if not output_path:
            output_path = str(target)

    try:
        # The agent sends per-run metrics as JSON; ignore anything absurdly big
        # instead of letting one request hold a huge string in memory.
        metrics_obj = json.loads(metrics) if metrics and len(metrics) <= 256_000 else {}
    except Exception:
        metrics_obj = {}
    updated = store().update(
        job_id,
        status="done",
        stage="完成",
        progress=1.0,
        output_path=output_path,
        mp3_path=mp3_path,
        segments=segment_info,
        stems=stem_info,
        metrics=metrics_obj,
        input_duration=input_duration,
        elapsed=elapsed,
    )
    return {"ok": True, "job": public_job(updated)}


@router.post("/agent/jobs/{job_id}/fail")
def agent_fail(request: Request, job_id: str, payload: dict[str, Any]):
    agent_id = require_agent(request)
    job = agent_job(job_id, agent_id)
    if job.get("status") == "cancelled":
        return {"ok": True}
    updated = store().update(
        job_id,
        status="failed",
        stage="失败",
        error=str(payload.get("error") or "本地转换失败")[:1000],
    )
    return {"ok": True, "job": public_job(updated)}
