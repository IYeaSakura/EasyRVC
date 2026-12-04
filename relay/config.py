"""Relay configuration loaded from environment variables."""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("RELAY_DATA", ROOT / "data" / "relay"))
JOB_DIR = DATA_DIR / "jobs"
DB_PATH = DATA_DIR / "relay.db"
MAX_UPLOAD_BYTES = int(os.environ.get("RELAY_MAX_UPLOAD_MB", "80")) * 1024 * 1024
# Result files can be much larger than inputs: a 10-minute 44.1 kHz stereo WAV
# alone is ~106 MB, plus MP3 and per-segment copies.
MAX_RESULT_BYTES = int(os.environ.get("RELAY_MAX_RESULT_MB", "400")) * 1024 * 1024
# A claimed/running job whose agent stops sending heartbeats (default every
# 20 s) is requeued after this many seconds.
AGENT_STALE_SECONDS = float(os.environ.get("RELAY_AGENT_STALE_S", "120"))
# How long a search request waits for an agent before returning "pending"; the
# browser then polls /api/songs/search/{id} instead of holding the connection.
SEARCH_WAIT_SECONDS = float(os.environ.get("RELAY_SEARCH_WAIT_S", "15"))
# Search answers are throw-away; drop them once the caller has had time to read.
SEARCH_TTL_SECONDS = float(os.environ.get("RELAY_SEARCH_TTL_S", "1800"))
# The node enforces its own limit, this is only a guard against absurd clips.
MAX_CLIP_SECONDS = float(os.environ.get("RELAY_MAX_CLIP_S", "600"))
PUBLIC_URL = os.environ.get("RELAY_PUBLIC_URL", "http://127.0.0.1:8080").rstrip("/")
API_KEYS = {
    key.strip()
    for key in os.environ.get("RELAY_API_KEYS", "").split(",")
    if key.strip()
}
AGENT_TOKEN = os.environ.get("RELAY_AGENT_TOKEN", "").strip()
CORS_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("RELAY_CORS_ORIGINS", "").split(",")
    if origin.strip()
]


def ensure_directories() -> None:
    JOB_DIR.mkdir(parents=True, exist_ok=True)
