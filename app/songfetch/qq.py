"""QQ Music: anonymous search, vkey playback (an account unlocks VIP tracks)."""

from __future__ import annotations

import json
import random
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
from .http import cookie_jar, download, get_json

REFERER = "https://y.qq.com/"
SEARCH_URL = "https://c.y.qq.com/soso/fcgi-bin/client_search_cp"
VKEY_URL = "https://u.y.qq.com/cgi-bin/musicu.fcg"
DETAIL_URL = "https://c.y.qq.com/v8/fcg-bin/fcg_play_single_song.fcg"
_SONG_RE = re.compile(r"(?:songDetail/|songmid=)([0-9A-Za-z]+)")
COVER_URL = "https://y.gtimg.cn/music/photo_new/T002R300x300M000{}.jpg"
# 104003: the account has no playback right (VIP / digital album / region).
NO_RIGHT = 104003


def mid_from(url: str) -> str:
    match = _SONG_RE.search(url or "")
    return match.group(1) if match else ""


def song_url(mid: str) -> str:
    return f"https://y.qq.com/n/ryqq/songDetail/{mid}"


def _account_uin(jar: dict[str, str]) -> str:
    for name in ("uin", "p_uin", "wxuin"):
        digits = "".join(ch for ch in str(jar.get(name) or "") if ch.isdigit())
        if digits:
            return digits.lstrip("0") or "0"
    return ""


class QQSource(Source):
    id = "qq"
    label = "QQ 音乐"
    note = "匿名播放受限，建议配置 Cookie"

    def search(self, query: str, limit: int) -> list[Candidate]:
        query = (query or "").strip()
        if not query:
            return []
        payload = get_json(
            SEARCH_URL,
            {
                "w": query,
                "format": "json",
                "n": max(1, limit),
                "p": 1,
                "new_json": 1,
                "cr": 1,
            },
            referer=REFERER,
        )
        if int(payload.get("code") or 0) != 0:
            raise SourceError(
                f"QQ 音乐搜索失败：{payload.get('message') or payload.get('code')}"
            )
        rows = ((payload.get("data") or {}).get("song") or {}).get("list") or []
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
        mid = target.song_id or mid_from(target.url)
        if not mid:
            raise SourceError(f"无法从链接识别 QQ 音乐歌曲 ID：{target.url}")
        audio_url, result = self._vkey(mid)
        if not audio_url:
            raise SourceError(self._no_stream_message(result))
        title, total, cover = self._detail(mid)
        path = workdir / "source.m4a"
        download(audio_url, path, referer=REFERER, on_progress=on_progress, cancel=cancel)
        return DownloadedMedia(
            path=str(path),
            title=title or f"qq-{mid}",
            duration=total,
            platform=self.id,
            source_url=song_url(mid),
            thumbnail=cover,
        )

    def status(self) -> dict[str, Any]:
        from . import media as media_tools

        configured = bool(cookie_jar(credentials.value("qq")))
        return {
            "id": self.id,
            "label": self.label,
            "enabled": media_tools.tool_status()["ready"],
            "note": "已配置账号 Cookie" if configured else self.note,
        }

    # ------------------------------------------------------------- internals
    @staticmethod
    def _row_candidate(row: Any) -> Candidate | None:
        if not isinstance(row, dict):
            return None
        mid = str(row.get("mid") or row.get("songmid") or "").strip()
        title = str(
            row.get("name") or row.get("songname") or row.get("title") or ""
        ).strip()
        if not mid or not title:
            return None
        artist = "/".join(
            str(item.get("name") or "")
            for item in (row.get("singer") or [])
            if isinstance(item, dict) and item.get("name")
        )
        interval = row.get("interval")
        album = row.get("album") if isinstance(row.get("album"), dict) else {}
        album_mid = str(album.get("mid") or row.get("albummid") or "")
        return Candidate(
            platform=QQSource.id,
            title=title,
            artist=artist,
            duration=int(interval) if isinstance(interval, (int, float)) else 0,
            url=song_url(mid),
            song_id=mid,
            extra={"cover": COVER_URL.format(album_mid) if album_mid else ""},
        )

    @staticmethod
    def _vkey(mid: str) -> tuple[str, int]:
        jar = cookie_jar(credentials.value("qq"))
        uin = _account_uin(jar)
        guid = str(random.randint(1_000_000_000, 9_999_999_999))
        body = {
            "req_0": {
                "module": "vkey.GetVkeyServer",
                "method": "CgiGetVkey",
                "param": {
                    "guid": guid,
                    "songmid": [mid],
                    "songtype": [0],
                    "uin": uin or "0",
                    "loginflag": 1,
                    "platform": "20",
                    "filename": [f"M500{mid}{mid}.mp3"],
                },
            },
            "comm": {"uin": int(uin or 0), "format": "json", "ct": 24, "cv": 0},
        }
        payload = get_json(
            VKEY_URL,
            {"format": "json", "data": json.dumps(body, separators=(",", ":"))},
            referer=REFERER,
            timeout=20.0,
        )
        data = ((payload.get("req_0") or {}).get("data")) or {}
        rows = data.get("midurlinfo") or [{}]
        row = rows[0] if isinstance(rows[0], dict) else {}
        purl = str(row.get("purl") or "").strip()
        result = int(row.get("result") or 0)
        if not purl:
            return "", result
        if purl.startswith(("http://", "https://")):
            return purl, result
        sips = [str(item) for item in (data.get("sip") or []) if str(item).strip()]
        sip = next(
            (item for item in sips if item.startswith("https://")),
            sips[0] if sips else "",
        )
        return f"{sip}{purl}", result

    @staticmethod
    def _no_stream_message(result: int) -> str:
        if result == NO_RIGHT:
            hint = (
                "当前账号没有该曲的播放权限"
                if cookie_jar(credentials.value("qq"))
                else "该曲需要 VIP 或数字专辑；在「取歌 → 音源凭据」填入已登录的 QQ 音乐 Cookie 可解锁"
            )
            return f"QQ 音乐未返回音频直链：{hint}"
        if not cookie_jar(credentials.value("qq")):
            return (
                "QQ 音乐未返回音频直链：匿名播放已被限制，"
                "在「取歌 → 音源凭据」填入 QQ 音乐 Cookie（或 cookies.txt 路径）后再试"
            )
        return f"QQ 音乐未返回音频直链（结果码 {result}），请换一首免费歌曲"

    @staticmethod
    def _detail(mid: str) -> tuple[str, float, str]:
        try:
            payload = get_json(
                DETAIL_URL,
                {"songmid": mid, "format": "json", "platform": "yqq"},
                referer=REFERER,
            )
        except SourceError:
            return "", 0.0, ""
        rows = payload.get("data") or []
        row = rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], dict) else {}
        title = str(row.get("name") or row.get("title") or "").strip()
        interval = row.get("interval")
        album = row.get("album") if isinstance(row.get("album"), dict) else {}
        album_mid = str(album.get("mid") or "")
        return (
            title,
            float(interval) if isinstance(interval, (int, float)) else 0.0,
            COVER_URL.format(album_mid) if album_mid else "",
        )
