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

#: Available separation backends.
#:
#: ``htdemucs`` is a single network, ``htdemucs_ft`` and the MDX family are
#: already ensembles of four networks inside Demucs itself, which is why they
#: are slower but score higher. ``sdr`` is the published vocal SDR on
#: MUSDB18-HQ, ``speed`` is the rough cost relative to ``htdemucs``.
#:
#: ``bs_roformer`` is the strongest published separator, but it needs the
#: optional ``bs_roformer`` package plus its own weights, so it is reported
#: as unavailable until those are installed.
BACKENDS: dict[str, dict[str, object]] = {
    "htdemucs": {
        "label": "HT-Demucs",
        "sdr": 9.20,
        "speed": "快",
        "note": "单网络，速度优先",
        "ensemble": False,
        "requires": None,
    },
    "htdemucs_ft": {
        "label": "HT-Demucs FT",
        "sdr": 9.37,
        "speed": "慢",
        "note": "4 网络融合，质量最好",
        "ensemble": True,
        "requires": None,
    },
    "mdx_extra_q": {
        "label": "MDX Extra (量化)",
        "sdr": None,
        "speed": "很快",
        "note": "量化权重，速度与质量折中",
        "ensemble": True,
        "requires": None,
    },
    "mdx_extra": {
        "label": "MDX Extra",
        "sdr": None,
        "speed": "中",
        "note": "Demucs v3 家族的融合模型",
        "ensemble": True,
        "requires": None,
    },
    "mdx": {
        "label": "MDX",
        "sdr": None,
        "speed": "中",
        "note": "经典 v3 家族",
        "ensemble": True,
        "requires": None,
    },
    "htdemucs_6s": {
        "label": "HT-Demucs 6 轨",
        "sdr": None,
        "speed": "慢",
        "note": "额外给出鼓、贝斯等分轨",
        "ensemble": False,
        "requires": None,
    },
    "bs_roformer": {
        "label": "BS-RoFormer",
        "sdr": 12.72,
        "speed": "慢",
        "note": "公开最强的人声模型，时频双轴注意力",
        "ensemble": False,
        "requires": "bs_roformer",
    },
    "mel_band_roformer": {
        "label": "Mel-Band RoFormer",
        "sdr": 10.98,
        "speed": "慢",
        "note": "频带切分 + 线性注意力，显存友好",
        "ensemble": False,
        "requires": "bs_roformer",
    },
    "ensemble": {
        "label": "Ensemble（多模型平均）",
        "sdr": 11.93,
        "speed": "很慢",
        "note": "多个分离器的输出取平均，残差互相抵消",
        "ensemble": True,
        "requires": None,
    },
}

#: Which backends the ensemble averages over (in order of confidence).
ENSEMBLE_ORDER = (
    "bs_roformer",
    "mel_band_roformer",
    "htdemucs_ft",
    "htdemucs",
    "mdx_extra",
)

#: The backend a newcomer gets: one network, fast enough for interactive use.
RECOMMENDED_BACKEND = "htdemucs"
#: The best quality that ships with the project.
BEST_BACKEND = "htdemucs_ft"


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
    roformer_installed = _roformer_available()
    members = [
        name
        for name in ENSEMBLE_ORDER
        if name in BACKENDS
        and (
            BACKENDS[name].get("requires") is None
            or (roformer_installed and _roformer_weight(name) is not None)
        )
    ]
    backends: dict[str, dict[str, object]] = {}
    for name, meta in BACKENDS.items():
        entry = dict(meta)
        requires = meta.get("requires")
        if requires == "bs_roformer":
            entry["available"] = bool(roformer_installed and _roformer_weight(name))
            if not roformer_installed:
                entry["reason"] = "缺少 einops / einx 等依赖"
            elif not entry["available"]:
                raw = SEPARATOR_DIR / str(
                    ROFORMER_CONFIGS.get(name, {}).get("weight", "")
                )
                if raw.is_file():
                    entry["reason"] = "权重文件不完整，请重新下载（scripts/download_models.py --separator）"
                else:
                    entry["reason"] = "缺少权重文件（scripts/download_models.py --separator）"
        elif name == "ensemble":
            entry["available"] = len(members) >= 2
            entry["members"] = members
            if not entry["available"]:
                entry["reason"] = "至少需要两个可用分离器"
        else:
            entry["available"] = bool(installed)
            if not installed:
                entry["reason"] = "需要安装 demucs"
        entry["recommended"] = name == RECOMMENDED_BACKEND
        entry["best"] = name == BEST_BACKEND
        backends[name] = entry
    return {
        "installed": installed,
        "model": MODEL_NAME,
        "checkpoint": str(checkpoint),
        "model_ready": checkpoint.is_file(),
        "ready": ready,
        "backends": backends,
        "recommended_backend": RECOMMENDED_BACKEND,
        "best_backend": BEST_BACKEND,
    }


