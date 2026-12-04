"""Shared signal-processing blocks.

These components are used by both the offline conversion pipeline and the
streaming voice changer, so they live outside :mod:`app.realtime` to keep the
dependency direction simple (the engine must never import the realtime
package, which imports the engine).

Everything here is plain numpy in / numpy out: no torch, no PortAudio, no
FastAPI — which makes it unit-testable without a GPU or a microphone.
"""

from __future__ import annotations

import numpy as np
from scipy import signal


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
    """Broadcast-style loudness control.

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


class SoftCompressor:
    """Feed-forward compressor with attack/release.

    RVC output peaks on plosives and on the first syllable after a pause.
    A gentle compressor with a fast attack and a slower release keeps those
    peaks from clipping without the pumping of a limiter.
    """

    def __init__(
        self,
        sample_rate: int,
        threshold_db: float = -20.0,
        ratio: float = 2.5,
        attack_ms: float = 5.0,
        release_ms: float = 120.0,
        makeup_db: float = 0.0,
    ) -> None:
        self._threshold = float(10.0 ** (threshold_db / 20.0))
        self._ratio = max(1.0, float(ratio))
        self._attack = max(1, int(sample_rate * attack_ms / 1000))
        self._release = max(1, int(sample_rate * release_ms / 1000))
        self._makeup = float(10.0 ** (makeup_db / 20.0))
        self._envelope = 0.0

    def _gain_for(self, level: float) -> float:
        if level <= self._threshold or level <= 1e-9:
            return 1.0
        over = level / self._threshold
        compressed = self._threshold * (over ** (1.0 / self._ratio))
        return min(1.0, compressed / level) * self._makeup

    def process(self, block: np.ndarray) -> np.ndarray:
        audio = np.asarray(block, dtype=np.float32).reshape(-1)
        if audio.size == 0:
            return audio
        gains = np.empty(audio.size, dtype=np.float32)
        envelope = self._envelope
        for index, sample in enumerate(audio):
            magnitude = abs(float(sample))
            if magnitude > envelope:
                alpha = 1.0 / self._attack
                envelope = magnitude * alpha + envelope * (1.0 - alpha)
            else:
                alpha = 1.0 / self._release
                envelope = magnitude * alpha + envelope * (1.0 - alpha)
            gains[index] = self._gain_for(envelope)
        self._envelope = envelope
        return (audio * gains).astype(np.float32)


class OutputChain:
    """Monitor-side polish: rumble filter, glue compression, de-ess, ceiling.

    The chain is deliberately gentle. It removes artefacts that the neural
    vocoder tends to produce (a 70 Hz rumble bed, sibilance around 6–9 kHz
    and sharp plosive peaks) without touching the timbre the model produced.
    """

    def __init__(
        self,
        sample_rate: int,
        highpass_hz: float = 70.0,
        compressor: bool = True,
        threshold_db: float = -20.0,
        ratio: float = 2.5,
        de_ess: bool = True,
        smooth_hz: float = 7000.0,
        smooth_amount: float = 0.35,
        ceiling: float = 0.98,
    ) -> None:
        self._highpass = StatefulHighPass(sample_rate, highpass_hz)
        self._compressor = (
            SoftCompressor(sample_rate, threshold_db=threshold_db, ratio=ratio)
            if compressor
            else None
        )
        self._smooth_amount = float(max(0.0, min(1.0, smooth_amount)))
        self._smooth = None
        if de_ess and self._smooth_amount > 0:
            # A one-pole low-pass mixed with the dry signal attenuates the
            # sibilance band without ringing the way a peaking EQ does.
            cutoff = min(max(smooth_hz, 1000.0), sample_rate * 0.45)
            alpha = float(
                np.exp(-2.0 * np.pi * cutoff / max(1.0, float(sample_rate)))
            )
            self._smooth = (alpha, np.zeros(1, dtype=np.float64))
        self._limiter = SoftLimiter(ceiling)

    def process(self, block: np.ndarray) -> np.ndarray:
        audio = self._highpass.process(block)
        if self._compressor is not None:
            audio = self._compressor.process(audio)
        if self._smooth is not None:
            alpha, state = self._smooth
            b = np.array([1.0 - alpha], dtype=np.float64)
            a = np.array([1.0, -alpha], dtype=np.float64)
            low, state = signal.lfilter(b, a, audio.astype(np.float64), zi=state)
            self._smooth = (alpha, state)
            dry = audio.astype(np.float64)
            mixed = (1.0 - self._smooth_amount) * dry + self._smooth_amount * low
            audio = mixed.astype(np.float32)
        return self._limiter.process(audio)
