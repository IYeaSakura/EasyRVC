"""Job inspection, audio delivery and the research console exports."""

from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, StreamingResponse

from .. import retention
from ..config import SUPPORTED_EXTENSIONS
from .deps import db, engine, jobs

router = APIRouter(tags=["jobs"])

CSV_COLUMNS = [
    "created_at",
    "job_id",
    "status",
    "device",
    "f0_device",
    "model",
    "input",
    "audio_seconds",
    "run",
    "elapsed_seconds",
    "rtf",
    "speed_x",
    "f0_seconds",
    "inference_seconds",
    "peak_vram_mb",
    "cpu_percent",
    "pitch",
    "index_rate",
    "protect",
    "rms_mix",
    "f0_method",
    "log_count",
    "last_log",
]


@router.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    job = jobs().get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    return job


@router.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    if not jobs().cancel(job_id):
        raise HTTPException(status_code=409, detail="任务不存在或已经结束")
    return {"ok": True}


@router.get("/api/jobs/{job_id}/logs")
def job_logs(job_id: str):
    job = db().get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"logs": job.get("logs") or []}


@router.get("/api/jobs/{job_id}/input")
def job_input(job_id: str):
    job = db().get(job_id)
    if not job or not job.get("input_path"):
        raise HTTPException(status_code=404, detail="输入音频不存在")
    path = Path(job["input_path"])
    if not path.is_file():
        raise HTTPException(status_code=404, detail="输入音频文件已丢失")
    media = SUPPORTED_EXTENSIONS.get(path.suffix.lower(), "application/octet-stream")
    return FileResponse(path, media_type=media, filename=job.get("input_name") or path.name)


@router.get("/api/jobs/{job_id}/segments/{index}/audio")
def job_segment_audio(job_id: str, index: int):
    job = db().get(job_id)
    if not job or job.get("status") != "done":
        raise HTTPException(status_code=404, detail="分段结果尚未就绪")
    for segment in (job.get("metrics") or {}).get("segment_files") or []:
        if int(segment.get("index", -1)) == int(index):
            path = Path(segment.get("path", ""))
            if path.is_file():
                return FileResponse(
                    path,
                    media_type="audio/wav",
                    filename=f"easyrvc-{job_id}-segment-{index:03d}.wav",
                )
    raise HTTPException(status_code=404, detail="分段文件不存在")


@router.get("/api/jobs/{job_id}/stems/{name}")
def job_stem(job_id: str, name: str):
    if name not in ("vocals", "accompaniment"):
        raise HTTPException(status_code=404, detail="未知音轨")
    job = db().get(job_id)
    if not job or job.get("status") != "done":
        raise HTTPException(status_code=404, detail="分离结果尚未完成")
    for item in (job.get("metrics") or {}).get("stem_files") or []:
        if item.get("name") == name:
            path = Path(item.get("path", ""))
            if path.is_file():
                return FileResponse(
                    path, media_type="audio/wav", filename=f"easyrvc-{job_id}-{name}.wav"
                )
    raise HTTPException(status_code=404, detail="音轨文件不存在")


@router.get("/api/jobs/{job_id}/audio")
def job_audio(job_id: str, format: str = "wav"):
    job = db().get(job_id)
    if not job or job.get("status") != "done":
        raise HTTPException(status_code=404, detail="转换结果尚未就绪")
    if format.lower() == "mp3":
        path = jobs().ensure_mp3(job)
        if path is None:
            raise HTTPException(status_code=501, detail="MP3 编码器不可用，请下载 WAV")
        return FileResponse(path, media_type="audio/mpeg", filename=f"easyrvc-{job_id}.mp3")
    if not job.get("output_path"):
        raise HTTPException(status_code=404, detail="输出文件不存在")
    path = Path(job["output_path"])
    if not path.is_file():
        raise HTTPException(status_code=404, detail="输出文件已丢失")
    return FileResponse(path, media_type="audio/wav", filename=f"easyrvc-{job_id}.wav")


