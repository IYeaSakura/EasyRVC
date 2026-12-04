import os
import sys
import time

if sys.platform == "darwin":
    os.environ.setdefault("OMP_NUM_THREADS", "1")

import torch
import torch.nn.functional as F

try:
    import faiss
except Exception:
    faiss = None

import numpy as np
from scipy import signal
from torch import Tensor

now_dir = os.getcwd()
sys.path.append(now_dir)

from rvc.lib.predictors.f0 import RMVPE, YIN

import logging

logging.getLogger("faiss").setLevel(logging.WARNING)

FILTER_ORDER = 5
CUTOFF_FREQUENCY = 48  # Hz
SAMPLE_RATE = 16000  # Hz
bh, ah = signal.butter(
    N=FILTER_ORDER, Wn=CUTOFF_FREQUENCY, btype="high", fs=SAMPLE_RATE
)


def _load_fcpe(device):
    """Load the FCPE pitch backend if the optional dependency is present.

    FCPE (a CREPE derivative) is roughly five times faster than RMVPE with a
    comparable accuracy, which matters for the streaming path. It is optional
    because it needs both the ``torchfcpe`` package and its weights.
    """
    try:
        from torchfcpe import spawn_model, spawn_bundled_infer_model
    except Exception as error:  # pragma: no cover - optional dependency
        raise RuntimeError(
            "FCPE 后端需要安装 torchfcpe 并提供 fcpe 权重，当前不可用"
        ) from error
    import os

    root = os.environ.get("EASYRVC_PREDICTORS", "")
    candidate = os.path.join(root, "fcpe.bin") if root else ""
    if candidate and os.path.isfile(candidate):
        try:
            return spawn_model(candidate, device=device)
        except Exception:
            pass
    return spawn_bundled_infer_model(device=device)


