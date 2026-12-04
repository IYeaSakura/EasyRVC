"""Audio helper tests: WAV IO, stereo handling, analysis helpers."""

from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path

import numpy as np

from app import audio as audio_io


class WavIoTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_mono_roundtrip(self) -> None:
        tone = (0.5 * np.sin(2 * np.pi * 220 * np.arange(1600) / 16000)).astype(np.float32)
        path = self.root / "mono.wav"
        audio_io.write_wav(path, tone, 16000)
        back = audio_io.read_wav(path)
        self.assertEqual(back.shape, tone.shape)
        self.assertLess(float(np.max(np.abs(back - tone))), 1e-3)

    def test_stereo_roundtrip_keeps_channels(self) -> None:
        left = np.linspace(-0.5, 0.5, 1000, dtype=np.float32)
        right = -left
        path = self.root / "stereo.wav"
        audio_io.write_wav_stereo(path, np.column_stack([left, right]), 44100)

        stereo = audio_io.read_wav_stereo(path)
        self.assertEqual(stereo.shape, (1000, 2))
        self.assertLess(float(np.max(np.abs(stereo[:, 0] - left))), 1e-3)
        self.assertLess(float(np.max(np.abs(stereo[:, 1] - right))), 1e-3)

        # read_wav() still downmixes for callers that only want mono.
        mono = audio_io.read_wav(path)
        self.assertEqual(mono.shape, (1000,))

    def test_read_wav_stereo_upmixes_mono(self) -> None:
        mono = np.full(64, 0.25, dtype=np.float32)
        path = self.root / "mono.wav"
        audio_io.write_wav(path, mono, 16000)
        stereo = audio_io.read_wav_stereo(path)
        self.assertEqual(stereo.shape, (64, 2))
        np.testing.assert_allclose(stereo[:, 0], stereo[:, 1])

    def test_decode_stereo_reads_stereo_wav(self) -> None:
        left = np.linspace(-0.25, 0.25, 800, dtype=np.float32)
        path = self.root / "stereo.wav"
        audio_io.write_wav_stereo(path, np.column_stack([left, left]), 16000)
        decoded = audio_io.decode_stereo(path, 16000)
        self.assertEqual(decoded.ndim, 2)
        self.assertEqual(decoded.shape[1], 2)
        self.assertGreater(decoded.shape[0], 0)

    def test_decode_stereo_reports_missing_file(self) -> None:
        with self.assertRaises(audio_io.AudioError):
            audio_io.decode_stereo(self.root / "missing.wav", 16000)


class AnalysisTests(unittest.TestCase):
    def test_normalize_peak_only_attenuates(self) -> None:
        loud = np.array([0.0, 2.0, -2.0], dtype=np.float32)
        np.testing.assert_allclose(audio_io.normalize_peak(loud, 0.95), [0.0, 0.95, -0.95])
        quiet = np.array([0.0, 0.1, -0.1], dtype=np.float32)
        np.testing.assert_allclose(audio_io.normalize_peak(quiet, 0.95), quiet)

    def test_waveform_peaks_shape_and_range(self) -> None:
        audio = np.random.default_rng(0).normal(0, 0.2, 48000).astype(np.float32)
        peaks = audio_io.waveform_peaks(audio, 120)
        self.assertEqual(len(peaks), 120)
        self.assertTrue(all(0.0 <= value <= 1.0 for value in peaks))
        self.assertAlmostEqual(max(peaks), 1.0, places=3)

    def test_waveform_peaks_handles_empty_audio(self) -> None:
        self.assertEqual(audio_io.waveform_peaks(np.zeros(0, dtype=np.float32), 32), [0.0] * 32)

    def test_rms_db_of_silence_is_floor(self) -> None:
        self.assertEqual(audio_io.rms_db(np.zeros(100, dtype=np.float32)), -120.0)
        self.assertTrue(math.isfinite(audio_io.rms_db(np.full(100, 0.5, dtype=np.float32))))


if __name__ == "__main__":
    unittest.main()
