"""Upload a finished local job's artifacts back to the relay."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any, Callable, Iterator

import requests

from .errors import TaskReassigned


class _ProgressReader:
    """File wrapper that reports how many bytes requests has consumed."""

    def __init__(self, handle, size: int, callback: Callable[[int], None]):
        self.handle = handle
        self.size = size
        self.callback = callback

    def read(self, amount: int = -1) -> bytes:
        data = self.handle.read(amount)
        if data:
            self.callback(len(data))
        return data

    def __len__(self) -> int:
        return self.size

    def close(self) -> None:
        self.handle.close()

    def __getattr__(self, name):
        return getattr(self.handle, name)


class ResultUploader:
    """Collects the files a job produced and posts them as one multipart form."""

    def __init__(
        self,
        session: requests.Session,
        relay: str,
        on_progress: Callable[[int, int], None] | None = None,
    ):
        self.session = session
        self.relay = relay.rstrip("/")
        self.on_progress = on_progress
        self.total_bytes = 0
        self._sent = 0

    def upload(self, task: dict[str, Any], job: dict[str, Any], node) -> int:
        """Push wav/mp3/stems/segments of ``job``; returns uploaded bytes."""
        with tempfile.TemporaryDirectory(prefix="easyrvc-upload-") as tmpdir:
            root = Path(tmpdir)
            entries = list(self._collect(task, job, node, root))
            if not entries:
                raise RuntimeError("本地任务没有产生任何结果文件")
            self.total_bytes = sum(path.stat().st_size for _, _, path, _ in entries)
            self._sent = 0
            return self._post(task, job, entries)

    # ------------------------------------------------------------- internals
    def _collect(
        self, task: dict[str, Any], job: dict[str, Any], node, root: Path
    ) -> Iterator[tuple[str, str, Path, str]]:
        job_id = job["id"]
        if task.get("kind") == "separate":
            for stem in job.get("stems") or []:
                name = f"{stem.get('name', 'stem')}.wav"
                path = root / name
                node.download(stem["url"], path)
                yield "stems", name, path, "audio/wav"
            return

        wav = root / "output.wav"
        node.download(f"/api/jobs/{job_id}/audio", wav)
        yield "file", wav.name, wav, "audio/wav"
        mp3 = root / "output.mp3"
        try:
            node.download(f"/api/jobs/{job_id}/audio?format=mp3", mp3)
        except Exception:
            mp3.unlink(missing_ok=True)
        else:
            yield "mp3", mp3.name, mp3, "audio/mpeg"
        for segment in job.get("segments") or []:
            name = f"segment-{int(segment['index']):03d}.wav"
            path = root / name
            try:
                node.download(segment.get("url") or segment.get("audio_url"), path)
            except Exception:
                continue
            yield "segments", name, path, "audio/wav"

    def _post(
        self,
        task: dict[str, Any],
        job: dict[str, Any],
        entries: list[tuple[str, str, Path, str]],
    ) -> int:
        self._report(0)
        handles = []
        files = []
        try:
            for field, name, path, mime in entries:
                handle = path.open("rb")
                handles.append(handle)
                reader = _ProgressReader(handle, path.stat().st_size, self._track)
                files.append((field, (name, reader, mime)))
            metrics = job.get("metrics") or {}
            elapsed = metrics.get(
                "total_s", metrics.get("separation_s", job.get("elapsed", 0))
            )
            response = self.session.post(
                f"{self.relay}/agent/jobs/{task['id']}/complete",
                files=files,
                data={
                    "metrics": json.dumps(metrics, ensure_ascii=False),
                    "elapsed": str(elapsed or 0),
                    "input_duration": str(job.get("input_duration", 0) or 0),
                },
                timeout=300,
            )
        finally:
            for handle in handles:
                try:
                    handle.close()
                except Exception:
                    pass
        if response.status_code == 409:
            raise TaskReassigned(response.text[:200])
        if not response.ok:
            raise RuntimeError(
                f"relay complete failed: {response.status_code} {response.text[:300]}"
            )
        self._report(self.total_bytes)
        return self.total_bytes

    def _track(self, uploaded: int) -> None:
        self._sent += uploaded
        self._report(self._sent)

    def _report(self, uploaded: int) -> None:
        if self.on_progress is not None:
            self.on_progress(uploaded, max(1, self.total_bytes))
