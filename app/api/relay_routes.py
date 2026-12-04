"""Relay agent configuration."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from ..engine import EngineError
from .deps import relay_node

router = APIRouter(tags=["relay"])


@router.get("/api/relay/status")
def relay_status():
    return relay_node().public()


@router.get("/api/relay/config")
def relay_config():
    return relay_node().public()


@router.put("/api/relay/config")
def save_relay_config(payload: dict[str, Any]):
    try:
        return {"ok": True, "relay": relay_node().save(payload)}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"启动 Agent 失败：{exc}") from exc


@router.post("/api/relay/start")
def start_relay_agent():
    try:
        return {"ok": True, "relay": relay_node().start()}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"启动 Agent 失败：{exc}") from exc


@router.post("/api/relay/stop")
def stop_relay_agent():
    return {"ok": True, "relay": relay_node().stop()}


@router.post("/api/relay/mode")
def set_relay_node_mode(payload: dict[str, Any]):
    enabled = bool(payload.get("enabled", False))
    return {"ok": True, "relay": relay_node().set_node_mode(enabled)}


@router.post("/api/relay/test")
def test_relay_agent():
    try:
        return {"ok": True, "test": relay_node().test(), "relay": relay_node().public()}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"连接测试失败：{exc}") from exc
