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

from .config import RealtimeConfig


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


class StatefulHighPass:
    """Butterworth high-pass whose filter state survives across blocks.

    The offline RVC pipeline removes rumble with ``signal.filtfilt``: zero
    phase, but non-causal, so every streaming block restarted the filter from
    zero state and produced a small transient at every block edge. A causal
    IIR with a carried ``zi`` keeps the response continuous; at 48 Hz the
    phase error above 200 Hz is negligible for speech.
    """

    def __init__(self, sample_rate: int, cutoff_hz: float = 48.0, order: int = 4) -> None:
        nyquist = max(1.0, sample_rate / 2.0)
        normalized = float(min(max(cutoff_hz / nyquist, 1e-4), 0.99))
        self._b, self._a = signal.butter(order, normalized, btype="high")
        self._zi = np.zeros(max(len(self._a), len(self._b)) - 1, dtype=np.complex128)

    def process(self, block: np.ndarray) -> np.ndarray:
        audio = np.asarray(block, dtype=np.float32).reshape(-1)
        if audio.size == 0:
            return audio
        out, self._zi = signal.lfilter(self._b, self._a, audio, zi=self._zi)
        return np.real(out).astype(np.float32)


class LoudnessNormalizer:
    """Broadcast-style loudness control on the microphone signal.

    RVC models are trained on peak-normalised material, so a quiet
    microphone makes the converted voice drift towards a different timbre.
    Normalising every block on its own would pump the level, therefore the
    gain is driven by a slow attack/release follower: the signal converges to
    the target RMS within a few hundred milliseconds and stays there.
    """

    def __init__(
        self,
        sample_rate: int,
        target_dbfs: float = -20.0,
        attack_ms: float = 20.0,
        release_ms: float = 300.0,
        max_gain: float = 8.0,
    ) -> None:
        self.target = float(10.0 ** (target_dbfs / 20.0))
        self._attack = max(1, int(sample_rate * attack_ms / 1000))
        self._release = max(1, int(sample_rate * release_ms / 1000))
        self._max_gain = float(max_gain)
        self._gain = 1.0
        self._counter = 0
        self._peak_ceiling = 0.98

    @property
    def gain(self) -> float:
        return self._gain

    def _target_gain(self, block: np.ndarray) -> float:
        rms = float(np.sqrt(np.mean(block * block) + 1e-12))
        if rms <= 1e-6:
            return self._gain
        gain = self.target / rms
        peak = float(np.max(np.abs(block))) + 1e-9
        if peak * gain > self._peak_ceiling:
            gain = self._peak_ceiling / peak
        return float(np.clip(gain, 1.0 / self._max_gain, self._max_gain))

    def process(self, block: np.ndarray) -> np.ndarray:
        audio = np.asarray(block, dtype=np.float32).reshape(-1)
        if audio.size == 0:
            return audio
        wanted = self._target_gain(audio)
        # One-pole follower per sample keeps the gain continuous inside the
        # block, so the smoothed waveform has no steps at block borders.
        alpha = np.linspace(0.0, 1.0, audio.size, dtype=np.float32)
        if wanted > self._gain:
            alpha = alpha * (self._attack / audio.size)
        else:
            alpha = alpha * (self._release / audio.size)
        gains = self._gain + (wanted - self._gain) * np.clip(alpha, 0.0, 1.0)
        self._gain = float(gains[-1])
        out = audio * gains
        peak = float(np.max(np.abs(out))) if out.size else 0.0
        if peak > self._peak_ceiling:
            out = out * (self._peak_ceiling / peak)
        return out.astype(np.float32)


class LevelGate:
    """RMS gate with hangover: silence never reaches the model.

    Feeding silence to RVC produces the amplified noise floor that made the
    old implementation sound like static, so the gate is part of the audio
    path rather than an optional effect.
    """

    def __init__(self, threshold_db: float, hang_ms: int, sample_rate: int) -> None:
        self.threshold_db = float(threshold_db)
        self._hang = max(0, int(sample_rate * hang_ms / 1000))
        self._open_for = 0
        self._level_db = -120.0

    @property
    def level_db(self) -> float:
        return round(self._level_db, 1)

    @property
    def open(self) -> bool:
        return self._open_for > 0

    def update(self, block: np.ndarray) -> bool:
        audio = np.asarray(block, dtype=np.float32).reshape(-1)
        if audio.size == 0:
            return self.open
        rms = float(np.sqrt(np.mean(audio * audio) + 1e-12))
        self._level_db = 20.0 * float(np.log10(rms + 1e-12))
        if self._level_db >= self.threshold_db:
            self._open_for = self._hang
        else:
            self._open_for = max(0, self._open_for - audio.size)
        return self.open

    def reset(self) -> None:
        self._open_for = 0
        self._level_db = -120.0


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


def best_alignment(needle: np.ndarray, haystack: np.ndarray, search: int, tilt: float = 0.0) -> int:
    """SOLA alignment: offset in ``[0, search]`` maximising normalised xcorr.

    ``tilt`` adds a small penalty proportional to the offset, so equally good
    candidates resolve to the smallest shift. Without it the winning offset
    jumps randomly between blocks, which is audible as wobble.
    """
    needle = np.asarray(needle, dtype=np.float32).reshape(-1)
    haystack = np.asarray(haystack, dtype=np.float32).reshape(-1)
    size = needle.size
    if size == 0 or haystack.size < size or search <= 0:
        return 0
    search = int(min(search, haystack.size - size))
    windows = np.lib.stride_tricks.sliding_window_view(haystack[: search + size], size)
    denom = np.linalg.norm(windows, axis=1) * (float(np.linalg.norm(needle)) + 1e-9)
    scores = (windows @ needle) / (denom + 1e-9)
    if tilt:
        offsets = np.arange(scores.size, dtype=np.float32) / max(1, search)
        scores = scores - float(tilt) * offsets
    return int(np.argmax(scores))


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
            return out
        offset = (
            best_alignment(self._link, segment, self._search, self._tilt)
            if self._search
            else 0
        )
        offset = max(0, min(offset, segment.size - need))
        self.last_offset = offset
        head = segment[offset : offset + self._fade]
        blended = head * self._fade_in + self._carry * self._fade_out
        tail = segment[offset + self._fade : offset + emit_length]
        out = np.concatenate([blended, tail])[:emit_length]
        self._carry = segment[offset + emit_length : offset + emit_length + self._fade].copy()
        self._link = out[-self._fade :].copy()
        return out


class SoftLimiter:
    """Gain stage that never pumps: fixed headroom + tanh knee."""

    def __init__(self, ceiling: float = 0.98) -> None:
        self._ceiling = float(ceiling)

    def process(self, block: np.ndarray) -> np.ndarray:
        audio = np.asarray(block, dtype=np.float32).reshape(-1)
        if audio.size == 0:
            return audio
        peak = float(np.max(np.abs(audio)))
        if peak > self._ceiling:
            audio = np.tanh(audio / peak * 1.2) * self._ceiling
        return audio.astype(np.float32)
