"""Local compute-node configuration for the public EasyRVC relay.

The compute node does not accept inbound traffic. It runs ``relay.agent`` as a
child process; the agent polls the relay and uploads finished jobs. This module
persists the address/token in ``data/relay_node.json`` and exposes safe status
for the About page.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from .config import DATA_DIR, ROOT, get_models
from .logging_setup import LOGGER

CONFIG_PATH = DATA_DIR / "relay_node.json"
LOG_PATH = DATA_DIR / "relay-agent.log"
STATUS_PATH = DATA_DIR / "relay-agent-status.json"


def _defaults() -> dict[str, Any]:
    return {
        "url": os.environ.get("RELAY_URL", "").strip(),
        "token": os.environ.get("RELAY_AGENT_TOKEN", "").strip(),
        "agent_id": os.environ.get("RELAY_AGENT_ID", "local-gpu").strip(),
        "name": os.environ.get("RELAY_AGENT_NAME", "本地 GPU").strip(),
        "local_url": os.environ.get("EASYRVC_URL", "http://127.0.0.1:7860").strip(),
        "local_key": os.environ.get("EASYRVC_API_KEY", "").strip(),
        "enabled": False,
        "node_mode": False,
        "internal_token": "",
    }


def _valid_url(value: str) -> bool:
    parsed = urlparse(value)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc) and not parsed.query


class RelayNode:
    def __init__(self, path: Path = CONFIG_PATH, log_path: Path = LOG_PATH):
        self.path = path
        self.log_path = log_path
        self.process: subprocess.Popen | None = None
        self.last_error = ""
        self.config = self._load()

    # ------------------------------------------------------------- config
    def _load(self) -> dict[str, Any]:
        data = _defaults()
        if self.path.is_file():
            try:
                stored = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(stored, dict):
                    data.update({k: stored[k] for k in data if k in stored})
            except Exception:
                pass
        if not data.get("internal_token"):
            data["internal_token"] = secrets.token_urlsafe(32)
        return data

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(self.path)

    def _agent_status(self) -> dict[str, Any]:
        data: dict[str, Any] = {}
        if STATUS_PATH.is_file():
            try:
                data = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        updated = float(data.get("updated_at") or 0)
        data["age_s"] = round(time.time() - updated, 1) if updated else None
        data["stale"] = bool(updated and time.time() - updated > 75)
        if not data:
            data = {
                "state": "starting" if self.running() else "stopped",
                "current_job": None,
                "last_error": self.last_error,
                "queue_depth": 0,
                "age_s": None,
                "stale": False,
            }
        return data

    def public(self) -> dict[str, Any]:
        return {
            "url": self.config["url"],
            "agent_id": self.config["agent_id"],
            "name": self.config["name"],
            "local_url": self.config["local_url"],
            "enabled": bool(self.config["enabled"]),
            "node_mode": bool(self.config.get("node_mode")),
            "token_set": bool(self.config["token"]),
            "local_key_set": bool(self.config["local_key"]),
            "running": self.running(),
            "pid": self.process.pid if self.process and self.running() else None,
            "last_error": self.last_error,
            "agent": self._agent_status(),
            "log_tail": self.log_tail(18),
        }

    def save(self, payload: dict[str, Any]) -> dict[str, Any]:
        url = str(payload.get("url", self.config["url"])).strip().rstrip("/")
        local_url = str(payload.get("local_url", self.config["local_url"])).strip().rstrip("/")
        if url and not _valid_url(url):
            raise ValueError("中转地址必须是 http(s)://域名或IP:端口")
        if local_url and not _valid_url(local_url):
            raise ValueError("本地地址必须是 http(s)://域名或IP:端口")
        token = str(payload.get("token", "") or "").strip()
        local_key = str(payload.get("local_key", "") or "").strip()
        previous = dict(self.config)
        self.config.update(
            {
                "url": url,
                "token": token or self.config["token"],
                "agent_id": str(payload.get("agent_id", self.config["agent_id"])).strip()[:80] or "local-gpu",
                "name": str(payload.get("name", self.config["name"])).strip()[:80] or "本地 GPU",
                "local_url": local_url or "http://127.0.0.1:7860",
                "local_key": local_key or self.config["local_key"],
                "enabled": bool(payload.get("enabled", self.config["enabled"])),
                "node_mode": bool(payload.get("node_mode", self.config.get("node_mode"))),
            }
        )
        try:
            self._write()
            if self.config["enabled"]:
                self.start()
            else:
                self.stop()
        except Exception:
            self.config = previous
            self._write()
            raise
        return self.public()

    # ------------------------------------------------------------- process
    def _stop_orphan_agents(self) -> None:
        """Kill old relay.agent processes with the same agent id.

        This prevents an old agent (for example one started before node-mode
        token support) from claiming tasks and receiving 423 Locked responses.
        """
        try:
            import psutil
        except Exception:
            return
        current = self.process.pid if self.process is not None and self.process.poll() is None else None
        for proc in psutil.process_iter(["pid", "cmdline"]):
            try:
                command = " ".join(proc.info.get("cmdline") or [])
                if "relay.agent" not in command:
                    continue
                if self.config.get("agent_id") and self.config["agent_id"] not in command:
                    continue
                if current and proc.pid == current:
                    continue
                LOGGER.info("stopping orphan relay agent pid=%s", proc.pid)
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except psutil.TimeoutExpired:
                    proc.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.TimeoutExpired):
                continue
            except Exception:
                continue

    def _probe_local(self) -> None:
        url = self.config["local_url"].rstrip("/") + "/api/health"
        headers = {}
        if self.config.get("local_key"):
            headers["Authorization"] = f"Bearer {self.config['local_key']}"
        try:
            response = requests.get(url, headers=headers, timeout=5)
            if response.status_code >= 400:
                raise RuntimeError(f"HTTP {response.status_code}")
        except Exception as exc:
            raise ValueError(
                f"本地 EasyRVC 不可达：{self.config['local_url']}（{exc}）。"
                "请检查端口，或点设置页的“使用当前地址”。"
            ) from exc

    def _command(self) -> list[str]:
        return [
            sys.executable,
            "-m",
            "relay.agent",
            "--relay",
            self.config["url"],
            "--local",
            self.config["local_url"],
            "--id",
            self.config["agent_id"],
            "--name",
            self.config["name"],
            "--wait",
            "20",
            "--status-file",
            str(STATUS_PATH),
        ]

    def start(self, probe: bool = True) -> dict[str, Any]:
        if self.running():
            return self.public()
        if not self.config["url"]:
            raise ValueError("请先填写中转节点地址")
        if not self.config["token"]:
            raise ValueError("请先填写 Agent Token")
        if not _valid_url(self.config["url"]):
            raise ValueError("中转地址格式不正确")
        self._stop_orphan_agents()
        if probe:
            self._probe_local()
        self.last_error = ""
        STATUS_PATH.unlink(missing_ok=True)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.write_text("", encoding="utf-8")
        log = self.log_path.open("ab")
        env = os.environ.copy()
        env["RELAY_AGENT_TOKEN"] = self.config["token"]
        env["EASYRVC_AGENT_TOKEN"] = self.config.get("internal_token", "")
        if self.config["local_key"]:
            env["EASYRVC_API_KEY"] = self.config["local_key"]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            self.process = subprocess.Popen(
                self._command(),
                cwd=str(ROOT),
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=env,
                creationflags=flags,
            )
        except Exception as exc:
            self.last_error = str(exc)
            log.close()
            raise
        finally:
            # Popen keeps the OS handle; the parent's Python file object can close.
            if self.process is not None:
                log.close()
        self.config["enabled"] = True
        self._write()
        return self.public()

    def stop(self) -> dict[str, Any]:
        process = self.process
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        self.process = None
        self.config["enabled"] = False
        self._write()
        try:
            STATUS_PATH.unlink(missing_ok=True)
        except Exception:
            pass
        return self.public()

    def running(self) -> bool:
        return bool(self.process is not None and self.process.poll() is None)

    def log_tail(self, lines: int = 18) -> str:
        if not self.log_path.is_file():
            return ""
        try:
            data = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            return "\n".join(data[-lines:])
        except Exception:
            return ""

    def test(self) -> dict[str, Any]:
        if not _valid_url(self.config["url"]):
            raise ValueError("请先填写合法的中转地址")
        if not self.config["token"]:
            raise ValueError("请先填写 Agent Token")
        self._probe_local()
        models = []
        for model in get_models(refresh=False).values():
            if model.ready:
                models.append(
                    {
                        "id": model.id,
                        "name": model.manifest.get("name", model.id),
                        "version": model.manifest.get("version", ""),
                        "sample_rate": model.manifest.get("sample_rate"),
                    }
                )
        started = time.perf_counter()
        response = requests.post(
            f"{self.config['url']}/agent/register",
            headers={
                "X-Agent-Token": self.config["token"],
                "X-Agent-Id": self.config["agent_id"] or "local-gpu",
            },
            json={"name": self.config["name"], "models": models},
            timeout=15,
        )
        elapsed = round((time.perf_counter() - started) * 1000, 1)
        if response.status_code >= 400:
            raise RuntimeError(f"Relay 返回 {response.status_code}: {response.text[:200]}")
        return {"ok": True, "latency_ms": elapsed, "models": len(models)}

    def set_node_mode(self, enabled: bool) -> dict[str, Any]:
        self.config["node_mode"] = bool(enabled)
        self._write()
        return self.public()

    def is_agent_token(self, value: str) -> bool:
        expected = self.config.get("internal_token", "")
        return bool(expected and value and secrets.compare_digest(str(value), expected))

    def shutdown(self) -> None:
        """Stop the child process without changing the saved auto-start flag."""
        process = self.process
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        self.process = None
