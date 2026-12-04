"""Service-layer tests: the conversion value object validates in one place."""

from __future__ import annotations

import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from app.audio import AudioInfo
from app.config import ModelState
from app.services.conversion import ConversionSettings
from app.services.errors import ServiceError
from app.services.uploads import StoredUpload


def ready_model() -> ModelState:
    return ModelState(
        manifest={"id": "feiyu", "name": "大肥鱼", "version": "v2"},
        directory=Path("/tmp/model"),
        pth_path=Path("/tmp/model/model.pth"),
        index_path=None,
        ready=True,
        checkpoint={"version": "v2", "sample_rate": 40000},
    )


class ConversionSettingsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.patches = [
            mock.patch("app.services.conversion.get_model", return_value=ready_model()),
            mock.patch(
                "app.services.conversion.separator.status", return_value={"ready": True}
            ),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self) -> None:
        for patch in reversed(self.patches):
            patch.stop()

    def test_defaults_build_a_valid_settings_object(self) -> None:
        settings = ConversionSettings.build()
        self.assertEqual(settings.device, "gpu")
        self.assertEqual(settings.f0_device, "cpu")
        self.assertEqual(settings.f0_method, "rmvpe")
        self.assertEqual(settings.segment_seconds, 60)

    def test_device_names_are_normalised(self) -> None:
        settings = ConversionSettings.build(device="GPU", f0_device="CPU")
        self.assertEqual((settings.device, settings.f0_device), ("gpu", "cpu"))

    def test_out_of_range_values_are_rejected_with_the_right_status(self) -> None:
        cases = (
            ({"device": "tpu"}, 422),
            ({"f0_device": "tpu"}, 422),
            ({"pitch": 25}, 422),
            ({"pitch": -25}, 422),
            ({"index_rate": 1.5}, 422),
            ({"protect": 0.9}, 422),
            ({"rms_mix": -0.1}, 422),
            ({"f0_method": "crepe"}, 422),
            ({"runs": 0}, 422),
            ({"vocal_gain_db": 20}, 422),
            ({"segment_seconds": 45}, 422),
            ({"segment_action": "split"}, 422),
        )
        for kwargs, status in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ServiceError) as caught:
                    ConversionSettings.build(**kwargs)
                self.assertEqual(caught.exception.status_code, status)

    def test_missing_model_is_404(self) -> None:
        with mock.patch(
            "app.services.conversion.get_model", side_effect=KeyError("没有这个模型")
        ):
            with self.assertRaises(ServiceError) as caught:
                ConversionSettings.build()
        self.assertEqual(caught.exception.status_code, 404)

    def test_model_without_weights_is_409(self) -> None:
        broken = replace(ready_model(), ready=False, problems=["权重缺失"])
        with mock.patch("app.services.conversion.get_model", return_value=broken):
            with self.assertRaises(ServiceError) as caught:
                ConversionSettings.build()
        self.assertEqual(caught.exception.status_code, 409)
        self.assertIn("权重缺失", str(caught.exception))

    def test_accompaniment_requires_demucs(self) -> None:
        with mock.patch(
            "app.services.conversion.separator.status", return_value={"ready": False}
        ):
            with self.assertRaises(ServiceError) as caught:
                ConversionSettings.build(keep_accompaniment=True)
        self.assertEqual(caught.exception.status_code, 409)

    def test_vocal_only_mode_works_without_demucs(self) -> None:
        with mock.patch(
            "app.services.conversion.separator.status", return_value={"ready": False}
        ):
            settings = ConversionSettings.build(keep_accompaniment=False)
        self.assertFalse(settings.keep_accompaniment)

    def test_job_kwargs_expose_every_validated_field(self) -> None:
        settings = ConversionSettings.build(pitch=4, runs=2, segment_seconds=0)
        kwargs = settings.as_job_kwargs()
        self.assertEqual(kwargs["pitch"], 4)
        self.assertEqual(kwargs["runs"], 2)
        self.assertEqual(kwargs["segment_seconds"], 0)
        self.assertIs(kwargs["model"], settings.model)
        self.assertNotIn("model_id", kwargs)


class StoredUploadTests(unittest.TestCase):
    def test_stored_upload_keeps_path_and_probe(self) -> None:
        info = AudioInfo(
            duration=12.5, sample_rate=44100, channels=2, frames=551250, size_bytes=2048
        )
        stored = StoredUpload(path=Path("/tmp/a.wav"), name="a.wav", info=info)
        self.assertEqual(stored.info.duration, 12.5)
        self.assertEqual(stored.name, "a.wav")


if __name__ == "__main__":
    unittest.main()
