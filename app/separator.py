"""Vocal/accompaniment separation via Demucs, then vocal + BGM remix.

This mirrors the standard RVC cover pipeline used by RVC WebUI / UVR / MSST:

    song -> Demucs separation -> vocals + accompaniment
         -> RVC voice conversion on vocals
         -> resample/align -> mix with accompaniment -> stereo result

Demucs runs in a subprocess so its CUDA memory is released before the RVC
model is loaded. This matters on 6 GB laptop GPUs.
"""

from __future__ import annotations

import math
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from . import audio as audio_io
from .logging_setup import LOGGER

ProgressFn = Callable[[float, str], None]
CancelFn = Callable[[], bool]

MODEL_NAME = "htdemucs"
MODEL_FILE = "955717e8-8726e21a.th"
MODEL_URL = "https://dl.fbaipublicfiles.com/demucs/hybrid_transformer/955717e8-8726e21a.th"


class SeparationError(RuntimeError):
    pass


@dataclass
class SeparationResult:
    vocals: np.ndarray
    instrumental: np.ndarray
    sample_rate: int
    seconds: float
    elapsed: float


def _checkpoint_path() -> Path:
    try:
        import torch

        return Path(torch.hub.get_dir()) / "checkpoints" / MODEL_FILE
    except Exception:
        return Path.home() / ".cache" / "torch" / "hub" / "checkpoints" / MODEL_FILE


def status() -> dict:
    try:
        import demucs  # noqa: F401

        installed = True
    except Exception:
        installed = False
    checkpoint = _checkpoint_path()
    ready = bool(installed and checkpoint.is_file() and checkpoint.stat().st_size > 80_000_000)
    return {
        "installed": installed,
        "model": MODEL_NAME,
        "checkpoint": str(checkpoint),
        "model_ready": checkpoint.is_file(),
        "ready": ready,
    }


def _run_demucs(
    source_wav: Path,
    out_dir: Path,
    device: str,
    progress: ProgressFn | None,
    cancel: CancelFn | None,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable,
        "-m",
        "demucs.separate",
        "-n",
        MODEL_NAME,
        "--two-stems=vocals",
        "-d",
        "cuda" if device.startswith("cuda") else "cpu",
        "-o",
        str(out_dir),
        str(source_wav),
    ]
    creationflags = 0
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    env = os.environ.copy()
    # Demucs 4.1 asks Hugging Face for its YAML metadata even when the
    # checkpoint is cached. Offline mode avoids multi-minute retry stalls.
    env.setdefault("HF_HUB_OFFLINE", "1")
    env.setdefault("TRANSFORMERS_OFFLINE", "1")
    env.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    LOGGER.debug("demucs command=%s", " ".join(command))
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        creationflags=creationflags,
        env=env,
    )
    assert process.stdout is not None
    last_update = 0.0
    try:
        for line in process.stdout:
            if cancel is not None and cancel():
                process.terminate()
                try:
                    process.wait(timeout=5)
                except Exception:
                    process.kill()
                raise SeparationError("任务已取消")
            clean = line.strip().replace("\r", " ")
            if not clean:
                continue
            # Demucs prints "Separating track ..." and a percentage progress bar.
            percent = None
            if "%" in clean:
                for token in clean.replace("|", " ").split():
                    if token.endswith("%"):
                        try:
                            percent = float(token[:-1])
                        except ValueError:
                            pass
            now = time.monotonic()
            if progress and (percent is not None or now - last_update > 2.0):
                fraction = 0.12 + 0.30 * (percent / 100.0 if percent is not None else 0.0)
                progress(min(0.42, fraction), "Demucs 分离人声 / 伴奏…")
                last_update = now
        returncode = process.wait()
    finally:
        process.stdout.close()
    if returncode != 0:
        raise SeparationError(f"Demucs 退出码 {returncode}")
    candidates = list(out_dir.glob(f"{MODEL_NAME}/*/vocals.wav"))
    if not candidates:
        raise SeparationError("Demucs 没有生成 vocals.wav")
    return candidates[0]


def separate(
    input_path: Path,
    work_dir: Path,
    device: str = "cuda",
    progress: ProgressFn | None = None,
    cancel: CancelFn | None = None,
) -> SeparationResult:
    """Separate a song into vocals and accompaniment using Demucs htdemucs."""
    if not status()["ready"]:
        raise SeparationError(
            "Demucs 未安装或 htdemucs 权重未下载。运行 "
            "scripts/download_models.py --separator，或 pip install demucs。"
        )
    started = time.perf_counter()
    work_dir.mkdir(parents=True, exist_ok=True)
    source = work_dir / "source-44k.wav"
    try:
        song = audio_io.decode_stereo(input_path, target_sr=44100)
        audio_io.write_wav_stereo(source, song, 44100)
    except Exception as exc:
        raise SeparationError(f"无法准备分离输入: {exc}") from exc

    if progress:
        progress(0.10, "Demucs 正在分离人声与伴奏…")
    if cancel is not None and cancel():
        raise SeparationError("任务已取消")

    try:
        vocals_path = _run_demucs(source, work_dir, device, progress, cancel)
    except SeparationError:
        raise
    except Exception as exc:
        raise SeparationError(f"Demucs 分离失败: {exc}") from exc

    stem_dir = vocals_path.parent
    accompaniment_path = stem_dir / "no_vocals.wav"
    if not accompaniment_path.is_file():
        raise SeparationError("Demucs 没有生成 no_vocals.wav")

    vocals = audio_io.decode_stereo(vocals_path, target_sr=44100)
    instrumental = audio_io.decode_stereo(accompaniment_path, target_sr=44100)
    elapsed = time.perf_counter() - started
    return SeparationResult(
        vocals=vocals,
        instrumental=instrumental,
        sample_rate=44100,
        seconds=len(instrumental) / 44100.0,
        elapsed=round(elapsed, 3),
    )


def mix(
    converted_vocal_path: Path,
    instrumental: np.ndarray,
    output_path: Path,
    vocal_sr: int = 40000,
    sample_rate: int = 44100,
    vocal_gain_db: float = 0.0,
    accompaniment_gain_db: float = 0.0,
) -> tuple[np.ndarray, float]:
    """Resample the RVC vocal to 44.1k, align it, and mix with the accompaniment."""
    from scipy.signal import resample_poly

    vocal = audio_io.decode_audio(converted_vocal_path, target_sr=int(vocal_sr))
    vocal = np.asarray(vocal, dtype=np.float32).reshape(-1)
    if sample_rate != vocal_sr:
        gcd = math.gcd(int(sample_rate), int(vocal_sr))
        vocal = resample_poly(
            vocal, int(sample_rate) // gcd, int(vocal_sr) // gcd
        ).astype(np.float32)

    instrumental = np.asarray(instrumental, dtype=np.float32)
    if instrumental.ndim == 1:
        instrumental = np.column_stack([instrumental, instrumental])
    length = len(instrumental)
    if len(vocal) < length:
        vocal = np.pad(vocal, (0, length - len(vocal)))
    else:
        vocal = vocal[:length]

    vocal_gain = 10.0 ** (float(vocal_gain_db) / 20.0)
    music_gain = 10.0 ** (float(accompaniment_gain_db) / 20.0)
    mixed = instrumental * music_gain + vocal[:, None] * vocal_gain
    peak = float(np.max(np.abs(mixed))) if mixed.size else 0.0
    if peak > 0.98:
        mixed = mixed * (0.98 / peak)
    audio_io.write_wav_stereo(output_path, mixed, sample_rate)
    return mixed, sample_rate
