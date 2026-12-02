"""Dependency-light YIN pitch tracker used when RMVPE is unavailable.

RVC only needs a 100 Hz F0 contour for pitch guidance. This implementation is
not a replacement for RMVPE in quality-critical work, but it keeps EasyRVC
usable on a fresh install before the 181 MB RMVPE checkpoint is downloaded.
"""

from __future__ import annotations

import numpy as np


class YIN:
    def __init__(
        self,
        sample_rate: int = 16000,
        hop_size: int = 160,
        frame_size: int = 1024,
        f0_min: float = 50.0,
        f0_max: float = 1100.0,
        threshold: float = 0.16,
    ):
        self.sample_rate = int(sample_rate)
        self.hop_size = int(hop_size)
        self.frame_size = int(frame_size)
        self.f0_min = float(f0_min)
        self.f0_max = float(f0_max)
        self.threshold = float(threshold)
        self.max_lag = max(2, int(self.sample_rate / self.f0_min))
        self.min_lag = max(2, int(self.sample_rate / self.f0_max))

    def _frames(self, audio: np.ndarray, start: int, end: int) -> np.ndarray:
        needed = end * self.hop_size + self.frame_size
        padded = np.pad(audio, (0, max(0, needed - audio.size)), mode="reflect")
        starts = np.arange(start, end, dtype=np.int64) * self.hop_size
        return padded[starts[:, None] + np.arange(self.frame_size)[None, :]]

    def get_f0(self, x, p_len: int | None = None, filter_radius: float = 0.03):
        audio = np.asarray(x, dtype=np.float32).reshape(-1)
        if audio.size == 0:
            return np.zeros(0, dtype=np.float32)
        peak = float(np.max(np.abs(audio)))
        if peak > 1e-9:
            audio = audio / peak
        count = int(p_len) if p_len else max(1, audio.size // self.hop_size)
        f0 = np.zeros(count, dtype=np.float32)
        chunk = 512
        for start in range(0, count, chunk):
            end = min(count, start + chunk)
            frames = self._frames(audio, start, end)
            frames = frames - frames.mean(axis=1, keepdims=True)
            spectrum = np.fft.rfft(frames, n=2 * self.frame_size, axis=1)
            autocorr = np.fft.irfft(
                np.abs(spectrum) ** 2, n=2 * self.frame_size, axis=1
            )[:, : self.max_lag + 2]
            energy = np.sum(frames * frames, axis=1, keepdims=True)
            # YIN difference function. The edge-energy correction is omitted
            # for speed; the CMNDF normalization keeps it robust enough here.
            diff = np.maximum(2.0 * (energy - autocorr[:, : self.max_lag + 1]), 0.0)
            diff[:, 0] = 0.0
            cumulative = np.cumsum(diff[:, 1:], axis=1)
            lags = np.arange(1, self.max_lag + 1, dtype=np.float32)
            cmndf = diff[:, 1:] * lags / np.maximum(cumulative, 1e-9)
            cmndf = np.concatenate(
                [np.ones((cmndf.shape[0], 1), dtype=np.float32), cmndf], axis=1
            )
            search = cmndf[:, self.min_lag : self.max_lag + 1]
            # Global CMNDF minimum is less prone to picking a spurious early
            # dip on sustained vowels than a first-crossing rule.
            best = np.argmin(search, axis=1) + self.min_lag
            confidence = cmndf[np.arange(cmndf.shape[0]), best]
            # Parabolic interpolation around the selected lag.
            left = cmndf[np.arange(cmndf.shape[0]), np.maximum(best - 1, 1)]
            center = confidence
            right = cmndf[
                np.arange(cmndf.shape[0]), np.minimum(best + 1, self.max_lag)
            ]
            denominator = left - 2.0 * center + right
            offset = np.where(
                np.abs(denominator) > 1e-9,
                0.5 * (left - right) / denominator,
                0.0,
            )
            offset = np.clip(offset, -0.5, 0.5)
            hz = self.sample_rate / np.maximum(best.astype(np.float32) + offset, 1.0)
            hz = np.where(confidence < 0.32, hz, 0.0)
            hz = np.where((hz >= self.f0_min) & (hz <= self.f0_max), hz, 0.0)
            f0[start:end] = hz.astype(np.float32)
        if count >= 3:
            try:
                from scipy.ndimage import median_filter

                smoothed = median_filter(f0, size=3, mode="nearest")
                f0 = np.where(f0 > 0, smoothed, 0.0).astype(np.float32)
            except Exception:
                pass
        return f0
