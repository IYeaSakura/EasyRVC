"""Engine helper tests: segmentation planning, padding and edge fades."""

from __future__ import annotations

import unittest

import numpy as np

from app.config import MAX_RUNS
from app.engine import ConversionRequest, RVCEngine


class SegmentationTests(unittest.TestCase):
    def test_short_audio_stays_in_one_piece(self) -> None:
        audio = np.zeros(16000 * 5, dtype=np.float32)
        self.assertEqual(RVCEngine._plan_segments(audio, 16000, 60), [(0, len(audio))])

    def test_zero_target_disables_segmentation(self) -> None:
        audio = np.zeros(16000 * 90, dtype=np.float32)
        self.assertEqual(RVCEngine._plan_segments(audio, 16000, 0), [(0, len(audio))])

    def test_long_audio_is_split_and_covers_everything(self) -> None:
        rng = np.random.default_rng(0)
        audio = (rng.normal(0, 0.05, 16000 * 95)).astype(np.float32)
        plan = RVCEngine._plan_segments(audio, 16000, 30)

        self.assertGreater(len(plan), 2)
        self.assertEqual(plan[0][0], 0)
        self.assertEqual(plan[-1][1], len(audio))
        for (_, end), (start, _) in zip(plan, plan[1:]):
            self.assertEqual(end, start, "segments must be contiguous")
        for start, end in plan:
            self.assertGreater(end - start, 0)

    def test_segments_prefer_low_energy_boundaries(self) -> None:
        # 40 s of tone with two silent gaps; the split should land in a gap.
        audio = np.full(16000 * 40, 0.3, dtype=np.float32)
        audio[16000 * 19 : 16000 * 21] = 0.0
        plan = RVCEngine._plan_segments(audio, 16000, 20)

        self.assertGreater(len(plan), 1)
        boundary = plan[0][1] / 16000.0
        self.assertTrue(18.0 <= boundary <= 22.0, f"boundary at {boundary:.2f}s")


class WaveformHelpersTests(unittest.TestCase):
    def test_fit_length_pads_and_truncates(self) -> None:
        audio = np.arange(10, dtype=np.float32)
        self.assertEqual(len(RVCEngine._fit_length(audio, 4)), 4)
        padded = RVCEngine._fit_length(audio, 14)
        self.assertEqual(len(padded), 14)
        self.assertEqual(float(padded[-1]), 0.0)

    def test_fade_edges_preserves_length_and_damps_edges(self) -> None:
        audio = np.ones(1000, dtype=np.float32)
        faded = RVCEngine._fade_edges(audio, 16000)
        self.assertEqual(faded.shape, audio.shape)
        self.assertLess(float(faded[0]), 0.1)
        self.assertLess(float(faded[-1]), 0.1)
        self.assertAlmostEqual(float(faded[500]), 1.0, places=5)


class RequestDefaultsTests(unittest.TestCase):
    def test_defaults_match_api_contract(self) -> None:
        from pathlib import Path

        request = ConversionRequest(input_path=Path("in.wav"), output_path=Path("out.wav"))
        self.assertEqual(request.runs, 1)
        self.assertEqual(request.segment_action, "merge")
        self.assertEqual(request.f0_method, "rmvpe")
        self.assertLessEqual(MAX_RUNS, 9)


if __name__ == "__main__":
    unittest.main()
