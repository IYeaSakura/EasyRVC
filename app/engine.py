"""RVC inference engine with explicit GPU/CPU switching and research metrics."""

from __future__ import annotations

from copy import copy as shallow_copy
import gc
import os
import platform
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np

from . import audio as audio_io
from . import separator
from .logging_setup import LOGGER
from .dsp import LoudnessNormalizer, OutputChain
from .config import (
    MAX_DURATION_SECONDS,
    ModelState,
    base_asset_status,
    get_model,
)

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
    index_smoothing: float = 0.35
    clear_protect: float = 0.33
    post_chain: bool = False
    loudness_normalize: bool = False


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


def _mb(value: int | float | None) -> float | None:
    if value is None:
        return None
    return round(float(value) / (1024 * 1024), 1)


def _cuda_stats() -> dict[str, Any]:
    try:
        import torch

        if not torch.cuda.is_available():
            return {}
        free, total = torch.cuda.mem_get_info(0)
        return {
            "gpu_name": torch.cuda.get_device_name(0),
            "vram_total_mb": _mb(total),
            "vram_free_mb": _mb(free),
            "vram_allocated_mb": _mb(torch.cuda.memory_allocated(0)),
            "vram_reserved_mb": _mb(torch.cuda.memory_reserved(0)),
            "vram_peak_mb": _mb(torch.cuda.max_memory_allocated(0)),
        }
    except Exception:
        return {}


def _cpu_percent() -> float | None:
    try:
        import psutil  # type: ignore

        return float(psutil.cpu_percent(interval=None))
    except Exception:
        return None


def _torch_threads() -> int:
    try:
        import torch

        return int(torch.get_num_threads())
    except Exception:
        return os.cpu_count() or 1


