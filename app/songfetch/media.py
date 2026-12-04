"""ffmpeg: turn a downloaded song or MV into a 44.1 kHz stereo WAV."""

from __future__ import annotations

import subprocess
from pathlib import Path

from ..audio import AudioError, probe_audio
from .base import SongError
from .http import require_ffmpeg


def extract_audio(
    source: Path,
    target: Path,
    *,
    start: float = 0.0,
    duration: float = 0.0,
    timeout: float = 600.0,
) -> dict:
    """Decode *source* (any container) to a 44.1 kHz stereo 16-bit WAV.

    ``start``/``duration`` cut a reference clip; ``-ss`` sits before ``-i`` so
    ffmpeg seeks instead of decoding everything up to the cut point.
    """
    ffmpeg = require_ffmpeg()
    command = [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y"]
    if start > 0:
        command += ["-ss", f"{start:.3f}"]
    command += ["-i", str(source), "-vn"]
    if duration > 0:
        command += ["-t", f"{duration:.3f}"]
    command += ["-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le", str(target)]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired as exc:
        raise SongError("音频转码超时，请换一个较短的视频") from exc
    if result.returncode != 0:
        message = (result.stderr or "").strip().splitlines()
        raise SongError(
            "ffmpeg 转码失败：" + (message[-1][:300] if message else "未知错误")
        )
    if not target.is_file() or target.stat().st_size < 1024:
        raise SongError("ffmpeg 没有产生有效音频，源文件可能不包含音轨")
    try:
        info = probe_audio(target)
    except AudioError as exc:
        raise SongError(f"转码结果无法读取：{exc}") from exc
    return {
        "duration": round(float(info.duration), 3),
        "sample_rate": int(info.sample_rate),
        "channels": int(info.channels),
        "size_bytes": target.stat().st_size,
    }


def encode_mp3(wav: Path, mp3: Path, bitrate: int = 192) -> Path | None:
    """Best-effort MP3 next to the WAV; the WAV is the real deliverable."""
    from ..audio import encode_mp3 as _encode

    try:
        return _encode(wav, mp3, bitrate=bitrate)
    except Exception:
        return None


def tool_status() -> dict:
    from ..audio import ffmpeg_executable

    binary = ffmpeg_executable()
    return {"ready": binary is not None, "path": str(binary) if binary else ""}


__all__ = ["extract_audio", "encode_mp3", "tool_status"]