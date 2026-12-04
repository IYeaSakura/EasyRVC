"""Types and title ranking shared by every music source."""

from __future__ import annotations

import html
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, ClassVar

PLATFORMS = ("bilibili", "netease", "qq", "kugou")
PLATFORM_LABELS = {
    "bilibili": "B 站",
    "netease": "网易云",
    "qq": "QQ 音乐",
    "kugou": "酷狗",
    "direct": "链接",
}


class SongError(RuntimeError):
    """A failure the user can act on (VIP-only track, nothing playable, ...)."""


class SourceError(SongError):
    """One platform failed; another source may still work."""


class FetchCancelled(RuntimeError):
    """The user cancelled while a download was in flight."""


@dataclass
class Candidate:
    """One search hit the user can pick from."""

    platform: str
    title: str
    artist: str = ""
    duration: int = 0
    url: str = ""
    song_id: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "platform_label": PLATFORM_LABELS.get(self.platform, self.platform),
            "title": self.title,
            "artist": self.artist,
            "duration": self.duration,
            "url": self.url,
            "song_id": self.song_id,
            "extra": self.extra,
        }


@dataclass
class DownloadedMedia:
    """A platform download before ffmpeg touches it."""

    path: str
    title: str = ""
    artist: str = ""
    duration: float = 0.0
    platform: str = ""
    source_url: str = ""
    thumbnail: str = ""


@dataclass
class DownloadTarget:
    """Everything a source needs to fetch one hit."""

    url: str
    song_id: str = ""
    album_id: str = ""
    title: str = ""
    artist: str = ""


Progress = Callable[[int, int], None]      # (bytes done, bytes total)
StageReport = Callable[[str, float, str], None]
CancelCheck = Callable[[], bool]


class Source(ABC):
    """One music platform: search it, then download a hit as raw media.

    Adding a platform means writing one subclass and registering it; nothing
    else in the pipeline (queue, relay protocol, UI) changes.
    """

    id: ClassVar[str] = ""
    label: ClassVar[str] = ""
    note: ClassVar[str] = ""
    #: Key in ``songfetch.credentials`` that unlocks member-only streams.
    credential: ClassVar[str] = ""

    @abstractmethod
    def search(self, query: str, limit: int) -> list[Candidate]:
        """Return best-match-first hits for *query*."""

    @abstractmethod
    def download(
        self,
        target: DownloadTarget,
        workdir: Path,
        *,
        on_progress: Progress | None = None,
        cancel: CancelCheck | None = None,
    ) -> DownloadedMedia:
        """Fetch the audio stream for *target* into *workdir*."""

    def status(self) -> dict[str, Any]:
        note = self.note
        if self.credential:
            from . import credentials

            if credentials.value(self.credential):
                note = f"{note}；已配置 Cookie" if note else "已配置 Cookie"
        return {
            "id": self.id,
            "label": self.label,
            "enabled": True,
            "note": note,
        }


@dataclass
class FetchResult:
    """A finished get-song task: WAV + MP3 plus what the UI wants to show."""

    audio_path: str
    mp3_path: str
    title: str
    artist: str
    platform: str
    source_url: str
    thumbnail: str = ""
    original_title: str = ""
    duration: float = 0.0
    clip_start: float = 0.0
    clip_seconds: float = 0.0
    sample_rate: int = 44100
    channels: int = 2
    bytes: int = 0
    attempts: list[dict[str, Any]] = field(default_factory=list)
    download_s: float = 0.0
    extract_s: float = 0.0
    total_s: float = 0.0

    @property
    def platform_label(self) -> str:
        return PLATFORM_LABELS.get(self.platform, self.platform)

    def as_song(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "artist": self.artist,
            "platform": self.platform,
            "platform_label": self.platform_label,
            "source_url": self.source_url,
            "thumbnail": self.thumbnail,
            "original_title": self.original_title,
            "clip_start": round(self.clip_start, 3),
            "clip_seconds": round(self.clip_seconds, 3),
            "bytes": self.bytes,
            "attempts": list(self.attempts),
        }

    def as_metrics(self) -> dict[str, Any]:
        """Job metrics payload, persisted with the record."""
        return {
            "mode": "song_fetch",
            "song": self.as_song(),
            "download_s": round(self.download_s, 3),
            "extract_s": round(self.extract_s, 3),
            "total_s": round(self.total_s, 3),
            "audio_duration_s": round(self.duration, 3),
            "output_sr": self.sample_rate,
            "output_channels": self.channels,
        }