def _quiet_frames(audio, window: int, frames: int):
    """Boolean mask of the frames that are (almost) silent.

    The mask is compared against the 95th percentile of the segment, so it
    adapts to the loudness of the speaker instead of using a fixed threshold.
    """
    signal = np.asarray(audio, dtype=np.float32).reshape(-1)
    if signal.size == 0 or frames <= 0 or window <= 0:
        return None
    count = min(int(frames), signal.size // window)
    if count <= 0:
        return None
    trimmed = signal[: count * window].reshape(count, window)
    energy = np.sqrt((trimmed.astype(np.float64) ** 2).mean(axis=1) + 1e-12)
    reference = float(np.percentile(energy, 95))
    reference = max(reference, float(energy.max()) * 0.25, 1e-9)
    mask = energy / reference < 0.08
    if mask.size < frames:
        padded = np.zeros(frames, dtype=bool)
        padded[: mask.size] = mask
        mask = padded
    return mask


def _clip_f0_range(f0, f0_min: int, f0_max: int):
    """Mark implausible F0 frames as unvoiced (0 Hz).

    RVC quantises F0 into 256 mel buckets over 50–1100 Hz. A frame that is
    really a rumble or a hiss therefore lands in a valid bucket and becomes
    audible as a metallic artefact; dropping it keeps the model in its
    unvoiced branch instead.
    """
    contour = np.asarray(f0, dtype=np.float64).copy()
    if contour.size == 0:
        return contour
    contour[(contour < f0_min) | (contour > f0_max)] = 0.0
    return contour


def _smooth_and_fix_octave(f0, radius: int = 2):
    """Median-smooth the F0 contour and repair octave-up errors.

    Two failures dominate real-time speech: isolated spikes (a single frame
    jumping to a harmonic) and sustained octave-up errors where the tracker
    locks onto the second harmonic for a few frames. The median filter kills
    the spikes; the octave repair halves a frame that sits at almost exactly
    twice a stable neighbourhood.
    """
    contour = np.asarray(f0, dtype=np.float64).copy()
    size = contour.size
    if size == 0:
        return contour
    smoothed = contour.copy()
    for index in range(size):
        if contour[index] <= 0:
            continue
        low = max(0, index - radius)
        high = min(size, index + radius + 1)
        window = contour[low:high]
        window = window[window > 0]
        if window.size:
            smoothed[index] = float(np.median(window))
    repaired = smoothed.copy()
    for index in range(1, size):
        if repaired[index] <= 0:
            continue
        low = max(0, index - radius - 1)
        reference = repaired[low:index]
        reference = reference[reference > 0]
        if reference.size < 2:
            continue
        median = float(np.median(reference))
        if median <= 0:
            continue
        ratio = repaired[index] / median
        # Only repair a clean double jump when the previous frame stayed
        # close to the neighbourhood median; real octave jumps are rare in
        # speech and a singer doubling the pitch would move the whole frame.
        previous = repaired[index - 1]
        stable = previous > 0 and abs(previous - median) / median < 0.12
        if stable and 1.8 < ratio < 2.2:
            repaired[index] = median
    return repaired


class AudioProcessor:
    """
    A class for processing audio signals, specifically for adjusting RMS levels.
    """

    @staticmethod
    def _rms_envelope(audio: np.ndarray, rate: int) -> np.ndarray:
        frame = max(2, rate // 2 * 2)
        hop = max(1, rate // 2)
        audio = np.asarray(audio, dtype=np.float32)
        if audio.size < frame:
            audio = np.pad(audio, (0, frame - audio.size), mode="constant")
        frames = np.lib.stride_tricks.sliding_window_view(audio, frame)[::hop]
        return np.sqrt(np.mean(np.square(frames), axis=1) + 1e-12)

    def change_rms(
        source_audio: np.ndarray,
        source_rate: int,
        target_audio: np.ndarray,
        target_rate: int,
        rate: float,
    ):
        """Match the target's short-time RMS envelope to the source."""
        source_audio = np.asarray(source_audio, dtype=np.float32)
        target_audio = np.asarray(target_audio, dtype=np.float32)
        rms1 = AudioProcessor._rms_envelope(source_audio, source_rate)
        rms2 = AudioProcessor._rms_envelope(target_audio, target_rate)
        target_positions = np.linspace(
            0.0, max(len(rms1) - 1, 0), num=target_audio.size, dtype=np.float32
        )
        source_positions = np.linspace(
            0.0, max(len(rms2) - 1, 0), num=target_audio.size, dtype=np.float32
        )
        rms1 = np.interp(target_positions, np.arange(len(rms1)), rms1)
        rms2 = np.interp(source_positions, np.arange(len(rms2)), rms2)
        rms2 = np.maximum(rms2, 1e-6)
        gain = np.power(rms1, 1.0 - rate) * np.power(rms2, rate - 1.0)
        return target_audio * gain.astype(np.float32)


class Autotune:
    """
    A class for applying autotune to a given fundamental frequency (F0) contour.
    """

    def __init__(self):
        """
        Initializes the Autotune class with a set of reference frequencies.
        """
        self.note_dict = [
            49.00,  # G1
            51.91,  # G#1 / Ab1
            55.00,  # A1
            58.27,  # A#1 / Bb1
            61.74,  # B1
            65.41,  # C2
            69.30,  # C#2 / Db2
            73.42,  # D2
            77.78,  # D#2 / Eb2
            82.41,  # E2
            87.31,  # F2
            92.50,  # F#2 / Gb2
            98.00,  # G2
            103.83,  # G#2 / Ab2
            110.00,  # A2
            116.54,  # A#2 / Bb2
            123.47,  # B2
            130.81,  # C3
            138.59,  # C#3 / Db3
            146.83,  # D3
            155.56,  # D#3 / Eb3
            164.81,  # E3
            174.61,  # F3
            185.00,  # F#3 / Gb3
            196.00,  # G3
            207.65,  # G#3 / Ab3
            220.00,  # A3
            233.08,  # A#3 / Bb3
            246.94,  # B3
            261.63,  # C4
            277.18,  # C#4 / Db4
            293.66,  # D4
            311.13,  # D#4 / Eb4
            329.63,  # E4
            349.23,  # F4
            369.99,  # F#4 / Gb4
            392.00,  # G4
            415.30,  # G#4 / Ab4
            440.00,  # A4
            466.16,  # A#4 / Bb4
            493.88,  # B4
            523.25,  # C5
            554.37,  # C#5 / Db5
            587.33,  # D5
            622.25,  # D#5 / Eb5
            659.25,  # E5
            698.46,  # F5
            739.99,  # F#5 / Gb5
            783.99,  # G5
            830.61,  # G#5 / Ab5
            880.00,  # A5
            932.33,  # A#5 / Bb5
            987.77,  # B5
            1046.50,  # C6
        ]

    def autotune_f0(self, f0, f0_autotune_strength):
        """
        Autotunes a given F0 contour by snapping each frequency to the closest reference frequency.

        Args:
            f0: The input F0 contour as a NumPy array.
        """
        autotuned_f0 = np.zeros_like(f0)
        for i, freq in enumerate(f0):
            closest_note = min(self.note_dict, key=lambda x: abs(x - freq))
            autotuned_f0[i] = freq + (closest_note - freq) * f0_autotune_strength
        return autotuned_f0


class Pipeline:
    """
    The main pipeline class for performing voice conversion, including preprocessing, F0 estimation,
    voice conversion using a model, and post-processing.
    """

    def __init__(self, tgt_sr, config):
        """
        Initializes the Pipeline class with target sampling rate and configuration parameters.

        Args:
            tgt_sr: The target sampling rate for the output audio.
            config: A configuration object containing various parameters for the pipeline.
        """
        self.x_pad = config.x_pad
        self.x_query = config.x_query
        self.x_center = config.x_center
        self.x_max = config.x_max
        self.sample_rate = 16000
        self.tgt_sr = tgt_sr
        self.window = 160
        self.t_pad = self.sample_rate * self.x_pad
        self.t_pad_tgt = tgt_sr * self.x_pad
        self.t_pad2 = self.t_pad * 2
        self.t_query = self.sample_rate * self.x_query
        self.t_center = self.sample_rate * self.x_center
        self.t_max = self.sample_rate * self.x_max
        self.time_step = self.window / self.sample_rate * 1000
        self.f0_min = 50
        self.f0_max = 1100
        self.f0_mel_min = 1127 * np.log(1 + self.f0_min / 700)
        self.f0_mel_max = 1127 * np.log(1 + self.f0_max / 700)
        self.device = config.device
        # EasyRVC can keep the vocoder on CUDA while running RMVPE on CPU.
        # None means "follow the main device".
        self.f0_device = None
        # Optional dict populated by EasyRVC with per-stage timings.
        self.metrics = None
        # Optional callable(fraction: float) used by the web job queue.
        self.progress_callback = None
        self.autotune = Autotune()
        self.f0_models = {}

    def get_f0(
        self,
        x,
        p_len,
        f0_method: str = "rmvpe",
        pitch: int = 0,
        f0_autotune: bool = False,
        f0_autotune_strength: float = 1.0,
        proposed_pitch: bool = False,
        proposed_pitch_threshold: float = 155.0,
        f0_min: int = None,
        f0_max: int = None,
        octave_protect: bool = False,
        clip_range: bool = True,
    ):
        """
        Estimates the fundamental frequency (F0) of a given audio signal using various methods.

        Args:
            x: The input audio signal as a NumPy array.
            p_len: Desired length of the F0 output.
            f0_up_key: Key to adjust the pitch of the F0 contour.
            f0_method: Method to use for F0 estimation (e.g., "crepe").
            filter_radius: Filter radius for smoothing F0.
            inp_f0: Input F0 contour if provided.
            f0_autotune: Whether to apply autotune to the F0 contour.
            f0_autotune_strength: Strength of autotune.
            proposed_pitch: whether to apply proposed pitch adjustment
            proposed_pitch_threshold: target frequency, 155.0 for male, 255.0 for female
            f0_min: Lowest plausible F0 in Hz; frames outside the range are unvoiced.
            f0_max: Highest plausible F0 in Hz.
            octave_protect: Repair second-harmonic (octave up) errors.
        """
        global f0_mel_min, f0_mel_max
        # EasyRVC may pin pitch extraction to CPU to save VRAM on 6 GB cards.
        pitch_device = getattr(self, "f0_device", None) or self.device
        x = x.astype(np.float32)
        # A silent window (real-time warm-up, VAD gap) has a zero quantile;
        # dividing by it produces NaN, which later becomes INT64_MIN when the
        # coarse pitch is cast and makes the CUDA embedding gather assert.
        scale = float(np.quantile(np.abs(x), 0.999))
        if scale > 1e-8 and np.isfinite(scale):
            x /= scale
        elif not np.isfinite(scale):
            x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
        low = self.f0_min if f0_min is None else int(f0_min)
        high = self.f0_max if f0_max is None else int(f0_max)
        if f0_method in ("yin", "pyin"):
            if "yin" not in self.f0_models:
                self.f0_models["yin"] = YIN(
                    sample_rate=self.sample_rate,
                    hop_size=self.window,
                    f0_min=low,
                    f0_max=high,
                )
            f0 = self.f0_models["yin"].get_f0(x, p_len=p_len)
        elif f0_method == "fcpe":
            if "fcpe" not in self.f0_models:
                self.f0_models["fcpe"] = _load_fcpe(pitch_device)
            f0 = self.f0_models["fcpe"].infer(
                x, sr=self.sample_rate, decoder_mode="local_argmax", threshold=0.006
            )
            f0 = np.asarray(f0, dtype=np.float32).reshape(-1)
            if p_len is not None and f0.size != p_len:
                fixed = np.zeros(p_len, dtype=np.float32)
                fixed[: min(p_len, f0.size)] = f0[: min(p_len, f0.size)]
                f0 = fixed
        elif f0_method == "rmvpe":
            if "rmvpe" not in self.f0_models:
                self.f0_models["rmvpe"] = RMVPE(
                    device=pitch_device,
                    sample_rate=self.sample_rate,
                    hop_size=self.window,
                    high_register={"enabled": False},
                )
            f0 = self.f0_models["rmvpe"].get_f0(x, filter_radius=0.03)

        # Streaming hygiene: keep the contour inside the plausible range of a
        # human voice and repair the octave-up errors that show up at block
        # edges. Both run before the pitch shift, so the limits refer to the
        # source pitch.
        if clip_range:
            f0 = _clip_f0_range(f0, low, high)
        if octave_protect:
            f0 = _smooth_and_fix_octave(f0)

        # f0 adjustments
        if f0_autotune is True:
            f0 = self.autotune.autotune_f0(f0, f0_autotune_strength)
        if proposed_pitch is True:
            limit = 12
            # calculate median f0 of the audio
            valid_f0 = np.where(f0 > 0)[0]
            if len(valid_f0) < 2:
                # no valid f0 detected
                up_key = 0
            else:
                median_f0 = float(
                    np.median(np.interp(np.arange(len(f0)), valid_f0, f0[valid_f0]))
                )
                if median_f0 <= 0 or np.isnan(median_f0):
                    up_key = 0
                else:
                    # calculate proposed shift
                    up_key = max(
                        -limit,
                        min(
                            limit,
                            int(
                                np.round(
                                    12 * np.log2(proposed_pitch_threshold / median_f0)
                                )
                            ),
                        ),
                    )
            print("calculated pitch offset:", up_key)
            f0 *= pow(2, (pitch + up_key) / 12)
        else:
            f0 *= pow(2, pitch / 12)
        # quantizing f0 to 255 buckets to make coarse f0
        f0bak = f0.copy()
        f0_mel = 1127 * np.log(1 + f0 / 700)
        f0_mel[f0_mel > 0] = (f0_mel[f0_mel > 0] - self.f0_mel_min) * 254 / (
            self.f0_mel_max - self.f0_mel_min
        ) + 1
        f0_mel[f0_mel <= 1] = 1
        f0_mel[f0_mel > 255] = 255
        # Last line of defence: never hand an out-of-range / NaN index to the
        # pitch embedding on the GPU.
        f0_coarse = np.nan_to_num(
            np.rint(f0_mel), nan=1.0, posinf=255.0, neginf=1.0
        ).astype(np.int64)
        f0_coarse = np.clip(f0_coarse, 0, 255)
        f0bak = np.nan_to_num(f0bak, nan=0.0, posinf=0.0, neginf=0.0)

        return f0_coarse, f0bak

    def voice_conversion(
        self,
        model,
        net_g,
        sid,
        audio0,
        pitch,
        pitchf,
        index,
        big_npy,
        index_rate,
        version,
        protect,
        clear_protect: float = 0.0,
        index_smoothing: float = 0.0,
        frame_offset: int = None,
        embedding_cache: dict = None,
    ):
        """
        Performs voice conversion on a given audio segment.

        Args:
            model: The feature extractor model.
            net_g: The generative model for synthesizing speech.
            sid: Speaker ID for the target voice.
            audio0: The input audio segment.
            pitch: Quantized F0 contour for pitch guidance.
            pitchf: Original F0 contour for pitch guidance.
            index: FAISS index for speaker embedding retrieval.
            big_npy: Speaker embeddings stored in a NumPy array.
            index_rate: Blending rate for speaker embedding retrieval.
            version: Model version (Keep to support old models).
            protect: Protection level for preserving the original pitch.
        """
        _inference_started = time.perf_counter()
        with torch.no_grad():
            pitch_guidance = pitch != None and pitchf != None
            # prepare source audio
            feats = torch.from_numpy(audio0).float()
            feats = feats.mean(-1) if feats.dim() == 2 else feats
            assert feats.dim() == 1, feats.dim()
            feats = feats.view(1, -1).to(self.device)
            # extract features
            feats = model(feats)["last_hidden_state"]
            feats = (
                model.final_proj(feats[0]).unsqueeze(0) if version == "v1" else feats
            )
            # make a copy for pitch guidance and protection
            feats0 = feats.clone() if pitch_guidance else None
            if (
                index
            ):  # set by parent function, only true if index is available, loaded, and index rate > 0
                feats = self._retrieve_speaker_embeddings(
                    feats,
                    index,
                    big_npy,
                    index_rate,
                    smoothing=index_smoothing,
                    frame_offset=frame_offset,
                    cache=embedding_cache,
                )
            # feature upsampling
            feats = F.interpolate(feats.permute(0, 2, 1), scale_factor=2).permute(
                0, 2, 1
            )
            # adjust the length if the audio is short
            p_len = min(audio0.shape[0] // self.window, feats.shape[1])
            if pitch_guidance:
                feats0 = F.interpolate(feats0.permute(0, 2, 1), scale_factor=2).permute(
                    0, 2, 1
                )
                pitch, pitchf = pitch[:, :p_len], pitchf[:, :p_len].float()
                # Pitch protection blending
                if protect < 0.5 or clear_protect > protect:
                    pitchff = pitchf.clone()
                    pitchff[pitchf > 0] = 1
                    pitchff[pitchf < 1] = protect
                    if clear_protect > protect:
                        # Per-frame protection: breath and whisper frames are
                        # almost silent, and converting them with the target
                        # voice produces the "robot breathing" artefact, so
                        # more of the original content is kept there.
                        quiet = _quiet_frames(audio0, self.window, pitchff.shape[1])
                        if quiet is not None and quiet.any():
                            indices = torch.from_numpy(
                                np.flatnonzero(quiet)
                            ).long().to(pitchff.device)
                            pitchff[0, indices] = float(clear_protect)
                    feats = feats * pitchff.unsqueeze(-1) + feats0 * (
                        1 - pitchff.unsqueeze(-1)
                    )
                    feats = feats.to(feats0.dtype)
            else:
                pitch, pitchf = None, None
            p_len = torch.tensor([p_len], device=self.device).long()
            audio1 = (
                (net_g.infer(feats.float(), p_len, pitch, pitchf, sid)[0][0, 0])
                .data.cpu()
                .float()
                .numpy()
            )
            # clean up
            del feats, feats0, p_len
        if self.metrics is not None:
            self.metrics["inference_seconds"] = round(
                self.metrics.get("inference_seconds", 0.0)
                + time.perf_counter()
                - _inference_started,
                4,
            )
            self.metrics["segments"] = int(self.metrics.get("segments", 0)) + 1
        return audio1

    def _retrieve_speaker_embeddings(
        self,
        feats,
        index,
        big_npy,
        index_rate,
        smoothing: float = 0.0,
        frame_offset: int = None,
        cache: dict = None,
    ):
        npy = feats[0].cpu().numpy()
        score, ix = index.search(npy, k=8)
        weight = np.square(1 / score)
        weight /= weight.sum(axis=1, keepdims=True)
        npy = np.sum(big_npy[ix] * np.expand_dims(weight, axis=2), axis=1)
        if cache is not None and frame_offset is not None and smoothing > 0:
            # Streaming: the same absolute frames appear again in the next
            # window, so blending them with the previous result keeps the
            # retrieved timbre continuous instead of jumping between the
            # nearest neighbours of every block.
            smoothed = npy.copy()
            for row in range(npy.shape[0]):
                key = int(frame_offset) + row
                previous = cache.get(key)
                if previous is not None:
                    smoothed[row] = smoothing * previous + (1.0 - smoothing) * npy[row]
                cache[key] = smoothed[row]
            npy = smoothed
        # FAISS scores/index data can promote this array to float64. Metal
        # rejects doubles during transfer, before operator fallback can run.
        if self.device == "mps":
            npy = npy.astype(np.float32)
        feats = (
            torch.from_numpy(npy).unsqueeze(0).to(self.device) * index_rate
            + (1 - index_rate) * feats
        )
        return feats

    def pipeline(
        self,
        model,
        net_g,
        sid,
        audio,
        pitch,
        f0_method,
        file_index,
        index_rate,
        pitch_guidance,
        volume_envelope,
        version,
        protect,
        f0_autotune,
        f0_autotune_strength,
        proposed_pitch,
        proposed_pitch_threshold,
        pad_s=None,
        normalize=True,
        speaker_index=None,
        speaker_bank=None,
        pre_filtered=False,
        f0_min=None,
        f0_max=None,
        octave_protect=False,
        index_smoothing=0.0,
        frame_offset=None,
        embedding_cache=None,
        clear_protect=0.0,
        clip_range=True,
    ):
        """
        The main pipeline function for performing voice conversion.

        Args:
            model: The feature extractor model.
            net_g: The generative model for synthesizing speech.
            sid: Speaker ID for the target voice.
            audio: The input audio signal.
            input_audio_path: Path to the input audio file.
            pitch: Key to adjust the pitch of the F0 contour.
            f0_method: Method to use for F0 estimation.
            file_index: Path to the FAISS index file for speaker embedding retrieval.
            index_rate: Blending rate for speaker embedding retrieval.
            pitch_guidance: Whether to use pitch guidance during voice conversion.
            tgt_sr: Target sampling rate for the output audio.
            resample_sr: Resampling rate for the output audio.
            version: Model version.
            protect: Protection level for preserving the original pitch.
            hop_length: Hop length for F0 estimation methods.
            f0_autotune: Whether to apply autotune to the F0 contour.
        """
        started = time.perf_counter()
        metrics = self.metrics if isinstance(self.metrics, dict) else None
        if metrics is not None:
            metrics.clear()
            metrics.update(
                {
                    "index_used": False,
                    "index_seconds": 0.0,
                    "f0_seconds": 0.0,
                    "inference_seconds": 0.0,
                    "segments": 0,
                    "f0_device": str(getattr(self, "f0_device", None) or self.device),
                    "f0_method": str(f0_method),
                }
            )
        index = speaker_index
        big_npy = speaker_bank
        if (
            index is None
            and file_index != ""
            and os.path.exists(file_index)
            and index_rate > 0
        ):
            if faiss is None:
                print("faiss is not installed; continuing without index retrieval")
            else:
                index_started = time.perf_counter()
                try:
                    index = faiss.read_index(file_index)
                    big_npy = index.reconstruct_n(0, index.ntotal)
                    if metrics is not None:
                        metrics["index_used"] = True
                        metrics["index_seconds"] = round(
                            time.perf_counter() - index_started, 4
                        )
                except Exception as error:
                    print(f"An error occurred reading the FAISS index: {error}")
                    index = big_npy = None
        if pad_s is None:
            t_pad, t_pad_tgt, t_pad2 = self.t_pad, self.t_pad_tgt, self.t_pad2
        else:
            t_pad = max(1, int(self.sample_rate * float(pad_s)))
            t_pad_tgt = max(1, int(self.tgt_sr * float(pad_s)))
            t_pad2 = t_pad * 2
        if pre_filtered:
            # The streaming path filters the microphone signal with a stateful
            # IIR, so the zero-phase filter below would only undo that work
            # and re-introduce a per-block transient.
            audio = np.asarray(audio, dtype=np.float32)
        else:
            audio = signal.filtfilt(bh, ah, audio)
        audio_pad = np.pad(audio, (self.window // 2, self.window // 2), mode="reflect")
        opt_ts = []
        if audio_pad.shape[0] > self.t_max:
            audio_sum = np.zeros_like(audio)
            for i in range(self.window):
                audio_sum += audio_pad[i : i - self.window]
            for t in range(self.t_center, audio.shape[0], self.t_center):
                opt_ts.append(
                    t
                    - self.t_query
                    + np.where(
                        np.abs(audio_sum[t - self.t_query : t + self.t_query])
                        == np.abs(audio_sum[t - self.t_query : t + self.t_query]).min()
                    )[0][0]
                )
        s = 0
        audio_opt = []
        t = None
        audio_pad = np.pad(audio, (t_pad, t_pad), mode="reflect")
        p_len = audio_pad.shape[0] // self.window
        sid = torch.tensor(sid, device=self.device).unsqueeze(0).long()
        if pitch_guidance:
            _f0_started = time.perf_counter()
            pitch, pitchf = self.get_f0(
                audio_pad,
                p_len,
                f0_method,
                pitch,
                f0_autotune,
                f0_autotune_strength,
                proposed_pitch,
                proposed_pitch_threshold,
                f0_min=f0_min,
                f0_max=f0_max,
                octave_protect=octave_protect,
                clip_range=clip_range,
            )
            if metrics is not None:
                metrics["f0_seconds"] = round(time.perf_counter() - _f0_started, 4)
            self._report_progress(0.02)
            pitch = pitch[:p_len]
            pitchf = pitchf[:p_len]
            if self.device == "mps":
                pitchf = pitchf.astype(np.float32)
            pitch = torch.tensor(pitch, device=self.device).unsqueeze(0).long()
            # Embedding tables are 256 rows (0..255). Clamp here so a corrupt
            # F0 frame can never trigger a device-side assert mid-conversion.
            pitch.clamp_(0, 255)
            pitchf = torch.tensor(pitchf, device=self.device).unsqueeze(0).float()
            pitchf = torch.nan_to_num(pitchf, nan=0.0, posinf=0.0, neginf=0.0)
        for t in opt_ts:
            t = t // self.window * self.window
            if pitch_guidance:
                audio_opt.append(
                    self.voice_conversion(
                        model,
                        net_g,
                        sid,
                        audio_pad[s : t + t_pad2 + self.window],
                        pitch[:, s // self.window : (t + t_pad2) // self.window],
                        pitchf[:, s // self.window : (t + t_pad2) // self.window],
                        index,
                        big_npy,
                        index_rate,
                        version,
                        protect,
                        clear_protect=clear_protect,
                        index_smoothing=index_smoothing,
                        frame_offset=(
                            None
                            if frame_offset is None
                            else frame_offset + s // self.window
                        ),
                        embedding_cache=embedding_cache,
                    )[t_pad_tgt:-t_pad_tgt]
                )
            else:
                audio_opt.append(
                    self.voice_conversion(
                        model,
                        net_g,
                        sid,
                        audio_pad[s : t + t_pad2 + self.window],
                        None,
                        None,
                        index,
                        big_npy,
                        index_rate,
                        version,
                        protect,
                        clear_protect=clear_protect,
                        index_smoothing=index_smoothing,
                        frame_offset=(
                            None
                            if frame_offset is None
                            else frame_offset + s // self.window
                        ),
                        embedding_cache=embedding_cache,
                    )[t_pad_tgt:-t_pad_tgt]
                )
            s = t
            self._report_progress(len(audio_opt) / (len(opt_ts) + 1))
        if pitch_guidance:
            audio_opt.append(
                self.voice_conversion(
                    model,
                    net_g,
                    sid,
                    audio_pad[t:],
                    pitch[:, t // self.window :] if t is not None else pitch,
                    pitchf[:, t // self.window :] if t is not None else pitchf,
                    index,
                    big_npy,
                    index_rate,
                    version,
                    protect,
                    clear_protect=clear_protect,
                    index_smoothing=index_smoothing,
                    frame_offset=(
                        None
                        if frame_offset is None
                        else frame_offset + (0 if t is None else t // self.window)
                    ),
                    embedding_cache=embedding_cache,
                )[t_pad_tgt:-t_pad_tgt]
            )
        else:
            audio_opt.append(
                self.voice_conversion(
                    model,
                    net_g,
                    sid,
                    audio_pad[t:],
                    None,
                    None,
                    index,
                    big_npy,
                    index_rate,
                    version,
                    protect,
                    clear_protect=clear_protect,
                    index_smoothing=index_smoothing,
                    frame_offset=(
                        None
                        if frame_offset is None
                        else frame_offset + (0 if t is None else t // self.window)
                    ),
                    embedding_cache=embedding_cache,
                )[t_pad_tgt:-t_pad_tgt]
            )
        self._report_progress(1.0)
        audio_opt = np.concatenate(audio_opt)
        if volume_envelope != 1:
            audio_opt = AudioProcessor.change_rms(
                audio, self.sample_rate, audio_opt, self.tgt_sr, volume_envelope
            )
        if normalize:
            audio_max = np.abs(audio_opt).max() / 0.99
            if audio_max > 1:
                audio_opt /= audio_max
        if pitch_guidance:
            del pitch, pitchf
        del sid
        if metrics is not None:
            metrics["pipeline_seconds"] = round(time.perf_counter() - started, 4)
        if torch.cuda.is_available() and not getattr(self, "realtime", False):
            torch.cuda.empty_cache()
        return audio_opt

    def _report_progress(self, fraction: float) -> None:
        callback = getattr(self, "progress_callback", None)
        if callback is not None:
            callback(max(0.0, min(1.0, float(fraction))))
