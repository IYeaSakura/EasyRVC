"""Health, runtime snapshot, debug logs and TTS voice metadata."""

from __future__ import annotations

import sys

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from .. import separator, tts
from ..config import (
    DEFAULT_MODEL_ID,
    MAX_UPLOAD_BYTES,
    SUPPORTED_EXTENSIONS,
    get_models,
)
from ..logging_setup import LEVEL_NAME, LOG_PATH, tail as tail_log
from .deps import APP_VERSION, REALTIME_ENABLED, auth_store, engine, realtime_manager

router = APIRouter(tags=["system"])


@router.get("/api/health")
def health():
    return {"status": "ok", "version": APP_VERSION, "auth": auth_store().enabled}


@router.get("/api/debug/logs")
def debug_logs(lines: int = 300):
    return {"path": str(LOG_PATH), "level": LEVEL_NAME, "lines": tail_log(lines)}


@router.get("/api/debug/logs/download")
def debug_logs_download():
    if not LOG_PATH.is_file():
        raise HTTPException(status_code=404, detail="日志文件尚未生成")
    return FileResponse(
        LOG_PATH,
        media_type="text/plain; charset=utf-8",
        filename="easyrvc-debug.log",
    )


@router.get("/api/tts/status")
def tts_status():
    return tts.status()


@router.get("/api/tts/voices")
def tts_voices():
    return tts.voices()


@router.get("/api/system")
def system():
    models = {key: item.public() for key, item in get_models(refresh=True).items()}
    default = models.get(DEFAULT_MODEL_ID)
    return {
        "version": APP_VERSION,
        "python": sys.version.split()[0],
        "models": models,
        "default_model": DEFAULT_MODEL_ID,
        "default_model_ready": bool(default and default.get("ready")),
        "engine": engine().status(),
        "runtime": engine().system_info(),
        "separation": separator.status(),
        "tts": tts.status(),
        "realtime": {**realtime_manager().status(), "available": REALTIME_ENABLED},
        "limits": {
            "max_upload_mb": round(MAX_UPLOAD_BYTES / (1024 * 1024), 1),
            "max_duration_s": 600,
            "formats": sorted(SUPPORTED_EXTENSIONS),
        },
    }
