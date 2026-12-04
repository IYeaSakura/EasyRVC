"""One class per relay job kind: how to hand it to the local node.

Adding a job kind means adding a handler and listing it in :data:`HANDLERS`;
nothing in the polling loop or the upload path has to change.
"""

from __future__ import annotations

import shutil
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from .local_api import LocalNodeError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .agent import Agent


@dataclass
class Submission:
    """What a handler produced: a local job to wait on, or a finished answer."""

    job: dict[str, Any] | None = None
    result: dict[str, Any] | None = None


def discard_input(path: Path) -> None:
    """Remove a downloaded relay input and its temporary directory."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
    shutil.rmtree(path.parent, ignore_errors=True)


class TaskHandler(ABC):
    """Translates one relay job kind into a call on the local node."""

    kind: ClassVar[str] = ""

    @abstractmethod
    def submit(self, agent: "Agent", task: dict[str, Any]) -> Submission:
        """Start the work; either return a local job or a complete answer."""


class _FileHandler(TaskHandler):
    """A kind that uploads the relay's input file to the node first."""

    @abstractmethod
    def _call(self, agent: "Agent", params: dict[str, Any], path: Path, name: str):
        ...

    def submit(self, agent: "Agent", task: dict[str, Any]) -> Submission:
        params = task.get("params") or {}
        path = agent.fetch_input(task)
        name = task.get("input_name") or path.name
        try:
            job = self._call(agent, params, path, name)
        finally:
            discard_input(path)
        return Submission(job=job)


class ConvertHandler(_FileHandler):
    kind = "convert"

    def _call(self, agent, params, path, name):
        return agent.node.submit_convert(params, path, name)


class SeparateHandler(_FileHandler):
    kind = "separate"

    def _call(self, agent, params, path, name):
        return agent.node.submit_separate(params, path, name)


class TTSHandler(TaskHandler):
    kind = "tts"

    def submit(self, agent: "Agent", task: dict[str, Any]) -> Submission:
        return Submission(job=agent.node.submit_tts(task.get("params") or {}))


class SongFetchHandler(TaskHandler):
    """Ask the node to download + extract; the node returns a normal job."""

    kind = "song_fetch"

    def submit(self, agent: "Agent", task: dict[str, Any]) -> Submission:
        params = {
            key: value
            for key, value in (task.get("params") or {}).items()
            if key != "task"
        }
        return Submission(job=agent.node.submit_fetch(params))


class SongSearchHandler(TaskHandler):
    """Search is synchronous and its answer is JSON, so no artifacts travel."""

    kind = "song_search"

    def submit(self, agent: "Agent", task: dict[str, Any]) -> Submission:
        params = task.get("params") or {}
        query = str(params.get("query") or "").strip()
        if not query:
            raise LocalNodeError("搜索任务缺少关键词")
        answer = agent.node.search(
            query,
            params.get("sources") or None,
            int(params.get("limit") or 8),
        )
        return Submission(result=answer)


HANDLERS: dict[str, TaskHandler] = {
    handler.kind: handler
    for handler in (
        ConvertHandler(),
        SeparateHandler(),
        TTSHandler(),
        SongFetchHandler(),
        SongSearchHandler(),
    )
}


def handler_for(kind: str) -> TaskHandler:
    handler = HANDLERS.get(kind or "")
    if handler is None:
        raise LocalNodeError(f"未知任务类型：{kind}")
    return handler