_TAG_RE = re.compile(r"<[^>]+>")
# Bilibili uploads decorate titles with the arrangement: covers, instrumentals
# and live cuts are the wrong input for a voice conversion.
_BANNED_TITLE = re.compile(
    r"翻唱|cover|纯音乐|伴奏|直播|合集|AMV|MAD|鬼畜|剪辑|教学|钢琴|吉他|翻弹|现场"
    r"|直拍|演唱会|音乐节|教唱|混剪|reaction|卡拉OK|ktv|曲谱|鼓谱|简谱|乐谱"
    r"|动态谱|架子鼓|AI修复|可视化|频谱",
    re.IGNORECASE,
)
_TITLE_NOISE_RE = re.compile(r"[\s\-_·・,，。.、!！?？'\"“”‘’()（）\[\]【】《》]+")
_VARIANT_RE = re.compile(
    r"深情|治愈|伤感|史诗|女声|男声|男生|女生|童声|合唱|和声|钢琴|吉他|清唱|哼唱|"
    r"现场|加速|慢速|抖音|翻唱|伴奏|纯音乐|铃声|片段|串烧|曲谱|鼓谱|简谱|乐谱"
    r"|架子鼓|AI修复|medley|cover|live|remix|dj",
    re.IGNORECASE,
)
# Uploader-made AI covers stack artifacts on top of the model's own conversion.
_AI_COVER_RE = re.compile(r"ai\s*(?:cover|翻唱)|rvc|sovits|diff-svc|变声", re.IGNORECASE)


def strip_tags(value: Any) -> str:
    """Drop Bilibili's ``<em class="keyword">`` highlight markup."""
    return html.unescape(_TAG_RE.sub("", str(value or ""))).strip()


def parse_duration(value: Any) -> int:
    """Accept ``MM:SS`` / ``HH:MM:SS`` strings or a numeric seconds value."""
    if isinstance(value, (int, float)):
        return int(value)
    parts = str(value or "").strip().split(":")
    if not parts or not all(part.isdigit() for part in parts):
        return 0
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + int(part)
    return seconds


def is_banned_title(title: str) -> bool:
    return bool(_BANNED_TITLE.search(title or ""))


def is_variant_title(title: str) -> bool:
    return bool(_VARIANT_RE.search(title or ""))


def is_ai_cover_title(title: str) -> bool:
    return bool(_AI_COVER_RE.search(title or ""))


def _stripped(value: str) -> str:
    return _TITLE_NOISE_RE.sub("", value or "")


def normalized_title(value: str) -> str:
    return _stripped(value).casefold()


def title_match_score(query: str, title: str) -> float:
    """How well *title* answers *query*: 1.0 exact, 0.2 unrelated.

    Anonymous searches rank unknown re-uploads above the original, so every
    source scores the returned title instead of trusting its own order.
    """
    wanted = normalized_title(query)
    found = normalized_title(title)
    if not wanted or not found:
        return 0.0
    if found == wanted:
        return 1.0
    if found.startswith(wanted):
        base = 0.7
    elif wanted in found:
        base = 0.4
    else:
        base = 0.2
    return max(0.1, base - 0.2) if _VARIANT_RE.search(found) else base


def title_rank_key(query: str, title: str) -> tuple[float, int]:
    """Sort key: similarity, then the caller's exact capitalisation."""
    wanted = _stripped(query)
    styled = int(bool(wanted) and wanted == _stripped(title))
    return title_match_score(query, title), styled


def fits_duration(seconds: int, limit: float) -> bool:
    return not seconds or seconds <= max(1.0, limit)
