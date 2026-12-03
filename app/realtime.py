"""Experimental low-latency microphone voice changer.

TODO(realtime): the UI is intentionally removed because the current chunked
RVC quality is not good enough. Keep this module as a reference, but do not
re-enable it without redesigning latency, context windows, F0 continuity and
CPU fallback. The public API endpoints are disabled unless
``EASYRVC_ENABLE_REALTIME=1``.

A single duplex PortAudio stream is used so input and output share one clock.
The RVC worker keeps a short raw-audio history as left context, converts a
window, trims the context, then crossfades into the output queue. Resampling is
derived from the loaded model's target sample rate instead of assuming 40 kHz,
which is important for the 48 kHz anime voices.
"""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass
from math import gcd
from typing import Any

import numpy as np

from .engine import RVCEngine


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
    highpass_hz: float = 70.0


def _resample(samples: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    if src_sr == dst_sr or len(samples) == 0:
        return np.asarray(samples, dtype=np.float32)
    from scipy.signal import resample_poly

    factor = gcd(int(src_sr), int(dst_sr))
    return resample_poly(
        np.asarray(samples, dtype=np.float32),
        int(dst_sr) // factor,
        int(src_sr) // factor,
    ).astype(np.float32)


class _Session:
    def __init__(self, engine: RVCEngine, loaded, config: _Config):
        self.engine = engine
        self.loaded = loaded
        self.config = config
        self.model_id = loaded.model.id
        self.target_sr = int(getattr(loaded.converter, "tgt_sr", 40000))
        self.sd = _sd()
        self.sample_rate = 48000
        self.block = 0
        self.chunk_samples = 0
        self.context_samples = 0
        self.input_queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=40)
        self.output_queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=8)
        self.stop_event = threading.Event()
        self.worker: threading.Thread | None = None
        self.stream = None
        self.error = ""
        self.chunks = 0
        self.underruns = 0
        self.in_level = 0.0
        self.out_level = 0.0
        self.last_process_ms = 0.0
        self.tail: np.ndarray | None = None
        self.started_at = time.time()
        self._history = np.zeros(0, dtype=np.float32)
        self._hp_sos = None
        self._hp_zi = None

    def _choose_rate(self) -> int:
        candidates = [48000, 44100, 32000]
        for rate in candidates:
            try:
                self.sd.check_input_settings(
                    device=self.config.input_device,
                    channels=1,
                    samplerate=rate,
                    dtype="float32",
                )
                self.sd.check_output_settings(
                    device=self.config.output_device,
                    channels=1,
                    samplerate=rate,
                    dtype="float32",
                )
                return rate
            except Exception:
                continue
        raise RealtimeError("麦克风/耳返设备没有共同支持的采样率（48000/44100/32000）")

    def start(self) -> None:
        self.sample_rate = self._choose_rate()
        self.block = int(self.sample_rate * 0.02)
        self.chunk_samples = int(self.sample_rate * self.config.chunk_ms / 1000)
        self.context_samples = int(self.sample_rate * 0.12)
        if self.config.highpass_hz > 0:
            from scipy.signal import butter

            self._hp_sos = butter(
                2, self.config.highpass_hz, btype="highpass", fs=self.sample_rate, output="sos"
            )
            self._hp_zi = np.zeros((self._hp_sos.shape[0], 2), dtype=np.float64)
        self.loaded.converter.vc.realtime = True
        self.worker = threading.Thread(target=self._run, name="easyrvc-realtime", daemon=True)
        self.worker.start()
        try:
            self.stream = self.sd.Stream(
                device=(self.config.input_device, self.config.output_device),
                channels=(1, 1),
                samplerate=self.sample_rate,
                blocksize=self.block,
                dtype="float32",
                callback=self._duplex_cb,
            )
            self.stream.start()
        except Exception as exc:
            self.stop()
            raise RealtimeError(f"打开音频设备失败：{exc}") from exc

    def _duplex_cb(self, indata, outdata, frames, time_info, status) -> None:
        del time_info
        if status:
            self.error = str(status)
        mono = np.asarray(indata[:, 0], dtype=np.float32).copy()
        if self._hp_sos is not None and self._hp_zi is not None:
            from scipy.signal import sosfilt

            mono, self._hp_zi = sosfilt(self._hp_sos, mono, zi=self._hp_zi)
            mono = mono.astype(np.float32)
        self.in_level = float(np.sqrt(np.mean(mono * mono) + 1e-12))
        try:
            self.input_queue.put_nowait(mono)
        except queue.Full:
            try:
                self.input_queue.get_nowait()
                self.input_queue.put_nowait(mono)
            except Exception:
                pass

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
        converted = vc.pipeline(
            model=self.loaded.converter.hubert_model,
            net_g=self.loaded.converter.net_g,
            sid=0,
            audio=np.asarray(chunk_16k, dtype=np.float32),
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
        buffer = np.zeros(0, dtype=np.float32)
        fade = int(0.030 * self.sample_rate)
        while not self.stop_event.is_set():
            try:
                block = self.input_queue.get(timeout=0.12)
            except queue.Empty:
                continue
            buffer = np.concatenate([buffer, block])
            while len(buffer) >= self.chunk_samples:
                chunk = buffer[: self.chunk_samples].copy()
                buffer = buffer[self.chunk_samples :]
                started = time.perf_counter()
                try:
                    # Keep 120 ms of past audio as model context. It costs a
                    # little GPU time but removes most chunk-onset artefacts.
                    context = self._history[-self.context_samples :]
                    if len(context) < self.context_samples:
                        context = np.pad(context, (self.context_samples - len(context), 0))
                    model_input = np.concatenate([context, chunk])
                    chunk_16k = _resample(model_input, self.sample_rate, 16000)
                    converted = self._convert(chunk_16k)
                    skip = int(round(len(context) * self.target_sr / self.sample_rate))
                    converted = converted[skip:]
                    out = _resample(converted, self.target_sr, self.sample_rate)
                    if len(out) >= self.chunk_samples:
                        out = out[: self.chunk_samples]
                    else:
                        out = np.pad(out, (0, self.chunk_samples - len(out)))
                    out = np.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0)
                    peak = float(np.max(np.abs(out))) if len(out) else 0.0
                    if peak > 0.95:
                        out *= 0.95 / peak
                    if self.tail is not None:
                        n = min(fade, len(out), len(self.tail))
                        if n > 1:
                            ramp = np.linspace(0.0, 1.0, n, dtype=np.float32)
                            out[:n] = self.tail[-n:] * (1 - ramp) + out[:n] * ramp
                    self.tail = out[-fade:].copy()
                    self._history = np.concatenate([self._history, chunk])[-self.context_samples :]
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
            "sample_rate": self.sample_rate,
            "target_sample_rate": self.target_sr,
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
        if self.stream is not None:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
        self.stream = None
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
