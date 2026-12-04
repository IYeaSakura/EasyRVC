"""Audio decoding, writing and lightweight analysis helpers.

The app deliberately keeps decoding outside the model graph. miniaudio covers
WAV/MP3/FLAC/OGG without a system FFmpeg install; a working ffmpeg binary is
used as a fallback when available.
"""

from __future__ import annotations

import math
import shutil
import subprocess
import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import numpy as np


class AudioError(RuntimeError):
    pass


@dataclass
class AudioInfo:
    duration: float
    sample_rate: int
    channels: int
    frames: int
    size_bytes: int
    codec: str = ""


def _miniaudio():
    try:
        import miniaudio  # type: ignore

        return miniaudio
    except Exception:
        return None


def _ffmpeg_candidates() -> Iterable[Path]:
    env = __import__("os").environ.get("EASYRVC_FFMPEG")
    if env:
        yield Path(env)
    root = Path(__file__).resolve().parent.parent
    yield root / "bin" / "ffmpeg.exe"
    which = shutil.which("ffmpeg")
    if which:
        yield Path(which)
    for candidate in (
        Path(r"C:\Program Files (x86)\FormatFactory\ffmpeg.exe"),
        Path(r"C:\Users\Yae_S\AppData\Roaming\bilibili\ffmpeg\ffmpeg.exe"),
    ):
        yield candidate


