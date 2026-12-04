"""Kugou: anonymous search plus the tracker stream endpoint.

Kugou answers ``status=1`` with a CDN URL for free tracks and ``status=2`` for
member-only catalogue entries, which becomes a song-level error so the caller
can pick another source.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from .base import (
    Candidate,
    DownloadTarget,
    DownloadedMedia,
    Source,
    SourceError,
    strip_tags,
    title_rank_key,
)
from . import credentials
from .http import download, get_json

REFERER = "https://www.kugou.com/"
SEARCH_URL = "https://mobilecdn.kugou.com/api/v3/search/song"
TRACKER_URL = "https://trackercdn.kugou.com/i/v2/"
# Classic web-player key: md5(hash + "kgcloudv2").
TRACKER_SALT = "kgcloudv2"
_HASH_RE = re.compile(r"(?:hash=)?([0-9a-fA-F]{32})")


def hash_from(url: str, fallback: str = "") -> str:
    match = _HASH_RE.search(url or "")
    return match.group(1) if match else (fallback or "")


def song_url(song_hash: str, album_id: str = "") -> str:
    suffix = f"&album_id={album_id}" if album_id else ""
    return f"https://www.kugou.com/song/#hash={song_hash}{suffix}"


class KugouSource(Source):
    id = "kugou"
    credential = "kugou"
    label = "酷狗"
    note = "部分曲目需要会员"

    def search(self, query: str, limit: int) -> list[Candidate]:
        query = (query or "").strip()
        if not query:
            return []
        payload = get_json(
            SEARCH_URL,
            {"format": "json", "keyword": query, "page": 1, "pagesize": max(1, limit)},
            referer=REFERER,
            insecure=True,
            cookies=credentials.value("kugou"),
        )
        if int(payload.get("status") or 0) != 1:
            raise SourceError(
                "酷狗搜索失败："
                f"errcode={payload.get('errcode')} {payload.get('error') or ''}".strip()
            )
        rows = (payload.get("data") or {}).get("info") or []
        candidates = [
            self._row_candidate(row) for row in (rows if isinstance(rows, list) else [])
        ]
        hits = [item for item in candidates if item is not None]
        hits.sort(key=lambda item: title_rank_key(query, item.title), reverse=True)
        return hits[:limit]

    def download(
        self,
        target: DownloadTarget,
        workdir: Path,
        *,
        on_progress=None,
        cancel=None,
    ) -> DownloadedMedia:
        song_hash = hash_from(target.url, target.song_id)
        if not song_hash:
            raise SourceError(f"无法从链接识别酷狗歌曲 hash：{target.url}")
        payload = self._stream(song_hash)
        if int(payload.get("status") or 0) != 1:
            raise SourceError(
                "酷狗没有返回音频直链：该曲目需要会员，或不在免费曲库；"
                "可在「取歌 → 音源凭据」填入酷狗 Cookie 后重试"
            )
        urls = [
            str(item)
            for item in (payload.get("url") or payload.get("backup_url") or [])
            if item
        ]
        if not urls:
            raise SourceError("酷狗返回的音频直链为空，请换一首歌")
        path = workdir / "source.mp3"
        download(
            urls[0],
            path,
            referer=REFERER,
            on_progress=on_progress,
            cancel=cancel,
            cookies=credentials.value("kugou"),
        )
        return DownloadedMedia(
            path=str(path),
            title=f"kugou-{song_hash[:8]}",
            platform=self.id,
            source_url=song_url(song_hash, target.album_id),
        )

    # ------------------------------------------------------------- internals
    @staticmethod
    def _row_candidate(row: Any) -> Candidate | None:
        if not isinstance(row, dict):
            return None
        song_hash = str(row.get("hash") or "").strip()
        title = strip_tags(row.get("songname") or row.get("filename"))
        if not song_hash or not title:
            return None
        album_id = str(row.get("album_id") or "")
        duration = row.get("duration")
        trans = row.get("trans_param") if isinstance(row.get("trans_param"), dict) else {}
        return Candidate(
            platform=KugouSource.id,
            title=title,
            artist=strip_tags(row.get("singername")),
            duration=int(duration) if isinstance(duration, (int, float)) else 0,
            url=song_url(song_hash, album_id),
            song_id=song_hash,
            extra={
                "album_id": album_id,
                "cover": trans.get("union_cover") or "",
            },
        )

    @staticmethod
    def _stream(song_hash: str) -> dict[str, Any]:
        key = hashlib.md5((song_hash + TRACKER_SALT).encode()).hexdigest()
        payload = get_json(
            TRACKER_URL,
            {
                "key": key,
                "hash": song_hash,
                "br": "hq",
                "appid": 1005,
                "pid": 2,
                "cmd": 25,
                "behavior": "play",
            },
            referer=REFERER,
            insecure=True,
            timeout=20.0,
        )
        return payload if isinstance(payload, dict) else {}
