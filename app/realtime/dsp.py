"""Pure DSP building blocks for the streaming voice changer.

Nothing in this module knows about FastAPI, torch or PortAudio — every class
here is a plain object with numpy in / numpy out, which keeps it unit-testable
without a GPU or a microphone.
"""

from __future__ import annotations

from collections import deque
from math import gcd

import numpy as np
from scipy import signal

from ..dsp import (
    LoudnessNormalizer,
    OutputChain,
    SoftCompressor,
    SoftLimiter,
    StatefulHighPass,
)
from .config import RealtimeConfig

__all__ = [
    "DcBlocker",
    "HistoryBuffer",
    "LevelGate",
    "LoudnessNormalizer",
    "OutputChain",
    "Resampler",
    "SampleQueue",
    "SoftCompressor",
    "SoftLimiter",
    "SolaJoiner",
    "StatefulHighPass",
    "WindowPlanner",
    "best_alignment",
    "best_alignment_with_score",
    "equal_power_fade",
]


class HistoryBuffer:
    """Absolute-index sample history over a preallocated ring buffer.

    The streaming worker addresses audio by absolute sample index
    (``read(end=n, length=m)``), so windows never drift and re-slicing never
    copies the whole history. Missing history (before the stream started) is
    returned as silence.
    """

    def __init__(self, capacity: int) -> None:
        self._buf = np.zeros(max(1, int(capacity)), dtype=np.float32)
        self._written = 0

    @property
    def capacity(self) -> int:
        return len(self._buf)

    @property
    def written(self) -> int:
        return self._written

    def write(self, block: np.ndarray) -> None:
        block = np.asarray(block, dtype=np.float32).reshape(-1)
        if block.size == 0:
            return
        cap = self.capacity
        if block.size >= cap:
            self._buf[:] = block[-cap:]
            self._written += block.size
            return
        pos = self._written % cap
        end = pos + block.size
        if end <= cap:
            self._buf[pos:end] = block
        else:
            first = cap - pos
            self._buf[pos:] = block[:first]
            self._buf[: end - cap] = block[first:]
        self._written += block.size

    def read(self, end: int, length: int) -> np.ndarray:
        """Return ``length`` samples ending at absolute index ``end``."""
        length = max(0, int(length))
        out = np.zeros(length, dtype=np.float32)
        if length == 0:
            return out
        cap = self.capacity
        start = int(end) - length
        valid_lo = max(0, self._written - cap)
        valid_hi = self._written
        first = max(start, valid_lo)
        last = min(int(end), valid_hi)
        if last <= first:
            return out
        offset = first - start
        indices = np.arange(first, last) % cap
        out[offset : offset + (last - first)] = self._buf[indices]
        return out

    def clear(self) -> None:
        self._buf[:] = 0.0
        self._written = 0


class SampleQueue:
    """Bounded FIFO that drops the oldest chunk instead of growing latency."""

    def __init__(self, maxlen: int) -> None:
        self._items: deque[np.ndarray] = deque(maxlen=max(1, int(maxlen)))
        self.dropped = 0

    @property
    def depth(self) -> int:
        return len(self._items)

    def push(self, chunk: np.ndarray) -> None:
        if len(self._items) == self._items.maxlen:
            self.dropped += 1
        self._items.append(np.asarray(chunk, dtype=np.float32))

    def pop(self, frames: int) -> np.ndarray:
        """Fill exactly ``frames`` samples, padding with silence on underrun."""
        out = np.zeros(frames, dtype=np.float32)
        filled = 0
        while filled < frames and self._items:
            piece = self._items[0]
            take = min(frames - filled, len(piece))
            out[filled : filled + take] = piece[:take]
            filled += take
            if take == len(piece):
                self._items.popleft()
            else:
                self._items[0] = piece[take:]
        return out

    def clear(self) -> None:
        self._items.clear()


class Resampler:
    """Polyphase resampler with a cached ratio (cheap to call per chunk)."""

    def __init__(self, src_rate: int, dst_rate: int) -> None:
        self.src_rate = int(src_rate)
        self.dst_rate = int(dst_rate)
        self.identity = self.src_rate == self.dst_rate
        factor = gcd(self.src_rate, self.dst_rate) or 1
        self._up = self.dst_rate // factor
        self._down = self.src_rate // factor

    def process(self, samples: np.ndarray) -> np.ndarray:
        audio = np.asarray(samples, dtype=np.float32).reshape(-1)
        if self.identity or audio.size == 0:
            return audio.astype(np.float32, copy=False)
        from scipy.signal import resample_poly

        return resample_poly(audio, self._up, self._down).astype(np.float32)