def _run_demucs(
    source_wav: Path,
    out_dir: Path,
    device: str,
    progress: ProgressFn | None,
    cancel: CancelFn | None,
    model_name: str = MODEL_NAME,
    shifts: int = 1,
    overlap: float = 0.25,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable,
        "-m",
        "demucs.separate",
        "-n",
        model_name,
        "--two-stems=vocals",
        "-d",
        "cuda" if device.startswith("cuda") else "cpu",
        "-o",
        str(out_dir),
    ]
    if shifts and shifts > 1:
        # Several random shifts are averaged; each extra shift costs one more
        # pass over the track but reduces the artefacts of a single split.
        command += ["--shifts", str(int(shifts))]
    if overlap and abs(float(overlap) - 0.25) > 1e-3:
        command += ["--overlap", str(float(overlap))]
    command.append(str(source_wav))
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
    candidates = list(out_dir.glob(f"{model_name}/*/vocals.wav"))
    if not candidates:
        raise SeparationError("Demucs 没有生成 vocals.wav")
    return candidates[0]


def _hann(length: int) -> np.ndarray:
    """Periodic Hann window (the definition scipy uses for STFT)."""
    return np.hanning(length + 1)[:-1].astype(np.float64)


def _stft(mono: np.ndarray, n_fft: int = 2048, hop: int = 512):
    """Complex short-time Fourier transform of one channel.

    Written by hand instead of using ``scipy.signal.stft`` because the
    window/overlap combination used here is not invertible with scipy's
    normalisation, which silently scaled the reconstruction by a huge factor.
    """
    signal = np.asarray(mono, dtype=np.float64).reshape(-1)
    pad = n_fft // 2
    if signal.size:
        padded = np.pad(signal, (pad, pad), mode="reflect")
    else:
        padded = np.zeros(n_fft, dtype=np.float64)
    count = 1 + max(0, (padded.size - n_fft) // hop)
    needed = (count - 1) * hop + n_fft
    if padded.size < needed:
        padded = np.pad(padded, (0, needed - padded.size))
    frames = np.lib.stride_tricks.sliding_window_view(padded, n_fft)[::hop][:count]
    return np.fft.rfft(frames * _hann(n_fft), axis=-1).T


def _istft(spec, n_fft: int = 2048, hop: int = 512, length: int | None = None):
    """Inverse STFT with overlap-add and the matching window normalisation."""
    window = _hann(n_fft)
    frames = np.fft.irfft(np.asarray(spec).T, n=n_fft, axis=-1) * window
    n_frames = frames.shape[0]
    if n_frames == 0:
        return np.zeros(0, dtype=np.float64)
    groups = max(1, n_fft // hop)
    out_len = (n_frames - 1) * hop + n_fft
    out = np.zeros(out_len, dtype=np.float64)
    norm = np.zeros(out_len, dtype=np.float64)
    # Classic overlap-add: every frame contributes its windowed block and the
    # window energy is accumulated alongside, so the reconstruction is exact
    # at every sample, including the first and the last.
    squared = window**2
    for index in range(n_frames):
        start = index * hop
        stop = start + n_fft
        out[start:stop] += frames[index]
        norm[start:stop] += squared
    out = out / np.maximum(norm, 1e-8)
    pad = n_fft // 2
    out = out[pad : out.size - pad] if out.size > 2 * pad else out
    if length is not None:
        if out.size < length:
            out = np.pad(out, (0, length - out.size))
        else:
            out = out[:length]
    return out


def suppress_residual(
    vocals: np.ndarray,
    instrumental: np.ndarray,
    strength: float = 1.0,
) -> np.ndarray:
    """Second-order Wiener suppression of the accompaniment inside the vocals.

    The separator returns ``vocals`` and ``no_vocals``; whatever leaks from
    the accompaniment into the vocal stem is what makes a converted voice
    sound "wet" or artefacted. With the mix ``S = V + A`` and the
    accompaniment ``A`` known, the classical Wiener mask keeps the part of
    the spectrum that the accompaniment cannot explain:

        M_v = clip( (|S|^2 - |A|^2) / |S|^2, 0, 1 )
        V_hat = M_v * S

    The result is blended with the original by ``strength`` so the user can
    dial the effect in gradually.
    """
    amount = float(np.clip(strength, 0.0, 1.0))
    if amount <= 0.0:
        return vocals
    vocal = np.asarray(vocals, dtype=np.float32)
    music = np.asarray(instrumental, dtype=np.float32)
    if vocal.ndim == 1:
        vocal = vocal[:, None]
    if music.ndim == 1:
        music = music[:, None]
    channels = min(vocal.shape[1], music.shape[1])
    if channels == 0:
        return vocals
    out = np.zeros_like(vocal[:, :channels])
    for channel in range(channels):
        vocal_spec = _stft(vocal[:, channel])
        music_spec = _stft(music[:, channel])
        length = min(vocal_spec.shape[1], music_spec.shape[1])
        if length == 0:
            out[:, channel] = vocal[:, channel]
            continue
        vocal_spec = vocal_spec[:, :length]
        music_spec = music_spec[:, :length]
        # Wiener mask on the vocal stem itself: what the accompaniment
        # explains inside the vocal stem is removed, everything else stays.
        power_vocal = np.abs(vocal_spec) ** 2
        power_music = np.abs(music_spec) ** 2
        mask = np.clip(1.0 - power_music / (power_vocal + 1e-12), 0.0, 1.0)
        estimate = vocal_spec * mask
        cleaned = _istft(estimate, length=vocal.shape[0])
        if cleaned.size < vocal.shape[0]:
            cleaned = np.pad(cleaned, (0, vocal.shape[0] - cleaned.size))
        blended = (1.0 - amount) * vocal[:, channel] + amount * cleaned
        out[:, channel] = blended
    if np.asarray(vocals).ndim == 1:
        return out[:, 0]
    return out


def reduce_noise(
    vocals: np.ndarray,
    strength: float = 1.0,
    sample_rate: int = 44100,
) -> np.ndarray:
    """Light spectral gating of the noise floor in the vocal stem.

    The noise floor is estimated per frame as the 10th percentile of the
    magnitude spectrum and subtracted with a soft mask. This is not a
    neural denoiser, but it removes the hiss that separation leaves behind.
    """
    amount = float(np.clip(strength, 0.0, 1.0))
    if amount <= 0.0:
        return vocals
    stem = np.asarray(vocals, dtype=np.float32)
    single = stem.ndim == 1
    if single:
        stem = stem[:, None]
    out = np.zeros_like(stem)
    for channel in range(stem.shape[1]):
        mono = stem[:, channel]
        if not np.any(mono):
            out[:, channel] = mono
            continue
        spec = _stft(mono)
        magnitude = np.abs(spec)
        floor = np.percentile(magnitude, 10, axis=0, keepdims=True) * 3.0
        # Over-subtracting spectral subtraction with a floor that keeps a
        # small amount of the original spectrum, so the result does not go
        # completely silent between words.
        subtracted = np.maximum(magnitude - floor, 0.0)
        gate = np.maximum(subtracted, 0.1 * magnitude) / (magnitude + 1e-12)
        gate = 1.0 - amount * (1.0 - gate)
        restored = _istft(spec * gate, length=mono.size)
        if restored.size < mono.size:
            restored = np.pad(restored, (0, mono.size - restored.size))
        out[:, channel] = restored[: mono.size]
    return out[:, 0] if single else out


#: Architectures of the optional RoFormer weights.
#:
#: The checkpoints published for BS-Roformer and Mel-Band Roformer come with
#: a fixed architecture; the values below are the ones the reference
#: inference code uses.
ROFORMER_CONFIGS: dict[str, dict[str, object]] = {
    "bs_roformer": {
        "module": "bs_roformer.bs_roformer",
        "class": "BSRoformer",
        "weight": "bs_roformer.ckpt",
        "params": {
            "dim": 64,
            "depth": 12,
            "stereo": True,
            "num_stems": 1,
            "time_transformer_depth": 3,
            "freq_transformer_depth": 2,
            "freqs_per_bands": (60, 30, 15),
            "dim_head": 64,
            "heads": 8,
            "attn_dropout": 0.0,
            "ff_dropout": 0.0,
            "flash_attn": True,
            "dim_freqs_in": 1025,
            "stft_n_fft": 2048,
            "stft_hop_length": 512,
            "stft_win_length": 2048,
        },
    },
    "mel_band_roformer": {
        "module": "bs_roformer.mel_band_roformer",
        "class": "MelBandRoformer",
        "weight": "mel_band_roformer.ckpt",
        "params": {
            "dim": 64,
            "depth": 12,
            "stereo": True,
            "num_stems": 1,
            "time_transformer_depth": 2,
            "freq_transformer_depth": 2,
            "linear_transformer_depth": 1,
            "num_bands": 60,
            "dim_head": 64,
            "heads": 8,
            "attn_dropout": 0.1,
            "ff_dropout": 0.1,
            "flash_attn": True,
            "dim_freqs_in": 1025,
            "sample_rate": 44100,
            "stft_n_fft": 2048,
            "stft_hop_length": 512,
            "stft_win_length": 2048,
        },
    },
}

SEPARATOR_DIR = Path(__file__).resolve().parent.parent / "assets" / "base" / "separators"


def _roformer_available() -> bool:
    """Whether the vendored RoFormer implementation can be imported.

    The model code lives in ``vendor/bs_roformer`` (MIT, see its README), so
    no extra pip install is required; only the general purpose dependencies
    (einops, einx, beartype, hyper-connections) have to be present.
    """
    try:
        import bs_roformer  # noqa: F401
        from bs_roformer.bs_roformer import BSRoformer  # noqa: F401
        from bs_roformer.mel_band_roformer import MelBandRoformer  # noqa: F401

        return True
    except Exception:
        return False


def _roformer_weight(name: str) -> Path | None:
    config = ROFORMER_CONFIGS.get(name)
    if not config:
        return None
    path = SEPARATOR_DIR / str(config["weight"])
    # The Mel-Band checkpoint is a compact (quantised) file of ~600 kB, so the
    # size check has to stay low. A truncated download still has a valid zip
    # header, so the end-of-central-directory record is checked as well.
    if not path.is_file() or path.stat().st_size < 100_000:
        return None
    try:
        with path.open("rb") as handle:
            handle.seek(max(0, path.stat().st_size - 4096))
            tail = handle.read()
    except OSError:
        return None
    if b"PK\x05\x06" not in tail:
        return None
    return path


def _load_roformer(name: str, device: str):
    """Build a RoFormer model and load its checkpoint, if both are present."""
    import importlib

    import torch

    config = ROFORMER_CONFIGS[name]
    weight = _roformer_weight(name)
    if weight is None:
        raise SeparationError(
            f"{name} 权重缺失，请把权重放到 {SEPARATOR_DIR} 后重试。"
        )
    module = importlib.import_module(str(config["module"]))
    model = getattr(module, str(config["class"]))(**dict(config["params"]))
    checkpoint = torch.load(str(weight), map_location="cpu", weights_only=False)
    state = checkpoint.get("model", checkpoint) if isinstance(checkpoint, dict) else checkpoint
    model.load_state_dict(state)
    model = model.to(device).eval()
    return model


def _run_roformer(
    source_wav: Path,
    device: str,
    name: str,
    progress: ProgressFn | None,
    cancel: CancelFn | None,
) -> tuple[np.ndarray, np.ndarray]:
    """Run a RoFormer separator over a stereo wav file.

    The network predicts a complex mask per time-frequency bin. The signal is
    cut into overlapping chunks (8 s with 1 s overlap), every chunk is
    masked, and the pieces are summed back with a raised cosine so the seams
    do not click.
    """
    import torch

    model = _load_roformer(name, device)
    audio, sample_rate = _read_stereo(source_wav)
    if sample_rate != 44100:
        raise SeparationError("RoFormer 后端要求 44.1 kHz 输入")
    tensor = torch.from_numpy(audio).to(device)
    channels, total = tensor.shape
    chunk = 352800  # 8 s
    overlap = 44100  # 1 s
    step = chunk - overlap
    window = torch.hann_window(chunk, device=device).clamp(min=1e-4)
    pieces: list[torch.Tensor] = []
    weights: list[torch.Tensor] = []
    starts = list(range(0, max(1, total), step))
    for index, start in enumerate(starts):
        if cancel is not None and cancel():
            raise SeparationError("任务已取消")
        end = min(start + chunk, total)
        segment = tensor[:, start:end]
        if segment.shape[-1] < 1024:
            continue
        with torch.no_grad():
            mask = model(segment.unsqueeze(0))
        mask = mask[0]
        if mask.dim() == 4:  # (stems, channels, freq, time)
            mask = mask[0]
        if mask.dim() == 3:  # (channels, freq, time)
            mask = mask.permute(1, 2, 0)  # (freq, time, channels*2)
        mask = mask.reshape(mask.shape[0], mask.shape[1], -1)
        if mask.shape[-1] != channels * 2:
            mask = mask[:, :, : channels * 2]
        spectrum = torch.stft(
            segment,
            n_fft=2048,
            hop_length=512,
            win_length=2048,
            return_complex=True,
        )
        mask_complex = torch.view_as_real(mask.permute(1, 2, 0)) if mask.dim() == 3 else None
        if mask_complex is None:
            mask_complex = torch.view_as_real(mask)
        mask_complex = mask_complex.to(spectrum.dtype)
        if mask_complex.shape[-1] == 1:
            mask_complex = mask_complex.expand(-1, -1, channels * 2)
        if mask_complex.shape[1] < spectrum.shape[-1]:
            pad = spectrum.shape[-1] - mask_complex.shape[1]
            mask_complex = torch.nn.functional.pad(mask_complex, (0, 0, 0, pad))
        masked = spectrum * mask_complex.permute(1, 2, 0).reshape(
            spectrum.shape[0], spectrum.shape[-1], channels
        ).permute(2, 0, 1).reshape(channels, spectrum.shape[0], spectrum.shape[-1])
        restored = torch.istft(
            masked,
            n_fft=2048,
            hop_length=512,
            win_length=2048,
            length=segment.shape[-1],
        )
        taper = window[: restored.shape[-1]]
        pieces.append(restored * taper)
        weights.append(taper.clone())
        if progress:
            progress(min(0.42, 0.12 + 0.30 * (index + 1) / max(1, len(starts))), f"{name} 分离中…")
    if not pieces:
        raise SeparationError(f"{name} 没有产生结果")
    length = max(piece.shape[-1] for piece in pieces)
    vocals = torch.zeros(channels, length, device=device)
    norm = torch.zeros(length, device=device)
    offset = 0
    for piece, taper in zip(pieces, weights):
        size = piece.shape[-1]
        vocals[:, offset : offset + size] += piece
        norm[offset : offset + size] += taper
        offset += step
    vocals = vocals / norm.clamp(min=1e-4)
    vocals_np = vocals.cpu().numpy().T
    mix_np = audio
    instrumental = mix_np - vocals_np
    return vocals_np.astype(np.float32), instrumental.astype(np.float32)


def _read_stereo(path: Path) -> tuple[np.ndarray, int]:
    import soundfile as sf

    data, rate = sf.read(str(path), always_2d=True, dtype="float32")
    return np.ascontiguousarray(data), int(rate)


def _run_ensemble(
    source_wav: Path,
    work_dir: Path,
    device: str,
    progress: ProgressFn | None,
    cancel: CancelFn | None,
    shifts: int,
    overlap: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Average the vocal stems of several separators.

    Different architectures make different mistakes, so the residual of one
    model is uncorrelated with the residual of another. Averaging the stems
    therefore cancels part of the artefacts, which is why the published
    ensembles reach a higher SDR than any single member.
    """
    members = [
        name
        for name in ENSEMBLE_ORDER
        if name in BACKENDS and status()["backends"][name]["available"]
    ]
    if len(members) < 2:
        raise SeparationError("可用的分离器不足两个，无法组成 ensemble")
    stems: list[np.ndarray] = []
    mix: np.ndarray | None = None
    for index, name in enumerate(members):
        if cancel is not None and cancel():
            raise SeparationError("任务已取消")
        if progress:
            progress(
                min(0.40, 0.10 + 0.30 * index / len(members)),
                f"ensemble {index + 1}/{len(members)}：{BACKENDS[name]['label']}…",
            )
        if name in ROFORMER_CONFIGS:
            vocal, _ = _run_roformer(source_wav, device, name, None, cancel)
        else:
            stem_dir = work_dir / f"ensemble-{name}"
            vocals_path = _run_demucs(
                source_wav,
                stem_dir,
                device,
                None,
                cancel,
                model_name=name,
                shifts=int(shifts),
                overlap=float(overlap),
            )
            vocal = audio_io.decode_stereo(vocals_path, target_sr=44100)
        stems.append(np.asarray(vocal, dtype=np.float32))
    if not stems:
        raise SeparationError("ensemble 没有产生结果")
    length = max(stem.shape[0] for stem in stems)
    channels = max(stem.shape[1] for stem in stems if stem.ndim > 1)
    accumulated = np.zeros((length, channels), dtype=np.float64)
    for stem in stems:
        piece = stem
        if piece.ndim == 1:
            piece = piece[:, None]
        rows = min(piece.shape[0], length)
        cols = min(piece.shape[1], channels)
        accumulated[:rows, :cols] += piece[:rows, :cols]
    vocals = (accumulated / len(stems)).astype(np.float32)
    original, _ = _read_stereo(source_wav)
    if original.ndim == 1:
        original = original[:, None]
    rows = min(original.shape[0], vocals.shape[0])
    instrumental = original[:rows] - vocals[:rows]
    if rows < vocals.shape[0]:
        vocals = vocals[:rows]
    return vocals, instrumental.astype(np.float32)


def separate(
    input_path: Path,
    work_dir: Path,
    device: str = "cuda",
    progress: ProgressFn | None = None,
    cancel: CancelFn | None = None,
    backend: str = RECOMMENDED_BACKEND,
    shifts: int = 1,
    overlap: float = 0.25,
    residual_suppression: float = 0.0,
    denoise: float = 0.0,
) -> SeparationResult:
    """Separate a song into vocals and accompaniment.

    ``backend`` selects one of the Demucs networks (or their built-in
    ensembles), ``shifts``/``overlap`` trade speed for quality, and the two
    post-processing stages clean the vocal stem afterwards.
    """
    if backend not in BACKENDS:
        raise SeparationError(f"未知的分离算法: {backend}")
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

    label = str(BACKENDS[backend].get("label") or backend)
    if progress:
        progress(0.10, f"{label} 正在分离人声与伴奏…")
    if cancel is not None and cancel():
        raise SeparationError("任务已取消")

    vocals: np.ndarray | None = None
    instrumental: np.ndarray | None = None
    if backend == "ensemble":
        vocals, instrumental = _run_ensemble(
            source, work_dir, device, progress, cancel, shifts, overlap
        )
    elif backend in ROFORMER_CONFIGS:
        try:
            vocals, instrumental = _run_roformer(
                source, device, backend, progress, cancel
            )
        except SeparationError:
            raise
        except Exception as exc:
            raise SeparationError(f"{backend} 分离失败: {exc}") from exc
    else:
        try:
            vocals_path = _run_demucs(
                source,
                work_dir,
                device,
                progress,
                cancel,
                model_name=backend,
                shifts=int(shifts),
                overlap=float(overlap),
            )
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
    if residual_suppression > 0:
        if progress:
            progress(0.44, "正在抑制人声轨里的伴奏残留…")
        vocals = suppress_residual(vocals, instrumental, residual_suppression)
    if denoise > 0:
        if progress:
            progress(0.46, "正在降低人声底噪…")
        vocals = reduce_noise(vocals, denoise)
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
