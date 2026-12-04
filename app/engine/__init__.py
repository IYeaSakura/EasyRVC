"""Conversion engine.

The engine used to be a single 900-line module. It is now split by
responsibility so that every part can be read, tested and replaced on its own:

``types``    the request/result contracts and the error types
``loader``  model lifecycle: loading, warm-up, hardware reporting
``planner``  segment planning and length bookkeeping for long audio
``runner``  the order of operations of one conversion job

:class:`RVCEngine` stays the single entry point that the API layer uses, so
callers do not have to know how the work is distributed internally.

Dependencies point in one direction only: ``runner`` uses ``loader`` and
``planner``, never the other way round, and nothing in this package imports
the realtime voice changer.
"""

from __future__ import annotations

from .loader import ModelLoader
from .planner import SegmentPlanner
from .runner import ConversionRunner
from .types import (
    CancelFn,
    ConversionCancelled,
    ConversionRequest,
    ConversionResult,
    EngineError,
    ProgressFn,
)

__all__ = [
    "CancelFn",
    "ConversionCancelled",
    "ConversionRequest",
    "ConversionResult",
    "EngineError",
    "ModelLoader",
    "ProgressFn",
    "RVCEngine",
    "SegmentPlanner",
]


class RVCEngine(ModelLoader, SegmentPlanner, ConversionRunner):
    """Facade over the loader, the segment planner and the job runner."""

    def __init__(self) -> None:
        ModelLoader.__init__(self)
