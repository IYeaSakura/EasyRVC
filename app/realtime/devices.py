"""Audio device discovery, rate planning and stream creation.

The only module that imports ``sounddevice``; everything above it talks to
plain dictionaries and a few small stream factories.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

import numpy as np

from .config import RealtimeError, SAMPLE_RATES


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

    # --------------------------------------------------------------- planning
    def hostapi(self, device: int) -> int:
        try:
            return int(self._sd.query_device(device)["hostapi"])
        except Exception:
            return -1

    def probe_rate(self, device: int, direction: str, preferred: int = 48000) -> int:
        """First rate one device accepts; input and output are probed separately."""
        sd = self._sd
        check = (
            sd.check_input_settings if direction == "input" else sd.check_output_settings
        )
        candidates = [int(preferred)]
        candidates += [rate for rate in SAMPLE_RATES if rate not in candidates]
        candidates += [rate for rate in (96000, 22050, 16000) if rate not in candidates]
        for rate in candidates:
            try:
                check(device=device, channels=1, samplerate=rate, dtype="float32")
                return rate
            except Exception:
                continue
        label = "麦克风" if direction == "input" else "耳返"
        raise RealtimeError(
            f"{label}设备不支持常见采样率（48k / 44.1k / 32k / 22.05k / 16k）"
        )

    def plan(self, input_device: int, output_device: int, preferred: int = 48000) -> "StreamPlan":
        """Decide whether one duplex stream is possible, or two streams are needed.

        PortAudio cannot combine devices from different host APIs in one full
        duplex stream, and a mic on 44.1 kHz with a headset on 48 kHz has no
        common rate at all. In both cases we open independent streams and
        resample in the processing thread instead of failing to start.
        """
        input_rate = self.probe_rate(input_device, "input", preferred)
        output_rate = self.probe_rate(output_device, "output", preferred)
        in_api, out_api = self.hostapi(input_device), self.hostapi(output_device)
        shared = (
            input_rate == output_rate
            and in_api >= 0
            and in_api == out_api
        )
        return StreamPlan(input_rate, output_rate, shared)

    # ---------------------------------------------------------------- streams
    def open_stream(
        self,
        input_device: int,
        output_device: int,
        sample_rate: int,
        block: int,
        callback: Callable[..., None],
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

    def open_input_stream(
        self, device: int, sample_rate: int, block: int, callback: Callable[..., None]
    ):
        try:
            return self._sd.InputStream(
                device=device,
                channels=1,
                samplerate=sample_rate,
                blocksize=block,
                dtype="float32",
                callback=callback,
            )
        except Exception as exc:
            raise RealtimeError(f"打开麦克风失败：{exc}") from exc

    def open_output_stream(
        self, device: int, sample_rate: int, block: int, callback: Callable[..., None]
    ):
        try:
            return self._sd.OutputStream(
                device=device,
                channels=1,
                samplerate=sample_rate,
                blocksize=block,
                dtype="float32",
                callback=callback,
            )
        except Exception as exc:
            raise RealtimeError(f"打开耳返输出失败：{exc}") from exc


@dataclass(frozen=True)
class StreamPlan:
    """How the two endpoints will be wired for one session."""

    input_rate: int
    output_rate: int
    shared: bool

    @property
    def resampling(self) -> bool:
        return self.input_rate != self.output_rate


def silent(frames: int) -> np.ndarray:
    return np.zeros(max(0, int(frames)), dtype=np.float32)
