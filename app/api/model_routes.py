"""Model listing/import and manual engine loading."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from .. import downloads
from ..config import (
    DEFAULT_MODEL_ID,
    MAX_MODEL_BYTES,
    MODEL_IMPORT_DIR,
    _read_checkpoint_header,
    get_models,
)
from ..engine import EngineError
from .deps import engine

router = APIRouter(tags=["models"])
CHUNK = 1024 * 1024


@router.get("/api/models")
def list_models():
    return {"models": [state.public() for state in get_models(refresh=False).values()]}


# --------------------------------------------------------- downloadable assets
@router.get("/api/models/assets")
def list_assets():
    """Which recommended files are missing, plus live download progress."""
    return {"ok": True, **downloads.manager().snapshot()}


@router.post("/api/models/assets/download")
def download_assets(payload: dict[str, Any] | None = None):
    """Queue the recommended assets (or an explicit subset) in the background."""
    ids = (payload or {}).get("ids")
    if ids is not None and not isinstance(ids, list):
        raise HTTPException(status_code=422, detail="ids 必须是数组")
    try:
        snapshot = downloads.manager().start([str(item) for item in ids] if ids else None)
    except KeyError as exc:
        raise HTTPException(status_code=422, detail=f"未知资源：{exc.args[0]}") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"ok": True, **snapshot}


@router.post("/api/models/assets/cancel")
def cancel_assets():
    """Stop after the current chunk; partial files stay for the next attempt."""
    return {"ok": True, **downloads.manager().cancel()}


@router.post("/api/models/import")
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

    try:
        await _save(pth, pth_path)
        if pth_path.stat().st_size < 1024:
            raise HTTPException(status_code=422, detail="权重文件过小")
        header = _read_checkpoint_header(pth_path)
        sample_rate = int(header.get("sample_rate") or 0)
        if sample_rate not in (32000, 40000, 48000):
            raise HTTPException(status_code=422, detail=f"不支持的 RVC 采样率：{sample_rate}")
        if index is not None and index.filename:
            await _save(index, index_path)
            _verify_index(index_path)
        else:
            index_path = None
        _write_manifest(
            directory,
            model_id=model_id,
            name=name,
            description=description,
            license_text=license,
            sample_rate=sample_rate,
            header=header,
            index_path=index_path,
        )
        state = get_models(refresh=True).get(model_id)
        if not state or not state.ready:
            problems = state.problems if state else []
            raise HTTPException(status_code=422, detail="模型校验失败：" + "；".join(problems))
        return {"ok": True, "model": state.public()}
    except Exception:
        shutil.rmtree(directory, ignore_errors=True)
        raise


@router.post("/api/engine/load")
def load_engine(payload: dict[str, Any]):
    try:
        loaded, seconds = engine().ensure_loaded(
            str(payload.get("model_id", DEFAULT_MODEL_ID)),
            str(payload.get("device", "gpu")),
            str(payload.get("f0_device", "cpu")),
        )
    except EngineError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "ok": True,
        "load_seconds": seconds,
        "device": loaded.device,
        "f0_device": loaded.f0_device,
        "model_id": loaded.model.id,
        "status": engine().status(),
    }


@router.post("/api/engine/unload")
def unload_engine():
    engine().unload()
    return {"ok": True, "status": engine().status()}


# ----------------------------------------------------------------- internals
async def _save(upload: UploadFile, target: Path) -> int:
    total = 0
    with target.open("wb") as handle:
        while True:
            chunk = await upload.read(CHUNK)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_MODEL_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail=f"{upload.filename} 超过 {MAX_MODEL_BYTES // CHUNK} MB 上限",
                )
            handle.write(chunk)
    return total


def _verify_index(path: Path) -> None:
    try:
        import faiss

        index = faiss.read_index(str(path))
        if index.d not in (256, 768):
            raise ValueError(f"索引维度 {index.d}，需要 256 或 768")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"索引校验失败：{exc}") from exc


def _write_manifest(
    directory: Path,
    *,
    model_id: str,
    name: str,
    description: str,
    license_text: str,
    sample_rate: int,
    header: dict[str, Any],
    index_path: Path | None,
) -> None:
    label = (name or model_id).strip()[:80]
    version = str(header.get("version", "v2"))
    manifest = {
        "id": model_id,
        "name": label,
        "short_name": label,
        "version": f"RVC {version} · {sample_rate // 1000} kHz",
        "description": description.strip()[:300],
        "language": "zh",
        "sample_rate": sample_rate,
        "rvc_version": version,
        "pth": "model.pth",
        "index": index_path.name if index_path else "",
        "source": "local import",
        "author": "local",
        "license": license_text.strip()[:300] or "用户导入，请自行确认模型与声音授权",
        "tags": ["Imported", f"{sample_rate // 1000} kHz", version],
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
