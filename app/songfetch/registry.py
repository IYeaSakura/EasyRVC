"""Source registry: the one place that knows which platforms exist."""

from __future__ import annotations

from typing import Iterable, Sequence
from urllib.parse import urlparse

from .base import PLATFORMS, Source, SourceError
from .bilibili import BilibiliSource
from .kugou import KugouSource
from .link import LinkSource
from .netease import NeteaseSource
from .qq import QQSource


def default_sources() -> list[Source]:
    return [BilibiliSource(), NeteaseSource(), QQSource(), KugouSource(), LinkSource()]


class SourceRegistry:
    """Ordered platform table with URL detection and capability reporting."""

    def __init__(self, sources: Iterable[Source] | None = None):
        self._sources: dict[str, Source] = {}
        for source in sources if sources is not None else default_sources():
            self.register(source)

    def register(self, source: Source) -> None:
        if not source.id:
            raise ValueError("source needs an id")
        self._sources[source.id] = source

    # ------------------------------------------------------------- accessors
    def get(self, name: str) -> Source | None:
        return self._sources.get((name or "").strip().lower())

    def require(self, name: str) -> Source:
        source = self.get(name)
        if source is None:
            raise SourceError(f"未知音源：{name}")
        return source

    @property
    def link(self) -> Source:
        return self._sources["direct"]

    def ids(self) -> tuple[str, ...]:
        return tuple(self._sources)

    def music_ids(self) -> tuple[str, ...]:
        return tuple(name for name in self._sources if name in PLATFORMS)

    def status(self) -> list[dict]:
        return [source.status() for source in self._sources.values()]

    # ------------------------------------------------------------- detection
    def detect_id(self, url: str) -> str:
        host = urlparse(url or "").netloc.lower()
        if "bilibili.com" in host or "b23.tv" in host:
            return "bilibili"
        if "music.163.com" in host or "163cn.tv" in host:
            return "netease"
        if "y.qq.com" in host or "qq.com" in host:
            return "qq"
        if "kugou.com" in host:
            return "kugou"
        return self.link.id

    def resolve(self, platform: str, url: str) -> Source:
        """The source for *platform*, falling back to URL detection."""
        source = self.get(platform) if platform else None
        if source is not None:
            return source
        return self.require(self.detect_id(url))

    def enabled(self, names: Sequence[str] | None = None) -> list[Source]:
        wanted = set(names or ())
        return [
            source
            for name, source in self._sources.items()
            if name in PLATFORMS and (not wanted or name in wanted)
        ]


_DEFAULT: SourceRegistry | None = None


def registry() -> SourceRegistry:
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = SourceRegistry()
    return _DEFAULT
