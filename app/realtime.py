"""Low-latency microphone voice changer with headphone monitoring.

The RVC pipeline runs on fixed chunks from a worker thread. A PortAudio duplex
pair feeds the worker and plays the converted chunks back, so the browser is
only a control surface. This is deliberately separate from the offline job
queue: only one real-time session and one model can be active at a time.
"""

from __future__ import annotations

import math
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from . import audio as audio_io
from .engine import EngineError, RVCEngine


class RealtimeError(RuntimeError):
    pass


def _sd():
    try:
        import sounddevice as sd  # type: ignore

        return sd
    except Exception as exc:
        raise RealtimeError("sounddevice 未安装，无法使用实时变声") from exc


def devices() -> dict[str, Any]:
    sd = _sd()
    inputs: list[dict[str, Any]] = []
    outputs: list[dict[str, Any]] = []
    try:
        raw = sd.query_devices()
        default_in, default_out = sd.default.device
        for index, device in enumerate(raw):
            entry = {
                "index": index,
                "name": device["name"],
                "hostapi": sd.query_hostapis(device["hostapi"])["name"],
                "default_samplerate": device["default_samplerate"],
            }
            if device["max_input_channels"] > 0:
                entry["channels"] = device["max_input_channels"]
                inputs.append(entry)
            if device["max_output_channels"] > 0:
                entry["channels"] = device["max_output_channels"]
                outputs.append(entry)
        return {
            "inputs": inputs,
            "outputs": outputs,
            "default_input": int(default_in) if default_in is not None else None,
            "default_output": int(default_out) if default_out is not None else None,
            "available": True,
        }
    except Exception as exc:
        return {"inputs": [], "outputs": [], "available": False, "error": str(exc)}


@dataclass
class _Config:
    device: str = "gpu"
    f0_device: str = "cpu"
    input_device: int = -1
    output_device: int = -1
    chunk_ms: int = 400
    monitor_gain: float = 1.0
    pitch: int = 0
    index_rate: float = 0.3
    protect: float = 0.33
    volume_envelope: float = 1.0


