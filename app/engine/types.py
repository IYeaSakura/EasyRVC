"""Data types and errors shared by the conversion engine.

Keeping them in one module means the loader, the runner and the API layer
can agree on the contract without importing each other.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

ProgressFn = Callable[[str, float, str], None]
CancelFn = Callable[[], bool]


class EngineError(RuntimeError):
    pass


class ConversionCancelled(RuntimeError):
    pass


@dataclass
class ConversionRequest:
    input_path: Path
    output_path: Path
    device: str = "gpu"  # gpu | cpu
    f0_device: str = "cpu"  # cpu | gpu
    pitch: int = 0
    index_rate: float = 0.3
    protect: float = 0.33
    rms_mix: float = 1.0
    f0_method: str = "rmvpe"
    model_id: str = "feiyu"
    keep_accompaniment: bool = True
    vocal_gain_db: float = 0.0
    accompaniment_gain_db: float = 0.0
    segment_seconds: int = 0
    segment_action: str = "merge"
    # Algorithmic enhancements; every one of them can be switched off.
    f0_min: int = 55
    f0_max: int = 1100
    f0_clip: bool = True
    octave_protect: bool = True
    index_smoothing: float = 0.75
    clear_protect: float = 0.33
    post_chain: bool = False
    loudness_normalize: bool = False
    # Separation controls.
    separation_backend: str = "htdemucs"
    separation_shifts: int = 1
    separation_overlap: float = 0.25
    residual_suppression: float = 0.0
    denoise: float = 0.0


@dataclass
class ConversionResult:
    output_path: Path
    output_sr: int
    output_duration: float
    metrics: dict[str, Any]
    runs: list[dict[str, Any]]
    waveform: list[float]
    output_peak: float
    output_rms_db: float
    mixed: bool = False
    segments: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class _Loaded:
    model: ModelState
    device: str
    f0_device: str
    converter: Any
    load_seconds: float
    index_path: str
    index_rate: float
    vram_model_mb: float | None = None
    extra: dict[str, Any] = field(default_factory=dict)
