"""Job package: one queue, pluggable task runners.

``JobManager`` owns records, queues, logging and cancellation; each task type
implements :class:`TaskRunner` and only does its own work. Adding a task means
adding one runner class — no edits to the queue, the log writer or the API.
"""

from .base import TaskContext, TaskRunner
from .manager import JobManager, default_runners
from .tasks import ConvertTask, FetchTask, SeparateTask

__all__ = [
    "ConvertTask",
    "FetchTask",
    "JobManager",
    "SeparateTask",
    "TaskContext",
    "TaskRunner",
    "default_runners",
]
