"""HTTP client for the local EasyRVC compute node.

The agent never runs conversion logic itself: it forwards a job to this node,
polls the returned job id and uploads whatever the node produced.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import requests

# Internal token that unlocks the node's relay-driven mode (see app/main.py).
AGENT_TOKEN_ENV = "EASYRVC_AGENT_TOKEN"


class LocalNodeError(RuntimeError):
    """The local node rejected a request, or relay mode refused the agent."""


class LocalNode:
    def __init__(self, base_url: str, api_key: str = "", timeout: float = 30.0):
        self.base = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(_headers(api_key))

    # ---------------------------------------------------------------- reads
    def system(self) -> dict[str, Any]:
        return self._get("/api/system")

    def models(self) -> list[dict[str, Any]]:
        payload = self.system().get("models") or {}
        return [
            {
                "id": model.get("id"),
                "name": model.get("name"),
                "version": model.get("version"),
                "sample_rate": model.get("sample_rate"),
            }
            for model in payload.values()
            if isinstance(model, dict) and model.get("ready")
        ]

    def songs(self) -> dict[str, Any]:
        """Get-song capability: whether the node can fetch and from where."""
        try:
            payload = self._get("/api/songs/sources")
        except LocalNodeError:
            return {"enabled": False, "sources": []}
        return {
            "enabled": bool(payload.get("enabled")),
            "sources": [
                {
                    "id": item.get("id"),
                    "label": item.get("label") or item.get("id"),
                    "note": item.get("note") or "",
                }
                for item in payload.get("sources") or []
                if isinstance(item, dict) and item.get("id")
            ],
        }

    def job(self, job_id: str) -> dict[str, Any]:
        return self._get(f"/api/jobs/{job_id}")

    # -------------------------------------------------------------- submits
    def search(self, query: str, sources: Any, limit: int) -> dict[str, Any]:
        response = self.session.post(
            f"{self.base}/api/songs/search",
            json={"query": query, "sources": sources, "limit": limit},
            timeout=max(self.timeout, 60),
        )
        self._check(response)
        return response.json().get("search") or {}

    def submit_fetch(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._submit("/api/songs/fetch", json=dict(params))

    def submit_convert(self, params: dict[str, Any], input_path: Path, name: str) -> dict[str, Any]:
        form = {
            "device": params.get("device", "gpu"),
            "f0_device": params.get("f0_device", "cpu"),
            "pitch": str(params.get("pitch", 0)),
            "index_rate": str(params.get("index_rate", 0.3)),
            "protect": str(params.get("protect", 0.33)),
            "rms_mix": str(params.get("rms_mix", 1.0)),
            "f0_method": params.get("f0_method", "rmvpe"),
            "model_id": params.get("model_id", "feiyu"),
            "runs": str(params.get("runs", 1)),
            "keep_accompaniment": str(bool(params.get("keep_accompaniment", True))).lower(),
            "vocal_gain_db": str(params.get("vocal_gain_db", 0)),
            "accompaniment_gain_db": str(params.get("accompaniment_gain_db", 0)),
            "segment_seconds": str(params.get("segment_seconds", 0)),
            "segment_action": params.get("segment_action", "merge"),
        }
        with input_path.open("rb") as handle:
            return self._submit("/api/convert", data=form, files={"file": (name, handle)})

    def submit_separate(self, params: dict[str, Any], input_path: Path, name: str) -> dict[str, Any]:
        with input_path.open("rb") as handle:
            return self._submit(
                "/api/separate",
                data={"device": params.get("device", "gpu")},
                files={"file": (name, handle)},
            )

    def submit_tts(self, params: dict[str, Any]) -> dict[str, Any]:
        form = {
            "device": params.get("device", "gpu"),
            "f0_device": params.get("f0_device", "cpu"),
            "pitch": str(params.get("pitch", 0)),
            "index_rate": str(params.get("index_rate", 0.3)),
            "protect": str(params.get("protect", 0.33)),
            "rms_mix": str(params.get("rms_mix", 1.0)),
            "f0_method": params.get("f0_method", "rmvpe"),
            "model_id": params.get("model_id", "feiyu"),
            "text": params.get("text", ""),
            "tts_engine": params.get("tts_engine", "auto"),
            "voice": params.get("voice", ""),
        }
        return self._submit("/api/tts", data=form)

    def cancel(self, job_id: str) -> None:
        try:
            self.session.post(f"{self.base}/api/jobs/{job_id}/cancel", timeout=20)
        except Exception:
            pass

    # -------------------------------------------------------------- helpers
    def download(self, url: str, target: Path) -> None:
        with self.session.get(f"{self.base}{url}", stream=True, timeout=120) as response:
            self._check(response)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("wb") as handle:
                for block in response.iter_content(1024 * 1024):
                    if block:
                        handle.write(block)

    def _get(self, path: str) -> dict[str, Any]:
        response = self.session.get(f"{self.base}{path}", timeout=self.timeout)
        self._check(response)
        return response.json()

    def _submit(self, path: str, **kwargs: Any) -> dict[str, Any]:
        response = self.session.post(f"{self.base}{path}", timeout=180, **kwargs)
        self._check(response)
        return response.json().get("job") or {}

    @staticmethod
    def _check(response: requests.Response) -> None:
        if response.status_code == 423:
            raise LocalNodeError(
                "本地节点模式拒绝 Agent（HTTP 423）：内部令牌未生效，"
                "请重启 EasyRVC 后再启动 Agent。"
                f" {(response.text or '')[:300]}"
            )
        response.raise_for_status()


def _headers(api_key: str) -> dict[str, str]:
    headers: dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    token = os.environ.get(AGENT_TOKEN_ENV)
    if token:
        headers["X-EasyRVC-Agent-Token"] = token
    return headers
