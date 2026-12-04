"""Get-song at the relay: forward a search/fetch to an agent, return the result.

The relay never talks to Bilibili or NetEase itself. It queues ``song_search``
and ``song_fetch`` jobs exactly like conversions; the agent on the compute node
does the network work and pushes back either JSON (search) or files (fetch).
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from ..config import MAX_CLIP_SECONDS, SEARCH_WAIT_SECONDS
from ..store import FETCH_KIND, SEARCH_KIND
from .deps import public_job, public_search, require_client, store

router = APIRouter(tags=["song"])

MAX_QUERY = 200


def _sources(payload: dict[str, Any]) -> list[str]:
    raw = payload.get("sources")
    if isinstance(raw, str):
        items = raw.split(",")
    elif isinstance(raw, (list, tuple)):
        items = raw
    else:
        items = []
    return [str(item).strip().lower() for item in items if str(item).strip()]


def _clip(payload: dict[str, Any]) -> tuple[float, float]:
    try:
        start = float(payload.get("start") or 0)
        duration = float(payload.get("duration") or 0)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="片段起点和时长必须是数字") from exc
    if start < 0 or duration < 0:
        raise HTTPException(status_code=422, detail="片段起点和时长不能为负")
    if 0 < duration < 1:
        raise HTTPException(status_code=422, detail="片段时长至少 1 秒")
    if duration > MAX_CLIP_SECONDS:
        raise HTTPException(
            status_code=422, detail=f"片段时长不能超过 {MAX_CLIP_SECONDS:.0f} 秒"
        )
    return start, duration


async def _wait(search_id: str, seconds: float) -> dict[str, Any]:
    """Poll a fresh search job; returns as soon as an agent answers it."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.0, seconds)
    while True:
        job = await asyncio.to_thread(store().get, search_id)
        if job and job.get("status") in ("done", "failed", "cancelled"):
            return job
        if loop.time() >= deadline:
            return job or {}
        await asyncio.sleep(0.25)


@router.get("/api/songs/sources")
def song_sources(request: Request):
    require_client(request)
    return {"ok": True, **store().song_sources()}


@router.post("/api/songs/search")
async def song_search(request: Request, payload: dict[str, Any]):
    require_client(request)
    query = str(payload.get("query") or "").strip()
    if not query:
        raise HTTPException(status_code=422, detail="请输入歌名、歌手或链接")
    if len(query) > MAX_QUERY:
        raise HTTPException(status_code=422, detail=f"搜索词不能超过 {MAX_QUERY} 字")
    try:
        limit = int(payload.get("limit") or 8)
    except (TypeError, ValueError):
        limit = 8
    search_id = uuid.uuid4().hex[:12]
    store().create(
        {
            "id": search_id,
            "kind": SEARCH_KIND,
            "model_id": "song",
            "model_label": "取歌",
            "input_name": query[:60],
            "params": {
                "task": SEARCH_KIND,
                "query": query,
                "sources": _sources(payload),
                "limit": max(1, min(20, limit)),
            },
        }
    )
    job = await _wait(search_id, SEARCH_WAIT_SECONDS)
    return {"ok": True, "search": public_search(job)}


@router.get("/api/songs/search/{search_id}")
def song_search_result(request: Request, search_id: str):
    require_client(request)
    job = store().get(search_id)
    if not job or job.get("kind") != SEARCH_KIND:
        raise HTTPException(status_code=404, detail="搜索任务不存在")
    return {"ok": True, "search": public_search(job)}


@router.post("/api/songs/fetch")
def song_fetch(request: Request, payload: dict[str, Any]):
    require_client(request)
    url = str(payload.get("url") or "").strip()
    if not url:
        raise HTTPException(status_code=422, detail="缺少歌曲或视频链接")
    if not url.lower().startswith(("http://", "https://")) or len(url) > 2048:
        raise HTTPException(status_code=422, detail="只支持 http/https 链接")
    start, duration = _clip(payload)
    title = str(payload.get("title") or "").strip()[:120]
    job = store().create(
        {
            "id": uuid.uuid4().hex[:12],
            "kind": FETCH_KIND,
            "model_id": "song",
            "model_label": "取歌",
            "input_name": title or "取歌",
            "params": {
                "task": FETCH_KIND,
                "url": url,
                "platform": str(payload.get("platform") or ""),
                "song_id": str(payload.get("song_id") or ""),
                "album_id": str(payload.get("album_id") or ""),
                "title": title,
                "artist": str(payload.get("artist") or "")[:120],
                "query": str(payload.get("query") or "")[:MAX_QUERY],
                "start": start,
                "duration": duration,
                "fallback": bool(payload.get("fallback", True)),
                "sources": _sources(payload),
            },
        }
    )
    return {"ok": True, "job": public_job(job)}


@router.get("/api/songs/history")
def song_history(request: Request, limit: int = 12):
    """Downloads only: search queries are transient and get purged."""
    require_client(request)
    rows = store().list(limit=max(1, min(50, limit)), kinds=(FETCH_KIND,))
    return {"ok": True, "jobs": [public_job(row) for row in rows]}
