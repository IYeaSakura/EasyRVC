"""Per-source login credentials, editable from the WebUI.

Two things can configure a source: an env var (for headless / docker setups) and
``<data>/song_credentials.json``, which is what the WebUI writes. The file wins,
because that is the value the user has just edited; clearing a field in the UI
falls back to the env var instead of silently keeping the old secret.

Values may be either a Netscape ``cookies.txt`` path or a raw ``k=v; k2=v2``
cookie string, so people can paste from DevTools without exporting a file.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from ..config import DATA_DIR

FILENAME = "song_credentials.json"

# id → how it is described in the UI. ``env`` is only used for the placeholder
# hint; the actual env lookup goes through ``FALLBACKS`` built at import time so
# ``EASYRVC_*`` keeps working exactly as before.
FIELDS: tuple[dict[str, str], ...] = (
    {
        "id": "bilibili",
        "label": "B 站",
        "env": "EASYRVC_BILI_COOKIES",
        "hint": "登录 bilibili.com 后从 DevTools 复制 Cookie（SESSDATA 等），或填 cookies.txt 路径。用于 412 风控和高码率音轨。",
        "placeholder": "SESSDATA=xxx; bili_jct=yyy   或   D:/cookies/bili.txt",
    },
    {
        "id": "qq",
        "label": "QQ 音乐",
        "env": "EASYRVC_QQ_COOKIES",
        "hint": "登录 y.qq.com 后复制 Cookie（uin、qm_keyst 等）。VIP / 数字专辑曲目需要它才能拿到直链。",
        "placeholder": "uin=123456; qm_keyst=xxx",
    },
    {
        "id": "netease",
        "label": "网易云",
        "env": "EASYRVC_NETEASE_COOKIES",
        "hint": "登录 music.163.com 后复制 Cookie（MUSIC_U 等）。可解锁会员音质；不填也能取普通曲目。",
        "placeholder": "MUSIC_U=xxx; __csrf=yyy",
    },
    {
        "id": "kugou",
        "label": "酷狗",
        "env": "EASYRVC_KUGOU_COOKIES",
        "hint": "登录 kugou.com 后复制 Cookie（token、userid 等）。部分曲目需要会员身份。",
        "placeholder": "token=xxx; userid=yyy",
    },
    {
        "id": "proxy",
        "label": "取歌代理",
        "env": "EASYRVC_SONG_PROXY",
        "hint": "B 站 / QQ 音乐在部分网络下需要代理。只影响取歌，不影响模型与转换。",
        "placeholder": "http://127.0.0.1:7890",
    },
)

FIELD_IDS = tuple(field["id"] for field in FIELDS)

_FALLBACKS = {
    "bilibili": os.environ.get("EASYRVC_BILI_COOKIES", "").strip(),
    "qq": os.environ.get("EASYRVC_QQ_COOKIES", "").strip(),
    "netease": os.environ.get("EASYRVC_NETEASE_COOKIES", "").strip(),
    "kugou": os.environ.get("EASYRVC_KUGOU_COOKIES", "").strip(),
    "proxy": os.environ.get("EASYRVC_SONG_PROXY", "").strip(),
}

_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {"stamp": None, "values": {}}


def path() -> Path:
    return Path(DATA_DIR) / FILENAME


def _stored() -> dict[str, str]:
    """Values saved by the UI, ignoring anything unreadable."""
    target = path()
    try:
        stat = target.stat()
    except OSError:
        _CACHE["stamp"], _CACHE["values"] = None, {}
        return {}
    stamp = (stat.st_mtime_ns, stat.st_size)
    with _LOCK:
        if _CACHE["stamp"] == stamp:
            return dict(_CACHE["values"])
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    values = {
        key: str(value).strip()
        for key, value in (raw.items() if isinstance(raw, dict) else [])
        if key in FIELD_IDS and str(value).strip()
    }
    with _LOCK:
        _CACHE["stamp"], _CACHE["values"] = stamp, dict(values)
    return values


def value(name: str) -> str:
    """Effective value for ``name``: saved file first, env var second."""
    if name not in FIELD_IDS:
        return ""
    return _stored().get(name) or _FALLBACKS.get(name, "")


def source_of(name: str) -> str:
    if _stored().get(name):
        return "saved"
    if _FALLBACKS.get(name):
        return "env"
    return ""


def _mask(text: str) -> str:
    """Never echo a secret back; a length hint is enough to tell them apart."""
    if not text:
        return ""
    if "://" in text and len(text) < 80:  # a proxy URL is not a secret
        return text
    head = text[:6]
    return f"{head}…（共 {len(text)} 字符）"


def summary() -> list[dict[str, Any]]:
    stored = _stored()
    rows: list[dict[str, Any]] = []
    for field in FIELDS:
        name = field["id"]
        current = stored.get(name) or _FALLBACKS.get(name, "")
        rows.append(
            {
                **field,
                "configured": bool(current),
                "source": source_of(name),
                "preview": _mask(current),
            }
        )
    return rows


def update(values: dict[str, Any]) -> list[dict[str, Any]]:
    """Apply a partial update; ``""`` clears a field (back to the env var)."""
    stored = _stored()
    for name in FIELD_IDS:
        if name not in values:
            continue
        raw = values.get(name)
        text = "" if raw is None else str(raw).strip()
        if text:
            stored[name] = text
        else:
            stored.pop(name, None)
    _write(stored)
    return summary()


def _write(stored: dict[str, str]) -> None:
    target = path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(stored, ensure_ascii=False, indent=2, sort_keys=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(payload + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, target)
    with _LOCK:
        _CACHE["stamp"] = None
        _CACHE["values"] = {}


def reset() -> list[dict[str, Any]]:
    target = path()
    try:
        target.unlink()
    except OSError:
        pass
    with _LOCK:
        _CACHE["stamp"] = None
        _CACHE["values"] = {}
    return summary()


__all__ = [
    "FIELDS",
    "FIELD_IDS",
    "path",
    "reset",
    "source_of",
    "summary",
    "update",
    "value",
]