def ffmpeg_executable() -> Path | None:
    """Return a *working* ffmpeg, not just a file with the right name."""
    for candidate in _ffmpeg_candidates():
        if not candidate.is_file():
            continue
        try:
            result = subprocess.run(
                [str(candidate), "-version"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=8,
            )
            if result.returncode == 0:
                return candidate
        except Exception:
            continue
    return None


def _decode_miniaudio(path: Path, target_sr: int, channels: int = 1) -> np.ndarray:
    miniaudio = _miniaudio()
    if miniaudio is None:
        raise AudioError("miniaudio 未安装")
    decoded = miniaudio.decode_file(
        str(path),
        output_format=miniaudio.SampleFormat.SIGNED16,
        nchannels=int(channels),
        sample_rate=int(target_sr),
    )
    samples = np.asarray(decoded.samples, dtype=np.int16)
    if samples.size == 0:
        raise AudioError("音频没有可解码的采样")
    audio = samples.astype(np.float32) / 32768.0
    if channels == 2:
        return audio.reshape(-1, 2)
    return audio.reshape(-1)


def _decode_ffmpeg(path: Path, target_sr: int, channels: int = 1) -> np.ndarray:
    ffmpeg = ffmpeg_executable()
    if ffmpeg is None:
        raise AudioError("没有可用的音频解码器（miniaudio/ffmpeg）")
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        cmd = [
            str(ffmpeg),
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(path),
            "-vn",
            "-ac",
            str(int(channels)),
            "-ar",
            str(int(target_sr)),
            "-c:a",
            "pcm_s16le",
            str(tmp_path),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if result.returncode != 0:
            raise AudioError(result.stderr.strip()[-400:] or "ffmpeg 解码失败")
        frames, file_channels = _read_wav_frames(tmp_path)
        if channels == 2:
            if file_channels == 1:
                frames = np.column_stack([frames, frames])
            return frames
        return frames.mean(axis=1) if frames.ndim > 1 else frames.reshape(-1)
    finally:
        tmp_path.unlink(missing_ok=True)


def decode_audio(path: str | Path, target_sr: int = 16000) -> np.ndarray:
    """Decode any supported upload to mono float32 at ``target_sr``."""
    path = Path(path)
    if not path.is_file():
        raise AudioError(f"文件不存在: {path}")
    errors: list[str] = []
    for decoder in (_decode_miniaudio, _decode_ffmpeg):
        try:
            audio = decoder(path, target_sr)
            if audio.size:
                return np.nan_to_num(audio, nan=0.0, posinf=0.0, neginf=0.0).astype(
                    np.float32
                )
        except Exception as exc:
            errors.append(f"{decoder.__name__}: {exc}")
    if path.suffix.lower() == ".wav":
        try:
            return read_wav(path).reshape(-1)
        except Exception as exc:
            errors.append(f"wave: {exc}")
    raise AudioError("无法解码音频：" + " | ".join(errors))


def decode_stereo(path: str | Path, target_sr: int = 44100) -> np.ndarray:
    """Decode any supported input to float32 stereo (samples, 2)."""
    path = Path(path)
    if not path.is_file():
        raise AudioError(f"文件不存在: {path}")
    errors: list[str] = []
    try:
        audio = _decode_miniaudio(path, target_sr, channels=2)
        if audio.size:
            return np.nan_to_num(audio, nan=0.0, posinf=0.0, neginf=0.0).astype(
                np.float32
            )
    except Exception as exc:
        errors.append(f"miniaudio: {exc}")
    try:
        audio = _decode_ffmpeg(path, target_sr, channels=2)
        if audio.size:
            return np.nan_to_num(audio, nan=0.0, posinf=0.0, neginf=0.0).astype(
                np.float32
            )
        errors.append("ffmpeg: 没有可解码的采样")
    except Exception as exc:
        errors.append(f"ffmpeg: {exc}")
    raise AudioError("无法解码为立体声：" + " | ".join(errors))


def write_wav_stereo(path: str | Path, audio: np.ndarray, sample_rate: int) -> None:
    """Write interleaved stereo 16-bit PCM WAV."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    audio = np.asarray(audio, dtype=np.float32)
    if audio.ndim == 1:
        audio = np.column_stack([audio, audio])
    audio = np.nan_to_num(audio, nan=0.0, posinf=0.0, neginf=0.0)
    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    if peak > 0.999:
        audio = audio * (0.999 / peak)
    pcm = np.clip(audio * 32767.0, -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(int(sample_rate))
        handle.writeframes(pcm.tobytes())


def _read_wav_frames(path: str | Path) -> tuple[np.ndarray, int]:
    """Read a PCM WAV as float32 frames, keeping the channel layout.

    Returns ``(samples, channels)`` where samples is 1-D for mono and
    ``(frames, channels)`` for multi-channel audio.
    """
    with wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        frames = handle.getnframes()
        raw = handle.readframes(frames)
    if width == 2:
        data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif width == 1:
        data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif width == 3:
        buf = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
        values = (
            buf[:, 0].astype(np.int32)
            | (buf[:, 1].astype(np.int32) << 8)
            | (buf[:, 2].astype(np.int32) << 16)
        )
        values = np.where(values & 0x800000, values - 0x1000000, values)
        data = values.astype(np.float32) / 8388608.0
    elif width == 4:
        data = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise AudioError(f"不支持的 WAV 位深: {width * 8} bit")
    if channels > 1:
        data = data.reshape(-1, channels)
    return data.astype(np.float32), channels


def read_wav(path: str | Path) -> np.ndarray:
    data, channels = _read_wav_frames(path)
    if channels > 1:
        data = data.mean(axis=1)
    return data.reshape(-1).astype(np.float32)


def read_wav_stereo(path: str | Path) -> np.ndarray:
    """Read a WAV as ``(frames, 2)`` float32, duplicating mono input."""
    data, channels = _read_wav_frames(path)
    if channels == 1:
        mono = data.reshape(-1)
        return np.column_stack([mono, mono]).astype(np.float32)
    if channels > 2:
        data = data[:, :2]
    return data.astype(np.float32)


def write_wav(path: str | Path, audio: np.ndarray, sample_rate: int) -> None:
    """Write mono 16-bit PCM WAV using only the standard library."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    audio = np.asarray(audio, dtype=np.float32).reshape(-1)
    audio = np.nan_to_num(audio, nan=0.0, posinf=0.0, neginf=0.0)
    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    if peak > 0.999:
        audio = audio * (0.999 / peak)
    pcm = np.clip(audio * 32767.0, -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(int(sample_rate))
        handle.writeframes(pcm.tobytes())


def encode_mp3(wav_path: str | Path, mp3_path: str | Path, bitrate: int = 192) -> Path:
    """Encode WAV to MP3 with lameenc (small, bundled via pip)."""
    try:
        import lameenc  # type: ignore
    except Exception as exc:
        raise AudioError("lameenc 未安装，无法导出 MP3") from exc
    with wave.open(str(wav_path), "rb") as handle:
        sample_rate = handle.getframerate()
        channels = handle.getnchannels()
    if channels == 2:
        audio = read_wav_stereo(wav_path)
    else:
        audio = read_wav(wav_path)
    encoder = lameenc.Encoder()
    encoder.set_in_sample_rate(int(sample_rate))
    encoder.set_channels(2 if channels == 2 else 1)
    encoder.set_bit_rate(int(bitrate))
    encoder.set_quality(2)
    pcm = np.clip(audio * 32767.0, -32768, 32767).astype("<i2").tobytes()
    data = encoder.encode(pcm) + encoder.flush()
    mp3_path = Path(mp3_path)
    mp3_path.parent.mkdir(parents=True, exist_ok=True)
    mp3_path.write_bytes(data)
    return mp3_path


def probe_audio(path: str | Path, target_sr: int = 16000) -> AudioInfo:
    path = Path(path)
    size = path.stat().st_size
    miniaudio = _miniaudio()
    if miniaudio is not None:
        try:
            info = miniaudio.get_file_info(str(path))
            duration = float(info.duration)
            return AudioInfo(
                duration=duration,
                sample_rate=int(info.sample_rate),
                channels=int(info.nchannels),
                frames=int(duration * info.sample_rate),
                size_bytes=size,
                codec=path.suffix.lstrip(".").upper(),
            )
        except Exception:
            pass
    audio = decode_audio(path, target_sr=target_sr)
    return AudioInfo(
        duration=len(audio) / float(target_sr),
        sample_rate=target_sr,
        channels=1,
        frames=len(audio),
        size_bytes=size,
        codec=path.suffix.lstrip(".").upper(),
    )


def normalize_peak(audio: np.ndarray, target: float = 0.95) -> np.ndarray:
    audio = np.asarray(audio, dtype=np.float32)
    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    if peak > target:
        audio = audio * (target / peak)
    return audio


def waveform_peaks(audio: np.ndarray, buckets: int = 640) -> list[float]:
    """Return normalized absolute peaks for a compact SVG/canvas waveform."""
    audio = np.asarray(audio, dtype=np.float32)
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    audio = audio.reshape(-1)
    audio = np.nan_to_num(audio, nan=0.0, posinf=0.0, neginf=0.0)
    if audio.size == 0:
        return [0.0] * buckets
    buckets = max(16, min(2000, int(buckets)))
    chunk = max(1, math.ceil(audio.size / buckets))
    padded = np.pad(audio, (0, chunk * buckets - audio.size), mode="constant")
    frames = padded.reshape(buckets, chunk)
    peaks = np.max(np.abs(frames), axis=1)
    top = float(np.max(peaks)) or 1.0
    return [round(float(x / top), 4) for x in peaks]


def rms_db(audio: np.ndarray) -> float:
    audio = np.asarray(audio, dtype=np.float32)
    if audio.size == 0:
        return -120.0
    rms = float(np.sqrt(np.mean(np.square(audio)) + 1e-12))
    return round(20.0 * math.log10(max(rms, 1e-6)), 2)
