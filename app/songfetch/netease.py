"""NetEase Cloud Music: anonymous search and a direct mp3 link."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .base import (
    Candidate,
    DownloadTarget,
    DownloadedMedia,
    Source,
    SourceError,
    title_rank_key,
)
from . import credentials
from .http import download, get_json

REFERER = "https://music.163.com/"
SEARCH_URL = "https://music.163.com/api/search/get"
PLAYER_URL = "https://music.163.com/api/song/enhance/player/url"
_SONG_RE = re.compile(r"(?:song\?id=|/song/)(\d+)")


def song_id_from(url: str) -> str:
    match = _SONG_RE.search(url or "")
    return match.group(1) if match else ""


def song_url(song_id: str) -> str:
    return f"https://music.163.com/song?id={song_id}"


class NeteaseSource(Source):
    id = "netease"
    credential = "netease"
    label = "网易云"
    note = "免登录，VIP 曲目无法取流"

    def search(self, query: str, limit: int) -> list[Candidate]:
        query = (query or "").strip()
        if not query:
            return []
        payload = get_json(
            SEARCH_URL,
            {"s": query, "type": 1, "limit": max(1, limit)},
            referer=REFERER,
            cookies=credentials.value("netease"),
        )
        if int(payload.get("code") or 200) != 200:
            raise SourceError(
                f"网易云搜索失败：{payload.get('message') or payload.get('code')}"
            )
        result = payload.get("result")
        songs = result.get("songs") if isinstance(result, dict) else None
        candidates = [
            self._row_candidate(song)
            for song in (songs if isinstance(songs, list) else [])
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
        song_id = target.song_id or song_id_from(target.url)
        if not song_id:
            raise SourceError(f"无法从链接识别网易云歌曲 ID：{target.url}")
        row = self._play_row(song_id)
        direct = str(row.get("url") or "").strip()
        if not direct:
            raise SourceError(
                "网易云没有返回音频直链：该曲需要 VIP 或数字专辑，"
                "可在「取歌 → 音源凭据」填入已登录的网易云 Cookie 后重试"
            )
        kind = str(row.get("type") or "").lower()
        suffix = f".{kind}" if kind in ("flac", "m4a", "wav", "mp3") else ".mp3"
        path = workdir / f"source{suffix}"
        download(
            direct,
            path,
            referer=REFERER,
            on_progress=on_progress,
            cancel=cancel,
            cookies=credentials.value("netease"),
        )
        return DownloadedMedia(
            path=str(path),
            title=f"netease-{song_id}",
            duration=self._duration(row),
            platform=self.id,
            source_url=song_url(song_id),
        )

    # ------------------------------------------------------------- internals
    @staticmethod
    def _row_candidate(song: Any) -> Candidate | None:
        if not isinstance(song, dict):
            return None
        song_id = str(song.get("id") or "").strip()
        title = str(song.get("name") or "").strip()
        if not song_id or not title:
            return None
        artists = song.get("artists") or song.get("ar") or []
        artist = "/".join(
            str(item.get("name") or "")
            for item in artists
            if isinstance(item, dict) and item.get("name")
        )
        raw_ms = song.get("duration") or song.get("dt") or 0
        seconds = int(raw_ms) // 1000 if isinstance(raw_ms, (int, float)) else 0
        album = song.get("album") if isinstance(song.get("album"), dict) else {}
        return Candidate(
            platform=NeteaseSource.id,
            title=title,
            artist=artist,
            duration=seconds,
            url=song_url(song_id),
            song_id=song_id,
            extra={"cover": album.get("picUrl") or ""},
        )

    @staticmethod
    def _play_row(song_id: str) -> dict[str, Any]:
        payload = get_json(
            PLAYER_URL,
            {"ids": json.dumps([int(song_id)]), "br": 320000},
            referer=REFERER,
            cookies=credentials.value("netease"),
            timeout=20.0,
        )
        rows = payload.get("data")
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            return rows[0]
        return {}

    @staticmethod
    def _duration(row: dict[str, Any]) -> float:
        trial = row.get("freeTrialInfo")
        if isinstance(trial, dict) and isinstance(trial.get("end"), (int, float)):
            # VIP files arrive as a 30-45s preview; report the audio we got.
            return float(trial["end"])
        raw_ms = row.get("time")
        return float(raw_ms) / 1000.0 if isinstance(raw_ms, (int, float)) else 0.0
