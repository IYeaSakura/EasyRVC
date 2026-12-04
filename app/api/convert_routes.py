"""Conversion entrypoints: upload, separation, TTS and re-using a result."""

from __future__ import annotations

import re
import shutil
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool

from .. import separator, tts
from ..audio import AudioError, probe_audio
from ..config import (
    DEFAULT_MODEL_ID,
    JOB_DIR,
    MAX_DURATION_SECONDS,
    MAX_UPLOAD_BYTES,
    get_model,
    get_models,
    recommended_offline_payload,
)
from ..services.conversion import ConversionSettings
from ..services.errors import ServiceError
from ..services.uploads import UploadService
from .deps import db, http_error, jobs, realtime_manager

router = APIRouter(tags=["convert"])

UPLOAD_DIR = JOB_DIR / "_uploads"


def uploads() -> UploadService:
    return UploadService(
        UPLOAD_DIR,
        max_bytes=MAX_UPLOAD_BYTES,
        max_duration=MAX_DURATION_SECONDS,
    )


def settings(**values: Any) -> ConversionSettings:
    try:
        return ConversionSettings.build(**values)
    except ServiceError as exc:
        raise http_error(exc) from exc


def _guard_engine_idle() -> None:
    if realtime_manager().active:
        raise HTTPException(
            status_code=409, detail="变声器正在运行，请先停止实时变声再提交离线任务"
        )


def _public(job: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "job": jobs().public(db().get(job["id"]) or job)}


# --------------------------------------------------------------------- routes
@router.get("/api/separate/backends")
def separate_backends():
    """The separation backends and their availability."""
    from .. import separator as separator_module

    state = separator_module.status()
    return {
        "backends": state["backends"],
        "recommended": state["recommended_backend"],
        "best": state["best_backend"],
    }


@router.get("/api/convert/recommended")
def convert_recommended():
    """The enhancement profile the WebUI applies in 新手 mode."""
    return {"recommended": recommended_offline_payload()}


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
    model_id: str = Form(DEFAULT_MODEL_ID),
    keep_accompaniment: bool = Form(True),
    vocal_gain_db: float = Form(0.0),
    accompaniment_gain_db: float = Form(0.0),
    segment_seconds: int = Form(60),
    segment_action: str = Form("merge"),
    f0_min: int = Form(55),
    f0_max: int = Form(1100),
    f0_clip: bool = Form(True),
    octave_protect: bool = Form(True),
    index_smoothing: float = Form(0.75),
    clear_protect: float = Form(0.33),
    post_chain: bool = Form(False),
    loudness_normalize: bool = Form(False),
    separation_backend: str = Form("htdemucs"),
    separation_shifts: int = Form(1),
    separation_overlap: float = Form(0.25),
    residual_suppression: float = Form(0.0),
    denoise: float = Form(0.0),
):
    _guard_engine_idle()
    config = settings(
        device=device,
        f0_device=f0_device,
        pitch=pitch,
        index_rate=index_rate,
        protect=protect,
        rms_mix=rms_mix,
        f0_method=f0_method,
        model_id=model_id,
        keep_accompaniment=keep_accompaniment,
        vocal_gain_db=vocal_gain_db,
        accompaniment_gain_db=accompaniment_gain_db,
        segment_seconds=segment_seconds,
        segment_action=segment_action,
        f0_min=f0_min,
        f0_max=f0_max,
        f0_clip=f0_clip,
        octave_protect=octave_protect,
        index_smoothing=index_smoothing,
        clear_protect=clear_protect,
        post_chain=post_chain,
        loudness_normalize=loudness_normalize,
        separation_backend=separation_backend,
        separation_shifts=separation_shifts,
        separation_overlap=separation_overlap,
        residual_suppression=residual_suppression,
        denoise=denoise,
    )
    try:
        stored = await uploads().save(file)
    except ServiceError as exc:
        raise http_error(exc) from exc
    job = jobs().create(
        input_path=stored.path,
        input_name=stored.name,
        **config.as_job_kwargs(),
    )
    db().update(job["id"], input_duration=round(stored.info.duration, 3))
    return _public(job)


@router.post("/api/separate")
async def separate_only(
    request: Request,
    file: UploadFile = File(...),
    device: str = Form("gpu"),
    backend: str = Form("htdemucs"),
    shifts: int = Form(1),
    overlap: float = Form(0.25),
    residual_suppression: float = Form(0.0),
    denoise: float = Form(0.0),
):
    """Demucs-only task: return vocals and accompaniment, no RVC conversion."""
    _guard_engine_idle()
    device = device.lower().strip()
    if device not in ("gpu", "cpu"):
        raise HTTPException(status_code=422, detail="device 必须是 gpu 或 cpu")
    if not separator.status()["ready"]:
        raise HTTPException(status_code=409, detail="Demucs 人声分离未就绪")
    try:
        stored = await uploads().save(file)
    except ServiceError as exc:
        raise http_error(exc) from exc
    try:
        model = get_model(DEFAULT_MODEL_ID)
    except KeyError:
        model = next(iter(get_models(refresh=True).values()))
    job = jobs().create(
        input_path=stored.path,
        input_name=stored.name,
        model=model,
        device=device,
        f0_device="cpu",
        pitch=0,
        index_rate=0,
        protect=0.33,
        rms_mix=1.0,
        f0_method="rmvpe",
        keep_accompaniment=True,
        segment_seconds=0,
        segment_action="merge",
        extra_params={
            "task": "separate",
            "separation_backend": backend,
            "separation_shifts": shifts,
            "separation_overlap": overlap,
            "residual_suppression": residual_suppression,
            "denoise": denoise,
        },
    )
    db().update(job["id"], input_duration=round(stored.info.duration, 3))
    return _public(job)


