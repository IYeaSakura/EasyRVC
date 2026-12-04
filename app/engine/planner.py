"""Segment planning and length fitting for long audio.

Long recordings are cut at the quietest point inside a candidate window so
that the seams fall between words instead of inside a syllable. The helpers
here only deal with sample bookkeeping; the inference itself lives in
``runner.py``.
"""

from __future__ import annotations

from typing import Any

import numpy as np


class SegmentPlanner:
    """Cuts audio into segments and aligns their lengths."""

    @staticmethod
    def _plan_segments(
        audio: np.ndarray, sample_rate: int = 16000, target_seconds: int = 0
    ) -> list[tuple[int, int]]:
        """Split near the requested duration, preferring low-energy boundaries."""
        total = len(audio)
        target = int(target_seconds) * sample_rate
        if target <= 0 or total <= int(target * 1.15):
            return [(0, total)]
        minimum = int(8 * sample_rate)
        search = int(2.0 * sample_rate)
        window = int(0.05 * sample_rate)
        squared = np.asarray(audio, dtype=np.float64) ** 2
        cumulative = np.concatenate([[0.0], np.cumsum(squared)])
        boundaries = [0]
        position = target
        while total - position > minimum:
            low = max(boundaries[-1] + minimum, position - search)
            high = min(total - minimum, position + search)
            if high <= low:
                break
            starts = np.arange(low, high, window, dtype=np.int64)
            if starts.size == 0:
                break
            energies = cumulative[np.minimum(starts + window, total)] - cumulative[starts]
            boundary = int(starts[int(np.argmin(energies))])
            boundaries.append(boundary)
            position = boundary + target
        boundaries.append(total)
        return [
            (boundaries[index], boundaries[index + 1])
            for index in range(len(boundaries) - 1)
            if boundaries[index + 1] > boundaries[index]
        ]

    @staticmethod
    def _fit_length(audio: np.ndarray, length: int) -> np.ndarray:
        audio = np.asarray(audio, dtype=np.float32).reshape(-1)
        if audio.size >= length:
            return audio[:length]
        return np.pad(audio, (0, length - audio.size))

    @staticmethod
    def _fade_edges(audio: np.ndarray, sample_rate: int) -> np.ndarray:
        audio = np.asarray(audio, dtype=np.float32).copy()
        fade = min(int(0.008 * sample_rate), max(1, audio.size // 4))
        if fade > 1:
            ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
            audio[:fade] *= ramp
            audio[-fade:] *= ramp[::-1]
        return audio

