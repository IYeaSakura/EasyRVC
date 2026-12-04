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


def _friendly_error(text: str) -> str:
    """Turn a multi-line PortAudio error into one actionable Chinese line."""
    message = str(text or "").strip()
    if not message:
        return "未知错误"
    if "-9999" in message or "WdmSyncIoctl" in message:
        return "驱动启动失败（PaErrorCode -9999：该设备的 WDM-KS 驱动不支持同步 IOCTL）"
    if "Invalid sample rate" in message:
        return "设备不支持该采样率"
    lowered = message.lower()
    if "unavailable" in lowered or "in use" in lowered or "exclusive" in lowered:
        return "设备被其它程序独占或不可用"
    if "Invalid device" in message or "invalid device" in lowered:
        return "设备索引无效"
    first = message.splitlines()[0].strip()
    return first[:200] if first else "未知错误"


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
        self._variants: dict[int, list[dict[str, Any]]] = {}
        self._names: dict[int, str] = {}
        self._hostapis: dict[int, str] = {}
        self._default_in: int | None = None
        self._default_out: int | None = None

    def snapshot(self) -> dict[str, Any]:
        sd = self._sd
        inputs: list[dict[str, Any]] = []
        outputs: list[dict[str, Any]] = []
        try:
            raw = sd.query_devices()
            default_in, default_out = sd.default.device
            self._names = {}
            self._hostapis = {}
            for index, device in enumerate(raw):
                entry = {
                    "index": index,
                    "name": device["name"],
                    "hostapi": sd.query_hostapis(device["hostapi"])["name"],
                    "default_samplerate": device["default_samplerate"],
                }
                self._names[index] = str(device["name"])
                self._hostapis[index] = str(entry["hostapi"])
                if device["max_input_channels"] > 0:
                    inputs.append({**entry, "channels": device["max_input_channels"]})
                if device["max_output_channels"] > 0:
                    outputs.append({**entry, "channels": device["max_output_channels"]})
            in_default = int(default_in) if default_in is not None else None
            out_default = int(default_out) if default_out is not None else None
            self._default_in = in_default
            self._default_out = out_default
            ui = _dedupe(inputs, in_default)
            uo = _dedupe(outputs, out_default)
            self._variants = {}
            for entry in ui + uo:
                self._variants[entry["index"]] = list(entry.get("variants") or [])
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
    def ensure_snapshot(self) -> None:
        """Refresh the cache so variant/name lookups are always available."""
        if not getattr(self, "_names", None):
            self.snapshot()

    def refresh(self) -> None:
        """Re-read the device table (host APIs may have changed)."""
        self.snapshot()

    def hostapi(self, device: int) -> int:
        try:
            return int(self._sd.query_device(device)["hostapi"])
        except Exception:
            return -1

    def hostapi_name(self, device: int) -> str:
        self.ensure_snapshot()
        return (getattr(self, "_hostapis", None) or {}).get(int(device), "")

    def describe(self, device: int) -> str:
        self.ensure_snapshot()
        names = getattr(self, "_names", None) or {}
        name = _friendly(names.get(int(device), f"设备 {device}"))
        api = self.hostapi_name(device)
        return f"{name} · {api}" if api else name

    def physical_key(self, device: int) -> str:
        """Identity of the physical device behind a PortAudio index."""
        self.ensure_snapshot()
        names = getattr(self, "_names", None) or {}
        name = names.get(int(device))
        if name is None:
            return f"index:{int(device)}"
        return _dedupe_key(name)

    def same_physical(self, first: int, second: int) -> bool:
        return self.physical_key(first) == self.physical_key(second)

    def default_pair(self) -> tuple[int, int] | None:
        """The system default input/output pair, if PortAudio reports one."""
        self.ensure_snapshot()
        default_in = getattr(self, "_default_in", None)
        default_out = getattr(self, "_default_out", None)
        if default_in is None or default_out is None:
            return None
        return int(default_in), int(default_out)

    def candidates(self, device: int) -> list[int]:
        """Host-API variants of one physical device, most reliable first.

        Windows exposes the same hardware through WASAPI / MME / DirectSound /
        WDM-KS. WDM-KS talks to the raw driver and often fails to start with
        ``PaErrorCode -9999`` (``WdmSyncIoctl: DeviceIoControl``), so it is
        only ever used as a last resort.
        """
        self.ensure_snapshot()
        variants = (getattr(self, "_variants", None) or {}).get(int(device)) or []
        ordered = sorted(
            variants,
            key=lambda item: (
                1 if "WDM-KS" in str(item.get("hostapi", "")) else 0,
                -_API_PRIORITY.get(str(item.get("hostapi", "")), 0),
                int(item.get("index", 0)),
            ),
        )
        indexes: list[int] = []
        for item in ordered:
            index = int(item["index"])
            if index not in indexes:
                indexes.append(index)
        if int(device) not in indexes:
            indexes.insert(0, int(device))
        return indexes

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
        common rate at all. Two independent physical devices must not share a
        duplex stream either: their clocks drift, so the timeline would slowly
        slip. In both cases we open independent streams and resample in the
        processing thread instead of failing to start.
        """
        input_rate = self.probe_rate(input_device, "input", preferred)
        output_rate = self.probe_rate(output_device, "output", preferred)
        in_api, out_api = self.hostapi(input_device), self.hostapi(output_device)
        shared = (
            input_rate == output_rate
            and in_api >= 0
            and in_api == out_api
            and self.same_physical(input_device, output_device)
        )
        return StreamPlan(input_rate, output_rate, shared)

    # ---------------------------------------------------------------- streams
    def _open(self, factory: Callable[[int], Any], label: str, block: int):
        """Open and start a stream, retrying with the driver default period.

        WDM-KS drivers frequently reject a user supplied block size, so the
        second attempt lets PortAudio pick the hardware period.
        """
        last = ""
        for candidate in (block, 0):
            stream = None
            try:
                stream = factory(candidate)
                stream.start()
                return stream
            except Exception as exc:
                last = str(exc)
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
        raise RealtimeError(f"{label}：{_friendly_error(last)}")

    def start_stream(
        self,
        input_device: int,
        output_device: int,
        sample_rate: int,
        block: int,
        callback: Callable[..., None],
    ):
        def factory(blocksize: int):
            return self._sd.Stream(
                device=(input_device, output_device),
                channels=(1, 1),
                samplerate=sample_rate,
                blocksize=blocksize,
                dtype="float32",
                callback=callback,
            )

        return self._open(factory, "打开音频设备失败", block)

    def start_input_stream(
        self, device: int, sample_rate: int, block: int, callback: Callable[..., None]
    ):
        def factory(blocksize: int):
            return self._sd.InputStream(
                device=device,
                channels=1,
                samplerate=sample_rate,
                blocksize=blocksize,
                dtype="float32",
                callback=callback,
            )

        return self._open(factory, "打开麦克风失败", block)

    def start_output_stream(
        self, device: int, sample_rate: int, block: int, callback: Callable[..., None]
    ):
        def factory(blocksize: int):
            return self._sd.OutputStream(
                device=device,
                channels=1,
                samplerate=sample_rate,
                blocksize=blocksize,
                dtype="float32",
                callback=callback,
            )

        return self._open(factory, "打开耳返输出失败", block)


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
