"""Downloadable model assets, shared by the CLI and the WebUI.

``scripts/download_models.py`` is the command-line front end; the Settings page
drives the same manifest through ``/api/models/assets``, so a dead mirror only
has to be fixed in one place.

Nothing here imports torch eagerly: the app may start before the weights exist,
and the download itself only needs requests.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import requests

from .config import BASE_ASSETS, MODELS_DIR, ROOT
from .logging_setup import LOGGER

CHUNK = 4 * 1024 * 1024
DEFAULT_HF = "https://hf-mirror.com"


def hf_endpoint() -> str:
    """Mirror root; ``EASYRVC_HF_ENDPOINT`` lets people switch to huggingface.co."""
    return os.environ.get("EASYRVC_HF_ENDPOINT", DEFAULT_HF).rstrip("/")


def separator_dir() -> Path:
    """Where the optional RoFormer weights live."""
    path = BASE_ASSETS / "separators"
    path.mkdir(parents=True, exist_ok=True)
    return path


def torch_checkpoints() -> Path:
    """Where ``torch.hub`` looks for Demucs, matching what the engine reads."""
    try:
        import torch

        return Path(torch.hub.get_dir()) / "checkpoints"
    except Exception:
        base = os.environ.get("TORCH_HOME") or str(ROOT / ".cache" / "torch")
        return Path(base) / "hub" / "checkpoints"


@dataclass(frozen=True)
class Asset:
    """One file EasyRVC needs, with mirrors and an integrity check."""

    id: str
    label: str
    group: str  # voice | base | separator
    path: Path
    size: int
    sha256: str | None = None
    note: str = ""
    #: Lower bound used when ``size`` is unknown (0). Keeps small but
    #: essential files (the RoFormer network configurations) checkable.
    min_size: int = 100_000
    #: ``{hf}`` is replaced by :func:`hf_endpoint` at request time.
    mirrors: tuple[str, ...] = ()

    def urls(self) -> list[str]:
        endpoint = hf_endpoint()
        return [url.format(hf=endpoint) for url in self.mirrors]


def _voice(name: str) -> Path:
    return MODELS_DIR / "feiyu" / name


ASSETS: tuple[Asset, ...] = (
    Asset(
        id="pth",
        label="大肥鱼 RVC v2 权重",
        group="voice",
        path=_voice("FeiyuVoice-RVC-v2.pth"),
        size=55172901,
        sha256="53a0b3aa0482a327e01281a91566a3ffc04ca8dd8c9b1d2d82b4927cfb981445",
        note="默认音色，训练授权见 models/feiyu/COPYRIGHT.md",
        mirrors=(
            "{hf}/Esmerubphire/FeiyuVoice-RVC/resolve/main/FeiyuVoice-RVC-v2.pth",
            "https://modelscope.cn/models/Esmerubphire/FeiyuVoice-RVC/resolve/master/FeiyuVoice-RVC-v2.pth",
        ),
    ),
    Asset(
        id="index",
        label="大肥鱼 检索索引",
        group="voice",
        path=_voice("FeiyuVoice-RVC-v1.index"),
        size=32004419,
        sha256="3821de84cf7ad3e2be40475ee06c261da03be25b0583e571f568da2658a0732a",
        note="FAISS 256 维，提升音色相似度",
        mirrors=(
            "{hf}/Esmerubphire/FeiyuVoice-RVC/resolve/main/FeiyuVoice-RVC-v1.index",
            "https://modelscope.cn/models/Esmerubphire/FeiyuVoice-RVC/resolve/master/FeiyuVoice-RVC-v1.index",
        ),
    ),
    Asset(
        id="contentvec",
        label="ContentVec 编码器",
        group="base",
        path=BASE_ASSETS / "contentvec" / "pytorch_model.bin",
        size=189206647,
        sha256="ffb0dc37941f6ff2b209eb7a90ca6702afb826d4669ffb05afcd54d734854824",
        note="所有 RVC 模型共用，缺它无法转换",
        mirrors=(
            "https://modelscope.cn/models/baicai1145/usvc-pretrained/resolve/master/contentvec/pytorch_model.bin",
            "{hf}/IAHispano/Applio/resolve/main/Resources/embedders/contentvec/pytorch_model.bin",
        ),
    ),
    Asset(
        id="rmvpe",
        label="RMVPE 音高预测",
        group="base",
        path=BASE_ASSETS / "predictors" / "rmvpe.pt",
        size=181184272,
        sha256="6d62215f4306e3ca278246188607209f09af3dc77ed4232efdd069798c4ec193",
        note="默认 F0 算法，缺失时自动退回 yin",
        mirrors=("{hf}/IAHispano/Applio/resolve/main/Resources/predictors/rmvpe.pt",),
    ),
    Asset(
        id="separator",
        label="Demucs 人声分离",
        group="separator",
        path=torch_checkpoints() / "955717e8-8726e21a.th",
        size=84141911,
        sha256=None,
        note="整首歌分离人声与伴奏（htdemucs）",
        mirrors=(
            "https://dl.fbaipublicfiles.com/demucs/hybrid_transformer/955717e8-8726e21a.th",
        ),
    ),
    Asset(
        id="separator_roformer",
        label="BS-RoFormer 分离权重",
        group="separator",
        path=separator_dir() / "bs_roformer.ckpt",
        size=0,
        sha256=None,
        note="公开最强的人声分离器；体积较大，下载耗时较长",
        mirrors=(
            "{hf}/1Mohammad/model_bs_roformer/resolve/main/"
            "model_bs_roformer_ep_317_sdr_12.9755.ckpt",
        ),
    ),
    Asset(
        id="separator_melband",
        label="Mel-Band RoFormer 分离权重",
        group="separator",
        path=separator_dir() / "mel_band_roformer.ckpt",
        size=0,
        sha256=None,
        note="频带切分 + 线性注意力，显存友好",
        mirrors=(
            "{hf}/Pragmaticl/music-source-separation-training-model/resolve/main/"
            "model_mel_band_roformer_ep_3005_sdr_11.4360.ckpt",
        ),
    ),
    Asset(
        id="separator_bs_roformer_config",
        label="BS-RoFormer 网络配置",
        group="separator",
        path=separator_dir() / "bs_roformer.yaml",
        size=0,
        min_size=500,
        sha256=None,
        note="RoFormer 的网络结构由同名 yaml 决定，缺了无法加载权重",
        mirrors=(
            "{hf}/Pragmaticl/music-source-separation-training-model/resolve/main/"
            "model_bs_roformer_ep_317_sdr_12.9755.yaml",
        ),
    ),
    Asset(
        id="separator_melband_config",
        label="Mel-Band RoFormer 网络配置",
        group="separator",
        path=separator_dir() / "mel_band_roformer.yaml",
        size=0,
        min_size=500,
        sha256=None,
        note="RoFormer 的网络结构由同名 yaml 决定，缺了无法加载权重",
        mirrors=(
            "{hf}/Pragmaticl/music-source-separation-training-model/resolve/main/"
            "model_mel_band_roformer_ep_3005_sdr_11.4360.yaml",
        ),
    ),
)

ASSETS_BY_ID: dict[str, Asset] = {asset.id: asset for asset in ASSETS}
#: What a fresh install needs before it can convert anything.
RECOMMENDED: tuple[str, ...] = ("contentvec", "rmvpe", "pth", "index", "separator")


# ------------------------------------------------------------------ helpers
def human_bytes(value: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if abs(value) < 1024 or unit == "GB":
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def is_installed(asset: Asset) -> bool:
    """Cheap check (size only); the hash is verified once, after downloading.

    An asset with ``size == 0`` has no known size (the RoFormer checkpoints
    are hosted outside the model repository), so only the presence and a
    sane minimum size are checked.
    """
    try:
        if not asset.path.is_file():
            return False
        actual = asset.path.stat().st_size
        if asset.size:
            return actual == asset.size
        return actual >= asset.min_size
    except OSError:
        return False


class _Cancelled(RuntimeError):
    pass


# ------------------------------------------------------------------ manager
@dataclass
class _Progress:
    state: str = "idle"  # queued | downloading | verifying | done | error | cancelled
    bytes_done: int = 0
    message: str = ""
    speed_bps: float = 0.0


@dataclass
class DownloadManager:
    """One download at a time, in a background thread, with resumable files.

    Downloads are serialised on purpose: the mirrors are the bottleneck and two
    concurrent 180 MB files make both look stalled.
    """

    assets: tuple[Asset, ...] = ASSETS

    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _progress: dict[str, _Progress] = field(default_factory=dict, repr=False)
    _queue: list[str] = field(default_factory=list, repr=False)
    _current: str = ""
    _cancel: threading.Event = field(default_factory=threading.Event, repr=False)
    _thread: threading.Thread | None = field(default=None, repr=False)

    # ---------------------------------------------------------------- read
    def asset(self, asset_id: str) -> Asset:
        for asset in self.assets:
            if asset.id == asset_id:
                return asset
        raise KeyError(asset_id)

    @property
    def running(self) -> bool:
        thread = self._thread
        return bool(thread and thread.is_alive())

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            items = []
            for asset in self.assets:
                progress = self._progress.get(asset.id, _Progress())
                installed = is_installed(asset)
                done = progress.bytes_done
                if installed:
                    state, done = "installed", asset.size
                else:
                    state = progress.state
                items.append(
                    {
                        "id": asset.id,
                        "label": asset.label,
                        "group": asset.group,
                        "note": asset.note,
                        "path": str(asset.path),
                        "size_bytes": asset.size,
                        "size_label": human_bytes(asset.size),
                        "installed": installed,
                        "state": state,
                        "bytes_done": done,
                        "percent": round(done * 100 / asset.size, 1) if asset.size else 0.0,
                        "speed_bps": round(progress.speed_bps),
                        "speed_label": f"{human_bytes(progress.speed_bps)}/s" if progress.speed_bps else "",
                        "message": progress.message,
                    }
                )
            current = self._current if self.running else ""
            missing = [item for item in items if not item["installed"]]
            return {
                "running": self.running,
                "current": current,
                "queue": list(self._queue),
                "recommended": list(RECOMMENDED),
                "missing": [item["id"] for item in missing],
                "missing_bytes": sum(item["size_bytes"] for item in missing),
                "assets": items,
            }

    # --------------------------------------------------------------- write
    def start(self, ids: Iterable[str] | None = None) -> dict[str, Any]:
        wanted = [asset_id for asset_id in (ids or RECOMMENDED)]
        unknown = [asset_id for asset_id in wanted if asset_id not in ASSETS_BY_ID]
        if unknown:
            raise KeyError(unknown[0])
        if self.running:
            raise RuntimeError("已有下载任务在进行中")
        pending = [
            asset_id for asset_id in wanted if not is_installed(self.asset(asset_id))
        ]
        with self._lock:
            self._queue = pending
            self._current = pending[0] if pending else ""
            for asset_id in pending:
                self._progress[asset_id] = _Progress(state="queued")
        if not pending:
            return self.snapshot()
        self._cancel.clear()
        self._thread = threading.Thread(
            target=self._run, args=(pending,), name="easyrvc-assets", daemon=True
        )
        self._thread.start()
        return self.snapshot()

    def cancel(self) -> dict[str, Any]:
        self._cancel.set()
        with self._lock:
            for asset_id in self._queue:
                progress = self._progress.get(asset_id)
                if progress and progress.state in ("queued", "downloading"):
                    progress.state = "cancelled"
                    progress.message = "已取消"
            self._queue = []
        return self.snapshot()

    # -------------------------------------------------------------- internals
    def _set(self, asset_id: str, **fields: Any) -> None:
        with self._lock:
            progress = self._progress.setdefault(asset_id, _Progress())
            for key, value in fields.items():
                setattr(progress, key, value)

    def _run(self, queue: list[str]) -> None:
        try:
            for asset_id in queue:
                if self._cancel.is_set():
                    break
                self._current = asset_id
                self._set(asset_id, state="downloading", bytes_done=0, message="")
                try:
                    self._fetch(self.asset(asset_id))
                except _Cancelled:
                    self._set(asset_id, state="cancelled", message="已取消")
                except Exception as exc:  # one bad mirror list should not stop the rest
                    LOGGER.warning("asset download failed id=%s err=%s", asset_id, exc)
                    self._set(asset_id, state="error", message=str(exc)[:300])
                with self._lock:
                    if asset_id in self._queue:
                        self._queue.remove(asset_id)
            if not self._cancel.is_set():
                self._refresh_models()
        finally:
            self._current = ""

    def _refresh_models(self) -> None:
        """A freshly downloaded .pth should appear without a restart."""
        try:
            from .config import get_models

            get_models(refresh=True)
        except Exception:  # never turn a finished download into an error
            LOGGER.debug("model refresh after download failed", exc_info=True)

    def _fetch(self, asset: Asset) -> None:
        asset.path.parent.mkdir(parents=True, exist_ok=True)
        part = asset.path.with_suffix(asset.path.suffix + ".part")
        if part.exists() and part.stat().st_size > asset.size:
            part.unlink()
        errors: list[str] = []
        for url in asset.urls():
            try:
                self._stream(url, part, asset)
                if part.stat().st_size != asset.size:
                    raise RuntimeError(
                        f"大小不符：{part.stat().st_size} != {asset.size}"
                    )
                if asset.sha256:
                    self._set(asset.id, state="verifying", message="校验 SHA-256…", speed_bps=0)
                    if sha256_file(part) != asset.sha256:
                        part.unlink(missing_ok=True)
                        raise RuntimeError("SHA-256 不匹配")
                part.replace(asset.path)
                self._set(asset.id, state="done", bytes_done=asset.size, message="已安装")
                return
            except _Cancelled:
                raise
            except Exception as exc:
                errors.append(f"{url.split('/')[2]}: {exc}")
                if part.exists() and part.stat().st_size >= asset.size:
                    part.unlink(missing_ok=True)
                time.sleep(1)
        raise RuntimeError("；".join(errors)[:300] or "所有镜像都失败")

    def _stream(self, url: str, part: Path, asset: Asset) -> None:
        offset = part.stat().st_size if part.exists() else 0
        headers = {"Range": f"bytes={offset}-", "Accept-Encoding": "identity"}
        started = time.perf_counter()
        last_bytes, last_at = offset, started
        with requests.get(
            url, headers=headers, stream=True, timeout=(30, 90), allow_redirects=True
        ) as response:
            if response.status_code == 416:  # already complete
                return
            if response.status_code not in (200, 206):
                raise RuntimeError(f"HTTP {response.status_code}")
            if response.status_code == 200 and offset:
                offset = 0  # server ignored Range, start over
                part.unlink(missing_ok=True)
            done = offset
            self._set(asset.id, bytes_done=done)
            with part.open("ab" if offset else "wb") as handle:
                for block in response.iter_content(chunk_size=CHUNK):
                    if self._cancel.is_set():
                        raise _Cancelled()
                    if not block:
                        continue
                    handle.write(block)
                    done += len(block)
                    now = time.perf_counter()
                    if now - last_at >= 0.5:
                        instant = (done - last_bytes) / (now - last_at)
                        self._set(
                            asset.id,
                            bytes_done=done,
                            speed_bps=instant,
                            message=f"{human_bytes(done)} / {human_bytes(asset.size)}",
                        )
                        last_bytes, last_at = done, now
                self._set(asset.id, bytes_done=done, speed_bps=0)


_MANAGER = DownloadManager()


def manager() -> DownloadManager:
    return _MANAGER


__all__ = [
    "ASSETS",
    "ASSETS_BY_ID",
    "Asset",
    "DownloadManager",
    "RECOMMENDED",
    "hf_endpoint",
    "human_bytes",
    "is_installed",
    "manager",
    "sha256_file",
    "torch_checkpoints",
]