class _Session:
    def __init__(self, engine: RVCEngine, loaded, config: _Config):
        self.engine = engine
        self.loaded = loaded
        self.config = config
        self.model_id = loaded.model.id
        self.sd = _sd()
        self.sample_rate = 48000
        self.block = int(self.sample_rate * 0.02)
        self.chunk_samples = int(self.sample_rate * config.chunk_ms / 1000)
        self.input_queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=40)
        self.output_queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=8)
        self.stop_event = threading.Event()
        self.worker: threading.Thread | None = None
        self.input_stream = None
        self.output_stream = None
        self.error = ""
        self.chunks = 0
        self.underruns = 0
        self.in_level = 0.0
        self.out_level = 0.0
        self.last_process_ms = 0.0
        self.tail: np.ndarray | None = None
        self.started_at = time.time()

    def start(self) -> None:
        try:
            self.sd.check_input_settings(
                device=self.config.input_device,
                channels=1,
                samplerate=self.sample_rate,
                dtype="float32",
            )
            self.sd.check_output_settings(
                device=self.config.output_device,
                channels=1,
                samplerate=self.sample_rate,
                dtype="float32",
            )
        except Exception as exc:
            raise RealtimeError(f"音频设备不支持 48 kHz 单声道: {exc}") from exc
        self.loaded.converter.vc.realtime = True
        self.worker = threading.Thread(target=self._run, name="easyrvc-realtime", daemon=True)
        self.worker.start()
        try:
            self.output_stream = self.sd.OutputStream(
                device=self.config.output_device,
                channels=1,
                samplerate=self.sample_rate,
                blocksize=self.block,
                dtype="float32",
                callback=self._output_cb,
            )
            self.input_stream = self.sd.InputStream(
                device=self.config.input_device,
                channels=1,
                samplerate=self.sample_rate,
                blocksize=self.block,
                dtype="float32",
                callback=self._input_cb,
            )
            self.output_stream.start()
            self.input_stream.start()
        except Exception as exc:
            self.stop()
            raise RealtimeError(f"打开音频设备失败: {exc}") from exc

    def _input_cb(self, indata, frames, time_info, status) -> None:
        del frames, time_info
        if status:
            self.error = str(status)
        mono = np.asarray(indata[:, 0], dtype=np.float32).copy()
        self.in_level = float(np.sqrt(np.mean(mono * mono) + 1e-12))
        try:
            self.input_queue.put_nowait(mono)
        except queue.Full:
            try:
                self.input_queue.get_nowait()
                self.input_queue.put_nowait(mono)
            except Exception:
                pass

    def _output_cb(self, outdata, frames, time_info, status) -> None:
        del time_info
        if status:
            self.error = str(status)
        block = np.zeros(frames, dtype=np.float32)
        filled = 0
        while filled < frames:
            try:
                piece = self.output_queue.get_nowait()
            except queue.Empty:
                break
            take = min(frames - filled, len(piece))
            block[filled : filled + take] = piece[:take]
            filled += take
            if take < len(piece):
                try:
                    self.output_queue.put_nowait(piece[take:])
                except queue.Full:
                    pass
        if filled < frames and self.chunks > 0:
            self.underruns += 1
        self.out_level = float(np.sqrt(np.mean(block * block) + 1e-12))
        outdata[:, 0] = block * float(self.config.monitor_gain)

    def _convert(self, chunk_16k: np.ndarray) -> np.ndarray:
        vc = self.loaded.converter.vc
        vc.metrics = {}
        vc.progress_callback = None
        vc.f0_device = "cpu" if self.loaded.f0_device == "cpu" else "cuda:0"
        with_np = np.asarray(chunk_16k, dtype=np.float32)
        converted = vc.pipeline(
            model=self.loaded.converter.hubert_model,
            net_g=self.loaded.converter.net_g,
            sid=0,
            audio=with_np,
            pitch=int(self.config.pitch),
            f0_method="rmvpe" if self.loaded.extra.get("rmvpe", True) else "yin",
            file_index=self.loaded.index_path,
            index_rate=float(np.clip(self.config.index_rate, 0, 1))
            if self.loaded.index_path
            else 0.0,
            pitch_guidance=bool(self.loaded.converter.use_f0),
            volume_envelope=float(self.config.volume_envelope),
            version=str(self.loaded.converter.version),
            protect=float(self.config.protect),
            f0_autotune=False,
            f0_autotune_strength=1.0,
            proposed_pitch=False,
            proposed_pitch_threshold=155.0,
        )
        return np.asarray(converted, dtype=np.float32).reshape(-1)

    def _run(self) -> None:
        from scipy.signal import resample_poly

        buffer = np.zeros(0, dtype=np.float32)
        fade = int(0.010 * self.sample_rate)
        while not self.stop_event.is_set():
            try:
                block = self.input_queue.get(timeout=0.12)
            except queue.Empty:
                continue
            buffer = np.concatenate([buffer, block])
            while len(buffer) >= self.chunk_samples:
                chunk = buffer[: self.chunk_samples]
                buffer = buffer[self.chunk_samples :]
                started = time.perf_counter()
                try:
                    chunk_16k = resample_poly(chunk, 1, 3).astype(np.float32)
                    converted = self._convert(chunk_16k)
                    out = resample_poly(converted, 6, 5).astype(np.float32)
                    if len(out) >= self.chunk_samples:
                        out = out[: self.chunk_samples]
                    else:
                        out = np.pad(out, (0, self.chunk_samples - len(out)))
                    if self.tail is not None:
                        n = min(fade, len(out), len(self.tail))
                        if n > 1:
                            ramp = np.linspace(0.0, 1.0, n, dtype=np.float32)
                            out[:n] = self.tail[-n:] * (1 - ramp) + out[:n] * ramp
                    self.tail = out[-fade:].copy()
                    self.last_process_ms = (time.perf_counter() - started) * 1000
                    try:
                        self.output_queue.put_nowait(out)
                    except queue.Full:
                        try:
                            self.output_queue.get_nowait()
                        except queue.Empty:
                            pass
                        try:
                            self.output_queue.put_nowait(out)
                        except queue.Full:
                            pass
                    self.chunks += 1
                except Exception as exc:
                    self.error = str(exc)
                    self.stop_event.set()
                    break

    def status(self) -> dict[str, Any]:
        latency = self.config.chunk_ms + self.last_process_ms + 20
        return {
            "running": not self.stop_event.is_set() and not self.error,
            "device": self.loaded.device,
            "model_id": getattr(self, "model_id", self.loaded.model.id),
            "f0_device": self.loaded.f0_device,
            "input_device": self.config.input_device,
            "output_device": self.config.output_device,
            "chunk_ms": self.config.chunk_ms,
            "latency_ms": round(latency, 1),
            "chunks": self.chunks,
            "underruns": self.underruns,
            "in_level": round(self.in_level, 5),
            "out_level": round(self.out_level, 5),
            "monitor_gain": self.config.monitor_gain,
            "error": self.error,
            "uptime_s": round(time.time() - self.started_at, 1),
        }

    def stop(self) -> None:
        self.stop_event.set()
        for stream in (self.input_stream, self.output_stream):
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass
        self.input_stream = None
        self.output_stream = None
        if self.worker is not None:
            self.worker.join(timeout=3)
            self.worker = None
        self.loaded.converter.vc.realtime = False


class RealtimeManager:
    def __init__(self, engine: RVCEngine):
        self.engine = engine
        self._lock = threading.RLock()
        self.session: _Session | None = None

    @property
    def active(self) -> bool:
        with self._lock:
            return bool(self.session and self.session.status()["running"])

    def devices(self) -> dict[str, Any]:
        return devices()

    def start(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self.stop_locked()
            device = str(payload.get("device", "gpu"))
            f0_device = str(payload.get("f0_device", "cpu"))
            input_device = int(payload.get("input_device", -1))
            output_device = int(payload.get("output_device", -1))
            chunk_ms = int(payload.get("chunk_ms", 400))
            if chunk_ms not in (120, 200, 300, 400):
                raise RealtimeError("分段延迟必须是 120/200/300/400 ms")
            if input_device < 0 or output_device < 0:
                raise RealtimeError("请选择麦克风输入和耳返输出设备")
            model_id = str(payload.get("model_id", "feiyu"))
            loaded, _ = self.engine.ensure_loaded(model_id, device, f0_device)
            config = _Config(
                device=device,
                f0_device=f0_device,
                input_device=input_device,
                output_device=output_device,
                chunk_ms=chunk_ms,
                monitor_gain=float(np.clip(float(payload.get("monitor_gain", 1.0)), 0, 1)),
                pitch=int(payload.get("pitch", 0)),
                index_rate=float(payload.get("index_rate", 0.3)),
                protect=float(payload.get("protect", 0.33)),
                volume_envelope=float(payload.get("rms_mix", 1.0)),
            )
            session = _Session(self.engine, loaded, config)
            session.start()
            self.session = session
            return session.status()

    def stop_locked(self) -> None:
        if self.session is not None:
            self.session.stop()
            self.session = None

    def stop(self) -> None:
        with self._lock:
            self.stop_locked()

    def status(self) -> dict[str, Any]:
        with self._lock:
            if self.session is None:
                return {"running": False}
            return self.session.status()
