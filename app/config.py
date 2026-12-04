"""Filesystem layout and model metadata for EasyRVC."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
DATA_DIR = Path(os.environ.get("EASYRVC_DATA", ROOT / "data"))
JOB_DIR = DATA_DIR / "jobs"
MODELS_DIR = Path(os.environ.get("EASYRVC_MODELS", ROOT / "models"))
ASSETS_DIR = ROOT / "assets"
BASE_ASSETS = ASSETS_DIR / "base"
DB_PATH = DATA_DIR / "easyrvc.db"

DEFAULT_MODEL_ID = os.environ.get("EASYRVC_MODEL", "feiyu")
MAX_UPLOAD_BYTES = int(os.environ.get("EASYRVC_MAX_UPLOAD_MB", "80")) * 1024 * 1024
MAX_MODEL_BYTES = int(os.environ.get("EASYRVC_MAX_MODEL_MB", "1200")) * 1024 * 1024
MODEL_IMPORT_DIR = MODELS_DIR / "imported"
MAX_DURATION_SECONDS = float(os.environ.get("EASYRVC_MAX_DURATION", "600"))

SUPPORTED_EXTENSIONS = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
}

# ------------------------------------------------------------------ song fetch
# Searching and downloading from public music sources happens on the compute
# node only; the relay forwards these tasks to an agent instead of running them.
SONG_FETCH_ENABLED = os.environ.get("EASYRVC_SONG_FETCH", "1").strip().lower() not in {
    "0",
    "false",
    "no",
    "off",
}
SONG_SOURCES = tuple(
    name
    for name in (
        item.strip().lower()
        for item in os.environ.get("EASYRVC_SONG_SOURCES", "bilibili,netease,qq,kugou").split(",")
    )
    if name
) or ("bilibili", "netease", "qq", "kugou")
# One song is a few MB; the cap only guards against an accidental video stream.
SONG_DOWNLOAD_BYTES = int(os.environ.get("EASYRVC_SONG_DOWNLOAD_MB", "200")) * 1024 * 1024
SONG_PROXY = os.environ.get("EASYRVC_SONG_PROXY", "").strip()
BILI_COOKIES = os.environ.get("EASYRVC_BILI_COOKIES", "").strip()
QQ_COOKIES = os.environ.get("EASYRVC_QQ_COOKIES", "").strip()

# The model package is a public, fan-made voice library. Keep attribution and
# the author's non-commercial condition visible in the UI and README.
FEIYU_MANIFEST: dict[str, Any] = {
    "id": "feiyu",
    "name": "大肥鱼 · FeiyuVoice",
    "short_name": "Feiyu v2",
    "version": "W61 · RVC v2",
    "description": "基于公开 FeiyuVoice-RVC v2 权重的肥鱼音色转换模型。",
    "language": "zh",
    "sample_rate": 40000,
    "rvc_version": "v2",
    "pth": "FeiyuVoice-RVC-v2.pth",
    "index": "FeiyuVoice-RVC-v1.index",
    "sha256": {
        "pth": "53a0b3aa0482a327e01281a91566a3ffc04ca8dd8c9b1d2d82b4927cfb981445",
        "index": "3821de84cf7ad3e2be40475ee06c261da03be25b0583e571f568da2658a0732a",
    },
    "source": "https://huggingface.co/Esmerubphire/FeiyuVoice-RVC",
    "mirror": "https://modelscope.cn/models/Esmerubphire/FeiyuVoice-RVC",
    "author": "Esmerubphire / FeiyuVoice contributors",
    "license": "模型仅限个人、非商业用途；详见模型仓库 NOTICE/COPYRIGHT。",
    "license_url": "https://huggingface.co/Esmerubphire/FeiyuVoice-RVC",
    "tags": ["40 kHz", "RVC v2", "Female", "Chinese", "非商业"],
    # Values published with the FeiyuVoice v2 inference manifest.
    "recommended": {
        "pitch": 0,
        "index_rate": 0.3,
        "protect": 0.33,
        "rms_mix": 1.0,
        "f0_method": "rmvpe",
        "f0_device": "cpu",
    },
    "preset_note": "FeiyuVoice 官方推理清单参数",
}

# Enriched with live file state by ``load_models``.
_MODELS: dict[str, dict[str, Any]] | None = None


@dataclass
class ModelState:
    manifest: dict[str, Any]
    directory: Path
    pth_path: Path
    index_path: Path | None
    ready: bool
    problems: list[str] = field(default_factory=list)
    size_bytes: int = 0
    index_size_bytes: int = 0
    checkpoint: dict[str, Any] = field(default_factory=dict)

    @property
    def id(self) -> str:
        return str(self.manifest.get("id") or self.directory.name)

    def public(self) -> dict[str, Any]:
        data = dict(self.manifest)
        data.update(
            {
                "ready": self.ready,
                "problems": self.problems,
                "size_bytes": self.size_bytes,
                "index_size_bytes": self.index_size_bytes,
                "has_index": self.index_path is not None,
                "checkpoint": self.checkpoint,
            }
        )
        data.pop("sha256", None)
        return data


def _read_checkpoint_header(path: Path) -> dict[str, Any]:
    """Read the small metadata fields from an RVC checkpoint without keeping it."""
    try:
        import torch

        cpt = torch.load(path, map_location="cpu", weights_only=True)
        config = cpt.get("config", [])
        return {
            "sample_rate": int(cpt.get("config", [0, 0, 0, 0, 40000])[-1]),
            "version": str(cpt.get("version", "v1")),
            "f0": bool(cpt.get("f0", 1)),
            "vocoder": str(cpt.get("vocoder", "HiFi-GAN")),
            "speakers": int(config[-3]) if len(config) >= 3 else 1,
            "params_m": round(
                sum(v.numel() for v in cpt.get("weight", {}).values()) / 1e6, 1
            ),
        }
    except Exception as exc:  # checkpoint may be incomplete or corrupt
        return {"error": str(exc)}


def _load_manifest_file(directory: Path) -> dict[str, Any]:
    manifest_path = directory / "model.json"
    if manifest_path.is_file():
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return dict(FEIYU_MANIFEST)


def discover_models() -> dict[str, ModelState]:
    """Scan ``models/*`` for RVC model directories."""
    found: dict[str, ModelState] = {}
    MODELS_DIR.mkdir(parents=True, exist_ok=True)

    # Always expose the curated Feiyu entry, even before it is downloaded.
    # Additional voices may live directly under models/ or in a collection
    # folder such as models/anime/<character>/.
    directories: list[Path] = [MODELS_DIR / DEFAULT_MODEL_ID]
    for manifest_path in sorted(MODELS_DIR.rglob("model.json")):
        if manifest_path.parent not in directories:
            directories.append(manifest_path.parent)
    for candidate in sorted(MODELS_DIR.iterdir()):
        if (
            candidate.is_dir()
            and candidate not in directories
            and any(candidate.glob("*.pth"))
        ):
            directories.append(candidate)

    for directory in directories:
        manifest = _load_manifest_file(directory)
        model_id = str(manifest.get("id") or directory.name)
        if model_id in found:
            continue
        pth_name = manifest.get("pth") or f"{directory.name}.pth"
        pth_path = directory / pth_name
        index_name = manifest.get("index")
        index_path = directory / index_name if index_name else None
        problems: list[str] = []

        if not pth_path.is_file() or pth_path.stat().st_size < 1_000_000:
            problems.append("缺少 RVC 权重 .pth")
        if index_path is not None and not index_path.is_file():
            problems.append("缺少 FAISS 索引 .index（仍可转换，索引检索关闭）")
            index_path = None

        checkpoint: dict[str, Any] = {}
        size = pth_path.stat().st_size if pth_path.is_file() else 0
        index_size = index_path.stat().st_size if index_path and index_path.is_file() else 0
        if pth_path.is_file() and size >= 1_000_000:
            checkpoint = _read_checkpoint_header(pth_path)

        found[model_id] = ModelState(
            manifest=manifest,
            directory=directory,
            pth_path=pth_path,
            index_path=index_path,
            ready=not any("缺少 RVC 权重" in p for p in problems),
            problems=problems,
            size_bytes=size,
            index_size_bytes=index_size,
            checkpoint=checkpoint,
        )
    return found


def get_models(refresh: bool = False) -> dict[str, ModelState]:
    global _MODELS
    if _MODELS is None or refresh:
        _MODELS = discover_models()
    return _MODELS


def get_model(model_id: str | None = None) -> ModelState:
    models = get_models()
    key = model_id or DEFAULT_MODEL_ID
    if key not in models:
        raise KeyError(f"未知模型: {key}")
    return models[key]


#: Recommended configuration for the offline conversion pipeline.
#:
#: The offline path keeps the material clean by default: the post-processing
#: chain and the loudness control stay off, while the pitch-tracking fixes
#: are on because they only remove artefacts.
RECOMMENDED_OFFLINE: dict[str, Any] = {
    "f0_clip": True,
    "f0_min": 55,
    "f0_max": 1100,
    "octave_protect": True,
    "index_smoothing": 0.75,
    "clear_protect": 0.33,
    "post_chain": False,
    "loudness_normalize": False,
}


def recommended_offline_payload() -> dict[str, Any]:
    """A copy of the recommended offline configuration."""
    return dict(RECOMMENDED_OFFLINE)


def base_asset_status() -> dict[str, Any]:
    contentvec = BASE_ASSETS / "contentvec" / "pytorch_model.bin"
    contentvec_cfg = BASE_ASSETS / "contentvec" / "config.json"
    rmvpe = BASE_ASSETS / "predictors" / "rmvpe.pt"
    fcpe = BASE_ASSETS / "predictors" / "fcpe.bin"
    return {
        "contentvec": {
            "ready": contentvec.is_file() and contentvec.stat().st_size > 100_000_000,
            "config": contentvec_cfg.is_file(),
            "path": str(contentvec),
            "size_bytes": contentvec.stat().st_size if contentvec.is_file() else 0,
        },
        "rmvpe": {
            "ready": rmvpe.is_file() and rmvpe.stat().st_size > 50_000_000,
            "path": str(rmvpe),
            "size_bytes": rmvpe.stat().st_size if rmvpe.is_file() else 0,
        },
        "fcpe": {
            "ready": fcpe.is_file(),
            "path": str(fcpe),
            "size_bytes": fcpe.stat().st_size if fcpe.is_file() else 0,
        },
    }


def ensure_directories() -> None:
    for path in (DATA_DIR, JOB_DIR, MODELS_DIR):
        path.mkdir(parents=True, exist_ok=True)
