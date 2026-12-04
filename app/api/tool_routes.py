"""External tools: status, manual override, probe and one-click install."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from .. import tools

router = APIRouter(tags=["tools"])


@router.get("/api/tools")
def list_tools():
    """Every dependency with its resolved path, version and install progress."""
    return tools.manager().snapshot()


@router.post("/api/tools/test")
def test_tool(payload: dict[str, Any]):
    """Probe one tool; ``path`` lets the WebUI test a path before saving it."""
    tool_id = str(payload.get("id") or "").strip()
    if tool_id not in tools.TOOLS_BY_ID:
        raise HTTPException(status_code=422, detail="不认识的组件")
    raw = payload.get("path")
    path = None if raw is None else str(raw)
    result = tools.manager().probe(tool_id, path)
    return {"ok": True, "result": result}


@router.put("/api/tools")
def save_tools(payload: dict[str, Any]):
    """Save manual paths; an empty string clears the override."""
    raw = payload.get("paths")
    if raw is None and "id" in payload:
        raw = {str(payload.get("id")): payload.get("path", "")}
    if not isinstance(raw, dict):
        raise HTTPException(status_code=422, detail="paths 必须是对象")
    try:
        saved = tools.manager().save_paths(raw)
    except KeyError as exc:
        raise HTTPException(status_code=422, detail=f"未知组件：{exc.args[0]}") from exc
    return {"ok": True, "paths": saved, **tools.manager().snapshot()}


@router.post("/api/tools/install")
def install_tool(payload: dict[str, Any] | None = None):
    """Download and unpack a tool in the background (ffmpeg) or pip install it."""
    tool_id = str((payload or {}).get("id") or "").strip()
    if tool_id not in tools.TOOLS_BY_ID:
        raise HTTPException(status_code=422, detail="不认识的组件")
    try:
        snapshot = tools.manager().install(tool_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return snapshot


@router.post("/api/tools/cancel")
def cancel_install():
    """Stop the running install; a partial archive resumes next time."""
    return tools.manager().cancel()
