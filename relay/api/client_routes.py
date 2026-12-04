"""Client-facing reads: health, node status, models, history and statistics."""

from __future__ import annotations

from fastapi import APIRouter, Request

from ..store import SONG_KINDS
from .deps import APP_VERSION, public_job, require_client, store

router = APIRouter(tags=["system"])


@router.get("/api/health")
def health():
    return {"status": "ok", "version": APP_VERSION}


@router.get("/api/system")
def system(request: Request):
    require_client(request)
    agents = store().agents()
    return {
        "version": APP_VERSION,
        "relay": True,
        "agents": agents,
        "models": store().models(),
        "songs": store().song_sources(),
        "online_agents": sum(1 for agent in agents if agent["online"]),
    }


@router.get("/api/models")
def models(request: Request):
    require_client(request)
    return {"models": store().models()}


@router.get("/api/history")
def history(request: Request, limit: int = 50, offset: int = 0):
    """Conversions only: get-song queries and downloads have their own list."""
    require_client(request)
    return {
        "jobs": [
            public_job(job)
            for job in store().list(limit=limit, offset=offset, exclude=SONG_KINDS)
        ],
        "stats": store().stats(exclude=SONG_KINDS),
    }


@router.get("/api/stats")
def stats(request: Request):
    require_client(request)
    return store().stats(exclude=SONG_KINDS)