class DcBlocker:
    """One-pole high-pass on the microphone signal (kills rumble and DC)."""

    def __init__(self, coefficient: float = 0.995) -> None:
        self._coefficient = float(coefficient)
        self._zi = np.zeros(1, dtype=np.float64)

    def process(self, block: np.ndarray) -> np.ndarray:
        audio = np.asarray(block, dtype=np.float32).reshape(-1)
        if audio.size == 0:
            return audio
        # y[n] = x[n] - x[n-1] + a*y[n-1], run as a one-pole IIR with state so
        # block boundaries stay continuous.
        b = np.array([1.0, -1.0], dtype=np.float64)
        a = np.array([1.0, -self._coefficient], dtype=np.float64)
        out, self._zi = signal.lfilter(b, a, audio, zi=self._zi)
        return out.astype(np.float32)


class LevelGate:
    """RMS gate with hangover and an adaptive noise floor.

    Feeding silence to RVC produces the amplified noise floor that made the
    old implementation sound like static, so the gate is part of the audio
    path rather than an optional effect. A fixed threshold cannot serve both
    a quiet room and a noisy one, so the gate also tracks the noise floor and
    opens relative to it.
    """

    def __init__(
        self,
        threshold_db: float,
        hang_ms: int,
        sample_rate: int,
        margin_db: float = 12.0,
        adaptive: bool = True,
        floor_db: float = -70.0,
    ) -> None:
        self.threshold_db = float(threshold_db)
        self._hang = max(0, int(sample_rate * hang_ms / 1000))
        self._margin = float(margin_db)
        self._adaptive = bool(adaptive)
        self._floor_db = float(floor_db)
        self._floor = 10.0 ** (self._floor_db / 20.0)
        self._open_for = 0
        self._level_db = -120.0
        self._noise = 0.0
        self._threshold = float(threshold_db)

    @property
    def level_db(self) -> float:
        return round(self._level_db, 1)

    @property
    def noise_db(self) -> float:
        if self._noise <= 1e-9:
            return -120.0
        return round(20.0 * float(np.log10(self._noise)), 1)

    @property
    def threshold(self) -> float:
        return round(self._threshold, 1)

    @property
    def open(self) -> bool:
        return self._open_for > 0

    def _track_noise(self, rms: float) -> None:
        # Follow the floor downwards quickly and upwards very slowly, so a
        # sustained noise source becomes the new reference level.
        if rms < self._noise or self._noise <= 1e-9:
            self._noise = rms * 0.7 + self._noise * 0.3
        else:
            self._noise = rms * 0.002 + self._noise * 0.998

    def update(self, block: np.ndarray) -> bool:
        audio = np.asarray(block, dtype=np.float32).reshape(-1)
        if audio.size == 0:
            return self.open
        rms = float(np.sqrt(np.mean(audio * audio) + 1e-12))
        self._level_db = 20.0 * float(np.log10(rms + 1e-12))
        if self._adaptive:
            self._track_noise(rms)
            noise_db = 20.0 * float(np.log10(self._noise + 1e-12))
            target = max(self._floor_db, noise_db + self._margin)
            self._threshold = 0.9 * self._threshold + 0.1 * target
        else:
            self._threshold = self.threshold_db
        if self._level_db >= self._threshold:
            self._open_for = self._hang
        else:
            self._open_for = max(0, self._open_for - audio.size)
        return self.open

    def reset(self) -> None:
        self._open_for = 0
        self._level_db = -120.0
        self._threshold = self.threshold_db


class WindowPlanner:
    """Turns "one more chunk" into concrete sample ranges."""

    def __init__(self, config: RealtimeConfig, sample_rate: int) -> None:
        self.config = config
        self.sample_rate = int(sample_rate)
        self.chunk = int(round(self.sample_rate * config.chunk_ms / 1000))
        self.context = int(round(self.sample_rate * config.context_ms / 1000))
        self.lookahead = int(round(self.sample_rate * config.lookahead_ms / 1000))

    @property
    def window_samples(self) -> int:
        return self.context + self.chunk + self.lookahead

    @property
    def history_capacity(self) -> int:
        # One extra block of slack so writes never race a read.
        return self.window_samples + self.chunk

    def window(self, history: HistoryBuffer, position: int) -> np.ndarray:
        """Audio for the chunk ending at absolute index ``position``."""
        return history.read(position + self.lookahead, self.window_samples)


