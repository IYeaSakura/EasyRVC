"""FastAPI entrypoint for EasyRVC."""

from __future__ import annotations

import csv
import io
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .audio import AudioError, probe_audio
from .config import (
    DEFAULT_MODEL_ID,
    JOB_DIR,
    MAX_UPLOAD_BYTES,
    SUPPORTED_EXTENSIONS,
    WEB_DIR,
    ensure_directories,
    get_model,
    get_models,
)
from .db import Database
from .engine import EngineError, RVCEngine
from .jobs import JobManager

APP_VERSION = "1.0.0"
_db: Database | None = None
_engine: RVCEngine | None = None
_jobs: JobManager | None = None


def db() -> Database:
    if _db is None:
        raise RuntimeError("database is not initialized")
    return _db


def engine() -> RVCEngine:
    if _engine is None:
        raise RuntimeError("engine is not initialized")
    return _engine


def jobs() -> JobManager:
    if _jobs is None:
        raise RuntimeError("job manager is not initialized")
    return _jobs


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _db, _engine, _jobs
    ensure_directories()
    _db = Database()
    interrupted = _db.mark_unfinished()
    _engine = RVCEngine()
    _jobs = JobManager(_db, _engine)
    app.state.interrupted = interrupted
    try:
        yield
    finally:
        if _jobs is not None:
            _jobs.shutdown()
        if _engine is not None:
            _engine.unload()
        if _db is not None:
            _db.close()


app = FastAPI(
    title="EasyRVC",
    version=APP_VERSION,
    description="A small PyTorch + FastAPI RVC voice-conversion lab.",
    lifespan=lifespan,
)

WEB_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/api/health")
def health():
    return {"status": "ok", "version": APP_VERSION}


@app.get("/api/system")
def system():
    models = {key: state.public() for key, state in get_models(refresh=False).items()}
    default = models.get(DEFAULT_MODEL_ID)
    return {
        "version": APP_VERSION,
        "python": __import__("sys").version.split()[0],
        "models": models,
        "default_model": DEFAULT_MODEL_ID,
        "default_model_ready": bool(default and default.get("ready")),
        "engine": engine().status(),
        "runtime": engine().system_info(),
        "limits": {
            "max_upload_mb": round(MAX_UPLOAD_BYTES / (1024 * 1024), 1),
            "max_duration_s": 600,
            "formats": sorted(SUPPORTED_EXTENSIONS),
        },
    }


@app.get("/api/models")
def models():
    return {"models": [state.public() for state in get_models(refresh=False).values()]}


@app.post("/api/engine/load")
def load_engine(payload: dict[str, Any]):
    device = str(payload.get("device", "gpu"))
    f0_device = str(payload.get("f0_device", "cpu"))
    model_id = str(payload.get("model_id", DEFAULT_MODEL_ID))
    try:
        loaded, seconds = engine().ensure_loaded(model_id, device, f0_device)
        return {
            "ok": True,
            "load_seconds": seconds,
            "device": loaded.device,
            "f0_device": loaded.f0_device,
            "model_id": loaded.model.id,
            "status": engine().status(),
        }
    except EngineError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/engine/unload")
def unload_engine():
    engine().unload()
    return {"ok": True, "status": engine().status()}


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
    model_id: str = Form(DEFAULT_MODEL_ID),
):
    device = device.lower().strip()
    f0_device = f0_device.lower().strip()
    if device not in ("gpu", "cpu"):
        raise HTTPException(status_code=422, detail="device 必须是 gpu 或 cpu")
    if f0_device not in ("gpu", "cpu"):
        raise HTTPException(status_code=422, detail="f0_device 必须是 gpu 或 cpu")
    if not (-24 <= pitch <= 24):
        raise HTTPException(status_code=422, detail="音高必须在 -24 到 +24 半音之间")
    if not (0 <= index_rate <= 1):
        raise HTTPException(status_code=422, detail="索引率必须在 0 到 1 之间")
    if not (0 <= protect <= 0.5):
        raise HTTPException(status_code=422, detail="保护值必须在 0 到 0.5 之间")
    if not (0 <= rms_mix <= 1):
        raise HTTPException(status_code=422, detail="RMS 混合必须在 0 到 1 之间")
    if f0_method not in ("rmvpe", "yin"):
        raise HTTPException(status_code=422, detail="f0_method 必须是 rmvpe 或 yin")
    if not (1 <= runs <= 5):
        raise HTTPException(status_code=422, detail="重复运行次数必须是 1 到 5")

    try:
        model = get_model(model_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not model.ready:
        raise HTTPException(
            status_code=409,
            detail="模型未就绪：" + "；".join(model.problems),
        )

    filename = Path(file.filename or "audio.wav").name
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=415,
            detail=f"不支持的格式 {suffix or '(无扩展名)'}；支持 "
            + "、".join(sorted(SUPPORTED_EXTENSIONS)),
        )

    upload_dir = JOB_DIR / "_uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    temporary = upload_dir / f"{uuid.uuid4().hex}{suffix}"
    total = 0
    try:
        with temporary.open("wb") as handle:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=f"文件超过 {MAX_UPLOAD_BYTES // (1024 * 1024)}MB 上限",
                    )
                handle.write(chunk)
        if total < 1024:
            raise HTTPException(status_code=422, detail="上传文件为空或过小")
        try:
            info = probe_audio(temporary)
        except AudioError as exc:
            raise HTTPException(status_code=422, detail=f"无法识别音频: {exc}") from exc
        if info.duration < 0.6:
            raise HTTPException(status_code=422, detail="音频太短，至少需要 0.6 秒")
        if info.duration > 600:
            raise HTTPException(status_code=422, detail="音频超过 10 分钟上限")
    except HTTPException:
        temporary.unlink(missing_ok=True)
        raise
    except Exception as exc:
        temporary.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=f"保存上传失败: {exc}") from exc

    job = jobs().create(
        input_path=temporary,
        input_name=filename,
        model=model,
        device=device,
        f0_device=f0_device,
        pitch=pitch,
        index_rate=index_rate,
        protect=protect,
        rms_mix=rms_mix,
        f0_method=f0_method,
        runs=runs,
    )
    job["input_duration"] = round(info.duration, 3)
    jobs().db.update(job["id"], input_duration=round(info.duration, 3))
    return {"ok": True, "job": jobs().public(jobs().db.get(job["id"]) or job)}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    job = jobs().get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    return job


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    if not jobs().cancel(job_id):
        raise HTTPException(status_code=409, detail="任务不存在或已经结束")
    return {"ok": True}


