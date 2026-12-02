"""Minimal librosa-compatible HTK mel filter bank.

RMVPE only needs ``librosa.filters.mel(..., htk=True)`` at construction time.
Keeping this small implementation local avoids pulling numba/librosa into the
runtime just for a 128x513 matrix.
"""

from __future__ import annotations

import numpy as np


def _hz_to_mel(freq):
    return 2595.0 * np.log10(1.0 + np.asarray(freq) / 700.0)


def _mel_to_hz(mel):
    return 700.0 * (10.0 ** (np.asarray(mel) / 2595.0) - 1.0)


def mel(
    sr: int,
    n_fft: int,
    n_mels: int = 128,
    fmin: float = 0.0,
    fmax: float | None = None,
    htk: bool = True,
) -> np.ndarray:
    if fmax is None:
        fmax = sr / 2.0
    fft_freqs = np.linspace(0.0, sr / 2.0, n_fft // 2 + 1)
    mel_min = _hz_to_mel(fmin)
    mel_max = _hz_to_mel(fmax)
    mel_points = np.linspace(mel_min, mel_max, n_mels + 2)
    hz_points = _mel_to_hz(mel_points)
    weights = np.zeros((n_mels, len(fft_freqs)), dtype=np.float32)
    for index in range(n_mels):
        lower, center, upper = hz_points[index : index + 3]
        left = (fft_freqs - lower) / max(center - lower, 1e-9)
        right = (upper - fft_freqs) / max(upper - center, 1e-9)
        weights[index] = np.maximum(0.0, np.minimum(left, right))
        # Slaney-style area normalization (librosa's default norm="slaney").
        weights[index] *= 2.0 / max(upper - lower, 1e-9)
    return weights
