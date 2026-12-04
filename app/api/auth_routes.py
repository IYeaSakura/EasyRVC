"""Login, session and API-key routes."""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from ..auth import COOKIE_SECURE, SESSION_COOKIE
from .deps import auth_store, request_token

router = APIRouter(tags=["auth"])

# Failed logins per client, pruned to the last minute.
_LOGIN_ATTEMPTS: dict[str, list[float]] = {}
_LOGIN_WINDOW = 60.0
_LOGIN_LIMIT = 8


@router.get("/api/auth/status")
def auth_status(request: Request):
    return auth_store().status(request_token(request))


@router.get("/api/auth/me")
def auth_me(request: Request):
    return auth_store().status(request_token(request))


@router.post("/api/auth/login")
def auth_login(request: Request, payload: dict[str, Any]):
    store = auth_store()
    if not store.enabled:
        raise HTTPException(status_code=400, detail="当前是本地模式，未启用登录")
    host = request.client.host if request.client else "unknown"
    now = time.time()
    recent = [stamp for stamp in _LOGIN_ATTEMPTS.get(host, []) if now - stamp < _LOGIN_WINDOW]
    _LOGIN_ATTEMPTS[host] = recent
    if len(recent) >= _LOGIN_LIMIT:
        raise HTTPException(status_code=429, detail="登录尝试过多，请稍后再试")
    if not store.check_password(str(payload.get("password", ""))):
        recent.append(now)
        _LOGIN_ATTEMPTS[host] = recent
        raise HTTPException(status_code=401, detail="密码错误")

    _LOGIN_ATTEMPTS.pop(host, None)
    token, expires = store.create_session()
    response = JSONResponse(
        {"ok": True, "expires_at": expires, "auth": store.status(token)}
    )
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=int(expires - now),
        httponly=True,
        samesite="lax",
        secure=_secure_cookie(request),
        path="/",
    )
    return response


@router.post("/api/auth/logout")
def auth_logout(request: Request):
    token = request.cookies.get(SESSION_COOKIE, "")
    if token:
        auth_store().delete_session(token)
    response = JSONResponse({"ok": True})
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@router.get("/api/auth/keys")
def list_api_keys():
    store = auth_store()
    if not store.enabled:
        raise HTTPException(status_code=400, detail="当前是本地模式，未启用密钥")
    return {"keys": store.list_keys()}


@router.post("/api/auth/keys")
def create_api_key(payload: dict[str, Any]):
    store = auth_store()
    if not store.enabled:
        raise HTTPException(status_code=400, detail="当前是本地模式，未启用密钥")
    name = str(payload.get("name") or "api").strip()
    scopes = payload.get("scopes")
    if scopes is not None and not isinstance(scopes, list):
        raise HTTPException(status_code=422, detail="scopes 必须是数组")
    created = store.create_key(name, [str(s) for s in (scopes or ["read", "convert"])])
    return {"ok": True, "key": created}


@router.delete("/api/auth/keys/{key_id}")
def revoke_api_key(key_id: str):
    if not auth_store().revoke_key(key_id):
        raise HTTPException(status_code=404, detail="密钥不存在或已吊销")
    return {"ok": True}


def _secure_cookie(request: Request) -> bool:
    """``auto`` follows the scheme the client actually reached us with."""
    if COOKIE_SECURE == "1":
        return True
    if COOKIE_SECURE != "auto":
        return False
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
    return request.url.scheme == "https" or forwarded == "https"
