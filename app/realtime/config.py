"""Realtime voice changer configuration.

Every knob lives here so the session, the converter and the HTTP layer never
need to know about each other's defaults. ``from_payload`` is the only place
that validates user input.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


class RealtimeError(RuntimeError):
    """Raised when a realtime session cannot be started or has failed."""


#: Latency presets: (chunk, context, look-ahead) milliseconds.
#:
#: ``chunk`` dominates the perceived delay; ``context`` never costs latency
#: because it is past audio that gets converted and thrown away. Canonical
#: realtime RVC implementations use 250 ms chunks with 2.5 s of context; we
#: keep context smaller because our decoder only needs ~240 ms of lead-in.
#:
#: The look-ahead is what keeps the *future* edge of the window real: the
#: pipeline pads the right side of the window by ``pad_s`` seconds, and any
#: padding that is not covered by real look-ahead audio becomes mirrored
#: (fake) content that leaks into the tail of the emitted chunk. Keeping
#: ``look-ahead + pad_s >= 240 ms`` covers the decoder's lead-in, and a
#: look-ahead of ~300 ms pushes the mirrored region completely outside the
#: receptive field of the emitted samples.
PRESETS: dict[str, dict[str, int]] = {
    "low": {"chunk_ms": 200, "context_ms": 600, "lookahead_ms": 96},
    "balanced": {"chunk_ms": 320, "context_ms": 1000, "lookahead_ms": 160},
    "stable": {"chunk_ms": 384, "context_ms": 1600, "lookahead_ms": 320},
}

SAMPLE_RATES = (48000, 44100, 32000)

#: Recommended configuration — the "basic" preset of the interface.
#:
#: Every algorithmic enhancement is an explicit switch, so a user can turn
#: any of them off and compare. This dictionary is the authoritative source
#: for the one-click "apply recommended" action and for the API that the
#: WebUI reads, so the two never drift apart.
RECOMMENDED: dict[str, Any] = {
    "preset": "balanced",
    "chunk_ms": 320,
    "context_ms": 1000,
    "lookahead_ms": 160,
    "crossfade_ms": 48,
    "sola_search_ms": 20,
    "sola_tilt": 0.02,
    "pad_s": 0.08,
    "stateful_filter": True,
    "loudness_normalize": True,
    "target_dbfs": -20.0,
    "f0_clip": True,
    "f0_min": 55,
    "f0_max": 1100,
    "octave_protect": True,
    "index_smoothing": 0.35,
    "gate_adaptive": True,
    "gate_margin_db": 12.0,
    "gate_db": -50.0,
    "clear_protect": 0.0,
    "post_chain": True,
    "post_compressor": True,
    "post_de_ess": True,
}


def recommended_payload() -> dict[str, Any]:
    """A copy of the recommended configuration."""
    return dict(RECOMMENDED)
# Backends the shared pipeline can run. FCPE is optional: it needs the
# ``torchfcpe`` package plus its weights, and the converter falls back with a
# clear message when they are missing.
F0_METHODS = ("rmvpe", "yin", "fcpe")


def _number(payload: dict[str, Any], key: str, default: float) -> float:
    raw = payload.get(key, default)
    if raw is None or raw == "":
        return float(default)
    try:
        return float(raw)
    except (TypeError, ValueError) as exc:
        raise RealtimeError(f"{key} 必须是数字") from exc


def _integer(payload: dict[str, Any], key: str, default: int) -> int:
    return int(round(_number(payload, key, default)))


@dataclass(frozen=True)
class RealtimeConfig:
    """Immutable description of one realtime session."""

    model_id: str = "feiyu"
    device: str = "gpu"
    f0_device: str = "cpu"
    input_device: int = -1
    output_device: int = -1
    preset: str = "balanced"
    chunk_ms: int = 320
    context_ms: int = 1000
    lookahead_ms: int = 160
    crossfade_ms: int = 48
    sola_search_ms: int = 20
    sola_tilt: float = 0.02
    sample_rate: int = 48000
    block_ms: int = 20
    queue_chunks: int = 2
    pad_s: float = 0.08
    gate_db: float = -50.0
    gate_hang_ms: int = 200
    gate_adaptive: bool = True
    gate_margin_db: float = 12.0
    post_chain: bool = True
    post_compressor: bool = True
    post_de_ess: bool = True
    post_highpass_hz: float = 70.0
    clear_protect: float = 0.0
    monitor_gain: float = 1.0
    pitch: int = 0
    index_rate: float = 0.0
    protect: float = 0.33
    volume_envelope: float = 1.0
    f0_method: str = "rmvpe"
    f0_min: int = 55
    f0_max: int = 1100
    f0_clip: bool = True
    octave_protect: bool = True
    stateful_filter: bool = True
    index_smoothing: float = 0.35
    loudness_normalize: bool = True
    target_dbfs: float = -20.0
    warmup_chunks: int = 1

    def __post_init__(self) -> None:
        if self.chunk_ms < 96 or self.chunk_ms > 600:
            raise RealtimeError("分块时长必须在 96–600 ms 之间")
        if self.context_ms < 160 or self.context_ms > 3000:
            raise RealtimeError("左上下文必须在 160–3000 ms 之间")
        if self.lookahead_ms < 0 or self.lookahead_ms > 400:
            raise RealtimeError("look-ahead 必须在 0–400 ms 之间")
        if self.chunk_ms + self.lookahead_ms > self.context_ms + self.chunk_ms:
            raise RealtimeError("上下文过短")
        if self.crossfade_ms < 0 or self.crossfade_ms > 120:
            raise RealtimeError("交叉淡化必须在 0–120 ms 之间")
        if self.sola_search_ms < 0 or self.sola_search_ms > 40:
            raise RealtimeError("SOLA 搜索范围必须在 0–40 ms 之间")
        if not 0.0 <= self.sola_tilt <= 0.5:
            raise RealtimeError("SOLA 偏移惩罚必须在 0–0.5 之间")
        if self.pad_s < 0.0 or self.pad_s > 0.5:
            raise RealtimeError("填充边距必须在 0–0.5 秒之间")
        if self.f0_min < 20 or self.f0_max > 2000 or self.f0_min >= self.f0_max:
            raise RealtimeError("F0 范围不合法")
        if not 0.0 <= self.gate_margin_db <= 40.0:
            raise RealtimeError("噪声门裕度必须在 0–40 dB 之间")
        if not 20.0 <= self.post_highpass_hz <= 300.0:
            raise RealtimeError("后处理高通必须在 20–300 Hz 之间")
        if not 0.0 <= self.clear_protect <= 0.9:
            raise RealtimeError("清音保护必须在 0–0.9 之间")
        if not 0.0 <= self.index_smoothing <= 0.95:
            raise RealtimeError("索引平滑必须在 0–0.95 之间")
        if not -60.0 <= self.target_dbfs <= 0.0:
            raise RealtimeError("目标响度必须在 -60–0 dBFS 之间")
        if self.sample_rate not in SAMPLE_RATES:
            raise RealtimeError("采样率只支持 48000 / 44100 / 32000")
        if self.block_ms < 5 or self.block_ms > 40:
            raise RealtimeError("音频块必须在 5–40 ms 之间")
        if self.queue_chunks < 1 or self.queue_chunks > 4:
            raise RealtimeError("输出队列只能是 1–4 块")
        if self.f0_method not in F0_METHODS:
            raise RealtimeError("不认识的 F0 算法")
        if self.input_device < 0 or self.output_device < 0:
            raise RealtimeError("请选择麦克风输入和耳返输出设备")

    @property
    def chunk_samples(self) -> int:
        return int(round(self.sample_rate * self.chunk_ms / 1000))

    @property
    def block_samples(self) -> int:
        return max(1, int(round(self.sample_rate * self.block_ms / 1000)))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "RealtimeConfig":
        """Build a validated config from the WebUI / API payload."""
        preset = str(payload.get("preset") or "balanced").strip().lower()
        base = PRESETS.get(preset, PRESETS["balanced"])
        device = str(payload.get("device") or "gpu").strip().lower()
        if device not in {"gpu", "cpu"}:
            device = "gpu"
        f0_device = str(payload.get("f0_device") or "cpu").strip().lower()
        if f0_device not in {"cpu", "gpu"}:
            f0_device = "cpu"
        return cls(
            model_id=str(payload.get("model_id") or "feiyu").strip(),
            device=device,
            f0_device=f0_device,
            input_device=_integer(payload, "input_device", -1),
            output_device=_integer(payload, "output_device", -1),
            preset=preset if preset in PRESETS else "balanced",
            chunk_ms=_integer(payload, "chunk_ms", base["chunk_ms"]),
            context_ms=_integer(payload, "context_ms", base["context_ms"]),
            lookahead_ms=_integer(payload, "lookahead_ms", base["lookahead_ms"]),
            crossfade_ms=_integer(payload, "crossfade_ms", 48),
            sola_search_ms=_integer(payload, "sola_search_ms", 20),
            sola_tilt=_number(payload, "sola_tilt", 0.02),
            sample_rate=_integer(payload, "sample_rate", 48000),
            block_ms=_integer(payload, "block_ms", 20),
            queue_chunks=_integer(payload, "queue_chunks", 2),
            pad_s=_number(payload, "pad_s", 0.08),
            gate_db=_number(payload, "gate_db", -50.0),
            gate_hang_ms=_integer(payload, "gate_hang_ms", 200),
            gate_adaptive=bool(payload.get("gate_adaptive", True)),
            gate_margin_db=_number(payload, "gate_margin_db", 12.0),
            post_chain=bool(payload.get("post_chain", True)),
            post_compressor=bool(payload.get("post_compressor", True)),
            post_de_ess=bool(payload.get("post_de_ess", True)),
            post_highpass_hz=_number(payload, "post_highpass_hz", 70.0),
            clear_protect=_number(payload, "clear_protect", 0.0),
            monitor_gain=_number(payload, "monitor_gain", 1.0),
            pitch=_integer(payload, "pitch", 0),
            index_rate=_number(payload, "index_rate", 0.0),
            protect=_number(payload, "protect", 0.33),
            volume_envelope=_number(payload, "rms_mix", 1.0),
            f0_method=str(payload.get("f0_method") or "rmvpe"),
            f0_min=_integer(payload, "f0_min", 55),
            f0_max=_integer(payload, "f0_max", 1100),
            f0_clip=bool(payload.get("f0_clip", True)),
            octave_protect=bool(payload.get("octave_protect", True)),
            stateful_filter=bool(payload.get("stateful_filter", True)),
            index_smoothing=_number(payload, "index_smoothing", 0.35),
            loudness_normalize=bool(payload.get("loudness_normalize", True)),
            target_dbfs=_number(payload, "target_dbfs", -20.0),
            warmup_chunks=_integer(payload, "warmup_chunks", 1),
        )

    def with_overrides(self, **changes: Any) -> "RealtimeConfig":
        data = self.to_dict()
        data.update(changes)
        return RealtimeConfig(**data)
