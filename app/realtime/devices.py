"""Audio device discovery and duplex stream creation.

The only module that imports ``sounddevice``; everything above it talks to
plain dictionaries and a tiny ``open_stream`` factory.
"""

from __future__ import annotations

import re
from typing import Any

import numpy as np

from .config import RealtimeError


def _sounddevice():
    try:
        import sounddevice as sd  # type: ignore
    except Exception as exc:  # pragma: no cover - depends on the host
        raise RealtimeError("sounddevice 未安装，无法使用实时变声") from exc
    return sd


# Windows exposes the same physical device once per audio API. WASAPI is the
# low-latency choice, MME the compatible fallback; DirectSound is deprecated
# and WDM-KS names are usually raw driver strings that mean nothing to users.
_API_PRIORITY = {
    "Windows WASAPI": 4,
    "WASAPI": 4,
    "MME": 3,
    "Windows MME": 3,
    "DirectSound": 2,
    "Windows DirectSound": 2,
    "WDM-KS": 1,
    "Windows WDM-KS": 1,
    "Core Audio": 4,
    "ALSA": 4,
    "PulseAudio": 3,
    "JACK": 2,
    "OSS": 1,
}


def _dedupe_key(name: str) -> str:
    """Collapse 'Headset (X)' / 'Headset (driver...X)' into one physical device."""
    text = str(name or "")
    # Repeatedly drop innermost parentheses so nested driver descriptions such
    # as '耳机 (@System32\...;(WH-1000XM6))' collapse to the same key.
    previous = None
    while previous != text:
        previous = text
        text = re.sub(r"\([^()]*\)", "", text)
    # PortAudio truncates some names mid-parenthesis ("... (ASUS").
    text = re.sub(r"\([^)]*$", "", text)
    text = re.sub(r"\s+", " ", text).strip().lower()
    return text or str(name or "").lower()


def _friendly(name: str) -> str:
    text = str(name or "").strip()
    if len(text) <= 64:
        return text
    # WDM-KS can return a 150-character driver path; keep the tail instead.
    return text[-48:].lstrip(" ;((").rstrip(" )") or text[:48]


def _dedupe(entries: list[dict[str, Any]], default_index: int | None) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        groups.setdefault(_dedupe_key(entry["name"]), []).append(entry)
    result: list[dict[str, Any]] = []
    for group in groups.values():
        group.sort(
            key=lambda item: (
                _API_PRIORITY.get(item["hostapi"], 0),
                item["index"] == default_index,
                -item["index"],
            ),
            reverse=True,
        )
        chosen = dict(group[0])
        chosen["name"] = _friendly(chosen["name"])
        chosen["variants"] = [
            {"index": item["index"], "hostapi": item["hostapi"]} for item in group
        ]
        chosen["variant_count"] = len(group)
        result.append(chosen)
    result.sort(key=lambda item: (item["name"].lower(), item["index"]))
    return result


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
            in_default = int(default_in) if default_in is not None else None
            out_default = int(default_out) if default_out is not None else None
            ui = _dedupe(inputs, in_default)
            uo = _dedupe(outputs, out_default)
            return {
                "available": True,
                "inputs": ui,
                "outputs": uo,
                "raw_input_count": len(inputs),
                "raw_output_count": len(outputs),
                "default_input": in_default,
                "default_output": out_default,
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
