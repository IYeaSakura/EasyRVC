"""Pure unit tests for the streaming voice changer (no GPU / microphone)."""

from __future__ import annotations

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
            config(f0_method="fcpe")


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

    def convert(self, audio):
        return np.zeros(len(audio), dtype=np.float32)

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