@app.get("/api/jobs/{job_id}/input")
def job_input(job_id: str):
    job = db().get(job_id)
    if not job or not job.get("input_path"):
        raise HTTPException(status_code=404, detail="输入音频不存在")
    path = Path(job["input_path"])
    if not path.is_file():
        raise HTTPException(status_code=404, detail="输入音频文件已丢失")
    media = SUPPORTED_EXTENSIONS.get(path.suffix.lower(), "application/octet-stream")
    return FileResponse(path, media_type=media, filename=job.get("input_name") or path.name)


@app.get("/api/jobs/{job_id}/audio")
def job_audio(job_id: str, format: str = "wav"):
    job = db().get(job_id)
    if not job or job.get("status") != "done":
        raise HTTPException(status_code=404, detail="转换结果尚未就绪")
    if format.lower() == "mp3":
        path = jobs().ensure_mp3(job)
        if path is None:
            raise HTTPException(status_code=501, detail="MP3 编码器不可用，请下载 WAV")
        return FileResponse(path, media_type="audio/mpeg", filename=f"easyrvc-{job_id}.mp3")
    if not job.get("output_path"):
        raise HTTPException(status_code=404, detail="输出文件不存在")
    path = Path(job["output_path"])
    if not path.is_file():
        raise HTTPException(status_code=404, detail="输出文件已丢失")
    return FileResponse(path, media_type="audio/wav", filename=f"easyrvc-{job_id}.wav")


@app.get("/api/history")
def history(limit: int = 50, offset: int = 0, device: str | None = None, status: str | None = None):
    return {
        "jobs": jobs().list(limit=limit, offset=offset, device=device, status=status),
        "stats": db().stats(),
    }


@app.get("/api/stats")
def stats():
    data = db().stats()
    data["system"] = engine().system_info()
    return data


@app.get("/api/history.csv")
def history_csv():
    records = db().recent_done(2000)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "created_at",
            "job_id",
            "status",
            "device",
            "f0_device",
            "model",
            "input",
            "audio_seconds",
            "run",
            "elapsed_seconds",
            "rtf",
            "speed_x",
            "f0_seconds",
            "inference_seconds",
            "peak_vram_mb",
            "cpu_percent",
            "pitch",
            "index_rate",
            "protect",
            "rms_mix",
            "f0_method",
        ]
    )
    for job in records:
        params = job.get("params") or {}
        runs = job.get("runs") or []
        if not runs:
            runs = [{}]
        for run in runs:
            writer.writerow(
                [
                    job.get("created_at"),
                    job.get("id"),
                    job.get("status"),
                    job.get("device"),
                    job.get("f0_device"),
                    job.get("model_label"),
                    job.get("input_name"),
                    job.get("input_duration"),
                    run.get("run", ""),
                    run.get("elapsed_s", job.get("elapsed")),
                    run.get("rtf", (job.get("metrics") or {}).get("rtf")),
                    run.get("speed_x", (job.get("metrics") or {}).get("speed_x")),
                    run.get("f0_s"),
                    run.get("inference_s"),
                    run.get("peak_vram_mb"),
                    run.get("cpu_percent"),
                    params.get("pitch"),
                    params.get("index_rate"),
                    params.get("protect"),
                    params.get("rms_mix"),
                    params.get("f0_method"),
                ]
            )
    response = StreamingResponse(
        iter([buffer.getvalue()]), media_type="text/csv; charset=utf-8"
    )
    response.headers["Content-Disposition"] = 'attachment; filename="easyrvc-research.csv"'
    return response


@app.delete("/api/history")
def clear_history():
    db().delete_all()
    return {"ok": True}


@app.exception_handler(EngineError)
async def engine_error_handler(request: Request, exc: EngineError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})
