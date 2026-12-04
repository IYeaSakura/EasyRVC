"""Generic link source: anything yt-dlp understands (MV pages, direct URLs)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .base import Candidate, DownloadTarget, DownloadedMedia, Source, SourceError


class LinkSource(Source):
    """Fallback for a pasted URL from a site we have no dedicated API for."""

    id = "direct"
    label = "视频 / 歌曲链接"
    note = "通过 yt-dlp 解析"

    def search(self, query: str, limit: int) -> list[Candidate]:
        # Nothing to search: the user hands us a URL instead.
        return []

    def download(
        self,
        target: DownloadTarget,
        workdir: Path,
        *,
        on_progress=None,
        cancel=None,
    ) -> DownloadedMedia:
        from . import ytdlp

        if not target.url:
            raise SourceError("缺少链接")
        media = ytdlp.download(
            target.url,
            workdir,
            on_progress=on_progress,
            cancel=cancel,
        )
        media.platform = self.id
        media.source_url = target.url
        return media

    def status(self) -> dict[str, Any]:
        from . import media as media_tools
        from . import ytdlp

        return {
            "id": self.id,
            "label": self.label,
            "enabled": ytdlp.available() and media_tools.tool_status()["ready"],
            "note": self.note,
        }
