"""Relay configuration loaded from environment variables."""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("RELAY_DATA", ROOT / "data" / "relay"))
JOB_DIR = DATA_DIR / "jobs"
DB_PATH = DATA_DIR / "relay.db"
MAX_UPLOAD_BYTES = int(os.environ.get("RELAY_MAX_UPLOAD_MB", "80")) * 1024 * 1024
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