@router.get("/api/history")
def history(
    limit: int = 50,
    offset: int = 0,
    device: str | None = None,
    status: str | None = None,
):
    return {
        "jobs": jobs().list(limit=limit, offset=offset, device=device, status=status),
        "stats": db().stats(),
    }


@router.get("/api/stats")
def stats():
    data = db().stats()
    data["system"] = engine().system_info()
    return data


@router.get("/api/history.csv")
def history_csv():
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(CSV_COLUMNS)
    for job in db().recent_done(2000):
        for row in _csv_rows(job):
            writer.writerow(row)
    response = StreamingResponse(
        iter([buffer.getvalue()]), media_type="text/csv; charset=utf-8"
    )
    response.headers["Content-Disposition"] = 'attachment; filename="easyrvc-research.csv"'
    return response


@router.delete("/api/history")
def clear_history():
    db().delete_all()
    return {"ok": True}


@router.delete("/api/history/{job_id}")
def delete_history(job_id: str):
    """Remove one record and everything it wrote to disk."""
    job = db().get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="记录不存在")
    if job.get("status") in retention.LIVE_STATES:
        raise HTTPException(status_code=409, detail="任务还在跑，先取消再删除")
    freed = retention.delete_job(db(), job)
    return {"ok": True, "id": job_id, "freed_bytes": freed}


@router.post("/api/history/delete")
def delete_history_batch(payload: dict[str, Any]):
    """Batch delete; in-flight jobs are skipped instead of failing the request."""
    ids = payload.get("ids")
    if not isinstance(ids, list) or not ids:
        raise HTTPException(status_code=422, detail="ids 必须是非空数组")
    removed: list[str] = []
    skipped: list[str] = []
    freed = 0
    for raw in ids[:500]:
        job = db().get(str(raw))
        if job is None or job.get("status") in retention.LIVE_STATES:
            skipped.append(str(raw))
            continue
        freed += retention.delete_job(db(), job)
        removed.append(str(raw))
    return {
        "ok": True,
        "removed": len(removed),
        "skipped": skipped,
        "freed_bytes": freed,
    }


@router.post("/api/history/cleanup")
def cleanup_history():
    """Run the retention sweep now (same rules as the automatic one)."""
    return {"ok": True, **retention.sweep(db())}


@router.get("/api/settings/retention")
def retention_settings():
    policy = retention.load()
    return {"ok": True, **policy.as_dict(), **retention.usage(db())}


@router.put("/api/settings/retention")
def retention_settings_update(payload: dict[str, Any]):
    """Save the limits and sweep immediately so the effect is visible."""
    try:
        days = max(0.0, float(payload.get("days", retention.DEFAULT_DAYS)))
        max_mb = max(0.0, float(payload.get("max_mb", retention.DEFAULT_MAX_MB)))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="天数与大小必须是数字") from exc
    policy = retention.save(retention.Policy(days=days, max_mb=max_mb))
    swept = retention.sweep(db(), policy=policy)
    return {"ok": True, **policy.as_dict(), **retention.usage(db()), "sweep": swept}


def _csv_rows(job: dict) -> list[list]:
    """One row per benchmark run; a single-run job still gets one row."""
    params = job.get("params") or {}
    metrics = job.get("metrics") or {}
    logs = job.get("logs") or []
    last_log = (logs[-1] or {}).get("message", "") if logs else ""
    runs = job.get("runs") or [{}]
    rows = []
    for run in runs:
        rows.append(
            [
                job.get("created_at"),
                job.get("id"),
                job.get("status"),
                job.get("device"),
                job.get("f0_device"),
                job.get("model_label"),
                job.get("input_name"),
                job.get("input_duration"),
                run.get("run", ""),
                run.get("elapsed_s", job.get("elapsed")),
                run.get("rtf", metrics.get("rtf")),
                run.get("speed_x", metrics.get("speed_x")),
                run.get("f0_s"),
                run.get("inference_s"),
                run.get("peak_vram_mb"),
                run.get("cpu_percent"),
                params.get("pitch"),
                params.get("index_rate"),
                params.get("protect"),
                params.get("rms_mix"),
                params.get("f0_method"),
                len(logs),
                last_log,
            ]
        )
    return rows
