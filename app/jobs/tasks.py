"""Concrete task runners: convert, separate, get-song."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import audio as audio_io
from .. import songfetch
from ..audio import probe_audio
from ..engine import ConversionRequest

from .base import TaskContext, TaskRunner


class ConvertTask(TaskRunner):
    """RVC conversion: optional Demucs separation, inference, remix."""

    task = ""
    lane = "default"
    failed_stage = "转换失败"

    def run(self, context: TaskContext) -> None:
        output_path = context.directory / "output.wav"
        context.update(status="running", stage="准备输入音频…", progress=0.01)
        context.log("开始处理任务", stage="start")
        self._probe(context)
        request = self._request(context, output_path)
        context.log(
            f"参数 pitch={request.pitch} · index={request.index_rate:.2f}"
            f" · protect={request.protect:.2f} · RMS={request.rms_mix:.2f}"
            f" · 分段 {request.segment_seconds or 'off'}s/{request.segment_action}",
            stage="config",
        )
        result = context.manager.engine.convert(
            request, progress=context.progress, cancel=context.cancelled
        )
        metrics = result.metrics or {}
        peak = metrics.get("peak_vram_mb")
        context.log(
            f"转换完成 · {context.elapsed():.2f}s · RTF {metrics.get('rtf', '—')}"
            f" · F0 {metrics.get('f0_seconds', '—')}s"
            f" · 推理 {metrics.get('inference_seconds', '—')}s"
            + (f" · 峰值显存 {peak}MB" if peak else ""),
            stage="done",
        )
        context.complete(
            "转换完成",
            output_path=str(result.output_path),
            metrics=metrics,
            runs=result.runs,
            input_duration=metrics.get("audio_duration_s", 0),
        )

    # ------------------------------------------------------------- internals
    @staticmethod
    def _probe(context: TaskContext) -> None:
        try:
            info = probe_audio(context.job["input_path"])
        except Exception:
            return
        context.update(input_duration=round(info.duration, 3))
        context.log(
            f"输入音频 {info.duration:.3f}s · {info.sample_rate} Hz"
            f" · {getattr(info, 'channels', '—')} ch",
            stage="probe",
        )

    @staticmethod
    def _request(context: TaskContext, output_path: Path) -> ConversionRequest:
        params: dict[str, Any] = context.params
        return ConversionRequest(
            input_path=Path(context.job["input_path"]),
            output_path=output_path,
            device=context.device,
            f0_device=str(context.job.get("f0_device") or "cpu"),
            pitch=int(params.get("pitch", 0)),
            index_rate=float(params.get("index_rate", 0.3)),
            protect=float(params.get("protect", 0.33)),
            rms_mix=float(params.get("rms_mix", 1.0)),
            f0_method=str(params.get("f0_method", "rmvpe")),
            model_id=str(context.job["model_id"]),
            keep_accompaniment=bool(params.get("keep_accompaniment", True)),
            vocal_gain_db=float(params.get("vocal_gain_db", 0.0)),
            accompaniment_gain_db=float(params.get("accompaniment_gain_db", 0.0)),
            segment_seconds=int(params.get("segment_seconds", 0)),
            segment_action=str(params.get("segment_action", "merge")),
            f0_min=int(params.get("f0_min", 55)),
            f0_max=int(params.get("f0_max", 1100)),
            f0_clip=bool(params.get("f0_clip", True)),
            octave_protect=bool(params.get("octave_protect", True)),
            index_smoothing=float(params.get("index_smoothing", 0.75)),
            clear_protect=float(params.get("clear_protect", 0.33)),
            post_chain=bool(params.get("post_chain", False)),
            loudness_normalize=bool(params.get("loudness_normalize", False)),
            separation_backend=str(params.get("separation_backend", "htdemucs")),
            separation_shifts=int(params.get("separation_shifts", 1)),
            separation_overlap=float(params.get("separation_overlap", 0.25)),
            residual_suppression=float(params.get("residual_suppression", 0.0)),
            denoise=float(params.get("denoise", 0.0)),
        )


class SeparateTask(TaskRunner):
    """Demucs only: write vocals and accompaniment, no RVC inference."""

    task = "separate"
    lane = "default"
    failed_stage = "分离失败"

    def run(self, context: TaskContext) -> None:
        from .. import separator

        context.update(status="running", stage="正在分离人声与伴奏…", progress=0.02)
        context.log(f"分离输入：{Path(context.job['input_path']).name}", stage="separate")
        if not separator.status()["ready"]:
            from ..engine import EngineError

            raise EngineError(
                "人声分离未就绪：请运行 scripts/download_models.py --separator"
            )
        params: dict[str, Any] = context.params
        backend = str(params.get("separation_backend", "htdemucs"))
        label = str(separator.BACKENDS.get(backend, {}).get("label") or backend)
        context.log(f"开始 {label} 人声分离", stage="separate")
        result = separator.separate(
            Path(context.job["input_path"]),
            context.directory / "separation",
            device="cuda" if context.gpu else "cpu",
            progress=lambda fraction, detail: context.progress(
                "separate", fraction, detail
            ),
            cancel=context.cancelled,
            backend=backend,
            shifts=int(params.get("separation_shifts", 1)),
            overlap=float(params.get("separation_overlap", 0.25)),
            residual_suppression=float(params.get("residual_suppression", 0.0)),
            denoise=float(params.get("denoise", 0.0)),
        )
        vocals_path = context.directory / "vocals.wav"
        accompaniment_path = context.directory / "accompaniment.wav"
        context.log(f"写出音轨：{vocals_path.name} / {accompaniment_path.name}", stage="write")
        audio_io.write_wav_stereo(vocals_path, result.vocals, result.sample_rate)
        audio_io.write_wav_stereo(accompaniment_path, result.instrumental, result.sample_rate)
        elapsed = context.elapsed()
        metrics = {
            "mode": "separate",
            "separation_s": round(result.elapsed, 3),
            "output_sr": result.sample_rate,
            "audio_duration_s": round(result.seconds, 3),
            "rtf": round(elapsed / max(result.seconds, 0.01), 4),
            "output_channels": 2,
            "stem_files": [
                {"name": "vocals", "path": str(vocals_path)},
                {"name": "accompaniment", "path": str(accompaniment_path)},
            ],
        }
        context.log(
            f"分离完成 · {result.elapsed:.2f}s · {result.seconds:.2f}s 音频"
            f" · {result.sample_rate} Hz",
            stage="done",
        )
        context.complete(
            "分离完成",
            output_path=str(vocals_path),
            metrics=metrics,
            input_duration=round(result.seconds, 3),
        )


class FetchTask(TaskRunner):
    """Get-song: download a recording from a public source and extract its audio."""

    task = "song_fetch"
    # Downloads are network-bound and must not stall a queued conversion.
    lane = "io"
    failed_stage = "取歌失败"

    def run(self, context: TaskContext) -> None:
        params = context.params
        request = songfetch.FetchRequest(
            url=str(params.get("url") or ""),
            platform=str(params.get("platform") or ""),
            song_id=str(params.get("song_id") or ""),
            album_id=str(params.get("album_id") or ""),
            title=str(params.get("title") or ""),
            artist=str(params.get("artist") or ""),
            query=str(params.get("query") or ""),
            start=float(params.get("start") or 0),
            duration=float(params.get("duration") or 0),
            fallback=bool(params.get("fallback", True)),
            sources=tuple(params.get("sources") or ()),
        )
        context.update(status="running", stage="正在解析来源…", progress=0.02)
        context.log(f"开始取歌 · {request.url}", stage="fetch")
        result = songfetch.fetch(
            request,
            context.directory,
            progress=lambda stage, fraction, detail: self._report(
                context, stage, fraction, detail
            ),
            cancel=context.cancelled,
        )
        for attempt in result.attempts:
            if attempt.get("ok"):
                context.log(
                    f"音源命中 · {attempt.get('platform')} · {attempt.get('title') or '—'}",
                    stage="source",
                )
            else:
                context.log(
                    f"音源失败 · {attempt.get('platform')} · {attempt.get('error')}",
                    stage="source",
                    level="warning",
                )
        context.log(
            f"取歌完成 · {result.title}"
            + (f" · {result.artist}" if result.artist else "")
            + f" · {result.duration:.1f}s · 下载 {result.download_s:.1f}s"
            f" · 转码 {result.extract_s:.1f}s",
            stage="done",
        )
        context.complete(
            "取歌完成",
            output_path=result.audio_path,
            mp3_path=result.mp3_path,
            metrics=result.as_metrics(),
            input_duration=round(result.duration, 3),
        )

    @staticmethod
    def _report(
        context: TaskContext, stage: str, fraction: float, detail: str
    ) -> None:
        if context.cancelled():
            raise songfetch.FetchCancelled("用户取消")
        # Leave the last few percent for writing the job record.
        context.progress(stage, 0.02 + max(0.0, min(1.0, fraction)) * 0.96, detail)
