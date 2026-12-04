"""One live microphone session: duplex stream + inference worker + telemetry."""

from __future__ import annotations

import threading
import time
from typing import Any

import numpy as np

from .config import RealtimeConfig, RealtimeError
from .converter import ChunkConverter
from .devices import DeviceCatalog, StreamPlan
from .dsp import (
    DcBlocker,
    HistoryBuffer,
    LevelGate,
    LoudnessNormalizer,
    OutputChain,
    Resampler,
    SampleQueue,
    SolaJoiner,
    StatefulHighPass,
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
        try:
            self.plan = self.catalog.plan(
                config.input_device, config.output_device, config.sample_rate
            )
        except RealtimeError:
            # The preferred pair may be unusable while another host-API variant
            # of the same hardware works; start() explores every candidate.
            self.plan = StreamPlan(config.sample_rate, config.sample_rate, False)
        self.input_device = config.input_device
        self.output_device = config.output_device
        self.model_sample_rate = converter.model_sample_rate
        self.dc_blocker = DcBlocker()
        self._configure(self.plan.input_rate, self.plan.output_rate)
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

    # ------------------------------------------------------------------ setup
    def _configure(self, input_rate: int, output_rate: int) -> None:
        """(Re)build every rate-dependent object of the processing chain."""
        self.input_rate = int(input_rate)
        self.output_rate = int(output_rate)
        # The processing pipeline runs at the microphone's rate; the monitor
        # signal is resampled to whatever rate the headphones actually accept.
        self.sample_rate = self.input_rate
        self.planner = WindowPlanner(self.config, self.sample_rate)
        fade_ms = max(
            1,
            min(
                self.config.crossfade_ms,
                max(1, self.config.lookahead_ms - self.config.sola_search_ms),
            ),
        )
        self.joiner = SolaJoiner(
            self.sample_rate,
            fade_ms,
            self.config.sola_search_ms,
            self.config.sola_tilt,
        )
        self.gate = LevelGate(
            self.config.gate_db,
            self.config.gate_hang_ms,
            self.sample_rate,
            margin_db=self.config.gate_margin_db,
            adaptive=self.config.gate_adaptive,
        )
        self.output_chain = (
            OutputChain(
                self.sample_rate,
                highpass_hz=self.config.post_highpass_hz,
                compressor=self.config.post_compressor,
                de_ess=self.config.post_de_ess,
            )
            if self.config.post_chain
            else None
        )
        # The microphone signal is filtered here, in the capture domain, with
        # state that survives across blocks: the offline pipeline uses a
        # zero-phase filtfilt, which cannot be continued across blocks and
        # therefore produced a transient at every block edge.
        self.highpass = (
            StatefulHighPass(self.input_rate, 48.0)
            if self.config.stateful_filter
            else None
        )
        self.normalizer = (
            LoudnessNormalizer(
                self.input_rate,
                target_dbfs=self.config.target_dbfs,
            )
            if self.config.loudness_normalize
            else None
        )
        self.resample_in = Resampler(self.input_rate, self.converter.input_sample_rate)
        self.resample_out = Resampler(self.model_sample_rate, self.input_rate)
        self.resample_monitor = Resampler(self.input_rate, self.output_rate)
        self.history = HistoryBuffer(self.planner.history_capacity)
        self.queue = SampleQueue(self.config.queue_chunks)

    # ------------------------------------------------------------------ start
    def start(self) -> None:
        self.converter.warmup(self.planner.window_samples // 3)
        self.catalog.refresh()
        errors: list[str] = []
        for input_index, output_index in self._candidate_pairs():
            try:
                plan = self.catalog.plan(
                    input_index, output_index, self.config.sample_rate
                )
            except RealtimeError as exc:
                errors.append(f"{input_index}/{output_index}：{exc}")
                continue
            self._configure(plan.input_rate, plan.output_rate)
            try:
                streams = self._open_streams(input_index, output_index, plan)
            except RealtimeError as exc:
                errors.append(
                    f"{self.catalog.describe(input_index)} → "
                    f"{self.catalog.describe(output_index)}：{exc}"
                )
                continue
            self.plan = plan
            self.input_device = input_index
            self.output_device = output_index
            self._streams = streams
            break
        else:
            raise RealtimeError(self._failure_message(errors))
        self._worker = threading.Thread(
            target=self._run, name="easyrvc-realtime", daemon=True
        )
        self._worker.start()
        self.started_at = time.time()

    def _candidate_pairs(self) -> list[tuple[int, int]]:
        """Device/host-API combinations to try, most promising first."""
        inputs = self.catalog.candidates(self.config.input_device)
        outputs = self.catalog.candidates(self.config.output_device)
        pairs: list[tuple[int, int]] = []
        for input_index in inputs:
            for output_index in outputs:
                pairs.append((input_index, output_index))
        # Last resort: the system default devices, which usually run through
        # the driver's own mixer and therefore survive broken WDM-KS setups.
        default_pair = self.catalog.default_pair()
        if default_pair and default_pair not in pairs:
            pairs.append(default_pair)
        return pairs

    def _open_streams(self, input_index: int, output_index: int, plan: StreamPlan):
        input_block = max(1, int(round(self.input_rate * self.config.block_ms / 1000)))
        output_block = max(1, int(round(self.output_rate * self.config.block_ms / 1000)))
        self._split = False
        if plan.shared:
            try:
                return [
                    self.catalog.start_stream(
                        input_index,
                        output_index,
                        self.input_rate,
                        input_block,
                        self._on_audio,
                    )
                ]
            except RealtimeError:
                # A duplex stream can fail where two independent streams work
                # (different host APIs are not combined by PortAudio anyway).
                self._split = True
        self._split = True
        streams: list[Any] = []
        try:
            streams.append(
                self.catalog.start_input_stream(
                    input_index, self.input_rate, input_block, self._on_input
                )
            )
            streams.append(
                self.catalog.start_output_stream(
                    output_index, self.output_rate, output_block, self._on_output
                )
            )
        except RealtimeError:
            for stream in streams:
                try:
                    stream.close()
                except Exception:
                    pass
            raise
        return streams

    @staticmethod
    def _failure_message(errors: list[str]) -> str:
        detail = "；".join(errors[:4]) if errors else "没有可用的音频接口"
        return (
            f"音频设备启动失败：{detail}。"
            "请在设备列表里换一个设备，或关闭正在占用麦克风/耳返的程序"
            "（浏览器、QQ、微信、会议软件等）后重试。"
        )

    def _used_default_devices(self) -> bool:
        pair = self.catalog.default_pair()
        return bool(pair and pair == (self.input_device, self.output_device))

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
        if self.highpass is not None:
            mono = self.highpass.process(mono)
        if self.normalizer is not None:
            mono = self.normalizer.process(mono)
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
                    segment = self._convert(window, position)
                    out = self.joiner.join(segment, chunk)
                    if self.output_chain is not None:
                        out = self.output_chain.process(out)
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

    def _convert(self, window: np.ndarray, position: int) -> np.ndarray:
        audio = self.resample_in.process(window)
        converted = self.converter.convert(audio, self._frame_offset(position))
        resampled = self.resample_out.process(converted)
        start = self.planner.context
        end = start + self.planner.chunk + self.joiner.fade + self.joiner.search
        segment = resampled[start:end]
        if segment.size == 0:
            raise RealtimeError("实时窗口为空，请检查模型采样率")
        return segment

    def _frame_offset(self, position: int) -> int:
        """Absolute feature-frame index of the window, for index smoothing.

        The pipeline pads the window with ``pad_s`` seconds of mirrored audio
        on the left, so the frame counter starts that much earlier than the
        real audio does.
        """
        scale = self.converter.input_sample_rate / float(self.sample_rate)
        start = position - self.planner.context - self.planner.chunk
        frames = int(start * scale) // 320
        pad_frames = int(self.config.pad_s * self.converter.input_sample_rate) // 320
        return frames - pad_frames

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
            "sola_score": round(self.joiner.last_score, 3),
            "noise_floor_db": self.gate.noise_db,
            "gate_threshold_db": self.gate.threshold,
            "sample_rate": self.sample_rate,
            "input_rate": self.input_rate,
            "output_rate": self.output_rate,
            "stream_mode": "split" if self._split else "duplex",
            "resampling": self.plan.resampling,
            "input_device": self.input_device,
            "output_device": self.output_device,
            "input_name": self.catalog.describe(self.input_device),
            "output_name": self.catalog.describe(self.output_device),
            "used_default_devices": self._used_default_devices(),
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
            "input_gain": round(self.normalizer.gain, 3) if self.normalizer else 1.0,
            "f0_min": self.config.f0_min,
            "f0_max": self.config.f0_max,
            "f0_clip": self.config.f0_clip,
            "octave_protect": self.config.octave_protect,
            "stateful_filter": self.config.stateful_filter,
            "post_chain": self.config.post_chain,
            "index_smoothing": self.config.index_smoothing,
            "pad_ms": round(self.config.pad_s * 1000, 1),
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
