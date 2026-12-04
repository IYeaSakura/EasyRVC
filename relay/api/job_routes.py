"""Conversion entrypoints on the relay: upload a file, queue it, serve results."""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from ..config import JOB_DIR, MAX_UPLOAD_BYTES
from ..logging_setup import LOGGER
from .deps import job_or_404, public_job, require_client, require_kind, store

router = APIRouter(tags=["jobs"])

MIN_UPLOAD_BYTES = 1024


def _convert_params(
    device: str,
    f0_device: str,
    pitch: int,
    index_rate: float,
    protect: float,
    rms_mix: float,
    f0_method: str,
    runs: int,
    model_id: str,
    keep_accompaniment: bool,
    vocal_gain_db: float,
    accompaniment_gain_db: float,
    segment_seconds: int,
    segment_action: str,
) -> dict[str, Any]:
    """The exact parameter set a node needs to reproduce a conversion."""
    return {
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


async def _receive(file: UploadFile, job_id: str) -> tuple[Path, int]:
    """Stream a client upload into the job directory."""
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
    if total < MIN_UPLOAD_BYTES:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail="上传文件为空或过小")
    return target, total


def _create(kind: str, job_id: str, params: dict[str, Any], target: Path, name: str) -> dict[str, Any]:
    """Persist a queued job pointing at an input file already on disk."""
    LOGGER.debug("relay create kind=%s id=%s model=%s", kind, job_id, params.get("model_id"))
    return store().create(
        {
            "id": job_id,
            "kind": kind,
            "device": params.get("device", "gpu"),
            "f0_device": params.get("f0_device", "cpu"),
            "model_id": params.get("model_id", "feiyu"),
            "model_label": params.get("model_id", "feiyu"),
            "input_name": name,
            "input_path": str(target),
            "params": params,
        }
    )


@router.post("/api/convert")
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
    target, _ = await _receive(file, job_id)
    params = _convert_params(
        device,
        f0_device,
        pitch,
        index_rate,
        protect,
        rms_mix,
        f0_method,
        runs,
        model_id,
        keep_accompaniment,
        vocal_gain_db,
        accompaniment_gain_db,
        segment_seconds,
        segment_action,
    )
    job = _create(
        "convert", job_id, params, target, Path(file.filename or "audio.wav").name
    )
    return {"ok": True, "job": public_job(job)}


@router.post("/api/separate")
async def separate(
    request: Request,
    file: UploadFile = File(...),
    device: str = Form("gpu"),
):
    require_client(request)
    device = (device or "gpu").lower()
    job_id = uuid.uuid4().hex[:12]
    target, _ = await _receive(file, job_id)
    job = _create(
        "separate",
        job_id,
        {"task": "separate", "device": device, "f0_device": "cpu", "model_id": "demucs"},
        target,
        Path(file.filename or "audio.wav").name,
    )
    return {"ok": True, "job": public_job(job)}


@router.post("/api/tts")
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


@router.post("/api/jobs/{job_id}/convert")
async def convert_from_job(
    request: Request,
    job_id: str,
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
    """Cover a finished job's audio without the browser moving any bytes."""
    require_client(request)
    source = job_or_404(job_id)
    if source.get("status") != "done":
        raise HTTPException(status_code=409, detail="该任务尚未完成，暂时没有音频结果")
    audio = Path(source.get("output_path") or "")
    if not audio.is_file() or audio.stat().st_size < MIN_UPLOAD_BYTES:
        raise HTTPException(status_code=409, detail="该任务没有可用的音频结果")
    params = _convert_params(
        device,
        f0_device,
        pitch,
        index_rate,
        protect,
        rms_mix,
        f0_method,
        runs,
        model_id,
        keep_accompaniment,
        vocal_gain_db,
        accompaniment_gain_db,
        segment_seconds,
        segment_action,
    )
    job_id_new = uuid.uuid4().hex[:12]
    directory = JOB_DIR / job_id_new
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"input{audio.suffix.lower() or '.wav'}"
    try:
        shutil.copy2(audio, target)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"复制结果音频失败：{exc}") from exc
    song = (source.get("metrics") or {}).get("song") or {}
    name = str(song.get("title") or source.get("input_name") or audio.stem)[:60]
    job = _create(
        "convert",
        job_id_new,
        params,
        target,
        f"{name}{target.suffix}",
    )
    return {"ok": True, "job": public_job(job)}


# ------------------------------------------------------------- job inspection
@router.get("/api/jobs/{job_id}")
def get_job(request: Request, job_id: str):
    require_client(request)
    return public_job(job_or_404(job_id))


@router.post("/api/jobs/{job_id}/cancel")
def cancel_job(request: Request, job_id: str):
    require_client(request)
    if not store().cancel(job_id):
        raise HTTPException(status_code=409, detail="任务不存在或已结束")
    return {"ok": True}


@router.get("/api/jobs/{job_id}/input")
def job_input(request: Request, job_id: str):
    require_client(request)
    job = job_or_404(job_id)
    path = Path(job.get("input_path", ""))
    if not path.is_file():
        raise HTTPException(status_code=404, detail="输入文件不存在")
    return FileResponse(path, filename=job.get("input_name") or path.name)


@router.get("/api/jobs/{job_id}/audio")
def job_audio(request: Request, job_id: str, format: str = "wav"):
    require_client(request)
    job = job_or_404(job_id)
    if job.get("status") != "done":
        raise HTTPException(status_code=404, detail="结果尚未就绪")
    wanted_mp3 = format.lower() == "mp3"
    path = Path(job.get("mp3_path") if wanted_mp3 else job.get("output_path"))
    if not path.is_file():
        raise HTTPException(status_code=404, detail="输出文件不存在")
    media = "audio/mpeg" if wanted_mp3 else "audio/wav"
    return FileResponse(
        path, media_type=media, filename=f"easyrvc-{job_id}.{'mp3' if wanted_mp3 else 'wav'}"
    )


@router.get("/api/jobs/{job_id}/stems/{name}")
def job_stem(request: Request, job_id: str, name: str):
    require_client(request)
    job = job_or_404(job_id)
    for item in job.get("stems") or []:
        if item.get("name") == name:
            path = Path(item.get("path", ""))
            if path.is_file():
                return FileResponse(
                    path, media_type="audio/wav", filename=f"easyrvc-{job_id}-{name}.wav"
                )
    raise HTTPException(status_code=404, detail="音轨文件不存在")


@router.get("/api/jobs/{job_id}/segments/{index}")
def job_segment(request: Request, job_id: str, index: int):
    require_client(request)
    job = job_or_404(job_id)
    require_kind(job, "convert", "tts", "song_fetch")
    for item in job.get("segments") or []:
        if int(item.get("index", -1)) == index:
            path = Path(item.get("path", ""))
            if path.is_file():
                return FileResponse(
                    path, media_type="audio/wav", filename=f"easyrvc-{job_id}-{index:03d}.wav"
                )
    raise HTTPException(status_code=404, detail="分段文件不存在")
