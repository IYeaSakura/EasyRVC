"""The contract between the queue and the code that does the work."""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .manager import JobManager


@dataclass
class TaskContext:
    """Everything a runner may touch, without knowing about threads or SQL."""

    manager: "JobManager"
    job: dict[str, Any]
    directory: Path
    started: float
    completed: bool = False

    @property
    def job_id(self) -> str:
        return self.job["id"]

    @property
    def params(self) -> dict[str, Any]:
        return self.job.get("params") or {}

    @property
    def device(self) -> str:
        return str(self.job.get("device") or "gpu")

    @property
    def gpu(self) -> bool:
        return self.device == "gpu"

    def log(self, message: str, stage: str = "", level: str = "info") -> None:
        self.manager.log(self.job_id, message, stage=stage, level=level)

    def progress(self, stage: str, fraction: float, detail: str) -> None:
        self.manager.report(self.job_id, stage, fraction, detail)

    def update(self, **fields: Any) -> dict[str, Any] | None:
        return self.manager.db.update(self.job_id, **fields)

    def cancelled(self) -> bool:
        return self.manager.is_cancelled(self.job_id)

    def elapsed(self) -> float:
        return time.perf_counter() - self.started

    def complete(self, stage: str, **fields: Any) -> None:
        payload: dict[str, Any] = {
            "status": "done",
            "stage": stage,
            "progress": 1.0,
            "elapsed": self.elapsed(),
        }
        payload.update(fields)
        self.update(**payload)
        self.completed = True


class TaskRunner(ABC):
    """One job type: how to recognise it, which lane it runs in, what it does."""

    task: ClassVar[str] = ""
    lane: ClassVar[str] = "default"
    failed_stage: ClassVar[str] = "处理失败"

    def matches(self, params: dict[str, Any]) -> bool:
        """``task`` is the marker in ``params``; an empty one means convert."""
        marker = str(params.get("task") or "")
        return marker == self.task if self.task else not marker

    @abstractmethod
    def run(self, context: TaskContext) -> None:
        """Do the work. Raise on failure, call ``context.complete()`` on success."""
