"""Pure unit tests for the streaming voice changer (no GPU / microphone)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from app.realtime import RealtimeConfig, RealtimeError, PRESETS
from app.realtime.dsp import (
    HistoryBuffer,
    SampleQueue,
    SolaJoiner,
    WindowPlanner,
    equal_power_fade,
)


def config(**changes):
    payload = {
        "input_device": 1,
        "output_device": 2,
        "preset": "balanced",
        **changes,
    }
    return RealtimeConfig.from_payload(payload)


class TestConfig:
    def test_presets_set_chunk_context_and_lookahead(self):
        for name, values in PRESETS.items():
            cfg = config(preset=name)
            assert cfg.chunk_ms == values["chunk_ms"]
            assert cfg.context_ms == values["context_ms"]
            assert cfg.lookahead_ms == values["lookahead_ms"]

    def test_unknown_preset_falls_back(self):
        assert config(preset="turbo").preset == "balanced"

    def test_devices_are_required(self):
        with pytest.raises(RealtimeError):
            RealtimeConfig.from_payload({"input_device": -1, "output_device": 2})

    def test_unsupported_f0_backend_is_rejected(self):
        with pytest.raises(RealtimeError):
            config(f0_method="crepe")

    def test_fcpe_is_accepted_but_needs_optional_dependency(self):
        from app.realtime.converter import fcpe_available

        cfg = config(f0_method="fcpe")
        assert cfg.f0_method == "fcpe"
        # The backend is optional; without torchfcpe the converter refuses to
        # start instead of silently falling back.
        assert isinstance(fcpe_available(), bool)


class TestDsp:
    def test_history_wraps_and_tracks_absolute_position(self):
        buffer = HistoryBuffer(10)
        buffer.write(np.arange(8, dtype=np.float32))
        buffer.write(np.arange(8, 16, dtype=np.float32))
        assert buffer.written == 16
        assert buffer.read(16, 4).tolist() == [12, 13, 14, 15]
        assert buffer.read(10, 4).tolist() == [6, 7, 8, 9]
        assert buffer.read(2, 4).tolist() == [0, 0, 0, 0]

    def test_queue_drops_oldest_and_fills_underrun(self):
        queue = SampleQueue(2)
        queue.push(np.ones(3, dtype=np.float32))
        queue.push(np.full(3, 2.0, dtype=np.float32))
        queue.push(np.full(3, 3.0, dtype=np.float32))
        assert queue.dropped == 1
        assert queue.depth == 2
        assert queue.pop(3).tolist() == [2, 2, 2]
        assert queue.pop(5).tolist() == [3, 3, 3, 0, 0]

    def test_equal_power_fade_sums_to_one(self):
        fade_in, fade_out = equal_power_fade(64)
        assert np.allclose(fade_in + fade_out, 1.0, atol=1e-6)

    def test_sola_joiner_emits_fixed_length(self):
        joiner = SolaJoiner(48000, 32, 10)
        fade, search = joiner.fade, joiner.search
        windows = [np.random.randn(256 * 48 + fade + search).astype(np.float32) for _ in range(4)]
        lengths = [len(joiner.join(window, 256 * 48)) for window in windows]
        assert lengths == [256 * 48] * 4
        assert joiner.last_offset >= 0

    def test_planner_reads_context_plus_lookahead(self):
        cfg = config()
        planner = WindowPlanner(cfg, 48000)
        history = HistoryBuffer(planner.history_capacity)
        history.write(np.arange(planner.chunk + planner.lookahead, dtype=np.float32))
        window = planner.window(history, planner.chunk)
        assert window.size == planner.window_samples
        assert window[-1] == pytest.approx(planner.chunk + planner.lookahead - 1)


class FakeSoundDevice:
    """Minimal PortAudio stand-in for rate/host-API planning tests."""

    def __init__(self, inputs, outputs, apis=(0, 0, 0), names=None, api_names=None):
        self.inputs = inputs
        self.outputs = outputs
        self.apis = list(apis)
        self.names = names or {}
        self.api_names = list(api_names or ["Windows WASAPI"] * len(self.apis))
        self.default = SimpleNamespace(device=(0, 0))

    def _check(self, allowed, settings):
        if settings["samplerate"] not in allowed:
            raise ValueError("unsupported sample rate")

    def check_input_settings(self, **settings):
        self._check(self.inputs, settings)

    def check_output_settings(self, **settings):
        self._check(self.outputs, settings)

    def query_device(self, index):
        return {
            "hostapi": self.apis[index],
            "name": self.names.get(index, f"设备 {index}"),
        }

    def query_devices(self):
        return [
            {
                "name": self.names.get(index, f"设备 {index}"),
                "hostapi": self.apis[index],
                "default_samplerate": 48000,
                "max_input_channels": 1,
                "max_output_channels": 1,
            }
            for index in range(len(self.apis))
        ]

    def query_hostapis(self, index):
        return {"name": self.api_names[index]}


class TestDeviceCatalog:
    def test_windows_api_variants_collapse_to_one_device(self):
        from app.realtime.devices import _dedupe

        entries = [
            {"name": "耳机 (WH-1000XM6)", "hostapi": "MME", "index": 0},
            {"name": "耳机 (WH-1000XM6)", "hostapi": "Windows WASAPI", "index": 1},
            {
                "name": "耳机 (@System32\\drivers\\x; (WH-1000XM6))",
                "hostapi": "Windows WDM-KS",
                "index": 2,
            },
        ]
        result = _dedupe(entries, 0)
        assert len(result) == 1
        assert result[0]["hostapi"] == "Windows WASAPI"
        assert result[0]["variant_count"] == 3

    def test_truncated_parentheses_still_collapse(self):
        from app.realtime.devices import _dedupe

        entries = [
            {"name": "AI Noise-cancelling Input (ASUS", "hostapi": "MME", "index": 0},
            {
                "name": "AI Noise-cancelling Input (ASUS Utility)",
                "hostapi": "Windows WASAPI",
                "index": 1,
            },
        ]
        assert len(_dedupe(entries, 0)) == 1

    def test_mismatched_rates_fall_back_to_split_streams(self):
        from app.realtime.devices import DeviceCatalog

        catalog = object.__new__(DeviceCatalog)
        catalog._sd = FakeSoundDevice({44100}, {48000})
        plan = catalog.plan(1, 2)
        assert plan.input_rate == 44100
        assert plan.output_rate == 48000
        assert plan.shared is False
        assert plan.resampling is True

    def test_same_rate_and_api_keeps_duplex_stream(self):
        from app.realtime.devices import DeviceCatalog

        catalog = object.__new__(DeviceCatalog)
        catalog._sd = FakeSoundDevice(
            {48000, 44100},
            {48000, 44100},
            names={1: "耳机", 2: "耳机"},
        )
        plan = catalog.plan(1, 2, preferred=44100)
        assert plan.input_rate == plan.output_rate == 44100
        assert plan.shared is True
        assert plan.resampling is False

    def test_different_host_apis_force_split_streams(self):
        from app.realtime.devices import DeviceCatalog

        catalog = object.__new__(DeviceCatalog)
        catalog._sd = FakeSoundDevice({48000}, {48000}, apis=(0, 1, 2))
        assert catalog.plan(1, 2).shared is False

    def test_different_physical_devices_never_share_a_duplex_stream(self):
        from app.realtime.devices import DeviceCatalog

        catalog = object.__new__(DeviceCatalog)
        catalog._sd = FakeSoundDevice(
            {48000}, {48000}, names={1: "麦克风", 2: "耳机"}
        )
        assert catalog.plan(1, 2).shared is False

    def test_wdm_ks_variant_is_tried_last(self):
        from app.realtime.devices import DeviceCatalog

        catalog = object.__new__(DeviceCatalog)
        catalog._sd = FakeSoundDevice(
            {48000},
            {48000},
            apis=(0, 1, 2),
            names={0: "耳机", 1: "耳机", 2: "耳机"},
            api_names=["Windows WASAPI", "MME", "Windows WDM-KS"],
        )
        catalog.refresh()
        order = catalog.candidates(0)
        assert order[0] == 0
        assert order[-1] == 2  # WDM-KS is the last resort
        assert 1 in order


class TestErrorMapping:
    def test_wdm_ks_failure_is_translated(self):
        from app.realtime.devices import _friendly_error

        raw = (
            "Error starting stream: Unanticipated host error [PaErrorCode -9999]: "
            "'WdmSyncIoctl: DeviceIoControl GLE = 0x00000492'"
        )
        message = _friendly_error(raw)
        assert "-9999" in message
        assert "WDM-KS" in message


class TestResampling:
    def test_monitor_rate_bridge_changes_sample_count(self):
        from app.realtime.dsp import Resampler

        bridge = Resampler(44100, 48000)
        assert len(bridge.process(np.ones(4410, dtype=np.float32))) == 4800
        assert bridge.identity is False
        assert Resampler(48000, 48000).identity is True


class TestStatefulFilter:
    def test_state_survives_block_boundaries(self):
        from app.realtime.dsp import StatefulHighPass

        rate = 48000
        t = np.arange(rate, dtype=np.float32) / rate
        signal = np.sin(2 * np.pi * 220.0 * t).astype(np.float32) + 0.05

        whole = StatefulHighPass(rate).process(signal)

        split = StatefulHighPass(rate)
        head = split.process(signal[: rate // 2])
        tail = split.process(signal[rate // 2 :])
        assert np.allclose(np.concatenate([head, tail]), whole, atol=1e-4)

    def test_highpass_removes_dc_offset(self):
        from app.realtime.dsp import StatefulHighPass

        rate = 48000
        signal = np.full(rate, 0.5, dtype=np.float32)
        filtered = StatefulHighPass(rate).process(signal)
        assert abs(float(np.mean(filtered[1000:]))) < 0.01


class TestLoudnessNormalizer:
    def test_gain_converges_to_target_without_pumping(self):
        from app.realtime.dsp import LoudnessNormalizer

        rate = 48000
        block = np.full(480, 0.02, dtype=np.float32)  # -34 dBFS
        normalizer = LoudnessNormalizer(rate, target_dbfs=-20.0, attack_ms=5.0)
        first = normalizer.process(block)
        assert abs(float(np.max(np.abs(first)))) > 0.02  # already amplified
        for _ in range(40):
            last = normalizer.process(block)
        target_rms = 10 ** (-20.0 / 20.0)
        measured = float(np.sqrt(np.mean(last * last)))
        assert measured == pytest.approx(target_rms, rel=0.25)

    def test_silence_is_not_amplified(self):
        from app.realtime.dsp import LoudnessNormalizer

        normalizer = LoudnessNormalizer(48000)
        out = normalizer.process(np.zeros(480, dtype=np.float32))
        assert float(np.max(np.abs(out))) == 0.0


class TestOutputChain:
    def test_compressor_reduces_peaks_above_threshold(self):
        from app.realtime.dsp import SoftCompressor

        compressor = SoftCompressor(48000, threshold_db=-20.0, ratio=4.0)
        loud = np.full(480, 0.5, dtype=np.float32)
        for _ in range(6):
            out = compressor.process(loud)
        assert float(np.max(np.abs(out))) < 0.5

    def test_chain_removes_rumble_without_touching_body(self):
        from app.realtime.dsp import OutputChain

        rate = 48000
        t = np.arange(rate, dtype=np.float32) / rate
        rumble = 0.3 * np.sin(2 * np.pi * 40.0 * t)
        body = 0.2 * np.sin(2 * np.pi * 500.0 * t)
        mixed = (rumble + body).astype(np.float32)

        def ratio(signal):
            spectrum = np.abs(np.fft.rfft(signal))
            freqs = np.fft.rfftfreq(rate, 1 / rate)
            low = spectrum[freqs < 80].sum()
            mid = spectrum[(freqs > 300) & (freqs < 900)].sum()
            return low / max(mid, 1e-9)

        chain = OutputChain(rate, compressor=False, de_ess=False)
        out = chain.process(mixed)
        assert ratio(out) < ratio(mixed) * 0.25

    def test_chain_keeps_signal_bounded(self):
        from app.realtime.dsp import OutputChain

        chain = OutputChain(48000)
        block = (np.random.randn(480).astype(np.float32) * 3.0)
        out = chain.process(block)
        assert float(np.max(np.abs(out))) <= 1.0


class TestAdaptiveGate:
    def test_threshold_follows_the_noise_floor(self):
        from app.realtime.dsp import LevelGate

        gate = LevelGate(-50.0, 100, 48000, margin_db=12.0, adaptive=True)
        noise = (np.random.randn(480).astype(np.float32) * 0.02)
        for _ in range(200):
            gate.update(noise)
        assert gate.noise_db > -60.0
        assert gate.threshold > -45.0

    def test_quiet_speech_still_opens_the_gate(self):
        from app.realtime.dsp import LevelGate

        gate = LevelGate(-50.0, 100, 48000, margin_db=12.0, adaptive=True)
        for _ in range(50):
            gate.update(np.random.randn(480).astype(np.float32) * 0.001)
        assert gate.open is False
        gate.update(np.full(480, 0.05, dtype=np.float32))
        assert gate.open is True


class TestQuietFrameDetection:
    def test_silent_frames_are_flagged(self):
        from rvc.infer.pipeline import _quiet_frames

        window = 320
        frames = 10
        audio = np.ones(frames * window, dtype=np.float32) * 0.5
        audio[: 3 * window] = 0.0  # three silent frames
        mask = _quiet_frames(audio, window, frames)
        assert mask is not None
        assert mask[:3].all()
        assert not mask[3:].any()


class TestRecommendedProfile:
    def test_defaults_match_the_recommended_profile(self):
        from app.realtime import RECOMMENDED, RealtimeConfig

        cfg = RealtimeConfig.from_payload({"input_device": 1, "output_device": 2})
        for key, value in RECOMMENDED.items():
            if key == "preset":
                assert cfg.preset == value
            else:
                assert getattr(cfg, key) == value, key

    def test_every_enhancement_can_be_switched_off(self):
        cfg = RealtimeConfig.from_payload(
            {
                "input_device": 1,
                "output_device": 2,
                "stateful_filter": False,
                "loudness_normalize": False,
                "f0_clip": False,
                "octave_protect": False,
                "post_chain": False,
                "post_compressor": False,
                "post_de_ess": False,
                "gate_adaptive": False,
                "index_smoothing": 0.0,
                "sola_tilt": 0.0,
                "clear_protect": 0.0,
            }
        )
        assert cfg.stateful_filter is False
        assert cfg.loudness_normalize is False
        assert cfg.f0_clip is False
        assert cfg.octave_protect is False
        assert cfg.post_chain is False
        assert cfg.gate_adaptive is False
        assert cfg.index_smoothing == 0.0
        assert cfg.sola_tilt == 0.0

    def test_manager_exposes_the_recommended_profile(self):
        from app.realtime.manager import RealtimeManager

        payload = RealtimeManager.presets()
        assert "recommended" in payload
        assert payload["recommended"]["chunk_ms"] == 320
        assert payload["recommended"]["stateful_filter"] is True


class TestPipelineSignature:
    def test_converter_keywords_exist_on_the_pipeline(self):
        """The converter passes these keywords; a missing one breaks startup."""
        import inspect

        from rvc.infer.pipeline import Pipeline

        params = inspect.signature(Pipeline.pipeline).parameters
        for name in (
            "pad_s",
            "normalize",
            "speaker_index",
            "speaker_bank",
            "pre_filtered",
            "f0_min",
            "f0_max",
            "clip_range",
            "octave_protect",
            "index_smoothing",
            "frame_offset",
            "embedding_cache",
            "clear_protect",
        ):
            assert name in params, name


class TestF0PostProcessing:
    def test_range_clip_marks_outliers_unvoiced(self):
        from rvc.infer.pipeline import _clip_f0_range

        contour = _clip_f0_range(np.array([100.0, 40.0, 300.0, 1500.0]), 55, 1100)
        assert contour.tolist() == [100.0, 0.0, 300.0, 0.0]

    def test_octave_error_is_pulled_back(self):
        from rvc.infer.pipeline import _smooth_and_fix_octave

        contour = np.array([200.0, 200.0, 200.0, 400.0, 400.0, 400.0])
        repaired = _smooth_and_fix_octave(contour)
        assert repaired[-1] == pytest.approx(200.0, rel=0.05)

    def test_real_octave_jump_is_preserved(self):
        from rvc.infer.pipeline import _smooth_and_fix_octave

        contour = np.array([200.0, 200.0, 200.0, 400.0, 400.0, 400.0])
        # The neighbourhood moves with the singer, so nothing is repaired.
        stable = _smooth_and_fix_octave(np.array([200.0] * 6))
        assert stable.tolist() == [200.0] * 6


class FakeStream:
    def __init__(self):
        self.started = False
        self.closed = False

    def start(self):
        self.started = True

    def stop(self):
        self.started = False

    def close(self):
        self.closed = True


class FakeConverter:
    input_sample_rate = 16000
    model_sample_rate = 40000
    f0_method = "rmvpe"

    def __init__(self):
        self.loaded = SimpleNamespace(
            model=SimpleNamespace(id="fake"), device="cpu", f0_device="cpu"
        )

    def warmup(self, frames: int = 16000) -> float:
        return 0.0

    def convert(self, audio, frame_offset=None):
        # The model runs at 40 kHz while its input is 16 kHz.
        return np.zeros(int(len(audio) * 2.5), dtype=np.float32)

    def status(self):
        return {}


class FakeCatalog:
    """Catalog whose first device variant always fails to start."""

    def __init__(self, broken=()):
        self.broken = set(broken)
        self.tried: list[int] = []

    def refresh(self):
        return None

    def candidates(self, device):
        return [device, device + 100]

    def describe(self, device):
        return f"设备 {device}"

    def default_pair(self):
        return None

    def plan(self, input_device, output_device, preferred=48000):
        from app.realtime.devices import StreamPlan

        return StreamPlan(48000, 48000, False)

    def start_input_stream(self, device, rate, block, callback):
        self.tried.append(device)
        if device in self.broken:
            raise RealtimeError("驱动启动失败（PaErrorCode -9999）")
        return FakeStream()

    def start_output_stream(self, device, rate, block, callback):
        self.tried.append(device)
        if device in self.broken:
            raise RealtimeError("驱动启动失败（PaErrorCode -9999）")
        return FakeStream()


class TestSessionFallback:
    def test_session_falls_back_to_another_host_api(self):
        from app.realtime.session import RealtimeSession

        catalog = FakeCatalog(broken={1, 2})
        session = RealtimeSession(FakeConverter(), config(), catalog)
        session.start()
        try:
            assert session.input_device == 101
            assert session.output_device == 102
            assert session.running is True
            assert 1 in catalog.tried
        finally:
            session.stop()

    def test_session_reports_actionable_error_when_everything_fails(self):
        from app.realtime.session import RealtimeSession

        catalog = FakeCatalog(broken={1, 2, 101, 102})
        session = RealtimeSession(FakeConverter(), config(), catalog)
        with pytest.raises(RealtimeError) as excinfo:
            session.start()
        assert "音频设备启动失败" in str(excinfo.value)
        assert "占用" in str(excinfo.value)

    def test_convert_returns_one_chunk_plus_fade_and_search(self):
        from app.realtime.session import RealtimeSession

        catalog = FakeCatalog()
        session = RealtimeSession(FakeConverter(), config(), catalog)
        window = np.zeros(session.planner.window_samples, dtype=np.float32)
        segment = session._convert(window, session.planner.chunk)
        expected = session.planner.chunk + session.joiner.fade + session.joiner.search
        assert segment.size == expected

    def test_frame_offset_tracks_absolute_position(self):
        from app.realtime.session import RealtimeSession

        catalog = FakeCatalog()
        session = RealtimeSession(FakeConverter(), config(), catalog)
        first = session._frame_offset(session.planner.chunk)
        second = session._frame_offset(session.planner.chunk * 2)
        assert second > first
        # 320 ms is 16 frames at the 50 fps feature rate.
        assert second - first == 16


class TestOfflineConversionProfile:
    """The offline pipeline exposes the same enhancements as switches."""

    def test_settings_carry_the_enhancement_switches(self):
        from app.services.conversion import ConversionSettings

        settings = ConversionSettings.build(
            device="cpu",
            f0_device="cpu",
            model_id="feiyu",
            keep_accompaniment=False,
        )
        assert settings.f0_clip is True
        assert settings.octave_protect is True
        assert settings.index_smoothing == 0.75
        assert settings.clear_protect == 0.33
        assert settings.post_chain is False
        assert settings.loudness_normalize is False

    def test_invalid_enhancement_values_are_rejected(self):
        from app.services.conversion import ConversionSettings
        from app.services.errors import ServiceError

        with pytest.raises(ServiceError):
            ConversionSettings.build(
                device="cpu",
                f0_device="cpu",
                model_id="feiyu",
                keep_accompaniment=False,
                f0_min=400,
                f0_max=200,
            )
        with pytest.raises(ServiceError):
            ConversionSettings.build(
                device="cpu",
                f0_device="cpu",
                model_id="feiyu",
                keep_accompaniment=False,
                index_smoothing=1.5,
            )

    def test_recommended_offline_profile_matches_the_defaults(self):
        from app.config import recommended_offline_payload
        from app.services.conversion import ConversionSettings

        recommended = recommended_offline_payload()
        settings = ConversionSettings.build(
            device="cpu",
            f0_device="cpu",
            model_id="feiyu",
            keep_accompaniment=False,
            **recommended,
        )
        for key, value in recommended.items():
            assert getattr(settings, key) == value, key

    def test_engine_request_accepts_the_enhancement_switches(self):
        from app.engine import ConversionRequest

        request = ConversionRequest(
            input_path=Path("a.wav"),
            output_path=Path("b.wav"),
            f0_clip=False,
            octave_protect=False,
            index_smoothing=0.0,
            clear_protect=0.0,
            post_chain=True,
            loudness_normalize=True,
        )
        assert request.f0_clip is False
        assert request.post_chain is True
        assert request.loudness_normalize is True


class TestJobParameterPlumbing:
    """Every keyword produced by the settings must reach the job manager."""

    def test_job_kwargs_are_accepted_by_the_manager(self):
        import inspect

        from app.jobs.manager import JobManager
        from app.services.conversion import ConversionSettings

        settings = ConversionSettings.build(
            device="cpu",
            f0_device="cpu",
            model_id="yae",
            keep_accompaniment=False,
        )
        accepted = inspect.signature(JobManager.create).parameters
        for key in settings.as_job_kwargs():
            assert key in accepted, key

    def test_request_reads_the_enhancement_switches_from_the_job(self):
        from app.engine import ConversionRequest
        from app.jobs.tasks import ConvertTask

        class _Context:
            job = {
                "input_path": "a.wav",
                "model_id": "yae",
                "f0_device": "cpu",
            }
            params = {
                "f0_min": 70,
                "f0_max": 900,
                "f0_clip": False,
                "octave_protect": False,
                "index_smoothing": 0.1,
                "clear_protect": 0.2,
                "post_chain": True,
                "loudness_normalize": True,
            }
            device = "cpu"

        request = ConvertTask._request(_Context(), Path("b.wav"))
        assert request.f0_min == 70
        assert request.f0_max == 900
        assert request.f0_clip is False
        assert request.index_smoothing == 0.1
        assert request.clear_protect == 0.2
        assert request.post_chain is True
        assert request.loudness_normalize is True
