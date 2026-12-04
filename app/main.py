"""FastAPI entrypoint: application wiring, middleware and static files."""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import api, retention, tools
from .api.deps import APP_VERSION, AppState, bind, peek, request_token, unbind
from .auth import ADMIN_PASSWORD, AuthStore
from .config import DATA_DIR, WEB_DIR, ensure_directories
from .db import Database
from .engine import EngineError, RVCEngine
from .jobs import JobManager
from .logging_setup import LOGGER
from .relay_node import RelayNode
from .realtime import RealtimeManager

RETENTION_INTERVAL_S = 600


async def _retention_loop(database) -> None:
    """Sweep at start-up, then every ten minutes."""
    while True:
        try:
            await run_in_threadpool(retention.sweep, database)
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("retention sweep failed")
        await asyncio.sleep(RETENTION_INTERVAL_S)


# Paths a compute node refuses to run by hand while it is relay-driven; the
# agent carries an internal token that unlocks them.
_NODE_LOCK_PREFIXES = ("/api/realtime/",)
_NODE_LOCK_PATHS = {
    "/api/convert",
    "/api/separate",
    "/api/tts",
    "/api/songs/search",
    "/api/songs/fetch",
    "/api/models/import",
    "/api/models/assets/download",
    "/api/models/assets/cancel",
    "/api/tools/install",
    "/api/tools/cancel",
    "/api/realtime/start",
    "/api/realtime/stop",
    "/api/engine/load",
    "/api/engine/unload",
}


def _required_scope(request: Request) -> str:
    path = request.url.path
    if path.startswith(("/api/auth/keys", "/api/debug")):
        return "admin"
    if path.startswith("/api/relay") and request.method not in ("GET", "HEAD", "OPTIONS"):
        return "admin"
    if path == "/api/models/import" or path.startswith("/api/models/assets"):
        return "admin"
    if path.startswith("/api/tools") and request.method not in ("GET", "HEAD", "OPTIONS"):
        return "admin"
    if path.startswith("/api/realtime") and request.method not in ("GET", "HEAD", "OPTIONS"):
        return "admin"
    if path.startswith("/api/settings") and request.method not in ("GET", "HEAD", "OPTIONS"):
        return "admin"
    if path.startswith("/api/songs/credentials"):
        return "admin"
    if path == "/api/history" and request.method == "DELETE":
        return "admin"
    if path.startswith("/api/auth"):
        return "read"
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return "read"
    return "convert"


def _node_locked(request: Request) -> bool:
    state = peek()
    if state is None or not state.relay.config.get("node_mode"):
        return False
    path = request.url.path
    if path in ("/api/relay/mode", "/api/relay/config", "/api/relay/status"):
        return False
    if path.startswith("/api/jobs/") and request.method == "POST":
        return not state.relay.is_agent_token(
            request.headers.get("x-easyrvc-agent-token", "")
        )
    if not (path in _NODE_LOCK_PATHS or path.startswith(_NODE_LOCK_PREFIXES)):
        return False
    return not state.relay.is_agent_token(request.headers.get("x-easyrvc-agent-token", ""))


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_directories()
    # An auto-installed ffmpeg must be visible to Demucs / yt-dlp subprocesses.
    tools.manager().apply_path()
    auth = AuthStore()
    LOGGER.info(
        "EasyRVC starting version=%s public=%s data=%s",
        APP_VERSION,
        auth.enabled,
        DATA_DIR,
    )
    if auth.enabled and not ADMIN_PASSWORD:
        raise RuntimeError("EASYRVC_PUBLIC=1 requires EASYRVC_ADMIN_PASSWORD to be set")
    relay = RelayNode()
    try:
        if relay.config.get("enabled"):
            relay.start(probe=False)
    except Exception as exc:
        relay.last_error = f"自动启动失败：{exc}"

    database = Database()
    app.state.interrupted = database.mark_unfinished()
    engine = RVCEngine()
    manager = JobManager(database, engine)
    state = AppState(
        db=database,
        engine=engine,
        jobs=manager,
        auth=auth,
        realtime=RealtimeManager(engine),
        relay=relay,
    )
    bind(state)
    LOGGER.info("EasyRVC ready models=%s", len(engine.status().get("model") or {}) or "—")
    sweeper = asyncio.create_task(_retention_loop(database))
    try:
        yield
    finally:
        sweeper.cancel()
        with suppress(asyncio.CancelledError):
            await sweeper
        state.realtime.stop()
        manager.shutdown()
        engine.unload()
        database.close()
        relay.shutdown()
        auth.close()
        unbind()


app = FastAPI(
    title="EasyRVC",
    version=APP_VERSION,
    description="A small PyTorch + FastAPI RVC voice-conversion lab.",
    lifespan=lifespan,
)

WEB_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")
api.register(app)


@app.middleware("http")
async def static_cache_middleware(request: Request, call_next):
    """Make the browser re-validate the front-end assets.

    The JavaScript modules are imported with static specifiers, so a query
    string on ``main.js`` cannot bust the cache of the modules it imports.
    ``no-cache`` does not forbid caching, it only requires revalidation: the
    answer is a cheap 304 while nothing changed and a fresh 200 as soon as a
    file is edited.
    """
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/static/") and path.endswith((".js", ".css", ".html", ".svg")):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


@app.middleware("http")
async def request_log_middleware(request: Request, call_next):
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        LOGGER.exception(
            "request failed method=%s path=%s", request.method, request.url.path
        )
        raise
    LOGGER.debug(
        "request method=%s path=%s status=%s duration_ms=%.1f ip=%s",
        request.method,
        request.url.path,
        response.status_code,
        (time.perf_counter() - started) * 1000,
        request.client.host if request.client else "?",
    )
    return response


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    if _node_locked(request):
        return JSONResponse(
            status_code=423,
            content={"detail": "算力节点模式已锁定，请退出节点模式后再手动操作"},
        )
    state = peek()
    if state is None or not state.auth.enabled:
        return await call_next(request)
    path = request.url.path
    if not path.startswith("/api/") or path in (
        "/api/health",
        "/api/auth/status",
        "/api/auth/me",
        "/api/auth/login",
    ):
        return await call_next(request)
    principal = state.auth.authenticate(request_token(request))
    if principal is None:
        LOGGER.debug(
            "auth denied method=%s path=%s ip=%s",
            request.method,
            path,
            request.client.host if request.client else "?",
        )
        return JSONResponse(
            status_code=401,
            content={"detail": "需要登录或 API 密钥"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    required = _required_scope(request)
    if not principal.allows(required):
        return JSONResponse(
            status_code=403, content={"detail": f"密钥缺少 {required} 权限"}
        )
    request.state.auth = principal
    return await call_next(request)


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/learning.html", include_in_schema=False)
def learning():
    return FileResponse(WEB_DIR / "learning.html")


@app.exception_handler(EngineError)
async def engine_error_handler(request: Request, exc: EngineError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})
