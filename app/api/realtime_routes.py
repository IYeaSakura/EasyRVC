"""Realtime voice changer endpoints.

Kept separate from the relay router: the two features share nothing except a
GPU, and the relay API is public while this one is strictly local/admin.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from ..engine import EngineError
from ..realtime import RealtimeError
from ..realtime.config import recommended_payload
from .deps import REALTIME_ENABLED, engine, realtime_manager

router = APIRouter(tags=["realtime"])


def _enabled() -> None:
    if not REALTIME_ENABLED:
        raise HTTPException(status_code=404, detail="实时变声已禁用")


@router.get("/api/realtime/presets")
def realtime_presets():
    _enabled()
    return realtime_manager().presets()


@router.get("/api/realtime/recommended")
def realtime_recommended():
    """The configuration the interface applies in 新手 mode."""
    _enabled()
    return {"recommended": recommended_payload()}


@router.get("/api/realtime/devices")
def realtime_devices():
    _enabled()
    return realtime_manager().devices()


@router.get("/api/realtime/status")
def realtime_status():
    _enabled()
    return {**realtime_manager().status(), "available": True}


@router.post("/api/realtime/start")
def realtime_start(payload: dict[str, Any]):
    _enabled()
    try:
        return {"ok": True, "status": realtime_manager().start(payload)}
    except RealtimeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except EngineError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/realtime/stop")
def realtime_stop():
    _enabled()
    realtime_manager().stop()
    return {"ok": True, "status": realtime_manager().status()}


@router.get("/api/realtime/engine")
def realtime_engine():
    _enabled()
    """What the session would load, without opening any device."""
    return engine().status()
