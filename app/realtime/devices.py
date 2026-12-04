"""Audio device discovery and duplex stream creation.

The only module that imports ``sounddevice``; everything above it talks to
plain dictionaries and a tiny ``open_stream`` factory.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from .config import RealtimeError


def _sounddevice():
    try:
        import sounddevice as sd  # type: ignore
    except Exception as exc:  # pragma: no cover - depends on the host
        raise RealtimeError("sounddevice 未安装，无法使用实时变声") from exc
    return sd


class DeviceCatalog:
    """Read-only view over PortAudio devices."""

    def __init__(self) -> None:
        self._sd = _sounddevice()

    def snapshot(self) -> dict[str, Any]:
        sd = self._sd
        inputs: list[dict[str, Any]] = []
        outputs: list[dict[str, Any]] = []
        try:
            raw = sd.query_devices()
            default_in, default_out = sd.default.device
            for index, device in enumerate(raw):
                entry = {
                    "index": index,
                    "name": device["name"],
                    "hostapi": sd.query_hostapis(device["hostapi"])["name"],
                    "default_samplerate": device["default_samplerate"],
                }
                if device["max_input_channels"] > 0:
                    inputs.append({**entry, "channels": device["max_input_channels"]})
                if device["max_output_channels"] > 0:
                    outputs.append({**entry, "channels": device["max_output_channels"]})
            return {
                "available": True,
                "inputs": inputs,
                "outputs": outputs,
                "default_input": int(default_in) if default_in is not None else None,
                "default_output": int(default_out) if default_out is not None else None,
            }
        except Exception as exc:  # pragma: no cover - depends on the host
            return {"available": False, "inputs": [], "outputs": [], "error": str(exc)}

    def pick_rate(self, input_device: int, output_device: int) -> int:
        """First sample rate both ends accept, preferring 48 kHz."""
        sd = self._sd
        for rate in (48000, 44100, 32000):
            try:
                sd.check_input_settings(
                    device=input_device, channels=1, samplerate=rate, dtype="float32"
                )
                sd.check_output_settings(
                    device=output_device, channels=1, samplerate=rate, dtype="float32"
                )
                return rate
            except Exception:
                continue
        raise RealtimeError("麦克风与耳返设备没有共同支持的采样率（48k / 44.1k / 32k）")

    def open_stream(
        self,
        input_device: int,
        output_device: int,
        sample_rate: int,
        block: int,
        callback,
    ):
        try:
            stream = self._sd.Stream(
                device=(input_device, output_device),
                channels=(1, 1),
                samplerate=sample_rate,
                blocksize=block,
                dtype="float32",
                callback=callback,
            )
        except Exception as exc:
            raise RealtimeError(f"打开音频设备失败：{exc}") from exc
        return stream


def silent(frames: int) -> np.ndarray:
    return np.zeros(max(0, int(frames)), dtype=np.float32)
