"""One live microphone session: duplex stream + inference worker + telemetry."""

from __future__ import annotations

import threading
import time
from typing import Any

import numpy as np

from .config import RealtimeConfig, RealtimeError
from .converter import ChunkConverter
from .devices import DeviceCatalog
from .dsp import (
    DcBlocker,
    HistoryBuffer,
    LevelGate,
    Resampler,
    SampleQueue,
    SoftLimiter,
    SolaJoiner,
    WindowPlanner,
)


def _rms(block: np.ndarray) -> float:
    if block.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.asarray(block, dtype=np.float32) ** 2) + 1e-12))


class RealtimeSession:
    """Owns the audio callback, the worker thread and all mutable state.

    The callback never blocks: it writes mic audio into a ring buffer and reads
    converted audio from a bounded queue. The worker converts one analysis
    window per iteration and always emits exactly one chunk, so latency cannot
    drift upward when inference is slower than realtime — the queue drops the
    oldest chunk instead.
    """

    def __init__(
        self,
        converter: ChunkConverter,
        config: RealtimeConfig,
        catalog: DeviceCatalog | None = None,
    ) -> None:
        self.converter = converter
        self.config = config
        self.catalog = catalog or DeviceCatalog()
        self.sample_rate = self.catalog.pick_rate(
            config.input_device, config.output_device
        )
        self.planner = WindowPlanner(config, self.sample_rate)
        self.model_sample_rate = converter.model_sample_rate
        fade_ms = max(
            1,
            min(
                config.crossfade_ms,
                max(1, config.lookahead_ms - config.sola_search_ms),
            ),
        )
        self.joiner = SolaJoiner(self.sample_rate, fade_ms, config.sola_search_ms)
        self.gate = LevelGate(config.gate_db, config.gate_hang_ms, self.sample_rate)
        self.limiter = SoftLimiter()
        self.dc_blocker = DcBlocker()
        self.resample_in = Resampler(self.sample_rate, converter.input_sample_rate)
        self.resample_out = Resampler(self.model_sample_rate, self.sample_rate)
        self.history = HistoryBuffer(self.planner.history_capacity)
        self.queue = SampleQueue(config.queue_chunks)
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._worker: threading.Thread | None = None
        self._stream = None
        self.error = ""
        self.started_at = 0.0
        self.chunks = 0
        self.muted_chunks = 0
        self.underruns = 0
        self.xruns = 0
        self.infer_ms = 0.0
        self.infer_max_ms = 0.0
        self.in_level = 0.0
        self.out_level = 0.0

    # ------------------------------------------------------------------ start
    def start(self) -> None:
        self.converter.warmup(self.planner.window_samples // 3)
        self._worker = threading.Thread(
            target=self._run, name="easyrvc-realtime", daemon=True
        )
        self._worker.start()
        self._stream = self.catalog.open_stream(
            self.config.input_device,
            self.config.output_device,
            self.sample_rate,
            self.config.block_samples,
            self._on_audio,
        )
        try:
            self._stream.start()
        except Exception as exc:
            self.stop()
            raise RealtimeError(f"启动音频流失败：{exc}") from exc
        self.started_at = time.time()

    # --------------------------------------------------------------- callback
    def _on_audio(self, indata, outdata, frames, time_info, status) -> None:
        del time_info
        if status:
            self.xruns += 1
        mono = np.asarray(indata[:, 0], dtype=np.float32).copy()
        mono = self.dc_blocker.process(mono)
        self.history.write(mono)
        self.in_level = _rms(mono)
        block = self.queue.pop(frames)
        if self.queue.depth == 0 and self.chunks > 0:
            self.underruns += 1
        scaled = block * float(self.config.monitor_gain)
        outdata[:, 0] = scaled
        self.out_level = _rms(scaled)
        self._ready.set()

    # ----------------------------------------------------------------- worker
    def _run(self) -> None:
        chunk = self.planner.chunk
        position = chunk
        while not self._stop.is_set():
            if self.history.written < position + self.planner.lookahead:
                self._ready.wait(0.02)
                self._ready.clear()
                continue
            window = self.planner.window(self.history, position)
            started = time.perf_counter()
            try:
                if self.gate.update(window):
                    segment = self._convert(window)
                    out = self.joiner.join(segment, chunk)
                    out = self.limiter.process(out)
                else:
                    self.joiner.reset()
                    out = np.zeros(chunk, dtype=np.float32)
                    self.muted_chunks += 1
            except RealtimeError as exc:
                self.error = str(exc)
                self._stop.set()
                break
            except Exception as exc:  # pragma: no cover - defensive
                self.error = f"实时推理异常：{exc}"
                self._stop.set()
                break
            elapsed = (time.perf_counter() - started) * 1000.0
            self.infer_ms = elapsed if not self.chunks else 0.8 * self.infer_ms + 0.2 * elapsed
            self.infer_max_ms = max(self.infer_max_ms, elapsed)
            self.queue.push(out)
            self.chunks += 1
            position += chunk
        self._ready.clear()

    def _convert(self, window: np.ndarray) -> np.ndarray:
        audio = self.resample_in.process(window)
        converted = self.converter.convert(audio)
        resampled = self.resample_out.process(converted)
        start = self.planner.context
        end = start + self.planner.chunk + self.joiner.fade + self.joiner.search
        segment = resampled[start:end]
        if segment.size == 0:
            raise RealtimeError("实时窗口为空，请检查模型采样率")
        return segment

    # ----------------------------------------------------------------- status
    @property
    def running(self) -> bool:
        return self._stream is not None and not self._stop.is_set() and not self.error

    def latency_ms(self) -> float:
        return (
            self.config.chunk_ms
            + self.config.lookahead_ms
            + self.infer_ms
            + self.queue.depth * self.config.chunk_ms
        )

    def status(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "error": self.error,
            "latency_ms": round(self.latency_ms(), 1),
            "infer_ms": round(self.infer_ms, 1),
            "infer_max_ms": round(self.infer_max_ms, 1),
            "chunk_ms": self.config.chunk_ms,
            "context_ms": self.config.context_ms,
            "lookahead_ms": self.config.lookahead_ms,
            "crossfade_ms": self.config.crossfade_ms,
            "sola_offset_ms": round(self.joiner.last_offset * 1000 / self.sample_rate, 1),
            "sample_rate": self.sample_rate,
            "model_sample_rate": self.model_sample_rate,
            "chunks": self.chunks,
            "muted_chunks": self.muted_chunks,
            "underruns": self.underruns,
            "overruns": self.queue.dropped,
            "xruns": self.xruns,
            "queue_depth": self.queue.depth,
            "in_level": round(self.in_level, 5),
            "out_level": round(self.out_level, 5),
            "gate_open": self.gate.open,
            "gate_db": self.gate.level_db,
            "monitor_gain": self.config.monitor_gain,
            "f0_method": self.converter.f0_method,
            "model_id": self.converter.loaded.model.id,
            "device": self.converter.loaded.device,
            "f0_device": self.converter.loaded.f0_device,
            "uptime_s": round(time.time() - self.started_at, 1) if self.started_at else 0,
            "config": self.config.to_dict(),
            "converter": self.converter.status(),
        }

    # ------------------------------------------------------------------- stop
    def stop(self) -> None:
        self._stop.set()
        self._ready.set()
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._worker is not None:
            self._worker.join(timeout=5)
            self._worker = None
        self._ready.clear()
