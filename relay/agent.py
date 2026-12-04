#!/usr/bin/env python
"""Local EasyRVC agent: polls a public relay, runs jobs, uploads results.

Example:
    python -m relay.agent --relay https://relay.example.com \\
        --token "$RELAY_AGENT_TOKEN" --local http://127.0.0.1:7860

The agent owns no conversion logic. It claims a job, hands it to the local node
through :mod:`relay.handlers`, mirrors the node's progress to the relay and
pushes the artifacts back.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import requests

from .errors import TaskReassigned
from .handlers import handler_for
from .local_api import LocalNode, LocalNodeError
from .uploader import ResultUploader

TERMINAL = {"done", "failed", "cancelled", "interrupted"}
HEARTBEAT_SECONDS = 20.0
POLL_INTERVAL = 0.8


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
        self.token = token
        self.agent_id = agent_id
        self.name = name or agent_id
        self.node = LocalNode(local, local_key)
        self.session = requests.Session()
        self.session.headers.update({"X-Agent-Token": token, "X-Agent-Id": agent_id})
        self.uploader = ResultUploader(self.session, self.relay, self._upload_progress)
        self.state = "starting"
        self.current_job: dict[str, Any] | None = None
        self.last_error = ""
        self.last_poll = 0.0
        self.poll_count = 0
        self.queue_depth = 0
        self.models_count = 0
        self.recent_tasks: list[dict[str, Any]] = []
        self._last_upload_log = 0.0
        self._heartbeat_stop: threading.Event | None = None
        self._heartbeat_thread: threading.Thread | None = None

    # ------------------------------------------------------------------- status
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
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            temporary.replace(path)
        except Exception:
            pass

    # -------------------------------------------------------------- registration
    def register(self) -> None:
        payload = {
            "name": self.name,
            "models": self.node.models(),
            "songs": self.node.songs(),
        }
        response = self.session.post(
            f"{self.relay}/agent/register", json=payload, timeout=30
        )
        response.raise_for_status()
        self.models_count = len(payload["models"])
        self.last_error = ""
        self.write_status("idle")
        self.log(
            f"registered {self.agent_id} with {self.models_count} models"
            f", songs={'on' if payload['songs'].get('enabled') else 'off'}"
        )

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

    # --------------------------------------------------------------- job input
    def fetch_input(self, task: dict[str, Any]) -> Path:
        """Download the relay's input file into a temporary directory."""
        url = self.relay + (task.get("input_url") or "")
        response = self.session.get(url, timeout=120)
        if response.status_code == 409:
            raise TaskReassigned(response.text[:200])
        response.raise_for_status()
        directory = Path(tempfile.mkdtemp(prefix="easyrvc-agent-"))
        target = directory / (task.get("input_name") or "input.wav")
        target.write_bytes(response.content)
        return target

    # ------------------------------------------------------------- local await
    def wait_local(
        self, local_job: dict[str, Any], relay_task: dict[str, Any]
    ) -> dict[str, Any]:
        job_id = local_job["id"]
        last = ""
        while True:
            job = self.node.job(job_id)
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
                    self.node.cancel(job_id)
                    raise TaskReassigned(posted.text[:200])
            if job.get("status") in TERMINAL:
                return job
            time.sleep(POLL_INTERVAL)

    # ------------------------------------------------------------------ results
    def push_result(self, task: dict[str, Any], result: dict[str, Any]) -> None:
        """Send a JSON answer (search hits) instead of files."""
        response = self.session.post(
            f"{self.relay}/agent/jobs/{task['id']}/result",
            json={"result": result},
            timeout=30,
        )
        if response.status_code == 409:
            raise TaskReassigned(response.text[:200])
        if not response.ok:
            raise RuntimeError(
                f"relay result failed: {response.status_code} {response.text[:300]}"
            )

    def _upload_progress(self, uploaded: int, total: int) -> None:
        if not self.current_job:
            return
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

    # ------------------------------------------------------------------- handle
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
            submission = handler_for(task.get("kind") or "").submit(self, task)
            if submission.result is not None:
                self.current_job["stage"] = "回传结果"
                self.write_status("working")
                self.push_result(task, submission.result)
            else:
                job = self.wait_local(submission.job or {}, task)
                if job.get("status") != "done":
                    self.fail(task, job.get("error") or f"local status {job.get('status')}")
                    return
                self.current_job["stage"] = "上传结果"
                self.write_status("uploading")
                self._last_upload_log = 0.0
                uploaded = self.uploader.upload(task, job, self.node)
                self.log(f"uploaded {task['id']} ({uploaded} bytes)")
                if self.current_job:
                    self.current_job["upload_progress"] = 1.0
                    self.current_job["stage"] = "上传完成"
                    self.write_status("uploading")
        except TaskReassigned as exc:
            self.log(f"skipped {task['id']}: {exc}")
            self.last_error = f"任务已重新分配：{exc}".strip()
            if self.current_job is not None:
                self.current_job["stage"] = "任务已重新分配"
        except Exception as exc:
            self.fail(task, str(exc))
        finally:
            self.stop_heartbeat()
            self._remember(task)
            self.current_job = None
            self.write_status("idle")

    def _remember(self, task: dict[str, Any]) -> None:
        finished = self.current_job or {}
        self.recent_tasks.append(
            {
                "id": finished.get("id") or task.get("id"),
                "kind": finished.get("kind") or task.get("kind"),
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

    # --------------------------------------------------------------------- loop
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
        last_heartbeat = time.time()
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
    parser.add_argument(
        "--local", default=os.environ.get("EASYRVC_URL", "http://127.0.0.1:7860")
    )
    parser.add_argument("--local-key", default=os.environ.get("EASYRVC_API_KEY", ""))
    parser.add_argument("--id", default=os.environ.get("RELAY_AGENT_ID", "local-gpu"))
    parser.add_argument("--name", default=os.environ.get("RELAY_AGENT_NAME", "本地 GPU"))
    parser.add_argument("--wait", type=int, default=20)
    parser.add_argument("--once", action="store_true")
    parser.add_argument(
        "--status-file", default=os.environ.get("RELAY_AGENT_STATUS_FILE", "")
    )
    args = parser.parse_args()
    if not args.relay or not args.token:
        raise SystemExit("需要 --relay 和 --token（或 RELAY_URL / RELAY_AGENT_TOKEN）")
    try:
        Agent(
            args.relay,
            args.token,
            args.local,
            args.id,
            args.local_key,
            args.name,
            args.status_file,
        ).loop(once=args.once, wait=args.wait)
    except LocalNodeError as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
