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
        self.plan = self.catalog.plan(
            config.input_device, config.output_device, config.sample_rate
        )
        self.input_rate = self.plan.input_rate
        self.output_rate = self.plan.output_rate
        # The processing pipeline runs at the microphone's rate; the monitor
        # signal is resampled to whatever rate the headphones actually accept.
        self.sample_rate = self.input_rate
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
        self.resample_in = Resampler(self.input_rate, converter.input_sample_rate)
        self.resample_out = Resampler(self.model_sample_rate, self.input_rate)
        self.resample_monitor = Resampler(self.input_rate, self.output_rate)
        self.history = HistoryBuffer(self.planner.history_capacity)
        self.queue = SampleQueue(config.queue_chunks)
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._worker: threading.Thread | None = None
        self._streams: list[Any] = []
        self._split = False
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
        input_block = max(1, int(round(self.input_rate * self.config.block_ms / 1000)))
        output_block = max(1, int(round(self.output_rate * self.config.block_ms / 1000)))
        try:
            if self.plan.shared:
                try:
                    self._streams = [
                        self.catalog.open_stream(
                            self.config.input_device,
                            self.config.output_device,
                            self.input_rate,
                            input_block,
                            self._on_audio,
                        )
                    ]
                except RealtimeError:
                    # A PortAudio duplex stream can still fail on odd drivers;
                    # independent streams are the compatible fallback.
                    self._streams = []
                    self._split = True
            if not self._streams:
                self._split = True
                self._streams = [
                    self.catalog.open_input_stream(
                        self.config.input_device, self.input_rate, input_block, self._on_input
                    ),
                    self.catalog.open_output_stream(
                        self.config.output_device, self.output_rate, output_block, self._on_output
                    ),
                ]
            for stream in self._streams:
                stream.start()
        except Exception as exc:
            self.stop()
            if isinstance(exc, RealtimeError):
                raise
            raise RealtimeError(f"启动音频流失败：{exc}") from exc
        self.started_at = time.time()

    # --------------------------------------------------------------- callbacks
    def _on_audio(self, indata, outdata, frames, time_info, status) -> None:
        """Single duplex stream (same device API and sample rate)."""
        del time_info
        if status:
            self.xruns += 1
        self._on_input(indata, frames)
        self._on_output(outdata, frames)

    def _on_input(self, indata, frames, time_info=None, status=None) -> None:
        del frames, time_info
        if status:
            self.xruns += 1
        mono = np.asarray(indata[:, 0], dtype=np.float32).copy()
        mono = self.dc_blocker.process(mono)
        self.history.write(mono)
        self.in_level = _rms(mono)
        self._ready.set()

    def _on_output(self, outdata, frames, time_info=None, status=None) -> None:
        del time_info
        if status:
            self.xruns += 1
        block = self.queue.pop(frames)
        if self.queue.depth == 0 and self.chunks > 0:
            self.underruns += 1
        scaled = block * float(self.config.monitor_gain)
        outdata[:, 0] = scaled
        self.out_level = _rms(scaled)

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
            self.queue.push(self.resample_monitor.process(out))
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
        return bool(self._streams) and not self._stop.is_set() and not self.error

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
            "input_rate": self.input_rate,
            "output_rate": self.output_rate,
            "stream_mode": "split" if self._split else "duplex",
            "resampling": self.plan.resampling,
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
        for stream in self._streams:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        self._streams = []
        if self._worker is not None:
            self._worker.join(timeout=5)
            self._worker = None
        self._ready.clear()
