#!/usr/bin/env python
"""Local EasyRVC agent: polls a public relay, runs jobs, uploads results.

Example:
    python -m relay.agent --relay https://relay.example.com \\
        --token "$RELAY_AGENT_TOKEN" --local http://127.0.0.1:7860
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import requests

TERMINAL = {"done", "failed", "cancelled", "interrupted"}
HEARTBEAT_SECONDS = 20.0


class TaskReassigned(RuntimeError):
    """The relay no longer wants this agent to work on the job."""


class _ProgressReader:
    def __init__(self, handle, size: int, callback):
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


class Agent:
    def __init__(
        self,
        relay: str,
        token: str,
        local: str,
        agent_id: str,
        local_key: str = "",
        name: str = "",
        status_file: str = "",
    ):
        self.relay = relay.rstrip("/")
        self.status_file = status_file
        self.local = local.rstrip("/")
        self.token = token
        self.agent_id = agent_id
        self.local_key = local_key
        self.name = name or agent_id
        self.session = requests.Session()
        self.session.headers.update({"X-Agent-Token": token, "X-Agent-Id": agent_id})
        self.state = "starting"
        self.current_job: dict[str, Any] | None = None
        self.last_error = ""
        self.last_poll = 0.0
        self.poll_count = 0
        self.queue_depth = 0
        self.models_count = 0
        self.recent_tasks: list[dict[str, Any]] = []
        self._uploaded = 0
        self._upload_total = 0
        self._last_upload_log = 0.0
        self._heartbeat_stop: threading.Event | None = None
        self._heartbeat_thread: threading.Thread | None = None

    def log(self, message: str) -> None:
        print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)

    def write_status(self, state: str | None = None, **extra: Any) -> None:
        if not self.status_file:
            return
        if state:
            self.state = state
        payload = {
            "state": self.state,
            "relay": self.relay,
            "agent_id": self.agent_id,
            "name": self.name,
            "current_job": self.current_job,
            "last_error": self.last_error,
            "last_poll": self.last_poll,
            "poll_count": self.poll_count,
            "queue_depth": self.queue_depth,
            "models_count": self.models_count,
            "recent_tasks": self.recent_tasks[-12:],
            "updated_at": time.time(),
        }
        payload.update(extra)
        try:
            path = Path(self.status_file)
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temporary.replace(path)
        except Exception:
            pass

    @property
    def local_headers(self) -> dict[str, str]:
        headers = {}
        if self.local_key:
            headers["Authorization"] = f"Bearer {self.local_key}"
        if os.environ.get("EASYRVC_AGENT_TOKEN"):
            headers["X-EasyRVC-Agent-Token"] = os.environ["EASYRVC_AGENT_TOKEN"]
        return headers

    def local_models(self) -> list[dict[str, Any]]:
        response = self.session.get(
            f"{self.local}/api/system", headers=self.local_headers, timeout=30
        )
        response.raise_for_status()
        models = response.json().get("models") or {}
        result = []
        for model in models.values():
            if model.get("ready"):
                result.append(
                    {
                        "id": model.get("id"),
                        "name": model.get("name"),
                        "version": model.get("version"),
                        "sample_rate": model.get("sample_rate"),
                    }
                )
        return result

    def register(self) -> None:
        payload = {"name": self.name, "models": self.local_models()}
        response = self.session.post(
            f"{self.relay}/agent/register", json=payload, timeout=30
        )
        response.raise_for_status()
        self.models_count = len(payload["models"])
        self.last_error = ""
        self.write_status("idle")
        self.log(f"registered {self.agent_id} with {self.models_count} models")

    def poll(self, wait: int = 20) -> dict[str, Any] | None:
        response = self.session.get(
            f"{self.relay}/agent/poll", params={"wait": wait}, timeout=wait + 15
        )
        response.raise_for_status()
        payload = response.json()
        self.last_poll = time.time()
        self.poll_count += 1
        self.queue_depth = int(payload.get("queued", 0) or 0)
        self.write_status("polling" if not payload.get("job") else "working")
        return payload.get("job")

    # ----------------------------------------------------------------- heartbeat
    def start_heartbeat(self, job_id: str) -> None:
        """Keep the relay job alive while downloading, running or uploading.

        The relay requeues jobs whose heartbeat goes stale, so a long local
        inference or a slow result upload must not look like a dead agent.
        """
        self.stop_heartbeat()
        stop = threading.Event()
        headers = {"X-Agent-Token": self.token, "X-Agent-Id": self.agent_id}
        url = f"{self.relay}/agent/jobs/{job_id}/heartbeat"

        def beat() -> None:
            while not stop.wait(HEARTBEAT_SECONDS):
                try:
                    requests.post(url, headers=headers, timeout=10)
                except Exception:
                    pass

        thread = threading.Thread(target=beat, name="easyrvc-heartbeat", daemon=True)
        self._heartbeat_stop = stop
        self._heartbeat_thread = thread
        thread.start()

    def stop_heartbeat(self) -> None:
        if self._heartbeat_stop is not None:
            self._heartbeat_stop.set()
        if self._heartbeat_thread is not None:
            self._heartbeat_thread.join(timeout=2)
        self._heartbeat_stop = None
        self._heartbeat_thread = None

    # ----------------------------------------------------------------- local
    def check_local(self, response) -> None:
        if response.status_code == 423:
            detail = (response.text or "")[:300]
            raise RuntimeError(
                "本地节点模式拒绝 Agent（HTTP 423）：内部令牌未生效，"
                "请重启 EasyRVC 后再启动 Agent。"
                f" {detail}"
            )
        response.raise_for_status()

    def run_local(self, task: dict[str, Any]) -> dict[str, Any]:
        params = task.get("params") or {}
        kind = task.get("kind")
        common = {
            "device": params.get("device", "gpu"),
            "f0_device": params.get("f0_device", "cpu"),
            "pitch": str(params.get("pitch", 0)),
            "index_rate": str(params.get("index_rate", 0.3)),
            "protect": str(params.get("protect", 0.33)),
            "rms_mix": str(params.get("rms_mix", 1.0)),
            "f0_method": params.get("f0_method", "rmvpe"),
            "model_id": params.get("model_id", "feiyu"),
        }
        if kind == "separate":
            input_path = self.download_input(task)
            try:
                with input_path.open("rb") as handle:
                    response = self.session.post(
                        f"{self.local}/api/separate",
                        files={"file": (task.get("input_name") or input_path.name, handle)},
                        data={"device": params.get("device", "gpu")},
                        headers=self.local_headers,
                        timeout=120,
                    )
                self.check_local(response)
                return response.json()["job"]
            finally:
                input_path.unlink(missing_ok=True)
                shutil.rmtree(input_path.parent, ignore_errors=True)

        if kind == "tts":
            form = {
                **common,
                "text": params.get("text", ""),
                "tts_engine": params.get("tts_engine", "auto"),
                "voice": params.get("voice", ""),
            }
            response = self.session.post(
                f"{self.local}/api/tts",
                data=form,
                headers=self.local_headers,
                timeout=180,
            )
            self.check_local(response)
            return response.json()["job"]

        input_path = self.download_input(task)
        try:
            form = {
                **common,
                "runs": str(params.get("runs", 1)),
                "keep_accompaniment": str(bool(params.get("keep_accompaniment", True))).lower(),
                "vocal_gain_db": str(params.get("vocal_gain_db", 0)),
                "accompaniment_gain_db": str(params.get("accompaniment_gain_db", 0)),
                "segment_seconds": str(params.get("segment_seconds", 0)),
                "segment_action": params.get("segment_action", "merge"),
            }
            with input_path.open("rb") as handle:
                response = self.session.post(
                    f"{self.local}/api/convert",
                    files={"file": (task.get("input_name") or input_path.name, handle)},
                    data=form,
                    headers=self.local_headers,
                    timeout=120,
                )
            self.check_local(response)
            return response.json()["job"]
        finally:
            input_path.unlink(missing_ok=True)
            shutil.rmtree(input_path.parent, ignore_errors=True)

    def download_input(self, task: dict[str, Any]) -> Path:
        url = self.relay + task.get("input_url", "")
        response = self.session.get(url, timeout=120)
        response.raise_for_status()
        directory = Path(tempfile.mkdtemp(prefix="easyrvc-agent-"))
        target = directory / (task.get("input_name") or "input.wav")
        target.write_bytes(response.content)
        return target

    def wait_local(self, local_job: dict[str, Any], relay_task: dict[str, Any]) -> dict[str, Any]:
        job_id = local_job["id"]
        last = ""
        while True:
            response = self.session.get(
                f"{self.local}/api/jobs/{job_id}", headers=self.local_headers, timeout=30
            )
            response.raise_for_status()
            job = response.json()
            signature = f"{job.get('status')}:{job.get('stage')}:{job.get('progress')}"
            if signature != last:
                last = signature
                self.current_job = {
                    "id": relay_task["id"],
                    "kind": relay_task.get("kind"),
                    "local_job_id": job.get("id"),
                    "stage": job.get("stage", "处理中"),
                    "progress": float(job.get("progress", 0) or 0),
                    "model_id": job.get("model_id"),
                    "device": job.get("device"),
                    "input_name": job.get("input_name"),
                    "logs": (job.get("logs") or [])[-12:],
                }
                self.write_status("working")
                try:
                    posted = self.session.post(
                        f"{self.relay}/agent/jobs/{relay_task['id']}/progress",
                        json={
                            "status": "running",
                            "stage": job.get("stage", "处理中"),
                            "progress": job.get("progress", 0),
                        },
                        timeout=20,
                    )
                except Exception:
                    posted = None
                if posted is not None and posted.status_code == 409:
                    # Cancelled by the user or requeued to another agent: stop
                    # burning GPU time on a result nobody will collect.
                    self.cancel_local(job_id)
                    raise TaskReassigned(posted.text[:200])
            if job.get("status") in TERMINAL:
                return job
            time.sleep(0.8)

    def cancel_local(self, job_id: str) -> None:
        try:
            self.session.post(
                f"{self.local}/api/jobs/{job_id}/cancel",
                headers=self.local_headers,
                timeout=20,
            )
        except Exception:
            pass

    def _upload_progress(self, uploaded: int) -> None:
        if not self.current_job:
            return
        total = max(1, self._upload_total)
        pct = min(1.0, uploaded / total)
        self.current_job.update(
            {
                "stage": f"上传结果 {round(pct * 100)}%",
                "upload_progress": round(pct, 4),
                "uploaded_bytes": uploaded,
                "upload_total_bytes": total,
            }
        )
        now = time.time()
        if now - self._last_upload_log > 0.25 or uploaded >= total:
            self._last_upload_log = now
            self.write_status("uploading")

    def _download(self, url: str, target: Path) -> None:
        with self.session.get(url, headers=self.local_headers, stream=True, timeout=120) as response:
            response.raise_for_status()
            with target.open("wb") as handle:
                for block in response.iter_content(1024 * 1024):
                    if block:
                        handle.write(block)

    def upload_result(self, relay_task: dict[str, Any], job: dict[str, Any]) -> None:
        job_id = job["id"]
        with tempfile.TemporaryDirectory(prefix="easyrvc-upload-") as tmpdir:
            root = Path(tmpdir)
            entries: list[tuple[str, str, Path, str]] = []
            if relay_task.get("kind") == "separate":
                for stem in job.get("stems") or []:
                    name = f"{stem.get('name', 'stem')}.wav"
                    path = root / name
                    self._download(self.local + stem["url"], path)
                    entries.append(("stems", name, path, "audio/wav"))
            else:
                wav = root / "output.wav"
                self._download(f"{self.local}/api/jobs/{job_id}/audio", wav)
                entries.append(("file", wav.name, wav, "audio/wav"))
                try:
                    mp3 = root / "output.mp3"
                    self._download(f"{self.local}/api/jobs/{job_id}/audio?format=mp3", mp3)
                    entries.append(("mp3", mp3.name, mp3, "audio/mpeg"))
                except Exception:
                    pass
                for segment in job.get("segments") or []:
                    try:
                        name = f"segment-{int(segment['index']):03d}.wav"
                        path = root / name
                        self._download(
                            self.local + (segment.get("url") or segment.get("audio_url")), path
                        )
                        entries.append(("segments", name, path, "audio/wav"))
                    except Exception:
                        continue
            self._uploaded = 0
            self._upload_total = sum(path.stat().st_size for _, _, path, _ in entries)
            self._last_upload_log = 0.0
            self.current_job = self.current_job or {}
            self.current_job.update(
                {
                    "stage": "上传结果 0%",
                    "upload_progress": 0.0,
                    "uploaded_bytes": 0,
                    "upload_total_bytes": self._upload_total,
                }
            )
            self.write_status("uploading")
            handles = []
            files = []
            try:
                for field, name, path, mime in entries:
                    handle = path.open("rb")
                    handles.append(handle)
                    reader = _ProgressReader(handle, path.stat().st_size, self._upload_progress)
                    files.append((field, (name, reader, mime)))
                metrics = job.get("metrics") or {}
                form = {
                    "metrics": json.dumps(metrics, ensure_ascii=False),
                    "elapsed": str(metrics.get("total_s", metrics.get("separation_s", job.get("elapsed", 0))) or 0),
                    "input_duration": str(job.get("input_duration", 0) or 0),
                }
                result = self.session.post(
                    f"{self.relay}/agent/jobs/{relay_task['id']}/complete",
                    files=files,
                    data=form,
                    timeout=300,
                )
                if result.status_code == 409:
                    raise TaskReassigned(result.text[:200])
                if not result.ok:
                    raise RuntimeError(f"relay complete failed: {result.status_code} {result.text[:300]}")
            finally:
                for handle in handles:
                    try:
                        handle.close()
                    except Exception:
                        pass
            if self.current_job:
                self.current_job["upload_progress"] = 1.0
                self.current_job["stage"] = "上传完成"
                self.write_status("uploading")
            self.log(f"uploaded {relay_task['id']} ({self._upload_total} bytes)")

    def handle(self, task: dict[str, Any]) -> None:
        self.log(f"got {task['id']} ({task.get('kind')})")
        self.current_job = {
            "id": task.get("id"),
            "kind": task.get("kind"),
            "stage": "领取任务",
            "progress": 0.0,
        }
        self.last_error = ""
        self.write_status("working")
        self.start_heartbeat(task["id"])
        try:
            local_job = self.run_local(task)
            if self.current_job is not None:
                self.current_job["local_job_id"] = local_job.get("id")
                self.current_job["model_id"] = local_job.get("model_id")
                self.current_job["input_name"] = local_job.get("input_name")
            job = self.wait_local(local_job, task)
            if job.get("status") == "done":
                self.current_job["stage"] = "上传结果"
                self.write_status("uploading")
                self.upload_result(task, job)
            else:
                self.fail(task, job.get("error") or f"local status {job.get('status')}")
        except TaskReassigned as exc:
            self.log(f"skipped {task['id']}: {exc}")
            self.last_error = f"任务已重新分配：{exc}".strip()
            if self.current_job is not None:
                self.current_job["stage"] = "任务已重新分配"
        except Exception as exc:
            self.fail(task, str(exc))
        finally:
            self.stop_heartbeat()
            finished = self.current_job or {"id": task.get("id"), "kind": task.get("kind"), "stage": "结束"}
            self.recent_tasks.append(
                {
                    "id": finished.get("id"),
                    "kind": finished.get("kind"),
                    "stage": finished.get("stage"),
                    "progress": finished.get("progress", 0),
                    "status": "failed" if self.last_error else "done",
                    "error": self.last_error,
                    "local_job_id": finished.get("local_job_id"),
                    "model_id": finished.get("model_id"),
                    "input_name": finished.get("input_name"),
                    "upload_progress": finished.get("upload_progress", 0),
                    "uploaded_bytes": finished.get("uploaded_bytes", 0),
                    "upload_total_bytes": finished.get("upload_total_bytes", 0),
                    "audio_url": (
                        f"/api/jobs/{finished.get('local_job_id')}/audio"
                        if finished.get("local_job_id") and not self.last_error
                        else ""
                    ),
                    "finished_at": time.time(),
                }
            )
            self.recent_tasks = self.recent_tasks[-12:]
            self.current_job = None
            self.write_status("idle")

    def fail(self, task: dict[str, Any], error: str) -> None:
        self.log(f"failed {task['id']}: {error}")
        self.last_error = error
        self.current_job = None
        self.write_status("error")
        try:
            self.session.post(
                f"{self.relay}/agent/jobs/{task['id']}/fail",
                json={"error": error[:1000]},
                timeout=20,
            )
        except Exception:
            pass

    def loop(self, once: bool = False, wait: int = 20) -> None:
        # The app may start the agent while its own HTTP server is still
        # booting; retry registration instead of exiting immediately.
        while True:
            try:
                self.register()
                self.write_status("idle")
                break
            except Exception as exc:
                self.last_error = str(exc)
                self.write_status("error")
                self.log(f"register failed: {exc}")
                if once:
                    return
                time.sleep(3)
        last_heartbeat = 0.0
        while True:
            if time.time() - last_heartbeat > 30:
                try:
                    self.register()
                except Exception as exc:
                    self.log(f"heartbeat failed: {exc}")
                last_heartbeat = time.time()
            try:
                task = self.poll(wait)
            except Exception as exc:
                self.log(f"poll failed: {exc}")
                time.sleep(5)
                continue
            if task:
                self.handle(task)
                if once:
                    return
            else:
                self.write_status("idle")
                if once:
                    return


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="EasyRVC relay agent")
    parser.add_argument("--relay", default=os.environ.get("RELAY_URL", ""))
    parser.add_argument("--token", default=os.environ.get("RELAY_AGENT_TOKEN", ""))
    parser.add_argument("--local", default=os.environ.get("EASYRVC_URL", "http://127.0.0.1:7860"))
    parser.add_argument("--local-key", default=os.environ.get("EASYRVC_API_KEY", ""))
    parser.add_argument("--id", default=os.environ.get("RELAY_AGENT_ID", "local-gpu"))
    parser.add_argument("--name", default=os.environ.get("RELAY_AGENT_NAME", "本地 GPU"))
    parser.add_argument("--wait", type=int, default=20)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--status-file", default=os.environ.get("RELAY_AGENT_STATUS_FILE", ""))
    args = parser.parse_args()
    if not args.relay or not args.token:
        raise SystemExit("需要 --relay 和 --token（或 RELAY_URL / RELAY_AGENT_TOKEN）")
    Agent(
        args.relay,
        args.token,
        args.local,
        args.id,
        args.local_key,
        args.name,
        args.status_file,
    ).loop(once=args.once, wait=args.wait)


if __name__ == "__main__":
    main()
