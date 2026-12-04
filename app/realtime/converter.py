"""Adapter between the shared RVC engine and one realtime session.

``ChunkConverter`` owns everything that is expensive but reusable: the loaded
model, the FAISS speaker index and the resamplers. ``RealtimeSession`` only
asks it for "convert this window".
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import numpy as np

from .config import RealtimeConfig, RealtimeError


def fcpe_available() -> bool:
    """Whether the optional FCPE pitch backend can be used."""
    try:
        import torchfcpe  # type: ignore  # noqa: F401
    except Exception:
        return False
    root = os.environ.get("EASYRVC_PREDICTORS", "")
    weight = Path(root) / "fcpe.bin" if root else None
    return bool(weight is None or weight.is_file())


class SpeakerIndex:
    """Loads a FAISS index exactly once per session.

    The offline pipeline reads the index on every call; for streaming that is
    tens of milliseconds of CPU jitter per chunk, so the session preloads it
    and passes the objects back into the pipeline.
    """

    def __init__(self, path: str) -> None:
        self.path = str(path or "")
        self._index: Any = None
        self._bank: np.ndarray | None = None
        self._ready = False
        self._error = ""

    @property
    def available(self) -> bool:
        return bool(self.path) and self._ready

    def ensure(self) -> tuple[Any, np.ndarray | None]:
        if self._ready:
            return self._index, self._bank
        self._ready = True
        if not self.path:
            return None, None
        try:
            import faiss  # type: ignore

            index = faiss.read_index(self.path)
            self._index = index
            self._bank = index.reconstruct_n(0, index.ntotal)
        except Exception as exc:  # pragma: no cover - depends on model files
            self._error = str(exc)
            self._index = None
            self._bank = None
        return self._index, self._bank

    def status(self) -> dict[str, Any]:
        return {"path": self.path, "available": self.available, "error": self._error}


class ChunkConverter:
    """Converts one analysis window, in and out at fixed sample rates."""

    def __init__(self, engine, loaded, config: RealtimeConfig) -> None:
        self.engine = engine
        self.loaded = loaded
        self.config = config
        self.converter = loaded.converter
        self._index = SpeakerIndex(loaded.index_path)
        self._f0_method = config.f0_method
        if self._f0_method == "rmvpe" and not loaded.extra.get("rmvpe", True):
            self._f0_method = "yin"
        if self._f0_method == "fcpe" and not fcpe_available():
            raise RealtimeError(
                "FCPE 后端不可用：需要安装 torchfcpe 并提供 fcpe 权重（assets/base/predictors/fcpe.bin）"
            )
        # Retrieved timbre per absolute feature frame; reused across blocks so
        # the FAISS neighbours cannot jump between blocks.
        self._embedding_cache: dict[int, np.ndarray] = {}
        self._cache_limit = 6000

    @property
    def input_sample_rate(self) -> int:
        return 16000

    @property
    def model_sample_rate(self) -> int:
        rate = self.loaded.extra.get("sample_rate") or getattr(
            self.converter, "tgt_sr", 40000
        )
        return int(rate)

    @property
    def f0_method(self) -> str:
        return self._f0_method

    def _index_rate(self) -> tuple[float, Any, np.ndarray | None]:
        if self.config.index_rate <= 0 or not self.loaded.index_path:
            return 0.0, None, None
        index, bank = self._index.ensure()
        if index is None or bank is None:
            return 0.0, None, None
        return float(np.clip(self.config.index_rate, 0.0, 1.0)), index, bank

    def warmup(self, frames: int = 16000) -> float:
        """Run one silent window so the first real chunk is not a stall."""
        # Use a low-level tone instead of digital silence: even with the
        # guarded F0 path, a real signal warms up cuDNN more representatively.
        count = max(1600, int(frames))
        t = np.arange(count, dtype=np.float32) / 16000.0
        tone = (0.02 * np.sin(2 * np.pi * 220.0 * t)).astype(np.float32)
        self.convert(tone)
        return 0.0

    def _prune_cache(self) -> None:
        if len(self._embedding_cache) <= self._cache_limit:
            return
        keep = sorted(self._embedding_cache)[-self._cache_limit // 2 :]
        self._embedding_cache = {key: self._embedding_cache[key] for key in keep}

    def convert(self, audio: np.ndarray, frame_offset: int = None) -> np.ndarray:
        vc = self.converter.vc
        if vc is None:
            raise RealtimeError("RVC 网络未初始化")
        vc.metrics = None
        vc.progress_callback = None
        vc.f0_device = "cpu" if self.loaded.f0_device == "cpu" else "cuda:0"
        index_rate, index, bank = self._index_rate()
        try:
            converted = vc.pipeline(
                model=self.converter.hubert_model,
                net_g=self.converter.net_g,
                sid=0,
                audio=np.asarray(audio, dtype=np.float32),
                pitch=int(self.config.pitch),
                f0_method=self._f0_method,
                file_index=self.loaded.index_path,
                index_rate=index_rate,
                pitch_guidance=bool(self.converter.use_f0),
                volume_envelope=float(self.config.volume_envelope),
                version=str(self.converter.version),
                protect=float(self.config.protect),
                f0_autotune=False,
                f0_autotune_strength=1.0,
                proposed_pitch=False,
                proposed_pitch_threshold=155.0,
                # Streaming: only the padding the decoder actually needs, and
                # no per-chunk peak normalisation (that pumps the level).
                pad_s=float(self.config.pad_s),
                normalize=False,
                speaker_index=index,
                speaker_bank=bank,
                # The microphone signal is already filtered with a stateful
                # high-pass, so the zero-phase filter is skipped. When the
                # enhancement is disabled the offline filter runs again.
                pre_filtered=bool(self.config.stateful_filter),
                f0_min=int(self.config.f0_min),
                f0_max=int(self.config.f0_max),
                clip_range=bool(self.config.f0_clip),
                octave_protect=bool(self.config.octave_protect),
                index_smoothing=float(self.config.index_smoothing),
                frame_offset=frame_offset,
                embedding_cache=self._embedding_cache,
                clear_protect=float(self.config.clear_protect),
            )
        except Exception as exc:
            raise RealtimeError(f"实时推理失败：{exc}") from exc
        self._prune_cache()
        return np.asarray(converted, dtype=np.float32).reshape(-1)

    def status(self) -> dict[str, Any]:
        return {
            "model_id": self.loaded.model.id,
            "model_sample_rate": self.model_sample_rate,
            "f0_method": self._f0_method,
            "index": self._index.status(),
        }
