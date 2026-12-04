"""FastAPI entrypoint for EasyRVC."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import realtime, separator, tts
from .audio import AudioError, probe_audio
from .auth import (
    ADMIN_PASSWORD,
    COOKIE_SECURE,
    SESSION_COOKIE,
    AuthStore,
)
from .config import (
    DATA_DIR,
    DEFAULT_MODEL_ID,
    JOB_DIR,
    MAX_MODEL_BYTES,
    MAX_RUNS,
    MAX_UPLOAD_BYTES,
    MODEL_IMPORT_DIR,
    SUPPORTED_EXTENSIONS,
    WEB_DIR,
    ensure_directories,
    get_model,
    get_models,
    _read_checkpoint_header,
)
from .db import Database
from .engine import EngineError, RVCEngine
from .jobs import JobManager
from .logging_setup import LEVEL_NAME, LOG_PATH, LOGGER, tail as tail_log
from .relay_node import RelayNode

APP_VERSION = "1.0.0"
# TODO(realtime): the voice changer is disabled until its quality is reworked.
# Set EASYRVC_ENABLE_REALTIME=1 only for local experiments.
REALTIME_ENABLED = os.environ.get("EASYRVC_ENABLE_REALTIME", "0").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
_db: Database | None = None
_engine: RVCEngine | None = None
_jobs: JobManager | None = None
_realtime: realtime.RealtimeManager | None = None
_auth: AuthStore | None = None
_relay_node: RelayNode | None = None
_login_attempts: dict[str, list[float]] = {}


def db() -> Database:
    if _db is None:
        raise RuntimeError("database is not initialized")
    return _db


def engine() -> RVCEngine:
    if _engine is None:
        raise RuntimeError("engine is not initialized")
    return _engine


def jobs() -> JobManager:
    if _jobs is None:
        raise RuntimeError("job manager is not initialized")
    return _jobs


def realtime_manager() -> realtime.RealtimeManager:
    if _realtime is None:
        raise RuntimeError("realtime manager is not initialized")
    return _realtime


def auth_store() -> AuthStore:
    if _auth is None:
        raise RuntimeError("auth store is not initialized")
    return _auth


def relay_node() -> RelayNode:
    if _relay_node is None:
        raise RuntimeError("relay node is not initialized")
    return _relay_node


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _db, _engine, _jobs, _realtime, _auth, _relay_node
    ensure_directories()
    _auth = AuthStore()
    LOGGER.info("EasyRVC starting version=%s public=%s data=%s", APP_VERSION, _auth.enabled, DATA_DIR)
    _relay_node = RelayNode()
    try:
        if _relay_node.config.get("enabled"):
            _relay_node.start(probe=False)
    except Exception as exc:
        _relay_node.last_error = f"自动启动失败：{exc}"
    if _auth.enabled and not ADMIN_PASSWORD:
        raise RuntimeError(
            "EASYRVC_PUBLIC=1 requires EASYRVC_ADMIN_PASSWORD to be set"
        )
    _db = Database()
    interrupted = _db.mark_unfinished()
    _engine = RVCEngine()
    _jobs = JobManager(_db, _engine)
    _realtime = realtime.RealtimeManager(_engine)
    app.state.interrupted = interrupted
    try:
        yield
    finally:
        if _realtime is not None:
            _realtime.stop()
        if _jobs is not None:
            _jobs.shutdown()
        if _engine is not None:
            _engine.unload()
        if _db is not None:
            _db.close()
        if _relay_node is not None:
            _relay_node.shutdown()
        if _auth is not None:
            _auth.close()


app = FastAPI(
    title="EasyRVC",
    version=APP_VERSION,
    description="A small PyTorch + FastAPI RVC voice-conversion lab.",
    lifespan=lifespan,
)

WEB_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


def _request_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.headers.get("x-api-key", "").strip() or request.cookies.get(
        SESSION_COOKIE, ""
    )


def _required_scope(request: Request) -> str:
    path = request.url.path
    if path.startswith("/api/auth/keys"):
        return "admin"
    if path.startswith("/api/debug"):
        return "admin"
    if path.startswith("/api/relay") and request.method not in ("GET", "HEAD", "OPTIONS"):
        return "admin"
    if path == "/api/models/import":
        return "admin"
    if path == "/api/history" and request.method == "DELETE":
        return "admin"
    if path.startswith("/api/auth"):
        return "read"
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return "read"
    return "convert"


_NODE_LOCK_PREFIXES = (
    "/api/realtime/",
)
_NODE_LOCK_PATHS = {
    "/api/convert",
    "/api/separate",
    "/api/tts",
    "/api/models/import",
    "/api/engine/load",
    "/api/engine/unload",
}


def _node_locked(request: Request) -> bool:
    if _relay_node is None or not _relay_node.config.get("node_mode"):
        return False
    path = request.url.path
    if path in ("/api/relay/mode", "/api/relay/config", "/api/relay/status"):
        return False
    if not (path in _NODE_LOCK_PATHS or path.startswith(_NODE_LOCK_PREFIXES)):
        if path.startswith("/api/jobs/") and request.method == "POST":
            return not _relay_node.is_agent_token(request.headers.get("x-easyrvc-agent-token", ""))
        return False
    return not _relay_node.is_agent_token(request.headers.get("x-easyrvc-agent-token", ""))


@app.middleware("http")
async def request_log_middleware(request: Request, call_next):
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        LOGGER.exception("request failed method=%s path=%s", request.method, request.url.path)
        raise
    elapsed = (time.perf_counter() - started) * 1000
    LOGGER.debug(
        "request method=%s path=%s status=%s duration_ms=%.1f ip=%s",
        request.method,
        request.url.path,
        response.status_code,
        elapsed,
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
    if _auth is None or not _auth.enabled:
        return await call_next(request)
    path = request.url.path
    if not path.startswith("/api/") or path in (
        "/api/health",
        "/api/auth/status",
        "/api/auth/me",
        "/api/auth/login",
    ):
        return await call_next(request)
    principal = _auth.authenticate(_request_token(request))
    if principal is None:
        LOGGER.debug("auth denied method=%s path=%s ip=%s", request.method, path, request.client.host if request.client else "?")
        return JSONResponse(
            status_code=401,
            content={"detail": "需要登录或 API 密钥"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    required = _required_scope(request)
    if not principal.allows(required):
        return JSONResponse(
            status_code=403,
            content={"detail": f"密钥缺少 {required} 权限"},
        )
    request.state.auth = principal
    return await call_next(request)


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/api/debug/logs")
def debug_logs(lines: int = 300):
    return {
        "path": str(LOG_PATH),
        "level": LEVEL_NAME,
        "lines": tail_log(lines),
    }


@app.get("/api/debug/logs/download")
def debug_logs_download():
    if not LOG_PATH.is_file():
        raise HTTPException(status_code=404, detail="日志文件尚未生成")
    return FileResponse(LOG_PATH, media_type="text/plain; charset=utf-8", filename="easyrvc-debug.log")


@app.get("/api/health")
def health():
    return {"status": "ok", "version": APP_VERSION, "auth": bool(_auth and _auth.enabled)}


@app.get("/api/auth/status")
def auth_status(request: Request):
    store = auth_store()
    return store.status(_request_token(request))


@app.get("/api/auth/me")
def auth_me(request: Request):
    return auth_store().status(_request_token(request))


@app.post("/api/auth/login")
def auth_login(request: Request, payload: dict[str, Any]):
    store = auth_store()
    if not store.enabled:
        raise HTTPException(status_code=400, detail="当前是本地模式，未启用登录")
    host = request.client.host if request.client else "unknown"
    now = time.time()
    recent = [stamp for stamp in _login_attempts.get(host, []) if now - stamp < 60]
    _login_attempts[host] = recent
    if len(recent) >= 8:
        raise HTTPException(status_code=429, detail="登录尝试过多，请稍后再试")
    password = str(payload.get("password", ""))
    if not store.check_password(password):
        recent.append(now)
        _login_attempts[host] = recent
        raise HTTPException(status_code=401, detail="密码错误")
    _login_attempts.pop(host, None)
    token, expires = store.create_session()
    response = JSONResponse(
        {
            "ok": True,
            "expires_at": expires,
            "auth": store.status(token),
        }
    )
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
    secure_cookie = COOKIE_SECURE == "1" or (
        COOKIE_SECURE == "auto" and (request.url.scheme == "https" or forwarded == "https")
    )
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=int(expires - now),
        httponly=True,
        samesite="lax",
        secure=secure_cookie,
        path="/",
    )
    return response


@app.post("/api/auth/logout")
def auth_logout(request: Request):
    token = request.cookies.get(SESSION_COOKIE, "")
    if token:
        auth_store().delete_session(token)
    response = JSONResponse({"ok": True})
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@app.get("/api/auth/keys")
def list_api_keys():
    if not auth_store().enabled:
        raise HTTPException(status_code=400, detail="当前是本地模式，未启用密钥")
    return {"keys": auth_store().list_keys()}


@app.post("/api/auth/keys")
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


@app.delete("/api/auth/keys/{key_id}")
def revoke_api_key(key_id: str):
    if not auth_store().revoke_key(key_id):
        raise HTTPException(status_code=404, detail="密钥不存在或已吊销")
    return {"ok": True}


@app.get("/api/system")
def system():
    models = {key: state.public() for key, state in get_models(refresh=True).items()}
    default = models.get(DEFAULT_MODEL_ID)
    return {
        "version": APP_VERSION,
        "python": __import__("sys").version.split()[0],
        "models": models,
        "default_model": DEFAULT_MODEL_ID,
        "default_model_ready": bool(default and default.get("ready")),
        "engine": engine().status(),
        "runtime": engine().system_info(),
        "separation": separator.status(),
        "tts": tts.status(),
        "realtime": {**realtime_manager().status(), "available": REALTIME_ENABLED},
        "limits": {
            "max_upload_mb": round(MAX_UPLOAD_BYTES / (1024 * 1024), 1),
            "max_duration_s": 600,
            "formats": sorted(SUPPORTED_EXTENSIONS),
        },
    }


@app.get("/api/tts/status")
def tts_status():
    return tts.status()


@app.get("/api/tts/voices")
def tts_voices():
    return tts.voices()


@app.post("/api/tts")
async def tts_generate(
    text: str = Form(...),
    device: str = Form("gpu"),
    f0_device: str = Form("cpu"),
    pitch: int = Form(0),
    index_rate: float = Form(0.3),
    protect: float = Form(0.33),
    rms_mix: float = Form(1.0),
    f0_method: str = Form("rmvpe"),
    tts_engine: str = Form("auto"),
    voice: str = Form(""),
    model_id: str = Form(DEFAULT_MODEL_ID),
):
    if realtime_manager().active:
        raise HTTPException(status_code=409, detail="变声器正在运行，请先停止实时变声")
    text = (text or "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="文本不能为空")
    if len(text) > tts.MAX_TEXT:
        raise HTTPException(status_code=422, detail=f"文本最多 {tts.MAX_TEXT} 字")
    if device not in ("gpu", "cpu") or f0_device not in ("gpu", "cpu"):
        raise HTTPException(status_code=422, detail="设备参数不合法")
    if not (-24 <= pitch <= 24):
        raise HTTPException(status_code=422, detail="音高必须在 -24 到 +24 半音之间")
    if not (0 <= index_rate <= 1) or not (0 <= protect <= 0.5) or not (0 <= rms_mix <= 1):
        raise HTTPException(status_code=422, detail="参数超出范围")
    if f0_method not in ("rmvpe", "yin"):
        raise HTTPException(status_code=422, detail="f0_method 必须是 rmvpe 或 yin")
    try:
        model = get_model(model_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not model.ready:
        raise HTTPException(status_code=409, detail="模型未就绪：" + "；".join(model.problems))

    directory = JOB_DIR / "_tts"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{uuid.uuid4().hex}.wav"
    try:
        synth = await run_in_threadpool(
            tts.synthesize, text, target, tts_engine, voice
        )
        info = probe_audio(target)
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if info.duration < 0.4:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail="合成音频过短")

    job = jobs().create(
        input_path=target,
        input_name=f"tts-{uuid.uuid4().hex[:6]}.wav",
        model=model,
        device=device,
        f0_device=f0_device,
        pitch=pitch,
        index_rate=index_rate,
        protect=protect,
        rms_mix=rms_mix,
        f0_method=f0_method,
        runs=1,
        keep_accompaniment=False,
        segment_seconds=0,
        segment_action="merge",
        extra_params={
            "source": "tts",
            "tts_text": text,
            "tts_engine": synth.get("engine"),
            "tts_voice": synth.get("voice"),
            "tts_synth_s": synth.get("seconds"),
        },
    )
    jobs().db.update(job["id"], input_duration=round(info.duration, 3))
    return {"ok": True, "job": jobs().public(jobs().db.get(job["id"]) or job)}


@app.post("/api/models/import")
async def import_model(
    pth: UploadFile = File(...),
    index: UploadFile | None = File(None),
    model_id: str = Form(...),
    name: str = Form(""),
    description: str = Form(""),
    license: str = Form(""),
):
    """Import a local RVC checkpoint (and optional FAISS index)."""
    model_id = model_id.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,31}", model_id):
        raise HTTPException(status_code=422, detail="模型 ID 只能使用 2–32 位小写字母、数字、- 或 _")
    if not pth.filename or Path(pth.filename).suffix.lower() != ".pth":
        raise HTTPException(status_code=415, detail="权重必须是 .pth 文件")
    if index is not None and index.filename and Path(index.filename).suffix.lower() != ".index":
        raise HTTPException(status_code=415, detail="索引必须是 .index 文件")
    if model_id in get_models(refresh=True):
        raise HTTPException(status_code=409, detail="模型 ID 已存在")
    directory = MODEL_IMPORT_DIR / model_id
    if directory.exists():
        raise HTTPException(status_code=409, detail="模型目录已存在")
    directory.mkdir(parents=True, exist_ok=False)
    pth_path = directory / "model.pth"
    index_path = directory / "model.index"

    async def save(upload: UploadFile, target: Path) -> int:
        total = 0
        with target.open("wb") as handle:
            while True:
                chunk = await upload.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_MODEL_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=f"{upload.filename} 超过 {MAX_MODEL_BYTES // (1024 * 1024)} MB 上限",
                    )
                handle.write(chunk)
        return total

    try:
        await save(pth, pth_path)
        if pth_path.stat().st_size < 1024:
            raise HTTPException(status_code=422, detail="权重文件过小")
        header = _read_checkpoint_header(pth_path)
        sample_rate = int(header.get("sample_rate") or 0)
        if sample_rate not in (32000, 40000, 48000):
            raise HTTPException(status_code=422, detail=f"不支持的 RVC 采样率：{sample_rate}")
        if index is not None and index.filename:
            await save(index, index_path)
            try:
                import faiss

                idx = faiss.read_index(str(index_path))
                if idx.d not in (256, 768):
                    raise ValueError(f"索引维度 {idx.d}，需要 256 或 768")
            except HTTPException:
                raise
            except Exception as exc:
                raise HTTPException(status_code=422, detail=f"索引校验失败：{exc}") from exc
        else:
            index_path = None
        manifest = {
            "id": model_id,
            "name": (name or model_id).strip()[:80],
            "short_name": (name or model_id).strip()[:80],
            "version": f"RVC {header.get('version', 'v2')} · {sample_rate // 1000} kHz",
            "description": description.strip()[:300],
            "language": "zh",
            "sample_rate": sample_rate,
            "rvc_version": str(header.get("version", "v2")),
            "pth": pth_path.name,
            "index": index_path.name if index_path else "",
            "source": "local import",
            "author": "local",
            "license": license.strip()[:300] or "用户导入，请自行确认模型与声音授权",
            "tags": ["Imported", f"{sample_rate // 1000} kHz", str(header.get("version", "v2"))],
            "recommended": {
                "pitch": 0,
                "index_rate": 0.3,
                "protect": 0.33,
                "rms_mix": 1.0,
                "f0_method": "rmvpe",
                "f0_device": "cpu",
            },
            "preset_note": "导入模型默认起始参数，请按素材微调",
        }
        (directory / "model.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        state = get_models(refresh=True).get(model_id)
        if not state or not state.ready:
            raise HTTPException(status_code=422, detail="模型校验失败：" + "；".join(state.problems if state else []))
        return {"ok": True, "model": state.public()}
    except Exception:
        shutil.rmtree(directory, ignore_errors=True)
        raise


@app.get("/api/models")
def models():
    return {"models": [state.public() for state in get_models(refresh=False).values()]}


@app.post("/api/engine/load")
def load_engine(payload: dict[str, Any]):
    device = str(payload.get("device", "gpu"))
    f0_device = str(payload.get("f0_device", "cpu"))
    model_id = str(payload.get("model_id", DEFAULT_MODEL_ID))
    try:
        loaded, seconds = engine().ensure_loaded(model_id, device, f0_device)
        return {
            "ok": True,
            "load_seconds": seconds,
            "device": loaded.device,
            "f0_device": loaded.f0_device,
            "model_id": loaded.model.id,
            "status": engine().status(),
        }
    except EngineError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/engine/unload")
def unload_engine():
    engine().unload()
    return {"ok": True, "status": engine().status()}


@app.get("/api/relay/status")
def relay_status():
    return relay_node().public()


@app.get("/api/relay/config")
def relay_config():
    return relay_node().public()


@app.put("/api/relay/config")
def save_relay_config(payload: dict[str, Any]):
    try:
        return {"ok": True, "relay": relay_node().save(payload)}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"启动 Agent 失败：{exc}") from exc


@app.post("/api/relay/start")
def start_relay_agent():
    try:
        return {"ok": True, "relay": relay_node().start()}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"启动 Agent 失败：{exc}") from exc


@app.post("/api/relay/stop")
def stop_relay_agent():
    return {"ok": True, "relay": relay_node().stop()}


@app.post("/api/relay/mode")
def set_relay_node_mode(payload: dict[str, Any]):
    enabled = bool(payload.get("enabled", False))
    return {"ok": True, "relay": relay_node().set_node_mode(enabled)}


@app.post("/api/relay/test")
def test_relay_agent():
    try:
        return {"ok": True, "test": relay_node().test(), "relay": relay_node().public()}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"连接测试失败：{exc}") from exc


@app.get("/api/realtime/devices")
def realtime_devices():
    if not REALTIME_ENABLED:
        raise HTTPException(status_code=501, detail="实时变声暂时停用（TODO：质量重做后再开放）")
    return realtime_manager().devices()


@app.get("/api/realtime/status")
def realtime_status():
    if not REALTIME_ENABLED:
        return {"running": False, "available": False, "todo": "实时变声暂未开放"}
    return {**realtime_manager().status(), "available": True}


@app.post("/api/realtime/start")
def realtime_start(payload: dict[str, Any]):
    if not REALTIME_ENABLED:
        raise HTTPException(status_code=501, detail="实时变声暂时停用（TODO：质量重做后再开放）")
    try:
        return {"ok": True, "status": realtime_manager().start(payload)}
    except realtime.RealtimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except EngineError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/realtime/stop")
def realtime_stop():
    if not REALTIME_ENABLED:
        return {"ok": True, "status": {"running": False, "available": False}}
    realtime_manager().stop()
    return {"ok": True, "status": realtime_manager().status()}


@app.post("/api/separate")
async def separate_only(
    request: Request,
    file: UploadFile = File(...),
    device: str = Form("gpu"),
):
    """Demucs-only task: return vocals and accompaniment, no RVC conversion."""
    if realtime_manager().active:
        raise HTTPException(status_code=409, detail="请先停止实时变声器")
    device = device.lower().strip()
    if device not in ("gpu", "cpu"):
        raise HTTPException(status_code=422, detail="device 必须是 gpu 或 cpu")
    if not separator.status()["ready"]:
        raise HTTPException(status_code=409, detail="Demucs 人声分离未就绪")
    filename = Path(file.filename or "audio.wav").name
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise HTTPException(status_code=415, detail="不支持的音频格式")
    upload_dir = JOB_DIR / "_uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    temporary = upload_dir / f"{uuid.uuid4().hex}{suffix}"
    total = 0
    try:
        with temporary.open("wb") as handle:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="文件超过上传上限")
                handle.write(chunk)
        if total < 1024:
            raise HTTPException(status_code=422, detail="上传文件为空或过小")
        info = probe_audio(temporary)
        if info.duration < 0.6:
            raise HTTPException(status_code=422, detail="音频至少需要 0.6 秒")
        if info.duration > 600:
            raise HTTPException(status_code=422, detail="音频超过 10 分钟上限")
    except HTTPException:
        temporary.unlink(missing_ok=True)
        raise
    except Exception as exc:
        temporary.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail=f"无法识别音频：{exc}") from exc
    try:
        model = get_model(DEFAULT_MODEL_ID)
    except KeyError:
        model = next(iter(get_models(refresh=True).values()))
    job = jobs().create(
        input_path=temporary,
        input_name=filename,
        model=model,
        device=device,
        f0_device="cpu",
        pitch=0,
        index_rate=0,
        protect=0.33,
        rms_mix=1.0,
        f0_method="rmvpe",
        runs=1,
        keep_accompaniment=True,
        segment_seconds=0,
        segment_action="merge",
        extra_params={"task": "separate"},
    )
    jobs().db.update(job["id"], input_duration=round(info.duration, 3))
    return {"ok": True, "job": jobs().public(jobs().db.get(job["id"]) or job)}


@app.post("/api/convert")
async def convert(
    request: Request,
    file: UploadFile = File(...),
    device: str = Form("gpu"),
    f0_device: str = Form("cpu"),
    pitch: int = Form(0),
    index_rate: float = Form(0.3),
    protect: float = Form(0.33),
    rms_mix: float = Form(1.0),
    f0_method: str = Form("rmvpe"),
    runs: int = Form(1),
    model_id: str = Form(DEFAULT_MODEL_ID),
    keep_accompaniment: bool = Form(True),
    vocal_gain_db: float = Form(0.0),
    accompaniment_gain_db: float = Form(0.0),
    segment_seconds: int = Form(60),
    segment_action: str = Form("merge"),
):
    if realtime_manager().active:
        raise HTTPException(status_code=409, detail="变声器正在运行，请先停止实时变声再提交离线任务")
    device = device.lower().strip()
    f0_device = f0_device.lower().strip()
    if device not in ("gpu", "cpu"):
        raise HTTPException(status_code=422, detail="device 必须是 gpu 或 cpu")
    if f0_device not in ("gpu", "cpu"):
        raise HTTPException(status_code=422, detail="f0_device 必须是 gpu 或 cpu")
    if not (-24 <= pitch <= 24):
        raise HTTPException(status_code=422, detail="音高必须在 -24 到 +24 半音之间")
    if not (0 <= index_rate <= 1):
        raise HTTPException(status_code=422, detail="索引率必须在 0 到 1 之间")
    if not (0 <= protect <= 0.5):
        raise HTTPException(status_code=422, detail="保护值必须在 0 到 0.5 之间")
    if not (0 <= rms_mix <= 1):
        raise HTTPException(status_code=422, detail="RMS 混合必须在 0 到 1 之间")
    if f0_method not in ("rmvpe", "yin"):
        raise HTTPException(status_code=422, detail="f0_method 必须是 rmvpe 或 yin")
    if not (1 <= runs <= MAX_RUNS):
        raise HTTPException(status_code=422, detail=f"重复运行次数必须是 1 到 {MAX_RUNS}")
    if not (-12 <= vocal_gain_db <= 12) or not (-12 <= accompaniment_gain_db <= 12):
        raise HTTPException(status_code=422, detail="混音增益必须在 -12 到 +12 dB 之间")
    if segment_seconds not in (0, 30, 60, 90, 120):
        raise HTTPException(status_code=422, detail="分段长度必须是 0/30/60/90/120 秒")
    if segment_action not in ("merge", "separate"):
        raise HTTPException(status_code=422, detail="分段输出方式必须是 merge 或 separate")
    if keep_accompaniment and not separator.status()["ready"]:
        raise HTTPException(
            status_code=409,
            detail="Demucs 人声分离未就绪。运行 scripts/download_models.py --separator，"
            "或在 WebUI 关闭“保留伴奏”只转换纯人声。",
        )

    try:
        model = get_model(model_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not model.ready:
        raise HTTPException(
            status_code=409,
            detail="模型未就绪：" + "；".join(model.problems),
        )

    filename = Path(file.filename or "audio.wav").name
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=415,
            detail=f"不支持的格式 {suffix or '(无扩展名)'}；支持 "
            + "、".join(sorted(SUPPORTED_EXTENSIONS)),
        )

    upload_dir = JOB_DIR / "_uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    temporary = upload_dir / f"{uuid.uuid4().hex}{suffix}"
    total = 0
    try:
        with temporary.open("wb") as handle:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=f"文件超过 {MAX_UPLOAD_BYTES // (1024 * 1024)}MB 上限",
                    )
                handle.write(chunk)
        if total < 1024:
            raise HTTPException(status_code=422, detail="上传文件为空或过小")
        try:
            info = probe_audio(temporary)
        except AudioError as exc:
            raise HTTPException(status_code=422, detail=f"无法识别音频: {exc}") from exc
        if info.duration < 0.6:
            raise HTTPException(status_code=422, detail="音频太短，至少需要 0.6 秒")
        if info.duration > 600:
            raise HTTPException(status_code=422, detail="音频超过 10 分钟上限")
    except HTTPException:
        temporary.unlink(missing_ok=True)
        raise
    except Exception as exc:
        temporary.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=f"保存上传失败: {exc}") from exc

    job = jobs().create(
        input_path=temporary,
        input_name=filename,
        model=model,
        device=device,
        f0_device=f0_device,
        pitch=pitch,
        index_rate=index_rate,
        protect=protect,
        rms_mix=rms_mix,
        f0_method=f0_method,
        runs=runs,
        keep_accompaniment=keep_accompaniment,
        vocal_gain_db=vocal_gain_db,
        accompaniment_gain_db=accompaniment_gain_db,
        segment_seconds=segment_seconds,
        segment_action=segment_action,
    )
    job["input_duration"] = round(info.duration, 3)
    jobs().db.update(job["id"], input_duration=round(info.duration, 3))
    return {"ok": True, "job": jobs().public(jobs().db.get(job["id"]) or job)}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    job = jobs().get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    return job


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    if not jobs().cancel(job_id):
        raise HTTPException(status_code=409, detail="任务不存在或已经结束")
    return {"ok": True}


@app.get("/api/jobs/{job_id}/logs")
def job_logs(job_id: str):
    job = db().get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"logs": job.get("logs") or []}


@app.get("/api/jobs/{job_id}/input")
def job_input(job_id: str):
    job = db().get(job_id)
    if not job or not job.get("input_path"):
        raise HTTPException(status_code=404, detail="输入音频不存在")
    path = Path(job["input_path"])
    if not path.is_file():
        raise HTTPException(status_code=404, detail="输入音频文件已丢失")
    media = SUPPORTED_EXTENSIONS.get(path.suffix.lower(), "application/octet-stream")
    return FileResponse(path, media_type=media, filename=job.get("input_name") or path.name)


@app.get("/api/jobs/{job_id}/segments/{index}/audio")
def job_segment_audio(job_id: str, index: int):
    job = db().get(job_id)
    if not job or job.get("status") != "done":
        raise HTTPException(status_code=404, detail="分段结果尚未就绪")
    segments = (job.get("metrics") or {}).get("segment_files") or []
    for segment in segments:
        if int(segment.get("index", -1)) == int(index):
            path = Path(segment.get("path", ""))
            if path.is_file():
                return FileResponse(
                    path,
                    media_type="audio/wav",
                    filename=f"easyrvc-{job_id}-segment-{index:03d}.wav",
                )
    raise HTTPException(status_code=404, detail="分段文件不存在")


@app.get("/api/jobs/{job_id}/stems/{name}")
def job_stem(job_id: str, name: str):
    if name not in ("vocals", "accompaniment"):
        raise HTTPException(status_code=404, detail="未知音轨")
    job = db().get(job_id)
    if not job or job.get("status") != "done":
        raise HTTPException(status_code=404, detail="分离结果尚未完成")
    for item in (job.get("metrics") or {}).get("stem_files") or []:
        if item.get("name") == name:
            path = Path(item.get("path", ""))
            if path.is_file():
                return FileResponse(
                    path, media_type="audio/wav", filename=f"easyrvc-{job_id}-{name}.wav"
                )
    raise HTTPException(status_code=404, detail="音轨文件不存在")


@app.get("/api/jobs/{job_id}/audio")
def job_audio(job_id: str, format: str = "wav"):
    job = db().get(job_id)
    if not job or job.get("status") != "done":
        raise HTTPException(status_code=404, detail="转换结果尚未就绪")
    if format.lower() == "mp3":
        path = jobs().ensure_mp3(job)
        if path is None:
            raise HTTPException(status_code=501, detail="MP3 编码器不可用，请下载 WAV")
        return FileResponse(path, media_type="audio/mpeg", filename=f"easyrvc-{job_id}.mp3")
    if not job.get("output_path"):
        raise HTTPException(status_code=404, detail="输出文件不存在")
    path = Path(job["output_path"])
    if not path.is_file():
        raise HTTPException(status_code=404, detail="输出文件已丢失")
    return FileResponse(path, media_type="audio/wav", filename=f"easyrvc-{job_id}.wav")


@app.get("/api/history")
def history(limit: int = 50, offset: int = 0, device: str | None = None, status: str | None = None):
    return {
        "jobs": jobs().list(limit=limit, offset=offset, device=device, status=status),
        "stats": db().stats(),
    }


@app.get("/api/stats")
def stats():
    data = db().stats()
    data["system"] = engine().system_info()
    return data


@app.get("/api/history.csv")
def history_csv():
    records = db().recent_done(2000)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "created_at",
            "job_id",
            "status",
            "device",
            "f0_device",
            "model",
            "input",
            "audio_seconds",
            "run",
            "elapsed_seconds",
            "rtf",
            "speed_x",
            "f0_seconds",
            "inference_seconds",
            "peak_vram_mb",
            "cpu_percent",
            "pitch",
            "index_rate",
            "protect",
            "rms_mix",
            "f0_method",
            "log_count",
            "last_log",
        ]
    )
    for job in records:
        params = job.get("params") or {}
        runs = job.get("runs") or []
        if not runs:
            runs = [{}]
        for run in runs:
            writer.writerow(
                [
                    job.get("created_at"),
                    job.get("id"),
                    job.get("status"),
                    job.get("device"),
                    job.get("f0_device"),
                    job.get("model_label"),
                    job.get("input_name"),
                    job.get("input_duration"),
                    run.get("run", ""),
                    run.get("elapsed_s", job.get("elapsed")),
                    run.get("rtf", (job.get("metrics") or {}).get("rtf")),
                    run.get("speed_x", (job.get("metrics") or {}).get("speed_x")),
                    run.get("f0_s"),
                    run.get("inference_s"),
                    run.get("peak_vram_mb"),
                    run.get("cpu_percent"),
                    params.get("pitch"),
                    params.get("index_rate"),
                    params.get("protect"),
                    params.get("rms_mix"),
                    params.get("f0_method"),
                    len(job.get("logs") or []),
                    ((job.get("logs") or [{}])[-1] or {}).get("message", ""),
                ]
            )
    response = StreamingResponse(
        iter([buffer.getvalue()]), media_type="text/csv; charset=utf-8"
    )
    response.headers["Content-Disposition"] = 'attachment; filename="easyrvc-research.csv"'
    return response


@app.delete("/api/history")
def clear_history():
    db().delete_all()
    return {"ok": True}


@app.exception_handler(EngineError)
async def engine_error_handler(request: Request, exc: EngineError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})