class RVCEngine:
    """A single-model, single-worker RVC engine.

    The engine keeps exactly one converter resident. Jobs asking for another
    device or model cause a deterministic reload; the reload cost is recorded
    separately so benchmark runs are not polluted by it.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._loaded: _Loaded | None = None
        self._last_error: str = ""
        self._load_count = 0

    # ------------------------------------------------------------------ state
    @property
    def loaded(self) -> _Loaded | None:
        return self._loaded

    def status(self) -> dict[str, Any]:
        loaded = self._loaded
        info: dict[str, Any] = {
            "loaded": loaded is not None,
            "device": loaded.device if loaded else None,
            "f0_device": loaded.f0_device if loaded else None,
            "model_id": loaded.model.id if loaded else None,
            "load_seconds": loaded.load_seconds if loaded else None,
            "load_count": self._load_count,
            "last_error": self._last_error,
            "torch_threads": _torch_threads(),
        }
        info.update(_cuda_stats())
        return info

    def system_info(self) -> dict[str, Any]:
        try:
            import torch

            cuda = bool(torch.cuda.is_available())
            gpu = {
                "available": cuda,
                "name": torch.cuda.get_device_name(0) if cuda else None,
                "count": torch.cuda.device_count() if cuda else 0,
                "torch": torch.__version__,
                "cuda": torch.version.cuda,
                "capability": (
                    ".".join(map(str, torch.cuda.get_device_capability(0)))
                    if cuda
                    else None
                ),
            }
        except Exception as exc:
            cuda = False
            gpu = {"available": False, "error": str(exc)}
        try:
            import faiss  # type: ignore

            faiss_ready = True
            faiss_version = getattr(faiss, "__version__", "?")
        except Exception:
            faiss_ready = False
            faiss_version = None
        assets = base_asset_status()
        try:
            import psutil

            memory_total_gb = round(psutil.virtual_memory().total / (1024 ** 3), 1)
        except Exception:
            memory_total_gb = None
        return {
            "gpu": gpu,
            "cuda_available": cuda,
            "cuda_stats": _cuda_stats(),
            "cpu_count": os.cpu_count() or 1,
            "memory_total_gb": memory_total_gb,
            "platform": f"{platform.system()} {platform.release()}",
            "python": platform.python_version(),
            "torch_threads": _torch_threads(),
            "faiss": {"ready": faiss_ready, "version": faiss_version},
            "assets": assets,
            "f0_methods": {
                "rmvpe": bool(assets["rmvpe"]["ready"]),
                "yin": True,
            },
            "engine": self.status(),
        }

    # ------------------------------------------------------------------ load
    def _dispose(self) -> None:
        if self._loaded is not None:
            converter = self._loaded.converter
            try:
                converter.cleanup_model()
            except Exception:
                pass
            self._loaded = None
        gc.collect()
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
                torch.cuda.ipc_collect()
        except Exception:
            pass

    def unload(self) -> None:
        with self._lock:
            self._dispose()
            self._last_error = ""

    def _warm_up(self, converter: Any, f0_method: str) -> float:
        """Run one short inference so one-off costs stay out of the measured runs.

        Constructing the pitch extractor and letting cuDNN pick/allocate its
        workspace happen only on the first real call. Without this warm-up the
        first benchmark run is systematically slower than later ones.
        """
        sample_rate = 16000
        length = sample_rate  # 1 s is long enough to survive VAD trimming
        t = np.arange(length, dtype=np.float32) / sample_rate
        tone = (0.08 * np.sin(2 * np.pi * 220.0 * t)).astype(np.float32)
        started = time.perf_counter()
        try:
            converter.vc.pipeline(
                model=converter.hubert_model,
                net_g=converter.net_g,
                sid=0,
                audio=tone,
                pitch=0,
                f0_method=f0_method,
                file_index="",
                index_rate=0.0,
                pitch_guidance=bool(converter.use_f0),
                volume_envelope=1.0,
                version=str(converter.version),
                protect=0.33,
                f0_autotune=False,
                f0_autotune_strength=1.0,
                proposed_pitch=False,
                proposed_pitch_threshold=155.0,
            )
            return round(time.perf_counter() - started, 3)
        except Exception as exc:
            if "out of memory" in str(exc).lower():
                # Let ensure_loaded() dispose the model and report a real error
                # instead of keeping a half-initialised GPU state.
                raise
            LOGGER.debug("warm-up skipped: %s", exc)
            return 0.0
        finally:
            converter.vc.progress_callback = None
            converter.vc.metrics = {}

    def ensure_loaded(
        self,
        model_id: str = "feiyu",
        device: str = "gpu",
        f0_device: str = "cpu",
        progress: ProgressFn | None = None,
    ) -> tuple[_Loaded, float]:
        device = "cpu" if device == "cpu" else "gpu"
        f0_device = "gpu" if f0_device == "gpu" and device == "gpu" else "cpu"
        with self._lock:
            if (
                self._loaded is not None
                and self._loaded.model.id == model_id
                and self._loaded.device == device
                and self._loaded.f0_device == f0_device
            ):
                return self._loaded, 0.0

            if progress:
                progress("loading", 0.03, "正在切换推理设备并加载模型…")
            self._dispose()
            model = get_model(model_id)
            if not model.ready:
                raise EngineError("模型尚未就绪：" + "；".join(model.problems))
            assets = base_asset_status()
            if not assets["contentvec"]["ready"]:
                raise EngineError(
                    "缺少 ContentVec 编码器 assets/base/contentvec/pytorch_model.bin，"
                    "请先运行 scripts/download_models.py --base"
                )

            started = time.perf_counter()
            try:
                import torch

                if device == "gpu" and not torch.cuda.is_available():
                    raise EngineError("当前 PyTorch 看不到 CUDA GPU，请改用 CPU 模式")
                torch.set_grad_enabled(False)
                try:
                    torch.set_float32_matmul_precision("high")
                except Exception:
                    pass

                from rvc.configs.config import Config
                from rvc.infer.infer import VoiceConverter

                config = shallow_copy(Config())
                if device == "gpu":
                    config.device = "cuda:0"
                    config.gpu_name = torch.cuda.get_device_name(0)
                    config.gpu_mem = int(
                        torch.cuda.get_device_properties(0).total_memory // (1024**3)
                    )
                else:
                    config.device = "cpu"
                    config.gpu_name = None
                    config.gpu_mem = None
                config.x_pad, config.x_query, config.x_center, config.x_max = (
                    config.device_config()
                )

                converter = VoiceConverter(config=config)
                converter.get_vc(str(model.pth_path), 0)
                converter.load_hubert("contentvec")
                converter.last_embedder_model = "contentvec"
                if converter.vc is None:
                    raise EngineError("RVC 网络初始化失败")

                faiss_ready = False
                try:
                    import faiss  # noqa: F401

                    faiss_ready = True
                except Exception:
                    faiss_ready = False
                index_path = (
                    str(model.index_path)
                    if model.index_path and faiss_ready
                    else ""
                )
                actual_f0 = "cpu" if f0_device == "cpu" else "cuda:0"
                converter.vc.f0_device = actual_f0
                converter.vc.progress_callback = None
                converter.vc.metrics = {}

                # Preload pitch models, then run a real one-second warm-up before
                # the first measured run (see ``_warm_up``). Without it RMVPE
                # construction and cuDNN workspace allocation pollute run #1 and
                # make 1/3/5-run benchmarks noisy.
                from rvc.lib.predictors.f0 import RMVPE as RMVPEPredictor, YIN

                converter.vc.f0_models["yin"] = YIN(
                    sample_rate=16000, hop_size=160, f0_min=50, f0_max=1100
                )
                if assets["rmvpe"]["ready"]:
                    converter.vc.f0_models["rmvpe"] = RMVPEPredictor(
                        device=actual_f0,
                        sample_rate=16000,
                        hop_size=160,
                        high_register={"enabled": False},
                    )
                converter.vc.progress_callback = None
                converter.vc.metrics = {}

                load_seconds = time.perf_counter() - started
                warmup_seconds = self._warm_up(
                    converter, "rmvpe" if assets["rmvpe"]["ready"] else "yin"
                )
                vram_model = None
                if device == "gpu":
                    vram_model = _mb(torch.cuda.memory_allocated(0))
                loaded = _Loaded(
                    model=model,
                    device=device,
                    f0_device=f0_device,
                    converter=converter,
                    load_seconds=round(load_seconds, 3),
                    index_path=index_path,
                    index_rate=1.0 if index_path else 0.0,
                    vram_model_mb=vram_model,
                    extra={
                        "faiss_ready": faiss_ready,
                        "index_available": bool(index_path),
                        "sample_rate": int(converter.tgt_sr),
                        "rvc_version": str(converter.version),
                        "f0": bool(converter.use_f0),
                        "speakers": int(converter.n_spk or 1),
                        "rmvpe": bool(assets["rmvpe"]["ready"]),
                        "warmup_s": warmup_seconds,
                    },
                )
                self._loaded = loaded
                self._load_count += 1
                self._last_error = ""
                if progress:
                    warm = f" + 预热 {warmup_seconds:.1f}s" if warmup_seconds else ""
                    progress(
                        "loading",
                        0.10,
                        f"模型已加载到 {'GPU' if device == 'gpu' else 'CPU'}"
                        f"（{load_seconds:.1f}s{warm}）",
                    )
                return loaded, round(load_seconds, 3)
            except Exception as exc:
                self._dispose()
                self._last_error = str(exc)
                if "out of memory" in str(exc).lower():
                    raise EngineError(
                        "CUDA 显存不足。请把 F0 设备设为 CPU，或切换到 CPU 模式后重试。"
                    ) from exc
                raise EngineError(f"模型加载失败: {exc}") from exc

    # --------------------------------------------------------------- convert
    def _check_cancel(self, cancel: CancelFn | None) -> None:
        if cancel is not None and cancel():
            raise ConversionCancelled("任务已取消")

    @staticmethod
    def _plan_segments(
        audio: np.ndarray, sample_rate: int = 16000, target_seconds: int = 0
    ) -> list[tuple[int, int]]:
        """Split near the requested duration, preferring low-energy boundaries."""
        total = len(audio)
        target = int(target_seconds) * sample_rate
        if target <= 0 or total <= int(target * 1.15):
            return [(0, total)]
        minimum = int(8 * sample_rate)
        search = int(2.0 * sample_rate)
        window = int(0.05 * sample_rate)
        squared = np.asarray(audio, dtype=np.float64) ** 2
        cumulative = np.concatenate([[0.0], np.cumsum(squared)])
        boundaries = [0]
        position = target
        while total - position > minimum:
            low = max(boundaries[-1] + minimum, position - search)
            high = min(total - minimum, position + search)
            if high <= low:
                break
            starts = np.arange(low, high, window, dtype=np.int64)
            if starts.size == 0:
                break
            energies = cumulative[np.minimum(starts + window, total)] - cumulative[starts]
            boundary = int(starts[int(np.argmin(energies))])
            boundaries.append(boundary)
            position = boundary + target
        boundaries.append(total)
        return [
            (boundaries[index], boundaries[index + 1])
            for index in range(len(boundaries) - 1)
            if boundaries[index + 1] > boundaries[index]
        ]

    @staticmethod
    def _fit_length(audio: np.ndarray, length: int) -> np.ndarray:
        audio = np.asarray(audio, dtype=np.float32).reshape(-1)
        if audio.size >= length:
            return audio[:length]
        return np.pad(audio, (0, length - audio.size))

    @staticmethod
    def _fade_edges(audio: np.ndarray, sample_rate: int) -> np.ndarray:
        audio = np.asarray(audio, dtype=np.float32).copy()
        fade = min(int(0.008 * sample_rate), max(1, audio.size // 4))
        if fade > 1:
            ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
            audio[:fade] *= ramp
            audio[-fade:] *= ramp[::-1]
        return audio

    def convert(
        self,
        request: ConversionRequest,
        progress: ProgressFn | None = None,
        cancel: CancelFn | None = None,
    ) -> ConversionResult:
        if request.device not in ("gpu", "cpu"):
            raise EngineError("device 必须是 gpu 或 cpu")
        if request.f0_method not in ("rmvpe", "yin"):
            raise EngineError("f0_method 必须是 rmvpe 或 yin")
        if int(request.segment_seconds) not in (0, 30, 60, 90, 120):
            raise EngineError("分段长度必须是 0 / 30 / 60 / 90 / 120 秒")
        if request.segment_action not in ("merge", "separate"):
            raise EngineError("分段输出方式必须是 merge 或 separate")
        if request.f0_method == "rmvpe" and not base_asset_status()["rmvpe"]["ready"]:
            request.f0_method = "yin"

        LOGGER.debug(
            "convert start model=%s device=%s f0=%s pitch=%s index=%.2f protect=%.2f rms=%.2f segment=%s/%s",
            request.model_id, request.device, request.f0_device, request.pitch,
            request.index_rate, request.protect, request.rms_mix,
            request.segment_seconds, request.segment_action,
        )
        self._check_cancel(cancel)
        loaded, load_seconds = self.ensure_loaded(
            request.model_id, request.device, request.f0_device, progress
        )

        started_all = time.perf_counter()
        separation = None
        vocal_source = request.input_path
        if request.keep_accompaniment:
            sep_status = separator.status()
            if not sep_status["ready"]:
                raise EngineError(
                    "人声分离未就绪：请运行 scripts/download_models.py --separator "
                    "（或 pip install demucs）后重试；也可以关闭“保留伴奏”只转换纯人声。"
                )
            if progress:
                progress("separate", 0.10, "Demucs 正在分离人声与伴奏…")
            try:
                separation = separator.separate(
                    request.input_path,
                    Path(request.output_path).parent / "separation",
                    device="cuda" if request.device == "gpu" else "cpu",
                    progress=(
                        (lambda fraction, detail: progress("separate", fraction, detail))
                        if progress
                        else None
                    ),
                    cancel=cancel,
                )
            except separator.SeparationError as exc:
                raise EngineError(str(exc)) from exc
            if progress:
                progress("preprocess", 0.46, "正在准备分离后的人声…")
            vocals_path = Path(request.output_path).parent / "vocals-44k.wav"
            audio_io.write_wav_stereo(vocals_path, separation.vocals, separation.sample_rate)
            vocal_source = vocals_path
        elif progress:
            progress("preprocess", 0.12, "正在解码并重采样输入音频…")

        try:
            audio = audio_io.decode_audio(vocal_source, target_sr=16000)
        except Exception as exc:
            raise EngineError(f"音频解码失败: {exc}") from exc
        audio = audio_io.normalize_peak(audio, 0.95)
        if request.loudness_normalize:
            # Align the level with the material the model was trained on.
            # The follower keeps the ramp gradual instead of a hard jump.
            normalizer = LoudnessNormalizer(16000, target_dbfs=-20.0)
            audio = normalizer.process(audio)
        duration = len(audio) / 16000.0
        if duration < 0.6:
            raise EngineError("音频太短，请上传至少 0.6 秒的清晰人声")
        if duration > MAX_DURATION_SECONDS:
            raise EngineError(
                f"音频过长（{duration:.0f}s），当前上限为 {MAX_DURATION_SECONDS:.0f}s"
            )
        self._check_cancel(cancel)

        index_rate = (
            float(np.clip(request.index_rate, 0.0, 1.0))
            if loaded.index_path
            else 0.0
        )
        runs: list[dict[str, Any]] = []
        output: np.ndarray | None = None
        output_sr = int(loaded.extra.get("sample_rate") or 40000)
        progress_base = 0.48 if separation else 0.18
        progress_span = 0.42 if separation else 0.72
        segment_plan = self._plan_segments(
            audio, 16000, int(request.segment_seconds)
        )
        total_units = max(1, len(segment_plan))
        segment_outputs: list[tuple[int, int, np.ndarray]] = []

        for segment_index in range(total_units):
            unit_index = segment_index
            seg_start, seg_end = segment_plan[segment_index]
            segment_audio = audio[seg_start:seg_end]
            segment_duration = (seg_end - seg_start) / 16000.0
            self._check_cancel(cancel)
            if progress:
                progress(
                    "f0",
                    progress_base + progress_span * unit_index / total_units,
                    f"第 {segment_index + 1}/{len(segment_plan)} 段 · 提取音高并转换…",
                )
            vc = loaded.converter.vc
            vc.metrics = {}
            vc.f0_device = "cpu" if loaded.f0_device == "cpu" else "cuda:0"

            def on_fraction(
                fraction: float,
                unit_index: int = unit_index,
                segment_index: int = segment_index,
            ) -> None:
                if cancel is not None and cancel():
                    raise ConversionCancelled("任务已取消")
                mapped = progress_base + progress_span * (
                    unit_index + fraction
                ) / total_units
                if progress:
                    progress(
                        "inference",
                        mapped,
                        f"第 {segment_index + 1}/{len(segment_plan)} 段 · 声码器推理 {fraction * 100:.0f}%",
                    )

            vc.progress_callback = on_fraction
            # The retrieval cache is keyed by absolute feature frame, so each
            # segment starts a fresh one.
            embedding_cache: dict[int, Any] = {}
            try:
                import torch

                if loaded.device == "gpu":
                    torch.cuda.synchronize()
                    torch.cuda.reset_peak_memory_stats(0)
                cpu_before = _cpu_percent()
                wall_started = time.perf_counter()
                converted = vc.pipeline(
                    model=loaded.converter.hubert_model,
                    net_g=loaded.converter.net_g,
                    sid=0,
                    audio=segment_audio,
                    pitch=int(request.pitch),
                    f0_method=request.f0_method,
                    file_index=loaded.index_path,
                    index_rate=index_rate,
                    pitch_guidance=bool(loaded.converter.use_f0),
                    volume_envelope=float(request.rms_mix),
                    version=str(loaded.converter.version),
                    protect=float(request.protect),
                    f0_autotune=False,
                    f0_autotune_strength=1.0,
                    proposed_pitch=False,
                    proposed_pitch_threshold=155.0,
                    # Enhancements (all switchable, see ConversionRequest).
                    f0_min=int(request.f0_min),
                    f0_max=int(request.f0_max),
                    clip_range=bool(request.f0_clip),
                    octave_protect=bool(request.octave_protect),
                    index_smoothing=float(request.index_smoothing),
                    clear_protect=float(request.clear_protect),
                    frame_offset=0,
                    embedding_cache=embedding_cache,
                )
                if loaded.device == "gpu":
                    torch.cuda.synchronize()
                elapsed = time.perf_counter() - wall_started
                cpu_after = _cpu_percent()
                peak_vram = peak_reserved = None
                if loaded.device == "gpu":
                    peak_vram = _mb(torch.cuda.max_memory_allocated(0))
                    peak_reserved = _mb(torch.cuda.max_memory_reserved(0))
            except ConversionCancelled:
                raise
            except Exception as exc:
                if "out of memory" in str(exc).lower():
                    self._dispose()
                    raise EngineError(
                        "CUDA 显存不足。建议：F0 设备选 CPU、关闭其他占显存程序，或改用 CPU 模式。"
                    ) from exc
                raise EngineError(f"推理失败: {exc}") from exc

            converted = np.asarray(converted, dtype=np.float32).reshape(-1)
            converted = np.nan_to_num(
                converted, nan=0.0, posinf=0.0, neginf=0.0
            )
            if converted.size and float(np.max(np.abs(converted))) < 1e-5:
                raise EngineError(
                    "模型输出为静音或无效波形。请检查 ContentVec 权重是否完整，"
                    "或尝试重新下载模型资源。"
                )
            segment_outputs.append((seg_start, seg_end, converted))
            stage_metrics = dict(vc.metrics or {})
            metrics = {
                "unit": unit_index + 1,
                "segment": segment_index + 1,
                "segment_start_s": round(seg_start / 16000.0, 3),
                "segment_end_s": round(seg_end / 16000.0, 3),
                "segment_duration_s": round(segment_duration, 3),
                "elapsed_s": round(elapsed, 3),
                "pipeline_s": stage_metrics.get("pipeline_seconds"),
                "f0_s": stage_metrics.get("f0_seconds"),
                "inference_s": stage_metrics.get("inference_seconds"),
                "index_s": stage_metrics.get("index_seconds"),
                "index_used": bool(stage_metrics.get("index_used")),
                "vad_segments": stage_metrics.get("segments"),
                "f0_device": stage_metrics.get("f0_device"),
                "f0_method": stage_metrics.get("f0_method"),
                "rtf": round(elapsed / segment_duration, 4)
                if segment_duration
                else None,
                "speed_x": round(segment_duration / elapsed, 2) if elapsed else None,
                "peak_vram_mb": peak_vram,
                "peak_vram_reserved_mb": peak_reserved,
                "cpu_percent": cpu_after,
                "cpu_percent_before": cpu_before,
                "audio_duration_s": round(segment_duration, 3),
                "output_peak": round(float(np.max(np.abs(converted))), 5),
                "output_rms_db": audio_io.rms_db(converted),
            }
            runs.append(metrics)
            if progress:
                progress(
                    "inference",
                    progress_base
                    + progress_span * (unit_index + 1) / total_units,
                    f"第 {segment_index + 1}/{len(segment_plan)} 段完成（{elapsed:.2f}s）",
                )

        if not segment_outputs:
            raise EngineError("推理没有产生音频")
        merged = np.zeros(int(round(duration * output_sr)), dtype=np.float32)
        for seg_start, seg_end, converted in segment_outputs:
            expected = int(round((seg_end - seg_start) / 16000.0 * output_sr))
            piece = self._fit_length(converted, expected)
            piece = self._fade_edges(piece, output_sr)
            position = int(round(seg_start / 16000.0 * output_sr))
            end = min(len(merged), position + expected)
            if end > position:
                merged[position:end] = piece[: end - position]
        output = merged
        self._check_cancel(cancel)
        if request.post_chain:
            if progress:
                progress("postprocess", 0.92, "正在做输出后处理（高通 / 压缩 / 去齿）…")
            chain = OutputChain(
                output_sr,
                highpass_hz=70.0,
                compressor=True,
                de_ess=True,
            )
            output = chain.process(output)
        mix_seconds = 0.0
        if separation is not None:
            if progress:
                progress("mix", 0.93, "正在把转换后的人声与伴奏混音…")
            vocal_tmp = Path(request.output_path).parent / "converted_vocal.wav"
            audio_io.write_wav(vocal_tmp, output, output_sr)
            mix_started = time.perf_counter()
            try:
                output, output_sr = separator.mix(
                    vocal_tmp,
                    separation.instrumental,
                    request.output_path,
                    vocal_sr=output_sr,
                    sample_rate=separation.sample_rate,
                    vocal_gain_db=request.vocal_gain_db,
                    accompaniment_gain_db=request.accompaniment_gain_db,
                )
            finally:
                # Temp vocal track is only an input to the mixer.
                vocal_tmp.unlink(missing_ok=True)
            mix_seconds = time.perf_counter() - mix_started
        else:
            if progress:
                progress("postprocess", 0.94, "正在写入 WAV 并分析波形…")
            output = audio_io.normalize_peak(output, 0.99)
            audio_io.write_wav(request.output_path, output, output_sr)

        segment_files: list[dict[str, Any]] = []
        # "merge" keeps a single continuous track; "separate" additionally
        # writes one file per segment for download. The merged track is always
        # produced because it is the primary result.
        if len(segment_plan) > 1 and request.segment_action == "separate":
            segments_dir = Path(request.output_path).parent / "segments"
            segments_dir.mkdir(parents=True, exist_ok=True)
            for index, (seg_start, seg_end) in enumerate(segment_plan):
                start_s = seg_start / 16000.0
                end_s = seg_end / 16000.0
                out_start = int(round(start_s * output_sr))
                out_end = min(len(output), int(round(end_s * output_sr)))
                piece = output[out_start:out_end]
                path = segments_dir / f"segment_{index + 1:03d}.wav"
                if separation is not None:
                    audio_io.write_wav_stereo(path, piece, output_sr)
                else:
                    audio_io.write_wav(path, piece, output_sr)
                segment_files.append(
                    {
                        "index": index + 1,
                        "start": round(start_s, 3),
                        "end": round(end_s, 3),
                        "duration": round(end_s - start_s, 3),
                        "path": str(path),
                    }
                )

        elapsed_all = time.perf_counter() - started_all
        totals = [r["elapsed_s"] for r in runs]
        rtfs = [r["rtf"] for r in runs if r["rtf"] is not None]
        best = min(totals) if totals else None
        metrics: dict[str, Any] = {
            "model_id": loaded.model.id,
            "model_label": loaded.model.manifest.get("name", loaded.model.id),
            "device": loaded.device,
            "f0_device": loaded.f0_device,
            "f0_method": request.f0_method,
            "audio_duration_s": round(duration, 3),
            "input_sr": 16000,
            "output_sr": output_sr,
            "output_duration_s": round(len(output) / output_sr, 3),
            "model_load_s": load_seconds,
            "engine_load_s": load_seconds,
            "warmup_s": loaded.extra.get("warmup_s", 0.0),
            "total_s": round(elapsed_all, 3),
            "separation_s": round(separation.elapsed, 3) if separation else 0.0,
            "mix_s": round(mix_seconds, 3),
            "keep_accompaniment": separation is not None,
            "output_channels": 2 if separation else 1,
            "segment_seconds": int(request.segment_seconds),
            "segment_count": len(segment_plan),
            "segment_action": request.segment_action,
            "segment_files": segment_files,
            "runs": 1,
            "elapsed_mean_s": round(sum(totals) / len(totals), 3) if totals else None,
            "elapsed_min_s": round(best, 3) if best else None,
            "rtf": round(elapsed_all / duration, 4) if duration else None,
            "rvc_rtf": round(sum(rtfs) / len(rtfs), 4) if rtfs else None,
            "rtf_min": round(min(rtfs), 4) if rtfs else None,
            "rtf_max": round(max(rtfs), 4) if rtfs else None,
            "f0_seconds": round(
                sum((r.get("f0_s") or 0.0) for r in runs) / len(runs), 4
            )
            if runs
            else None,
            "inference_seconds": round(
                sum((r.get("inference_s") or 0.0) for r in runs) / len(runs), 4
            )
            if runs
            else None,
            "segments": max((r.get("segments") or 0) for r in runs) if runs else 0,
            "speed_x": round(duration / elapsed_all, 2)
            if elapsed_all > 0
            else None,
            "peak_vram_mb": max(
                (r["peak_vram_mb"] for r in runs if r["peak_vram_mb"] is not None),
                default=None,
            ),
            "vram_model_mb": loaded.vram_model_mb,
            "faiss_ready": loaded.extra.get("faiss_ready"),
            "index_available": loaded.extra.get("index_available"),
            "index_used": any(r.get("index_used") for r in runs),
            "index_rate": index_rate,
            "rvc_version": loaded.extra.get("rvc_version"),
            "speakers": loaded.extra.get("speakers"),
            "output_peak": round(float(np.max(np.abs(output))), 5),
            "output_rms_db": audio_io.rms_db(output),
            "waveform": audio_io.waveform_peaks(output, 720),
            "params": {
                "pitch": int(request.pitch),
                "index_rate": index_rate,
                "protect": float(request.protect),
                "rms_mix": float(request.rms_mix),
                "f0_method": request.f0_method,
                "keep_accompaniment": separation is not None,
                "vocal_gain_db": float(request.vocal_gain_db),
                "accompaniment_gain_db": float(request.accompaniment_gain_db),
                "segment_seconds": int(request.segment_seconds),
                "segment_action": request.segment_action,
            },
            "hardware": {
                "gpu_name": _cuda_stats().get("gpu_name"),
                "vram_total_mb": _cuda_stats().get("vram_total_mb"),
                "cpu_count": os.cpu_count(),
                "torch_threads": _torch_threads(),
            },
        }
        if progress:
            progress("done", 1.0, "转换完成")
        return ConversionResult(
            output_path=Path(request.output_path),
            output_sr=output_sr,
            output_duration=len(output) / output_sr,
            metrics=metrics,
            runs=runs,
            waveform=audio_io.waveform_peaks(output, 720),
            output_peak=round(float(np.max(np.abs(output))), 5),
            output_rms_db=audio_io.rms_db(output),
            mixed=separation is not None,
            segments=segment_files,
        )
