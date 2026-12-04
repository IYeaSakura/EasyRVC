"""Single-worker conversion queue with persistent research records."""

from __future__ import annotations

import queue
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import audio as audio_io
from .audio import AudioError, encode_mp3, probe_audio
from .config import JOB_DIR, ModelState
from .db import Database
from .logging_setup import LOGGER
from .engine import (
    ConversionCancelled,
    ConversionRequest,
    EngineError,
    RVCEngine,
)


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class JobManager:
    # Logs used to be rewritten to SQLite on every single line (on top of the
    # progress update), which doubled the write rate of a long job. Flush at
    # most this often; progress writes carry the current log snapshot anyway.
    LOG_FLUSH_SECONDS = 0.75

    def __init__(self, db: Database, engine: RVCEngine):
        self.db = db
        self.engine = engine
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._cancelled: set[str] = set()
        self._lock = threading.RLock()
        self._worker = threading.Thread(
            target=self._run, name="easyrvc-worker", daemon=True
        )
        self._stopping = False
        self._last_progress: dict[str, tuple[str, float, float]] = {}
        self._logs: dict[str, list[dict[str, Any]]] = {}
        self._started: dict[str, float] = {}
        self._log_flushed: dict[str, float] = {}
        self._worker.start()

    # ------------------------------------------------------------------ log
    def _log(
        self,
        job_id: str,
        message: str,
        stage: str = "",
        level: str = "info",
        persist: bool = True,
    ) -> None:
        """Append a structured, timestamped line for the research console."""
        now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        snapshot: list[dict[str, Any]] = []
        flush = False
        with self._lock:
            entries = self._logs.setdefault(job_id, [])
            entries.append(
                {
                    "t": now,
                    "elapsed_s": round(time.perf_counter() - self._started.get(job_id, time.perf_counter()), 4),
                    "stage": stage,
                    "level": level,
                    "message": message,
                }
            )
            if len(entries) > 400:
                del entries[:-400]
            if persist:
                last = self._log_flushed.get(job_id, 0.0)
                flush = time.monotonic() - last >= self.LOG_FLUSH_SECONDS
                if flush:
                    self._log_flushed[job_id] = time.monotonic()
                    snapshot = list(entries)
        LOGGER.debug("job=%s stage=%s %s", job_id, stage, message)
        if flush:
            try:
                self.db.update(job_id, logs=snapshot)
            except Exception:
                pass

    def _flush_logs(self, job_id: str) -> None:
        """Persist the current in-memory log tail immediately (terminal states)."""
        with self._lock:
            snapshot = list(self._logs.get(job_id, []))
            self._log_flushed[job_id] = time.monotonic()
        if not snapshot:
            return
        try:
            self.db.update(job_id, logs=snapshot)
        except Exception:
            pass

    def _release(self, job_id: str) -> None:
        """Drop per-job memory after the record has been written."""
        self._flush_logs(job_id)
        with self._lock:
            self._logs.pop(job_id, None)
            self._started.pop(job_id, None)
            self._log_flushed.pop(job_id, None)
            self._last_progress.pop(job_id, None)

    # ------------------------------------------------------------------ queue
    def create(
        self,
        *,
        input_path: Path,
        input_name: str,
        model: ModelState,
        device: str,
        f0_device: str,
        pitch: int,
        index_rate: float,
        protect: float,
        rms_mix: float,
        f0_method: str,
        runs: int,
        keep_accompaniment: bool = True,
        vocal_gain_db: float = 0.0,
        accompaniment_gain_db: float = 0.0,
        segment_seconds: int = 0,
        segment_action: str = "merge",
        extra_params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        job_id = uuid.uuid4().hex[:12]
        directory = JOB_DIR / job_id
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / ("input" + Path(input_name).suffix.lower())
        if input_path != target:
            input_path.replace(target)
        params = {
            "pitch": int(pitch),
            "index_rate": round(float(index_rate), 3),
            "protect": round(float(protect), 3),
            "rms_mix": round(float(rms_mix), 3),
            "f0_method": f0_method,
            "runs": int(runs),
            "keep_accompaniment": bool(keep_accompaniment),
            "vocal_gain_db": round(float(vocal_gain_db), 2),
            "accompaniment_gain_db": round(float(accompaniment_gain_db), 2),
            "segment_seconds": int(segment_seconds),
            "segment_action": segment_action,
        }
        if extra_params:
            params.update(extra_params)
        job = self.db.create(
            {
                "id": job_id,
                "status": "queued",
                "stage": "排队中",
                "progress": 0.0,
                "device": device,
                "f0_device": f0_device,
                "model_id": model.id,
                "model_label": model.manifest.get("name", model.id),
                "input_name": Path(input_name).name,
                "input_path": str(target),
                "params": params,
            }
        )
        self._logs[job_id] = []
        self._started[job_id] = time.perf_counter()
        self._log_flushed[job_id] = 0.0
        self._log(
            job_id,
            f"任务创建 · {Path(input_name).name} · {model.manifest.get('name', model.id)} · {device.upper()} / F0 {f0_device.upper()}",
            stage="queued",
        )
        if extra_params and extra_params.get("source") == "tts":
            self._log(
                job_id,
                f"TTS 基础语音 · {extra_params.get('tts_engine', '?')} / {extra_params.get('tts_voice', '?')} · 合成 {extra_params.get('tts_synth_s', '?')}s",
                stage="tts",
            )
        self._queue.put(job_id)
        return job

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            job = self.db.get(job_id)
            if not job:
                return False
            if job["status"] in ("done", "failed", "cancelled", "interrupted"):
                return False
            self._cancelled.add(job_id)
        if job["status"] == "queued":
            self.db.update(
                job_id,
                status="cancelled",
                stage="已取消",
                error="用户取消",
                progress=0.0,
            )
        return True

    def is_cancelled(self, job_id: str) -> bool:
        with self._lock:
            return job_id in self._cancelled

    def submit_cancel(self, job_id: str) -> bool:
        return self.cancel(job_id)

    def shutdown(self) -> None:
        self._stopping = True
        self._queue.put(None)
        self._worker.join(timeout=5)

    # ----------------------------------------------------------------- worker
    def _run(self) -> None:
        while True:
            job_id = self._queue.get()
            if job_id is None:
                return
            job = self.db.get(job_id)
            if not job:
                continue
            if job["status"] == "cancelled":
                continue
            self._process(job)

    def _progress(self, job_id: str, stage: str, fraction: float, detail: str) -> None:
        now = time.monotonic()
        with self._lock:
            previous = self._last_progress.get(job_id)
            if previous:
                last_stage, last_value, last_at = previous
                if stage == last_stage and fraction - last_value < 0.015 and now - last_at < 0.6:
                    return
            self._last_progress[job_id] = (stage, fraction, now)
        # Append the log line and persist it together with the progress in a
        # single UPDATE instead of writing the same row twice.
        self._log(job_id, detail, stage=stage, persist=False)
        with self._lock:
            snapshot = list(self._logs.get(job_id, []))
            self._log_flushed[job_id] = time.monotonic()
        self.db.update(
            job_id,
            status="running",
            stage=detail,
            progress=max(0.0, min(1.0, fraction)),
            logs=snapshot,
        )

    def _process(self, job: dict[str, Any]) -> None:
        job_id = job["id"]
        started = time.perf_counter()
        directory = JOB_DIR / job_id
        output_path = directory / "output.wav"
        params = job.get("params") or {}

        if params.get("task") == "separate":
            self._process_separation(job, started, directory)
            return

        try:
            self.db.update(
                job_id,
                status="running",
                stage="准备输入音频…",
                progress=0.01,
            )
            self._log(job_id, "开始处理任务", stage="start")
            try:
                info = probe_audio(job["input_path"])
                self.db.update(job_id, input_duration=round(info.duration, 3))
                self._log(job_id, f"输入音频 {info.duration:.3f}s · {info.sample_rate} Hz · {getattr(info, 'channels', '—')} ch", stage="probe")
            except Exception:
                pass

            request = ConversionRequest(
                input_path=Path(job["input_path"]),
                output_path=output_path,
                device=job["device"],
                f0_device=job["f0_device"],
                pitch=int(params.get("pitch", 0)),
                index_rate=float(params.get("index_rate", 0.3)),
                protect=float(params.get("protect", 0.33)),
                rms_mix=float(params.get("rms_mix", 1.0)),
                f0_method=str(params.get("f0_method", "rmvpe")),
                runs=int(params.get("runs", 1)),
                model_id=job["model_id"],
                keep_accompaniment=bool(params.get("keep_accompaniment", True)),
                vocal_gain_db=float(params.get("vocal_gain_db", 0.0)),
                accompaniment_gain_db=float(
                    params.get("accompaniment_gain_db", 0.0)
                ),
                segment_seconds=int(params.get("segment_seconds", 0)),
                segment_action=str(params.get("segment_action", "merge")),
            )
            self._log(
                job_id,
                f"参数 pitch={request.pitch} · index={request.index_rate:.2f} · protect={request.protect:.2f} · RMS={request.rms_mix:.2f} · 分段 {request.segment_seconds or 'off'}s/{request.segment_action}",
                stage="config",
            )
            result = self.engine.convert(
                request,
                progress=lambda stage, fraction, detail: self._progress(
                    job_id, stage, fraction, detail
                ),
                cancel=lambda: self.is_cancelled(job_id),
            )
            elapsed = time.perf_counter() - started
            self.db.update(
                job_id,
                status="done",
                stage="转换完成",
                progress=1.0,
                output_path=str(result.output_path),
                metrics=result.metrics,
                runs=result.runs,
                elapsed=elapsed,
                input_duration=result.metrics.get("audio_duration_s", 0),
            )
            peak = result.metrics.get("peak_vram_mb")
            self._log(
                job_id,
                f"转换完成 · {elapsed:.2f}s · RTF {result.metrics.get('rtf', '—')} · F0 {result.metrics.get('f0_seconds', '—')}s · 推理 {result.metrics.get('inference_seconds', '—')}s"
                + (f" · 峰值显存 {peak}MB" if peak else ""),
                stage="done",
            )
        except ConversionCancelled:
            self.db.update(
                job_id,
                status="cancelled",
                stage="已取消",
                error="用户取消",
                elapsed=time.perf_counter() - started,
            )
            self._log(job_id, "任务已取消", stage="cancelled", level="warning")
        except (EngineError, AudioError) as exc:
            self.db.update(
                job_id,
                status="failed",
                stage="转换失败",
                error=str(exc),
                elapsed=time.perf_counter() - started,
            )
            self._log(job_id, f"转换失败：{exc}", stage="failed", level="error")
        except Exception as exc:  # unexpected failure is still a recorded result
            self.db.update(
                job_id,
                status="failed",
                stage="转换失败",
                error=f"{type(exc).__name__}: {exc}",
                elapsed=time.perf_counter() - started,
            )
            self._log(job_id, f"转换异常：{type(exc).__name__}: {exc}", stage="failed", level="error")
        finally:
            with self._lock:
                self._cancelled.discard(job_id)
            self._release(job_id)

    def _process_separation(self, job: dict[str, Any], started: float, directory: Path) -> None:
        """Demucs-only job: write vocals and accompaniment, no RVC inference."""
        job_id = job["id"]
        try:
            self.db.update(job_id, status="running", stage="正在分离人声与伴奏…", progress=0.02)
            self._log(job_id, f"分离输入：{Path(job['input_path']).name}", stage="separate")
            self._log(job_id, "开始 Demucs 人声分离", stage="separate")
            from . import separator

            if not separator.status()["ready"]:
                raise EngineError(
                    "人声分离未就绪：请运行 scripts/download_models.py --separator"
                )
            result = separator.separate(
                Path(job["input_path"]),
                directory / "separation",
                device="cuda" if job["device"] == "gpu" else "cpu",
                progress=lambda fraction, detail: self._progress(job_id, "separate", fraction, detail),
                cancel=lambda: self.is_cancelled(job_id),
            )
            vocals_path = directory / "vocals.wav"
            accompaniment_path = directory / "accompaniment.wav"
            audio_io.write_wav_stereo(vocals_path, result.vocals, result.sample_rate)
            self._log(job_id, f"写出音轨：{vocals_path.name} / {accompaniment_path.name}", stage="write")
            audio_io.write_wav_stereo(accompaniment_path, result.instrumental, result.sample_rate)
            elapsed = time.perf_counter() - started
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
            self._log(
                job_id,
                f"分离完成 · {result.elapsed:.2f}s · {result.seconds:.2f}s 音频 · {result.sample_rate} Hz",
                stage="done",
            )
            self.db.update(
                job_id,
                status="done",
                stage="分离完成",
                progress=1.0,
                output_path=str(vocals_path),
                metrics=metrics,
                elapsed=elapsed,
                input_duration=round(result.seconds, 3),
            )
        except ConversionCancelled:
            self._log(job_id, "分离已取消", stage="cancelled", level="warning")
            self.db.update(job_id, status="cancelled", stage="已取消", error="用户取消", elapsed=time.perf_counter() - started)
        except (EngineError, AudioError) as exc:
            self.db.update(job_id, status="failed", stage="分离失败", error=str(exc), elapsed=time.perf_counter() - started)
            self._log(job_id, f"分离失败：{exc}", stage="failed", level="error")
        except Exception as exc:
            self.db.update(
                job_id,
                status="failed",
                stage="分离失败",
                error=f"{type(exc).__name__}: {exc}",
                elapsed=time.perf_counter() - started,
            )
            self._log(job_id, f"分离异常：{type(exc).__name__}: {exc}", stage="failed", level="error")
        finally:
            with self._lock:
                self._cancelled.discard(job_id)
            self._release(job_id)

    # --------------------------------------------------------------- read API
    @staticmethod
    def public(job: dict[str, Any], include_logs: bool = True) -> dict[str, Any]:
        job = dict(job)
        if job.get("input_path"):
            job["input_url"] = f"/api/jobs/{job['id']}/input"
        if job.get("output_path"):
            job["audio_url"] = f"/api/jobs/{job['id']}/audio"
        if job.get("mp3_path"):
            job["mp3_url"] = f"/api/jobs/{job['id']}/audio?format=mp3"
        metrics = job.get("metrics")
        if isinstance(metrics, dict):
            metrics = dict(metrics)
            raw_stems = metrics.pop("stem_files", [])
            if raw_stems:
                job["stems"] = [
                    {
                        "name": item.get("name"),
                        "url": f"/api/jobs/{job['id']}/stems/{item.get('name')}",
                    }
                    for item in raw_stems
                ]
            raw_segments = metrics.pop("segment_files", [])
            segments = []
            for segment in raw_segments:
                item = dict(segment)
                item["audio_url"] = (
                    f"/api/jobs/{job['id']}/segments/{item.get('index', 1)}/audio"
                )
                item.pop("path", None)
                segments.append(item)
            if segments:
                job["segments"] = segments
            job["metrics"] = metrics
        job.pop("input_path", None)
        job.pop("output_path", None)
        job.pop("mp3_path", None)
        job["logs"] = (job.get("logs") or []) if include_logs else []
        return job

    def get(self, job_id: str) -> dict[str, Any] | None:
        job = self.db.get(job_id)
        return self.public(job) if job else None

    def list(self, limit: int = 50, offset: int = 0, device: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
        return [self.public(job, include_logs=False) for job in self.db.list(limit, offset, device, status)]

    def ensure_mp3(self, job: dict[str, Any]) -> Path | None:
        output = job.get("output_path")
        if not output:
            return None
        mp3_path = Path(output).with_suffix(".mp3")
        if mp3_path.is_file() and mp3_path.stat().st_size > 0:
            return mp3_path
        try:
            encode_mp3(output, mp3_path)
            self.db.update(job["id"], mp3_path=str(mp3_path))
            return mp3_path
        except Exception:
            return None