def equal_power_fade(length: int) -> tuple[np.ndarray, np.ndarray]:
    """Raised-cosine fade pair that sums to exactly one (no comb filtering)."""
    length = max(1, int(length))
    ramp = 0.5 - 0.5 * np.cos(np.pi * np.linspace(0.0, 1.0, length))
    return ramp.astype(np.float32), (1.0 - ramp).astype(np.float32)


def best_alignment_with_score(
    needle: np.ndarray, haystack: np.ndarray, search: int, tilt: float = 0.0
) -> tuple[int, float]:
    """SOLA alignment returning the offset and its normalised correlation.

    ``tilt`` adds a small penalty proportional to the offset, so equally good
    candidates resolve to the smallest shift. Without it the winning offset
    jumps randomly between blocks, which is audible as wobble.
    """
    needle = np.asarray(needle, dtype=np.float32).reshape(-1)
    haystack = np.asarray(haystack, dtype=np.float32).reshape(-1)
    size = needle.size
    if size == 0 or haystack.size < size or search <= 0:
        return 0, 0.0
    search = int(min(search, haystack.size - size))
    windows = np.lib.stride_tricks.sliding_window_view(haystack[: search + size], size)
    denom = np.linalg.norm(windows, axis=1) * (float(np.linalg.norm(needle)) + 1e-9)
    scores = (windows @ needle) / (denom + 1e-9)
    if tilt:
        offsets = np.arange(scores.size, dtype=np.float32) / max(1, search)
        scores = scores - float(tilt) * offsets
    best = int(np.argmax(scores))
    return best, float(scores[best])


def best_alignment(needle: np.ndarray, haystack: np.ndarray, search: int, tilt: float = 0.0) -> int:
    """SOLA alignment: offset in ``[0, search]`` maximising normalised xcorr."""
    return best_alignment_with_score(needle, haystack, search, tilt)[0]


class SolaJoiner:
    """Overlap-add seam with SOLA alignment.

    Each converted chunk arrives with ``chunk + search + fade`` samples; the
    leading ``fade`` samples are blended with the carry from the previous
    chunk, and the trailing ``fade`` samples become the next carry. The emitted
    length is always exactly ``chunk``, so the timeline never drifts.
    """

    def __init__(
        self,
        sample_rate: int,
        crossfade_ms: int,
        search_ms: int,
        tilt: float = 0.02,
    ) -> None:
        self._fade = max(1, int(round(sample_rate * crossfade_ms / 1000)))
        self._search = max(0, int(round(sample_rate * search_ms / 1000)))
        self._tilt = float(tilt)
        self._fade_in, self._fade_out = equal_power_fade(self._fade)
        self._carry: np.ndarray | None = None
        self._link: np.ndarray | None = None
        self.last_offset = 0
        self.last_score = 0.0

    @property
    def fade(self) -> int:
        return self._fade

    @property
    def search(self) -> int:
        return self._search

    def reset(self) -> None:
        self._carry = None
        self._link = None
        self.last_offset = 0
        self.last_score = 0.0

    def join(self, segment: np.ndarray, emit_length: int) -> np.ndarray:
        segment = np.asarray(segment, dtype=np.float32).reshape(-1)
        emit_length = max(1, int(emit_length))
        need = emit_length + self._fade
        if segment.size < need:
            segment = np.pad(segment, (0, need - segment.size))
        if self._carry is None or self._link is None:
            out = segment[:emit_length].copy()
            self._carry = segment[emit_length : emit_length + self._fade].copy()
            self._link = out[-self._fade :].copy()
            self.last_offset = 0
            self.last_score = 0.0
            return out
        offset, score = (
            best_alignment_with_score(self._link, segment, self._search, self._tilt)
            if self._search
            else (0, 0.0)
        )
        offset = max(0, min(offset, segment.size - need))
        self.last_offset = offset
        self.last_score = score
        head = segment[offset : offset + self._fade]
        blended = head * self._fade_in + self._carry * self._fade_out
        tail = segment[offset + self._fade : offset + emit_length]
        out = np.concatenate([blended, tail])[:emit_length]
        self._carry = segment[offset + emit_length : offset + emit_length + self._fade].copy()
        self._link = out[-self._fade :].copy()
        return out
