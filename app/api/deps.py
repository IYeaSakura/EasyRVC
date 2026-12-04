"""Shared application state and HTTP helpers for the API layer."""

from __future__ import annotations

import os
from dataclasses import dataclass

from fastapi import HTTPException, Request

from ..auth import SESSION_COOKIE, AuthStore
from ..db import Database
from ..engine import RVCEngine
from ..jobs import JobManager
from ..relay_node import RelayNode
from ..realtime import RealtimeManager

APP_VERSION = "1.1.0"
# The streaming path is on by default now; EASYRVC_ENABLE_REALTIME=0 hides it
# again for deployments without audio hardware.
REALTIME_ENABLED = os.environ.get("EASYRVC_ENABLE_REALTIME", "1").strip().lower() not in {
    "0",
    "false",
    "no",
    "off",
}


@dataclass
class AppState:
    db: Database
    engine: RVCEngine
    jobs: JobManager
    auth: AuthStore
    realtime: RealtimeManager
    relay: RelayNode


_state: AppState | None = None


def bind(state: AppState) -> None:
    global _state
    _state = state


def unbind() -> None:
    global _state
    _state = None


def peek() -> AppState | None:
    """State for middleware, which may run before the lifespan finished."""
    return _state


def state() -> AppState:
    if _state is None:
        raise RuntimeError("application state is not initialized")
    return _state


def db() -> Database:
    return state().db


def engine() -> RVCEngine:
    return state().engine


def jobs() -> JobManager:
    return state().jobs


def auth_store() -> AuthStore:
    return state().auth


def realtime_manager() -> RealtimeManager:
    return state().realtime


def relay_node() -> RelayNode:
    return state().relay


def request_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.headers.get("x-api-key", "").strip() or request.cookies.get(
        SESSION_COOKIE, ""
    )


def http_error(exc: Exception) -> HTTPException:
    """Render a :class:`ServiceError` as the response the client expects."""
    status = int(getattr(exc, "status_code", 400) or 400)
    return HTTPException(status_code=status, detail=str(exc))
