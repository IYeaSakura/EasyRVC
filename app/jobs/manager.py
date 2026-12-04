"""Job manager: records, two lanes, logging, cancellation, read API."""

from __future__ import annotations

import queue
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from ..audio import AudioError, encode_mp3
from ..config import JOB_DIR, ModelState
from ..db import Database
from ..engine import ConversionCancelled, EngineError, RVCEngine
from ..logging_setup import LOGGER
from ..songfetch import FetchCancelled, SongError
from .base import TaskContext, TaskRunner
from .tasks import ConvertTask, FetchTask, SeparateTask

LANE_DEFAULT = "default"
LANE_IO = "io"


def default_runners() -> list[TaskRunner]:
    return [SeparateTask(), FetchTask(), ConvertTask()]


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _with_percent(detail: str, fraction: float) -> str:
    """``Demucs 分离人声 / 伴奏…`` + ``42%`` — the stage label stays clean."""
    text = (detail or "").strip()
    if not text or "%" in text or fraction <= 0.0 or fraction >= 1.0:
        return text
    return f"{text.rstrip('…').rstrip('.').strip()} · {fraction * 100:.0f}%"


class JobManager:
    # Logs used to be rewritten to SQLite on every single line (on top of the
    # progress update), which doubled the write rate of a long job. Flush at
    # most this often; progress writes carry the current log snapshot anyway.
    LOG_FLUSH_SECONDS = 0.75

    def __init__(
        self,
        db: Database,
        engine: RVCEngine,
        runners: Iterable[TaskRunner] | None = None,
    ):
        self.db = db
        self.engine = engine
        self._runners = list(runners or default_runners())
        self._queues: dict[str, queue.Queue[str | None]] = {}
        self._threads: list[threading.Thread] = []
        self._cancelled: set[str] = set()
        self._lock = threading.RLock()
        self._stopping = False
        self._last_progress: dict[str, tuple[str, float, float]] = {}
        self._logs: dict[str, list[dict[str, Any]]] = {}
        self._started: dict[str, float] = {}
        self._log_flushed: dict[str, float] = {}
        self._last_sweep = 0.0
        self._start_workers()

    # ------------------------------------------------------------------ setup
    def _start_workers(self) -> None:
        for lane in self._lanes():
            self._queues[lane] = queue.Queue()
            thread = threading.Thread(
                target=self._work,
                args=(lane,),
                name=f"easyrvc-{lane}",
                daemon=True,
            )
            thread.start()
            self._threads.append(thread)

    def _lanes(self) -> list[str]:
        seen: list[str] = []
        for runner in self._runners:
            if runner.lane not in seen:
                seen.append(runner.lane)
        return seen or [LANE_DEFAULT]

    def runner_for(self, params: dict[str, Any]) -> TaskRunner:
        for runner in self._runners:
            if runner.matches(params):
                return runner
        raise RuntimeError(f"没有可处理该任务的 runner：{params.get('task')!r}")

    # -------------------------------------------------------------------- log
    def log(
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
                    "elapsed_s": round(
                        time.perf_counter()
                        - self._started.get(job_id, time.perf_counter()),
                        4,
                    ),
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

    # ---------------------------------------------------------------- progress
    def report(self, job_id: str, stage: str, fraction: float, detail: str) -> None:
        now = time.monotonic()
        with self._lock:
            previous = self._last_progress.get(job_id)
            if previous:
                last_stage, last_value, last_at = previous
                if (
                    stage == last_stage
                    and fraction - last_value < 0.015
                    and now - last_at < 0.6
                ):
                    return
            self._last_progress[job_id] = (stage, fraction, now)
        # Append the log line and persist it together with the progress in a
        # single UPDATE instead of writing the same row twice. The percentage
        # goes into the line so a log stays readable after the bar is gone.
        self.log(job_id, _with_percent(detail, fraction), stage=stage, persist=False)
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

    # ----------------------------------------------------------------- create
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
        keep_accompaniment: bool = True,
        vocal_gain_db: float = 0.0,
        accompaniment_gain_db: float = 0.0,
        segment_seconds: int = 0,
        segment_action: str = "merge",
        f0_min: int = 55,
        f0_max: int = 1100,
        f0_clip: bool = True,
        octave_protect: bool = True,
        index_smoothing: float = 0.75,
        clear_protect: float = 0.33,
        post_chain: bool = False,
        loudness_normalize: bool = False,
        separation_backend: str = "htdemucs",
        separation_shifts: int = 1,
        separation_overlap: float = 0.25,
        residual_suppression: float = 0.0,
        denoise: float = 0.0,
        extra_params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Queue a conversion (or separation/TTS, marked through ``extra_params``)."""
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
            "keep_accompaniment": bool(keep_accompaniment),
            "vocal_gain_db": round(float(vocal_gain_db), 2),
            "accompaniment_gain_db": round(float(accompaniment_gain_db), 2),
            "segment_seconds": int(segment_seconds),
            "segment_action": segment_action,
            "f0_min": int(f0_min),
            "f0_max": int(f0_max),
            "f0_clip": bool(f0_clip),
            "octave_protect": bool(octave_protect),
            "index_smoothing": round(float(index_smoothing), 3),
            "clear_protect": round(float(clear_protect), 3),
            "post_chain": bool(post_chain),
            "loudness_normalize": bool(loudness_normalize),
            "separation_backend": str(separation_backend),
            "separation_shifts": int(separation_shifts),
            "separation_overlap": round(float(separation_overlap), 3),
            "residual_suppression": round(float(residual_suppression), 3),
            "denoise": round(float(denoise), 3),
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
        self._track(job_id)
        self.log(
            job_id,
            f"任务创建 · {Path(input_name).name}"
            f" · {model.manifest.get('name', model.id)}"
            f" · {device.upper()} / F0 {f0_device.upper()}",
            stage="queued",
        )
        if params.get("source") == "tts":
            self.log(
                job_id,
                f"TTS 基础语音 · {params.get('tts_engine', '?')}"
                f" / {params.get('tts_voice', '?')}"
                f" · 合成 {params.get('tts_synth_s', '?')}s",
                stage="tts",
            )
        self._enqueue(job_id, self.runner_for(params))
        return job

    def create_fetch(
        self,
        *,
        url: str,
        platform: str = "",
        song_id: str = "",
        album_id: str = "",
        title: str = "",
        artist: str = "",
        query: str = "",
        start: float = 0.0,
        duration: float = 0.0,
        fallback: bool = True,
        sources: Any = None,
    ) -> dict[str, Any]:
        """Queue a get-song task: download from a music source, extract audio."""
        job_id = uuid.uuid4().hex[:12]
        (JOB_DIR / job_id).mkdir(parents=True, exist_ok=True)
        label = title or url
        params = {
            "task": "song_fetch",
            "url": url,
            "platform": platform,
            "song_id": song_id,
            "album_id": album_id,
            "title": title,
            "artist": artist,
            "query": query or title,
            "start": round(float(start or 0), 3),
            "duration": round(float(duration or 0), 3),
            "fallback": bool(fallback),
            "sources": list(sources or ()),
        }
        job = self.db.create(
            {
                "id": job_id,
                "status": "queued",
                "stage": "排队中",
                "progress": 0.0,
                "device": "cpu",
                "f0_device": "cpu",
                "model_id": "song",
                "model_label": "取歌",
                "input_name": label[:180],
                "params": params,
            }
        )
        self._track(job_id)
        self.log(
            job_id,
            f"取歌任务 · {label} · {platform or '自动识别来源'}",
            stage="queued",
        )
        self._enqueue(job_id, self.runner_for(params))
        return job

    def _track(self, job_id: str) -> None:
        self._logs[job_id] = []
        self._started[job_id] = time.perf_counter()
        self._log_flushed[job_id] = 0.0

    def _enqueue(self, job_id: str, runner: TaskRunner) -> None:
        lane = runner.lane if runner.lane in self._queues else LANE_DEFAULT
        self._queues[lane].put(job_id)

    # ------------------------------------------------------------------ queue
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
        for worker in self._queues.values():
            worker.put(None)
        for thread in self._threads:
            thread.join(timeout=5)

    def _work(self, lane: str) -> None:
        worker = self._queues[lane]
        while True:
            job_id = worker.get()
            if job_id is None:
                return
            job = self.db.get(job_id)
            if not job or job["status"] == "cancelled":
                continue
            self._execute(job)

    def _execute(self, job: dict[str, Any]) -> None:
        """Run one job, mapping every failure onto the job record."""
        job_id = job["id"]
        started = time.perf_counter()
        try:
            runner = self.runner_for(job.get("params") or {})
        except RuntimeError as exc:
            self._write(job_id, status="failed", stage="任务失败", error=str(exc))
            self._release(job_id)
            return
        context = TaskContext(
            manager=self,
            job=job,
            directory=JOB_DIR / job_id,
            started=started,
        )
        try:
            runner.run(context)
        except (ConversionCancelled, FetchCancelled):
            self._write(
                job_id,
                status="cancelled",
                stage="已取消",
                error="用户取消",
                elapsed=context.elapsed(),
            )
            self.log(job_id, "任务已取消", stage="cancelled", level="warning")
        except (EngineError, AudioError, SongError) as exc:
            self._write(
                job_id,
                status="failed",
                stage=runner.failed_stage,
                error=str(exc),
                elapsed=context.elapsed(),
            )
            self.log(job_id, f"{runner.failed_stage}：{exc}", stage="failed", level="error")
        except Exception as exc:  # unexpected failure is still a recorded result
            self._write(
                job_id,
                status="failed",
                stage=runner.failed_stage,
                error=f"{type(exc).__name__}: {exc}",
                elapsed=context.elapsed(),
            )
            self.log(
                job_id,
                f"{runner.failed_stage}异常：{type(exc).__name__}: {exc}",
                stage="failed",
                level="error",
            )
        finally:
            with self._lock:
                self._cancelled.discard(job_id)
            self._release(job_id)
            self._sweep_after_job()

    def _sweep_after_job(self) -> None:
        """Keep the disk inside the retention policy without a timer of its own."""
        now = time.monotonic()
        if now - self._last_sweep < 120:
            return
        self._last_sweep = now
        from .. import retention

        try:
            retention.sweep(self.db)
        except Exception:  # cleanup must never fail a finished job
            LOGGER.debug("retention sweep after job failed", exc_info=True)

    def _write(self, job_id: str, **fields: Any) -> dict[str, Any] | None:
        """Update a record, tolerating a database closed by a process shutdown."""
        try:
            return self.db.update(job_id, **fields)
        except sqlite3.ProgrammingError:
            LOGGER.debug("database closed while finishing job=%s", job_id)
            return None

    # --------------------------------------------------------------- read API
    @staticmethod
    def public(job: dict[str, Any], include_logs: bool = True) -> dict[str, Any]:
        data = dict(job)
        if data.get("input_path"):
            data["input_url"] = f"/api/jobs/{data['id']}/input"
        if data.get("output_path"):
            data["audio_url"] = f"/api/jobs/{data['id']}/audio"
        if data.get("mp3_path"):
            data["mp3_url"] = f"/api/jobs/{data['id']}/audio?format=mp3"
        metrics = data.get("metrics")
        if isinstance(metrics, dict):
            data["metrics"] = metrics
            JobManager._attach_artifacts(data, dict(metrics))
        data.pop("input_path", None)
        data.pop("output_path", None)
        data.pop("mp3_path", None)
        data["logs"] = (data.get("logs") or []) if include_logs else []
        return data

    @staticmethod
    def _attach_artifacts(job: dict[str, Any], metrics: dict[str, Any]) -> None:
        """Turn on-disk paths into URLs the browser can load."""
        job_id = job["id"]
        raw_stems = metrics.pop("stem_files", [])
        if raw_stems:
            job["stems"] = [
                {"name": item.get("name"), "url": f"/api/jobs/{job_id}/stems/{item.get('name')}"}
                for item in raw_stems
            ]
        raw_segments = metrics.pop("segment_files", [])
        segments = []
        for segment in raw_segments:
            item = dict(segment)
            item["audio_url"] = f"/api/jobs/{job_id}/segments/{item.get('index', 1)}/audio"
            item.pop("path", None)
            segments.append(item)
        if segments:
            job["segments"] = segments

    def get(self, job_id: str) -> dict[str, Any] | None:
        job = self.db.get(job_id)
        return self.public(job) if job else None

    def list(
        self,
        limit: int = 50,
        offset: int = 0,
        device: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        return [
            self.public(job, include_logs=False)
            for job in self.db.list(limit, offset, device, status)
        ]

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
