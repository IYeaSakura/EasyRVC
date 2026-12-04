"""Model lifecycle: loading, warm-up, reporting and releasing.

The loader owns everything that is expensive and global (the network, the
vocoder and the FAISS index) and knows nothing about how a conversion is
executed. The runner asks it for a loaded model and hands it back when the
job is done.
"""

from __future__ import annotations

import gc
import os
import platform
import threading
import time
from copy import copy as shallow_copy
from typing import Any

import numpy as np

from ..config import ModelState, base_asset_status, get_model
from ..logging_setup import LOGGER
from .metrics import _cuda_stats, _cpu_percent, _mb, _torch_threads
from .types import ConversionCancelled, EngineError, ProgressFn, _Loaded


class ModelLoader:
    """Owns the loaded model and the hardware it runs on."""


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
