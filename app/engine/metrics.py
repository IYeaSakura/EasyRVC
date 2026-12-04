"""Hardware sampling helpers.

Both the loader (for the system panel) and the runner (for the per-job
metrics) need the same numbers, so they live in one place instead of being
duplicated or imported across module boundaries.
"""

from __future__ import annotations

import os
import platform
import time
from typing import Any


def _mb(value: int | float | None) -> float | None:
    if value is None:
        return None
    return round(float(value) / (1024 * 1024), 1)


def _cuda_stats() -> dict[str, Any]:
    try:
        import torch

        if not torch.cuda.is_available():
            return {}
        free, total = torch.cuda.mem_get_info(0)
        return {
            "gpu_name": torch.cuda.get_device_name(0),
            "vram_total_mb": _mb(total),
            "vram_free_mb": _mb(free),
            "vram_allocated_mb": _mb(torch.cuda.memory_allocated(0)),
            "vram_reserved_mb": _mb(torch.cuda.memory_reserved(0)),
            "vram_peak_mb": _mb(torch.cuda.max_memory_allocated(0)),
        }
    except Exception:
        return {}


def _cpu_percent() -> float | None:
    try:
        import psutil  # type: ignore

        return float(psutil.cpu_percent(interval=None))
    except Exception:
        return None


def _torch_threads() -> int:
    try:
        import torch

        return int(torch.get_num_threads())
    except Exception:
        return os.cpu_count() or 1
