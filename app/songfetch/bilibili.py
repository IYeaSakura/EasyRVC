"""Bilibili: search the web API, download the audio stream with yt-dlp."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .base import (
    Candidate,
    DownloadTarget,
    DownloadedMedia,
    FetchCancelled,
    Source,
    SourceError,
    is_banned_title,
    parse_duration,
    strip_tags,
    title_rank_key,
)
from . import credentials
from .http import cookie_jar, get_json

REFERER = "https://www.bilibili.com/"
# The signed (wbi) endpoint is what the website itself calls; the legacy path
# still answers for some clients, so it is the fallback.
SEARCH_URLS = (
    "https://api.bilibili.com/x/web-interface/wbi/search/type",
    "https://api.bilibili.com/x/web-interface/search/type",
)
_BVID_RE = re.compile(r"(BV[0-9A-Za-z]{10}|av\d+)", re.IGNORECASE)


def bvid_from(url: str) -> str:
    match = _BVID_RE.search(url or "")
    return match.group(1) if match else ""


def watch_url(bvid: str) -> str:
    return f"https://www.bilibili.com/video/{bvid}"


def _thumbnail(value: Any) -> str:
    text = str(value or "").strip()
    return "https:" + text if text.startswith("//") else text


class BilibiliSource(Source):
    id = "bilibili"
    label = "B 站"
    note = "需要 yt-dlp"

    def search(self, query: str, limit: int) -> list[Candidate]:
        query = (query or "").strip()
        if not query:
            return []
        payload = self._search_payload(query)
        rows = (payload.get("data") or {}).get("result")
        clean: list[Candidate] = []
        decorated: list[Candidate] = []
        for row in rows if isinstance(rows, list) else []:
            candidate = self._row_candidate(row)
            if candidate is None:
                continue
            (decorated if is_banned_title(candidate.title) else clean).append(candidate)
        # Covers, live cuts and instrumentals stay as a last resort so an
        # unusual query still returns something instead of an empty list.
        hits = clean or decorated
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
        from . import ytdlp

        bvid = target.song_id or bvid_from(target.url)
        if not bvid:
            raise SourceError(f"无法从链接识别 B 站视频号：{target.url}")
        page = watch_url(bvid)
        try:
            media = ytdlp.download(
                page,
                workdir,
                referer=REFERER,
                cookies_path=credentials.value("bilibili"),
                on_progress=on_progress,
                cancel=cancel,
            )
        except FetchCancelled:
            raise
        media.platform = self.id
        media.source_url = page
        return media

    def status(self) -> dict[str, Any]:
        from . import media as media_tools
        from . import ytdlp

        ready = ytdlp.available() and media_tools.tool_status()["ready"]
        note = "需要 yt-dlp"
        if cookie_jar(credentials.value("bilibili")):
            note += "；已配置 Cookie"
        return {"id": self.id, "label": self.label, "enabled": ready, "note": note}

    # ------------------------------------------------------------- internals
    def _search_payload(self, query: str) -> dict[str, Any]:
        errors: list[str] = []
        for url in SEARCH_URLS:
            try:
                data = get_json(
                    url,
                    {"search_type": "video", "keyword": query, "page": 1},
                    referer=REFERER,
                )
            except SourceError as exc:
                errors.append(str(exc))
                continue
            if int(data.get("code") or 0) == 0:
                return data
            errors.append(f"code={data.get('code')} {data.get('message') or ''}".strip())
        raise SourceError(
            "B 站搜索失败：" + ("；".join(errors[:2]) or "接口无响应")
            + "（412 风控时可在「取歌 → 音源凭据」填 B 站 Cookie 或配置代理）"
        )

    @staticmethod
    def _row_candidate(row: Any) -> Candidate | None:
        if not isinstance(row, dict):
            return None
        bvid = str(row.get("bvid") or "").strip()
        title = strip_tags(row.get("title"))
        if not bvid or not title:
            return None
        return Candidate(
            platform=BilibiliSource.id,
            title=title,
            artist=str(row.get("author") or "").strip(),
            duration=parse_duration(row.get("duration")),
            url=watch_url(bvid),
            song_id=bvid,
            extra={
                "cover": _thumbnail(row.get("pic")),
                "plays": row.get("play"),
                "pubdate": row.get("pubdate"),
            },
        )
