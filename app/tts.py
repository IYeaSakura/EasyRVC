"""Text-to-speech front-end for EasyRVC.

The TTS stage produces a clean base voice, then the normal RVC engine turns it
into the Feiyu timbre. Edge TTS is used when available (natural prosody);
Windows SAPI is the fully offline fallback. The GPU/CPU choice applies to the
RVC timbre-conversion stage.
"""

from __future__ import annotations

import asyncio
import base64
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from . import audio as audio_io

MAX_TEXT = 1200

EDGE_VOICES = [
    {"id": "zh-CN-XiaoxiaoNeural", "name": "晓晓 · 温柔女声", "language": "zh-CN"},
    {"id": "zh-CN-XiaoyiNeural", "name": "晓伊 · 活泼女声", "language": "zh-CN"},
    {"id": "zh-CN-YunxiNeural", "name": "云希 · 青年男声", "language": "zh-CN"},
    {"id": "zh-CN-YunjianNeural", "name": "云健 · 沉稳男声", "language": "zh-CN"},
    {"id": "en-US-AriaNeural", "name": "Aria · English", "language": "en-US"},
]

SAPI_VOICES = [
    {"id": "Microsoft Huihui Desktop", "name": "Huihui · 中文女声", "language": "zh-CN"},
    {"id": "Microsoft Zira Desktop", "name": "Zira · English", "language": "en-US"},
]


class TTSError(RuntimeError):
    pass


def _edge_available() -> bool:
    try:
        import edge_tts  # noqa: F401

        return True
    except Exception:
        return False


def _sapi_available() -> bool:
    return os.name == "nt"


def status() -> dict[str, Any]:
    return {
        "edge": _edge_available(),
        "sapi": _sapi_available(),
        "voices": EDGE_VOICES if _edge_available() else SAPI_VOICES,
        "default_engine": "edge" if _edge_available() else "sapi",
    }


def voices() -> dict[str, Any]:
    return status()


def _synthesize_edge(text: str, voice: str, mp3_path: Path) -> None:
    try:
        import edge_tts
    except Exception as exc:
        raise TTSError("edge-tts 未安装") from exc

    async def run() -> None:
        communicate = edge_tts.Communicate(text, voice)
        await communicate.save(str(mp3_path))

    try:
        asyncio.run(run())
    except Exception as exc:
        raise TTSError(f"Edge TTS 失败: {exc}") from exc


def _synthesize_sapi(text: str, voice: str, wav_path: Path) -> None:
    if not _sapi_available():
        raise TTSError("SAPI 仅支持 Windows")
    encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
    target = str(wav_path).replace("'", "''")
    selected = (voice or "Microsoft Huihui Desktop").replace("'", "''")
    script = f"""
$ErrorActionPreference = 'Stop'
$text = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded}'))
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {{ $s.SelectVoice('{selected}') }} catch {{ }}
$s.Rate = 0
$s.SetOutputToWaveFile('{target}')
$s.Speak($text)
$s.Dispose()
"""
    result = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    if result.returncode != 0:
        raise TTSError(result.stderr.strip()[-400:] or "SAPI 合成失败")


def synthesize(
    text: str,
    out_wav: Path,
    engine: str = "auto",
    voice: str = "",
) -> dict[str, Any]:
    text = (text or "").strip()
    if not text:
        raise TTSError("文本不能为空")
    if len(text) > MAX_TEXT:
        raise TTSError(f"文本过长（最多 {MAX_TEXT} 字）")
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    engine = engine if engine in ("auto", "edge", "sapi") else "auto"
    errors: list[str] = []

    if engine in ("auto", "edge") and _edge_available():
        mp3 = out_wav.with_suffix(".mp3")
        try:
            _synthesize_edge(text, voice or "zh-CN-XiaoxiaoNeural", mp3)
            audio = audio_io.decode_audio(mp3, target_sr=16000)
            audio_io.write_wav(out_wav, audio, 16000)
            mp3.unlink(missing_ok=True)
            return {
                "engine": "edge",
                "voice": voice or "zh-CN-XiaoxiaoNeural",
                "seconds": round(time.perf_counter() - started, 3),
            }
        except Exception as exc:
            errors.append(str(exc))
            mp3.unlink(missing_ok=True)

    if engine in ("auto", "sapi") and _sapi_available():
        wav = out_wav.with_suffix(".sapi.wav")
        try:
            _synthesize_sapi(text, voice or "Microsoft Huihui Desktop", wav)
            audio = audio_io.decode_audio(wav, target_sr=16000)
            audio_io.write_wav(out_wav, audio, 16000)
            wav.unlink(missing_ok=True)
            return {
                "engine": "sapi",
                "voice": voice or "Microsoft Huihui Desktop",
                "seconds": round(time.perf_counter() - started, 3),
            }
        except Exception as exc:
            errors.append(str(exc))
            wav.unlink(missing_ok=True)

    raise TTSError("TTS 失败：" + " | ".join(errors or ["没有可用的 TTS 引擎"]))
