"""Public relay that accepts jobs and lets a local EasyRVC agent poll them."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from .config import (
    AGENT_TOKEN,
    API_KEYS,
    CORS_ORIGINS,
    JOB_DIR,
    MAX_RESULT_BYTES,
    MAX_UPLOAD_BYTES,
    ensure_directories,
)
from .store import RelayStore
from .logging_setup import LOGGER

APP_VERSION = "1.0.0"
_store: RelayStore | None = None


def store() -> RelayStore:
    if _store is None:
        raise RuntimeError("relay store is not initialized")
    return _store


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _store
    ensure_directories()
    if not API_KEYS or not AGENT_TOKEN:
        raise RuntimeError(
            "relay requires RELAY_API_KEYS and RELAY_AGENT_TOKEN environment variables"
        )
    _store = RelayStore()
    janitor = asyncio.create_task(_reap_stale_jobs())
    try:
        yield
    finally:
        janitor.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await janitor
        if _store is not None:
            _store.close()


async def _reap_stale_jobs(interval: float = 30.0) -> None:
    """Requeue abandoned jobs even when no agent is polling."""
    while True:
        await asyncio.sleep(interval)
        try:
            count = await asyncio.to_thread(store().requeue_stale)
            if count:
                LOGGER.info("relay requeued %s stale job(s)", count)
        except Exception:
            LOGGER.exception("relay stale-job scan failed")


app = FastAPI(title="EasyRVC Relay", version=APP_VERSION, lifespan=lifespan)
if CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=CORS_ORIGINS,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "X-API-Key", "Content-Type", "X-Agent-Token", "X-Agent-Id"],
    )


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


def public_job(job: dict[str, Any]) -> dict[str, Any]:
    data = dict(job)
    data["params"] = job.get("params") or {}
    data["metrics"] = job.get("metrics") or {}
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
    data.pop("input_path", None)
    data.pop("output_path", None)
    data.pop("mp3_path", None)
    data.pop("heartbeat_at", None)
    return data


@app.middleware("http")
async def relay_request_log(request: Request, call_next):
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        LOGGER.exception("relay request failed method=%s path=%s", request.method, request.url.path)
        raise
    LOGGER.debug(
        "relay request method=%s path=%s status=%s duration_ms=%.1f",
        request.method,
        request.url.path,
        response.status_code,
        (time.perf_counter() - started) * 1000,
    )
    return response


@app.get("/api/health")
def health():
    return {"status": "ok", "version": APP_VERSION}


@app.get("/api/system")
def system(request: Request):
    require_client(request)
    agents = store().agents()
    return {
        "version": APP_VERSION,
        "relay": True,
        "agents": agents,
        "models": store().models(),
        "online_agents": sum(1 for agent in agents if agent["online"]),
    }


@app.get("/api/models")
def models(request: Request):
    require_client(request)
    return {"models": store().models()}


@app.post("/api/separate")
async def separate(
    request: Request,
    file: UploadFile = File(...),
    device: str = Form("gpu"),
):
    require_client(request)
    job_id = uuid.uuid4().hex[:12]
    directory = JOB_DIR / job_id
    directory.mkdir(parents=True, exist_ok=True)
    suffix = Path(file.filename or ".wav").suffix.lower() or ".wav"
    target = directory / f"input{suffix}"
    total = 0
    with target.open("wb") as handle:
        while True:
            block = await file.read(1024 * 1024)
            if not block:
                break
            total += len(block)
            if total > MAX_UPLOAD_BYTES:
                raise HTTPException(status_code=413, detail="上传文件超过限制")
            handle.write(block)
    if total < 1024:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail="上传文件为空或过小")
    LOGGER.debug("relay create kind=separate id=%s bytes=%s device=%s", job_id, total, device)
    job = store().create(
        {
            "id": job_id,
            "kind": "separate",
            "device": device.lower(),
            "f0_device": "cpu",
            "model_id": "demucs",
            "model_label": "Demucs",
            "input_name": Path(file.filename or "audio.wav").name,
            "input_path": str(target),
            "params": {"task": "separate", "device": device.lower()},
        }
    )
    return {"ok": True, "job": public_job(job)}


@app.post("/api/convert")
async def convert(
    request: Request,
    file: UploadFile = File(...),
    device: str = Form("gpu"),
    f0_device: str = Form("cpu"),
    pitch: int = Form(0),
    index_rate: float = Form(0.3),
    protect: float = Form(0.33),
    rms_mix: float = Form(1.0),
    f0_method: str = Form("rmvpe"),
    runs: int = Form(1),
    model_id: str = Form("feiyu"),
    keep_accompaniment: bool = Form(True),
    vocal_gain_db: float = Form(0.0),
    accompaniment_gain_db: float = Form(0.0),
    segment_seconds: int = Form(60),
    segment_action: str = Form("merge"),
):
    require_client(request)
    job_id = uuid.uuid4().hex[:12]
    directory = JOB_DIR / job_id
    directory.mkdir(parents=True, exist_ok=True)
    suffix = Path(file.filename or ".wav").suffix.lower() or ".wav"
    target = directory / f"input{suffix}"
    total = 0
    try:
        with target.open("wb") as handle:
            while True:
                block = await file.read(1024 * 1024)
                if not block:
                    break
                total += len(block)
                if total > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="上传文件超过限制")
                handle.write(block)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    if total < 1024:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail="上传文件为空或过小")
    params = {
        "device": device.lower(),
        "f0_device": f0_device.lower(),
        "pitch": int(pitch),
        "index_rate": float(index_rate),
        "protect": float(protect),
        "rms_mix": float(rms_mix),
        "f0_method": f0_method,
        "runs": int(runs),
        "keep_accompaniment": bool(keep_accompaniment),
        "vocal_gain_db": float(vocal_gain_db),
        "accompaniment_gain_db": float(accompaniment_gain_db),
        "segment_seconds": int(segment_seconds),
        "segment_action": segment_action,
        "model_id": model_id,
    }
    LOGGER.debug("relay create kind=convert id=%s bytes=%s model=%s", job_id, total, model_id)
    job = store().create(
        {
            "id": job_id,
            "kind": "convert",
            "device": params["device"],
            "f0_device": params["f0_device"],
            "model_id": model_id,
            "model_label": model_id,
            "input_name": Path(file.filename or "audio.wav").name,
            "input_path": str(target),
            "params": params,
        }
    )
    return {"ok": True, "job": public_job(job)}


@app.post("/api/tts")
async def tts(
    request: Request,
    text: str = Form(...),
    device: str = Form("gpu"),
    f0_device: str = Form("cpu"),
    pitch: int = Form(0),
    index_rate: float = Form(0.3),
    protect: float = Form(0.33),
    rms_mix: float = Form(1.0),
    f0_method: str = Form("rmvpe"),
    tts_engine: str = Form("auto"),
    voice: str = Form(""),
    model_id: str = Form("feiyu"),
):
    require_client(request)
    text = (text or "").strip()
    if not text or len(text) > 1200:
        raise HTTPException(status_code=422, detail="文本必须为 1–1200 字")
    params = {
        "text": text,
        "device": device.lower(),
        "f0_device": f0_device.lower(),
        "pitch": int(pitch),
        "index_rate": float(index_rate),
        "protect": float(protect),
        "rms_mix": float(rms_mix),
        "f0_method": f0_method,
        "tts_engine": tts_engine,
        "voice": voice,
        "model_id": model_id,
    }
    job = store().create(
        {
            "id": uuid.uuid4().hex[:12],
            "kind": "tts",
            "device": params["device"],
            "f0_device": params["f0_device"],
            "model_id": model_id,
            "model_label": model_id,
            "input_name": "tts",
            "params": params,
        }
    )
    return {"ok": True, "job": public_job(job)}


def _job_or_404(job_id: str) -> dict[str, Any]:
    job = store().get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    return job


@app.get("/api/jobs/{job_id}")
def get_job(request: Request, job_id: str):
    require_client(request)
    return public_job(_job_or_404(job_id))


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(request: Request, job_id: str):
    require_client(request)
    if not store().cancel(job_id):
        raise HTTPException(status_code=409, detail="任务不存在或已结束")
    return {"ok": True}


@app.get("/api/jobs/{job_id}/input")
def job_input(request: Request, job_id: str):
    require_client(request)
    job = _job_or_404(job_id)
    path = Path(job.get("input_path", ""))
    if not path.is_file():
        raise HTTPException(status_code=404, detail="输入文件不存在")
    return FileResponse(path, filename=job.get("input_name") or path.name)


@app.get("/api/jobs/{job_id}/audio")
def job_audio(request: Request, job_id: str, format: str = "wav"):
    require_client(request)
    job = _job_or_404(job_id)
    if job.get("status") != "done":
        raise HTTPException(status_code=404, detail="结果尚未就绪")
    path = Path(job.get("mp3_path") if format.lower() == "mp3" else job.get("output_path"))
    if not path.is_file():
        raise HTTPException(status_code=404, detail="输出文件不存在")
    media = "audio/mpeg" if format.lower() == "mp3" else "audio/wav"
    return FileResponse(path, media_type=media, filename=f"easyrvc-{job_id}.{format.lower()}")


@app.get("/api/jobs/{job_id}/stems/{name}")
def job_stem(request: Request, job_id: str, name: str):
    require_client(request)
    job = _job_or_404(job_id)
    for item in job.get("stems") or []:
        if item.get("name") == name:
            path = Path(item.get("path", ""))
            if path.is_file():
                return FileResponse(path, media_type="audio/wav", filename=f"easyrvc-{job_id}-{name}.wav")
    raise HTTPException(status_code=404, detail="音轨文件不存在")


@app.get("/api/jobs/{job_id}/segments/{index}")
def job_segment(request: Request, job_id: str, index: int):
    require_client(request)
    job = _job_or_404(job_id)
    for item in job.get("segments") or []:
        if int(item.get("index", -1)) == index:
            path = Path(item.get("path", ""))
            if path.is_file():
                return FileResponse(path, media_type="audio/wav", filename=f"easyrvc-{job_id}-{index:03d}.wav")
    raise HTTPException(status_code=404, detail="分段文件不存在")


@app.get("/api/history")
def history(request: Request, limit: int = 50, offset: int = 0):
    require_client(request)
    return {"jobs": [public_job(job) for job in store().list(limit=limit, offset=offset)], "stats": store().stats()}


@app.get("/api/stats")
def stats(request: Request):
    require_client(request)
    return store().stats()


# ---------------------------------------------------------------- agent side
def _agent_job(job_id: str, agent_id: str) -> dict[str, Any]:
    """Load a job and make sure it still belongs to the calling agent."""
    job = _job_or_404(job_id)
    owner = str(job.get("agent_id") or "")
    if owner and owner != agent_id:
        raise HTTPException(status_code=409, detail="任务已重新分配给其他 Agent")
    return job


async def _save_upload(upload: UploadFile, target: Path, budget: dict[str, int]) -> int:
    """Stream an agent upload to disk, enforcing the per-job result budget."""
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


@app.post("/agent/register")
def agent_register(payload: dict[str, Any], request: Request):
    agent_id = require_agent(request)
    store().register_agent(
        agent_id,
        str(payload.get("name") or agent_id),
        payload.get("models") if isinstance(payload.get("models"), list) else [],
    )
    return {"ok": True, "agent_id": agent_id}


@app.get("/agent/poll")
async def agent_poll(request: Request, wait: int = 20):
    # Async on purpose: a synchronous long-poll occupied a worker thread for the
    # whole wait window and could exhaust the thread pool with a few agents.
    agent_id = require_agent(request)
    deadline = time.monotonic() + max(0, min(wait, 30))
    while True:
        job = await asyncio.to_thread(store().claim, agent_id)
        if job:
            LOGGER.debug("relay claim agent=%s job=%s kind=%s", agent_id, job.get("id"), job.get("kind"))
            task = public_job(job)
            task["kind"] = job["kind"]
            task["input_url"] = f"/agent/jobs/{job['id']}/input" if job.get("input_path") else ""
            return {"job": task, "queued": store().stats().get("queued", 0)}
        if time.monotonic() >= deadline:
            return {"job": None, "queued": store().stats().get("queued", 0)}
        await asyncio.sleep(0.8)


@app.post("/agent/jobs/{job_id}/heartbeat")
def agent_heartbeat(request: Request, job_id: str):
    agent_id = require_agent(request)
    job = _agent_job(job_id, agent_id)
    if job.get("status") in ("done", "failed", "cancelled"):
        return {"ok": True, "status": job["status"]}
    store().update(job_id, heartbeat_at=time.time())
    return {"ok": True, "status": job.get("status")}


@app.get("/agent/jobs/{job_id}/input")
def agent_job_input(request: Request, job_id: str):
    require_agent(request)
    job = _job_or_404(job_id)
    path = Path(job.get("input_path", ""))
    if not path.is_file():
        raise HTTPException(status_code=404, detail="输入文件不存在")
    return FileResponse(path, filename=job.get("input_name") or path.name)


@app.post("/agent/jobs/{job_id}/progress")
def agent_progress(request: Request, job_id: str, payload: dict[str, Any]):
    agent_id = require_agent(request)
    job = _agent_job(job_id, agent_id)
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


@app.post("/agent/jobs/{job_id}/complete")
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
    job = _agent_job(job_id, agent_id)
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
        if await _save_upload(file, output, budget):
            output_path = str(output)
        else:
            output.unlink(missing_ok=True)
    mp3_path = ""
    if mp3 is not None:
        target = directory / "output.mp3"
        if await _save_upload(mp3, target, budget):
            mp3_path = str(target)
        else:
            target.unlink(missing_ok=True)
    segment_info = []
    for index, segment in enumerate(segments):
        target = directory / f"segment-{index:03d}.wav"
        if not await _save_upload(segment, target, budget):
            target.unlink(missing_ok=True)
            continue
        segment_info.append({"index": index, "path": str(target), "name": segment.filename or target.name})
    stem_info = []
    for stem in stems:
        name = Path(stem.filename or "stem.wav").stem.replace(" ", "-")[:40] or "stem"
        target = directory / f"stem-{name}.wav"
        if not await _save_upload(stem, target, budget):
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


@app.post("/agent/jobs/{job_id}/fail")
def agent_fail(request: Request, job_id: str, payload: dict[str, Any]):
    agent_id = require_agent(request)
    job = _agent_job(job_id, agent_id)
    if job.get("status") == "cancelled":
        return {"ok": True}
    updated = store().update(
        job_id,
        status="failed",
        stage="失败",
        error=str(payload.get("error") or "本地转换失败")[:1000],
    )
    return {"ok": True, "job": public_job(updated)}
