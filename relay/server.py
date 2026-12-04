"""Public relay that accepts jobs and lets a local EasyRVC agent poll them."""

from __future__ import annotations

import asyncio
import contextlib
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from . import api
from .api.deps import APP_VERSION, bind, store, unbind
from .config import (
    AGENT_TOKEN,
    API_KEYS,
    CORS_ORIGINS,
    SEARCH_TTL_SECONDS,
    ensure_directories,
)
from .logging_setup import LOGGER
from .store import SEARCH_KIND, RelayStore

JANITOR_SECONDS = 30.0


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_directories()
    if not API_KEYS or not AGENT_TOKEN:
        raise RuntimeError(
            "relay requires RELAY_API_KEYS and RELAY_AGENT_TOKEN environment variables"
        )
    db = RelayStore()
    bind(db)
    janitor = asyncio.create_task(_janitor())
    try:
        yield
    finally:
        janitor.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await janitor
        db.close()
        unbind()


async def _janitor(interval: float = JANITOR_SECONDS) -> None:
    """Requeue abandoned jobs and drop expired search answers while idle."""
    while True:
        await asyncio.sleep(interval)
        try:
            count = await asyncio.to_thread(_sweep)
            if count:
                LOGGER.info("relay requeued %s stale job(s)", count)
        except Exception:
            LOGGER.exception("relay stale-job scan failed")


def _sweep() -> int:
    count = store().requeue_stale()
    store().purge((SEARCH_KIND,), SEARCH_TTL_SECONDS)
    return count


app = FastAPI(title="EasyRVC Relay", version=APP_VERSION, lifespan=lifespan)
if CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=CORS_ORIGINS,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "X-API-Key",
            "Content-Type",
            "X-Agent-Token",
            "X-Agent-Id",
        ],
    )


@app.middleware("http")
async def relay_request_log(request: Request, call_next):
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        LOGGER.exception(
            "relay request failed method=%s path=%s", request.method, request.url.path
        )
        raise
    LOGGER.debug(
        "relay request method=%s path=%s status=%s duration_ms=%.1f",
        request.method,
        request.url.path,
        response.status_code,
        (time.perf_counter() - started) * 1000,
    )
    return response


api.register(app)
