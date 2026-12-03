"""Relay logging (DEBUG via RELAY_LOG_LEVEL)."""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler

from .config import DATA_DIR

LOG_PATH = DATA_DIR / "relay.log"
LEVEL_NAME = os.environ.get("RELAY_LOG_LEVEL", "INFO").upper()
LEVEL = getattr(logging, LEVEL_NAME, logging.INFO)
_configured = False


def setup_logging() -> logging.Logger:
    global _configured
    logger = logging.getLogger("easyrvc.relay")
    if _configured:
        return logger
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)-7s [%(threadName)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    handler = RotatingFileHandler(
        LOG_PATH, maxBytes=4 * 1024 * 1024, backupCount=2, encoding="utf-8"
    )
    handler.setFormatter(formatter)
    handler.setLevel(LEVEL)
    stream = logging.StreamHandler(sys.stderr)
    stream.setFormatter(formatter)
    stream.setLevel(max(logging.INFO, LEVEL))
    logger.addHandler(handler)
    logger.addHandler(stream)
    logger.setLevel(LEVEL)
    logger.propagate = False
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    _configured = True
    logger.info("relay logging initialized path=%s level=%s", LOG_PATH, LEVEL_NAME)
    return logger


LOGGER = setup_logging()
