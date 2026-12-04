"""Conversion parameters as a validated value object.

Both ``POST /api/convert`` (an upload) and ``POST /api/jobs/{id}/convert``
(an existing result) build one of these, so the rules live in exactly one place.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .. import separator
from ..config import DEFAULT_MODEL_ID, ModelState, get_model
from .errors import ServiceError


@dataclass(frozen=True)
class ConversionSettings:
    model: ModelState
    device: str
    f0_device: str
    pitch: int
    index_rate: float
    protect: float
    rms_mix: float
    f0_method: str
    keep_accompaniment: bool
    vocal_gain_db: float
    accompaniment_gain_db: float
    segment_seconds: int
    segment_action: str
    f0_min: int
    f0_max: int
    f0_clip: bool
    octave_protect: bool
    index_smoothing: float
    clear_protect: float
    post_chain: bool
    loudness_normalize: bool
    separation_backend: str
    separation_shifts: int
    separation_overlap: float
    residual_suppression: float
    denoise: float

    # ------------------------------------------------------------------ build
    @classmethod
    def build(
        cls,
        *,
        device: str = "gpu",
        f0_device: str = "cpu",
        pitch: int = 0,
        index_rate: float = 0.3,
        protect: float = 0.33,
        rms_mix: float = 1.0,
        f0_method: str = "rmvpe",
        model_id: str = DEFAULT_MODEL_ID,
        keep_accompaniment: bool = True,
        vocal_gain_db: float = 0.0,
        accompaniment_gain_db: float = 0.0,
        segment_seconds: int = 60,
        segment_action: str = "merge",
        f0_min: int = 55,
        f0_max: int = 1100,
        f0_clip: bool = True,
        octave_protect: bool = True,
        index_smoothing: float = 0.75,
        clear_protect: float = 0.33,
        post_chain: bool = False,
        loudness_normalize: bool = False,
        separation_backend: str = "htdemucs",
        separation_shifts: int = 1,
        separation_overlap: float = 0.25,
        residual_suppression: float = 0.0,
        denoise: float = 0.0,
    ) -> "ConversionSettings":
        device = str(device).lower().strip()
        f0_device = str(f0_device).lower().strip()
        if device not in ("gpu", "cpu"):
            raise ServiceError("device 必须是 gpu 或 cpu", 422)
        if f0_device not in ("gpu", "cpu"):
            raise ServiceError("f0_device 必须是 gpu 或 cpu", 422)
        if not (-24 <= int(pitch) <= 24):
            raise ServiceError("音高必须在 -24 到 +24 半音之间", 422)
        if not (0 <= float(index_rate) <= 1):
            raise ServiceError("索引率必须在 0 到 1 之间", 422)
        if not (0 <= float(protect) <= 0.5):
            raise ServiceError("保护值必须在 0 到 0.5 之间", 422)
        if not (0 <= float(rms_mix) <= 1):
            raise ServiceError("RMS 混合必须在 0 到 1 之间", 422)
        if f0_method not in ("rmvpe", "yin"):
            raise ServiceError("f0_method 必须是 rmvpe 或 yin", 422)
        if not (-12 <= float(vocal_gain_db) <= 12) or not (
            -12 <= float(accompaniment_gain_db) <= 12
        ):
            raise ServiceError("混音增益必须在 -12 到 +12 dB 之间", 422)
        if int(segment_seconds) not in (0, 30, 60, 90, 120):
            raise ServiceError("分段长度必须是 0/30/60/90/120 秒", 422)
        if segment_action not in ("merge", "separate"):
            raise ServiceError("分段输出方式必须是 merge 或 separate", 422)
        if not (20 <= int(f0_min) <= 500) or not (200 <= int(f0_max) <= 2000):
            raise ServiceError("F0 范围不合法", 422)
        if int(f0_min) >= int(f0_max):
            raise ServiceError("F0 下限必须小于上限", 422)
        if not (0.0 <= float(index_smoothing) <= 0.95):
            raise ServiceError("索引平滑必须在 0 到 0.95 之间", 422)
        if not (0.0 <= float(clear_protect) <= 0.9):
            raise ServiceError("清音保护必须在 0 到 0.9 之间", 422)
        from .. import separator as separator_module

        backends = separator_module.status()["backends"]
        if separation_backend not in backends:
            raise ServiceError(f"未知的分离算法: {separation_backend}", 422)
        if not backends[separation_backend]["available"]:
            reason = backends[separation_backend].get("reason") or "当前不可用"
            raise ServiceError(f"分离算法 {separation_backend} 不可用：{reason}", 409)
        if int(separation_shifts) not in (1, 2, 4, 8):
            raise ServiceError("移位平均次数必须是 1 / 2 / 4 / 8", 422)
        if not (0.05 <= float(separation_overlap) <= 0.9):
            raise ServiceError("重叠率必须在 0.05 到 0.9 之间", 422)
        if not (0.0 <= float(residual_suppression) <= 1.0):
            raise ServiceError("残留抑制必须在 0 到 1 之间", 422)
        if not (0.0 <= float(denoise) <= 1.0):
            raise ServiceError("降噪强度必须在 0 到 1 之间", 422)
        if keep_accompaniment and not separator.status()["ready"]:
            raise ServiceError(
                "Demucs 人声分离未就绪。运行 scripts/download_models.py --separator，"
                "或在 WebUI 关闭“保留伴奏”只转换纯人声。",
                409,
            )
        try:
            model = get_model(model_id)
        except KeyError as exc:
            raise ServiceError(str(exc), 404) from exc
        if not model.ready:
            raise ServiceError("模型未就绪：" + "；".join(model.problems), 409)
        return cls(
            model=model,
            device=device,
            f0_device=f0_device,
            pitch=int(pitch),
            index_rate=float(index_rate),
            protect=float(protect),
            rms_mix=float(rms_mix),
            f0_method=f0_method,
            keep_accompaniment=bool(keep_accompaniment),
            vocal_gain_db=float(vocal_gain_db),
            accompaniment_gain_db=float(accompaniment_gain_db),
            segment_seconds=int(segment_seconds),
            segment_action=segment_action,
            f0_min=int(f0_min),
            f0_max=int(f0_max),
            f0_clip=bool(f0_clip),
            octave_protect=bool(octave_protect),
            index_smoothing=float(index_smoothing),
            clear_protect=float(clear_protect),
            post_chain=bool(post_chain),
            loudness_normalize=bool(loudness_normalize),
            separation_backend=str(separation_backend),
            separation_shifts=int(separation_shifts),
            separation_overlap=float(separation_overlap),
            residual_suppression=float(residual_suppression),
            denoise=float(denoise),
        )

    def as_job_kwargs(self) -> dict[str, Any]:
        """Keyword arguments for :meth:`JobManager.create`."""
        return {
            "model": self.model,
            "device": self.device,
            "f0_device": self.f0_device,
            "pitch": self.pitch,
            "index_rate": self.index_rate,
            "protect": self.protect,
            "rms_mix": self.rms_mix,
            "f0_method": self.f0_method,
            "keep_accompaniment": self.keep_accompaniment,
            "vocal_gain_db": self.vocal_gain_db,
            "accompaniment_gain_db": self.accompaniment_gain_db,
            "segment_seconds": self.segment_seconds,
            "segment_action": self.segment_action,
            "f0_min": self.f0_min,
            "f0_max": self.f0_max,
            "f0_clip": self.f0_clip,
            "octave_protect": self.octave_protect,
            "index_smoothing": self.index_smoothing,
            "clear_protect": self.clear_protect,
            "post_chain": self.post_chain,
            "loudness_normalize": self.loudness_normalize,
            "separation_backend": self.separation_backend,
            "separation_shifts": self.separation_shifts,
            "separation_overlap": self.separation_overlap,
            "residual_suppression": self.residual_suppression,
            "denoise": self.denoise,
        }