@router.post("/api/tts")
async def tts_generate(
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
    model_id: str = Form(DEFAULT_MODEL_ID),
):
    if realtime_manager().active:
        raise HTTPException(status_code=409, detail="变声器正在运行，请先停止实时变声")
    text = (text or "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="文本不能为空")
    if len(text) > tts.MAX_TEXT:
        raise HTTPException(status_code=422, detail=f"文本最多 {tts.MAX_TEXT} 字")
    config = settings(
        device=device,
        f0_device=f0_device,
        pitch=pitch,
        index_rate=index_rate,
        protect=protect,
        rms_mix=rms_mix,
        f0_method=f0_method,
        model_id=model_id,
        keep_accompaniment=False,
        segment_seconds=0,
        segment_action="merge",
    )

    directory = JOB_DIR / "_tts"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{uuid.uuid4().hex}.wav"
    try:
        synth = await run_in_threadpool(tts.synthesize, text, target, tts_engine, voice)
        info = probe_audio(target)
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if info.duration < 0.4:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail="合成音频过短")

    job = jobs().create(
        input_path=target,
        input_name=f"tts-{uuid.uuid4().hex[:6]}.wav",
        extra_params={
            "source": "tts",
            "tts_text": text,
            "tts_engine": synth.get("engine"),
            "tts_voice": synth.get("voice"),
            "tts_synth_s": synth.get("seconds"),
        },
        **config.as_job_kwargs(),
    )
    db().update(job["id"], input_duration=round(info.duration, 3))
    return _public(job)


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
    model_id: str = Form(DEFAULT_MODEL_ID),
    keep_accompaniment: bool = Form(True),
    vocal_gain_db: float = Form(0.0),
    accompaniment_gain_db: float = Form(0.0),
    segment_seconds: int = Form(60),
    segment_action: str = Form("merge"),
):
    """Feed a finished job's audio into a conversion without moving bytes.

    The get-song tab uses this to turn a fetched song into a cover in one step;
    a separation result works the same way.
    """
    _guard_engine_idle()
    source = db().get(job_id)
    if not source:
        raise HTTPException(status_code=404, detail="任务不存在")
    if source.get("status") != "done":
        raise HTTPException(status_code=409, detail="该任务尚未完成，暂时没有音频结果")
    audio = Path(source.get("output_path") or "")
    if not audio.is_file() or audio.stat().st_size < 1024:
        raise HTTPException(status_code=409, detail="该任务没有可用的音频结果")
    try:
        info = probe_audio(audio)
    except AudioError as exc:
        raise HTTPException(status_code=422, detail=f"结果音频无法读取：{exc}") from exc
    if info.duration < 0.6:
        raise HTTPException(status_code=422, detail="音频太短，至少需要 0.6 秒")
    if info.duration > MAX_DURATION_SECONDS:
        raise HTTPException(
            status_code=422,
            detail=f"音频超过 {MAX_DURATION_SECONDS:.0f} 秒上限，请先取片段",
        )
    config = settings(
        device=device,
        f0_device=f0_device,
        pitch=pitch,
        index_rate=index_rate,
        protect=protect,
        rms_mix=rms_mix,
        f0_method=f0_method,
        model_id=model_id,
        keep_accompaniment=keep_accompaniment,
        vocal_gain_db=vocal_gain_db,
        accompaniment_gain_db=accompaniment_gain_db,
        segment_seconds=segment_seconds,
        segment_action=segment_action,
    )
    suffix = audio.suffix.lower() or ".wav"
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    temporary = UPLOAD_DIR / f"{uuid.uuid4().hex}{suffix}"
    try:
        shutil.copy2(audio, temporary)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"复制结果音频失败：{exc}") from exc
    song = (source.get("metrics") or {}).get("song") or {}
    base = re.sub(r'[\\/:*?"<>|]+', "_", str(song.get("title") or "")).strip("._ ")[:60]
    try:
        job = jobs().create(
            input_path=temporary,
            input_name=(base or audio.stem) + suffix,
            **config.as_job_kwargs(),
        )
    except Exception as exc:
        temporary.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=f"创建转换任务失败：{exc}") from exc
    db().update(job["id"], input_duration=round(info.duration, 3))
    return _public(job)
