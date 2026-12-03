"""Application logging for troubleshooting.

Set ``EASYRVC_LOG_LEVEL=DEBUG`` for verbose request/job/engine traces. Logs are
written to ``data/easyrvc.log`` with rotation and are available in the About
page / ``GET /api/debug/logs`` (admin in public mode).
"""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import DATA_DIR

LOG_PATH = DATA_DIR / "easyrvc.log"
LEVEL_NAME = os.environ.get("EASYRVC_LOG_LEVEL", "INFO").upper()
LEVEL = getattr(logging, LEVEL_NAME, logging.INFO)
_configured = False


def setup_logging() -> logging.Logger:
    global _configured
    logger = logging.getLogger("easyrvc")
    if _configured:
        return logger
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)-7s %(name)s [%(threadName)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler = RotatingFileHandler(
        LOG_PATH, maxBytes=6 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    file_handler.setLevel(LEVEL)
    stream_handler = logging.StreamHandler(sys.stderr)
    stream_handler.setFormatter(formatter)
    stream_handler.setLevel(max(logging.INFO, LEVEL))
    logger.addHandler(file_handler)
    logger.addHandler(stream_handler)
    logger.setLevel(LEVEL)
    logger.propagate = False
    # Third-party request spam is only useful when explicitly debugging.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    _configured = True
    logger.info("logging initialized path=%s level=%s", LOG_PATH, LEVEL_NAME)
    return logger


def tail(lines: int = 300) -> str:
    """Return the last N lines without loading a potentially huge file."""
    if not LOG_PATH.is_file():
        return ""
    try:
        with LOG_PATH.open("r", encoding="utf-8", errors="replace") as handle:
            data = handle.readlines()
        return "".join(data[-max(1, min(lines, 2000)) :])
    except Exception as exc:
        return f"unable to read log: {exc}"


LOGGER = setup_logging()
