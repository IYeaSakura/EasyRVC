"""Get-song routes: search public sources, fetch audio, recent fetches."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.concurrency import run_in_threadpool

from .. import songfetch
from ..config import MAX_DURATION_SECONDS
from ..logging_setup import LOGGER
from .deps import db, jobs

router = APIRouter(tags=["song"])


@router.get("/api/songs/sources")
def song_sources():
    """Which platforms this node can actually reach right now."""
    return {
        "ok": True,
        "enabled": songfetch.enabled(),
        "sources": songfetch.sources_status(),
    }


@router.post("/api/songs/search")
async def song_search(payload: dict[str, Any]):
    """Search every selected platform; runs here, never on the relay."""
    if not songfetch.enabled():
        raise HTTPException(status_code=409, detail="取歌功能已关闭（EASYRVC_SONG_FETCH=0）")
    query = str(payload.get("query") or "").strip()
    if not query:
        raise HTTPException(status_code=422, detail="请输入歌名、歌手或链接")
    if len(query) > 200:
        raise HTTPException(status_code=422, detail="搜索词不能超过 200 字")
    try:
        limit = int(payload.get("limit") or 8)
    except (TypeError, ValueError):
        limit = 8
    try:
        result = await run_in_threadpool(
            songfetch.search, query, payload.get("sources"), limit
        )
    except songfetch.SongError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        LOGGER.exception("song search failed query=%s", query)
        raise HTTPException(status_code=500, detail=f"搜索失败：{exc}") from exc
    return {
        "ok": True,
        "search": {"id": uuid.uuid4().hex[:12], "status": "done", **result},
    }


@router.post("/api/songs/fetch")
def song_fetch(payload: dict[str, Any]):
    """Queue a get-song job: download the source and extract a WAV."""
    if not songfetch.enabled():
        raise HTTPException(status_code=409, detail="取歌功能已关闭（EASYRVC_SONG_FETCH=0）")
    url = str(payload.get("url") or "").strip()
    if not url:
        raise HTTPException(status_code=422, detail="缺少歌曲或视频链接")
    if not url.lower().startswith(("http://", "https://")) or len(url) > 2048:
        raise HTTPException(status_code=422, detail="只支持 http/https 链接")
    try:
        start = float(payload.get("start") or 0)
        duration = float(payload.get("duration") or 0)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="片段起点和时长必须是数字") from exc
    if start < 0 or duration < 0:
        raise HTTPException(status_code=422, detail="片段起点和时长不能为负")
    if 0 < duration < 1:
        raise HTTPException(status_code=422, detail="片段时长至少 1 秒")
    if duration > MAX_DURATION_SECONDS or start > 36000:
        raise HTTPException(
            status_code=422,
            detail=f"片段时长不能超过 {MAX_DURATION_SECONDS:.0f} 秒",
        )
    job = jobs().create_fetch(
        url=url,
        platform=str(payload.get("platform") or ""),
        song_id=str(payload.get("song_id") or ""),
        album_id=str(payload.get("album_id") or ""),
        title=str(payload.get("title") or ""),
        artist=str(payload.get("artist") or ""),
        query=str(payload.get("query") or ""),
        start=start,
        duration=duration,
        fallback=bool(payload.get("fallback", True)),
        sources=payload.get("sources"),
    )
    return {"ok": True, "job": jobs().public(job)}


@router.get("/api/songs/credentials")
def song_credentials():
    """Which platforms have a login cookie saved (values are never echoed)."""
    return {"ok": True, "fields": songfetch.credentials.summary()}


@router.put("/api/songs/credentials")
def song_credentials_update(payload: dict[str, Any]):
    """Save cookie / proxy values; an empty string clears that field."""
    return {"ok": True, "fields": songfetch.credentials.update(payload or {})}


@router.delete("/api/songs/credentials")
def song_credentials_reset():
    """Drop everything the WebUI saved and fall back to env vars."""
    return {"ok": True, "fields": songfetch.credentials.reset()}


@router.post("/api/songs/credentials/test")
def song_credentials_test(payload: dict[str, Any]):
    """Ask the platform whether a cookie still works — nothing is saved.

    Omit ``value`` to test what is currently in effect (saved file, then env
    var); pass it to test what the form already has typed in.
    """
    name = str(payload.get("id") or "").strip()
    if name not in songfetch.credentials.FIELD_IDS:
        raise HTTPException(status_code=422, detail="不认识的音源")
    raw = payload.get("value")
    value = None if raw is None else str(raw)
    try:
        result = songfetch.probe.test(name, value)
    except KeyError as exc:
        raise HTTPException(status_code=422, detail="不认识的音源") from exc
    except Exception as exc:
        LOGGER.exception("song credential probe failed id=%s", name)
        raise HTTPException(status_code=500, detail=f"测试失败：{exc}") from exc
    return {"ok": True, "result": result}


@router.get("/api/songs/history")
def song_history(limit: int = 12):
    """Recent get-song jobs (kept out of the research console)."""
    rows = db().list(limit=max(1, min(50, int(limit))), task="song_fetch")
    return {"ok": True, "jobs": [jobs().public(row, include_logs=False) for row in rows]}
