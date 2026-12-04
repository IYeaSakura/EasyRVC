"""Get-song service: search across platforms, then fetch one recording."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..config import MAX_DURATION_SECONDS, SONG_FETCH_ENABLED, SONG_SOURCES
from . import media
from .base import (
    PLATFORM_LABELS,
    Candidate,
    DownloadTarget,
    DownloadedMedia,
    FetchCancelled,
    FetchResult,
    SongError,
    Source,
    StageReport,
    title_match_score,
)
from .registry import SourceRegistry, registry

# Used to break ties between equally good hits: a real song page beats a
# re-upload, and Bilibili is the one source that never needs an account.
_PLATFORM_ORDER = {"netease": 0, "qq": 1, "kugou": 2, "bilibili": 3, "direct": 4}


@dataclass
class FetchRequest:
    url: str = ""
    platform: str = ""
    song_id: str = ""
    album_id: str = ""
    title: str = ""
    artist: str = ""
    query: str = ""
    start: float = 0.0
    duration: float = 0.0
    fallback: bool = True
    sources: tuple[str, ...] = field(default_factory=tuple)


def enabled() -> bool:
    return SONG_FETCH_ENABLED


def active_sources(sources: Any = None) -> tuple[str, ...]:
    """Normalize the caller's source list against the configured platforms."""
    if isinstance(sources, str):
        wanted = [item.strip().lower() for item in sources.split(",") if item.strip()]
    elif isinstance(sources, (list, tuple)):
        wanted = [str(item).strip().lower() for item in sources if str(item).strip()]
    else:
        wanted = []
    configured = tuple(name for name in SONG_SOURCES if name in PLATFORM_LABELS)
    known = [name for name in (wanted or list(configured)) if name in configured]
    return tuple(dict.fromkeys(known)) or configured


def sources_status() -> list[dict[str, Any]]:
    return registry().status()


class SongService:
    """Search + fetch, injected with a registry so tests can swap sources."""

    def __init__(self, sources: SourceRegistry | None = None):
        self.registry = sources or registry()

    # ---------------------------------------------------------------- search
    def search(self, query: str, sources: Any = None, limit: int = 8) -> dict[str, Any]:
        query = (query or "").strip()
        if not query:
            raise SongError("请输入歌名、歌手或链接")
        names = active_sources(sources)
        limit = max(1, min(20, int(limit or 8)))
        per_source = max(2, math.ceil(limit / max(1, len(names))))
        results: list[Candidate] = []
        errors: dict[str, str] = {}
        for source in self.registry.enabled(names):
            try:
                results.extend(source.search(query, per_source))
            except SongError as exc:
                errors[source.id] = str(exc)
            except Exception as exc:  # a source may break in unexpected ways
                errors[source.id] = f"{type(exc).__name__}: {exc}"[:240]
        if not results and not errors:
            raise SongError("没有找到结果，换个关键词或歌名试试")
        results.sort(
            key=lambda item: (-_score(query, item), _PLATFORM_ORDER.get(item.platform, 9))
        )
        return {
            "query": query,
            "sources": list(names),
            "results": [item.as_dict() for item in _dedupe(results, limit)],
            "errors": errors,
        }

    # ----------------------------------------------------------------- fetch
    def fetch(
        self,
        request: FetchRequest,
        workdir: Path,
        *,
        progress: StageReport | None = None,
        cancel: Callable[[], bool] | None = None,
    ) -> FetchResult:
        if not enabled():
            raise SongError("取歌功能已关闭（EASYRVC_SONG_FETCH=0）")
        if not request.url:
            raise SongError("缺少歌曲或视频链接")
        workdir = Path(workdir)
        workdir.mkdir(parents=True, exist_ok=True)
        started = time.perf_counter()
        report = _Reporter(progress)

        downloaded, attempts, download_seconds = self._download_all(
            request, workdir, report, cancel
        )
        audio_path = workdir / "output.wav"
        report("extract", 0.72, "正在用 ffmpeg 提取音频…")
        extract_started = time.perf_counter()
        info = media.extract_audio(
            Path(downloaded.path),
            audio_path,
            start=max(0.0, float(request.start or 0)),
            duration=max(0.0, float(request.duration or 0)),
        )
        extract_seconds = time.perf_counter() - extract_started
        _check_duration(float(info["duration"]))

        report("encode", 0.94, "正在编码 MP3…")
        mp3_path = media.encode_mp3(audio_path, workdir / "output.mp3")
        report("write", 0.99, "写入结果…")
        _cleanup_scratch(workdir, downloaded.path)

        platform = downloaded.platform or self.registry.detect_id(request.url)
        return FetchResult(
            audio_path=str(audio_path),
            mp3_path=str(mp3_path) if mp3_path else "",
            title=(request.title or downloaded.title or "未命名").strip(),
            artist=(request.artist or downloaded.artist or "").strip(),
            platform=platform,
            source_url=downloaded.source_url or request.url,
            thumbnail=downloaded.thumbnail or "",
            original_title=downloaded.title or "",
            duration=float(info["duration"]),
            clip_start=max(0.0, float(request.start or 0)),
            clip_seconds=max(0.0, float(request.duration or 0)),
            sample_rate=int(info["sample_rate"]),
            channels=int(info["channels"]),
            bytes=int(info["size_bytes"]),
            attempts=attempts,
            download_s=download_seconds,
            extract_s=extract_seconds,
            total_s=time.perf_counter() - started,
        )

    # ------------------------------------------------------------- internals
    def _download_all(
        self,
        request: FetchRequest,
        workdir: Path,
        report: "_Reporter",
        cancel: Callable[[], bool] | None,
    ) -> tuple[DownloadedMedia, list[dict[str, Any]], float]:
        targets = self._targets(request)
        started = time.perf_counter()
        attempts: list[dict[str, Any]] = []
        last_error = ""
        for index, (source, target) in enumerate(targets):
            report(
                "download",
                0.04,
                f"正在获取：{source.label} · {target.title or target.url}",
            )
            base = 0.05 + index * 0.02
            scratch = workdir / f"source-{source.id}"
            scratch.mkdir(parents=True, exist_ok=True)
            try:
                media_result = source.download(
                    target,
                    scratch,
                    on_progress=lambda done, total, _base=base: report(
                        "download",
                        min(0.70, _base + (done / total if total else 0) * 0.62),
                        f"下载中 {done // 1024} KB"
                        + (f" / {total // 1024} KB" if total else ""),
                    ),
                    cancel=cancel,
                )
            except FetchCancelled:
                raise
            except SongError as exc:
                last_error = str(exc)
                attempts.append(
                    {
                        "platform": source.id,
                        "title": target.title,
                        "ok": False,
                        "error": last_error,
                    }
                )
                if not request.fallback or index + 1 >= len(targets):
                    break
                report("download", 0.05, f"{source.label} 取流失败，换源重试")
                continue
            attempts.append(
                {"platform": source.id, "title": target.title, "ok": True, "error": ""}
            )
            return media_result, attempts, time.perf_counter() - started
        raise SongError(last_error or "所有音源都没有取到可用音频")

    def _targets(self, request: FetchRequest) -> list[tuple[Source, DownloadTarget]]:
        primary = self.registry.resolve(request.platform, request.url)
        targets = [
            (
                primary,
                DownloadTarget(
                    url=request.url,
                    song_id=request.song_id,
                    album_id=request.album_id,
                    title=request.title,
                    artist=request.artist,
                ),
            )
        ]
        if not request.fallback or not request.query:
            return targets
        for source in self.registry.enabled(active_sources(request.sources)):
            if source.id == primary.id:
                continue
            try:
                hits = source.search(request.query, 3)
            except SongError:
                continue
            except Exception:
                continue
            for hit in hits:
                if title_match_score(request.query, hit.title) < 0.35:
                    continue
                targets.append(
                    (
                        source,
                        DownloadTarget(
                            url=hit.url,
                            song_id=hit.song_id,
                            album_id=str(hit.extra.get("album_id") or ""),
                            title=hit.title,
                            artist=hit.artist,
                        ),
                    )
                )
                break
            if len(targets) >= 4:
                break
        return targets


class _Reporter:
    """Guards the optional progress callback."""

    def __init__(self, callback: StageReport | None):
        self.callback = callback

    def __call__(self, stage: str, fraction: float, detail: str) -> None:
        if self.callback is None:
            return
        self.callback(stage, max(0.0, min(1.0, fraction)), detail)


def _score(query: str, item: Candidate) -> float:
    """Title similarity, plus a nudge when the query names the artist."""
    score = title_match_score(query, item.title)
    if item.artist and item.artist.casefold() in query.casefold():
        score += 0.3
    return score


def _dedupe(items: list[Candidate], limit: int) -> list[Candidate]:
    seen: set[tuple[str, str, str]] = set()
    unique: list[Candidate] = []
    for item in items:
        key = (item.platform, item.title.casefold(), item.artist.casefold())
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
        if len(unique) >= limit:
            break
    return unique


def _check_duration(seconds: float) -> None:
    if seconds < 0.6:
        raise SongError(f"提取到的音频只有 {seconds:.2f}s，太短了")
    if seconds > MAX_DURATION_SECONDS:
        raise SongError(
            f"音频 {seconds:.0f}s 超过 {MAX_DURATION_SECONDS:.0f}s 上限，"
            "请填写片段起点和时长后再取"
        )


def _cleanup_scratch(workdir: Path, media_path: str) -> None:
    """Drop the downloaded container and the per-source scratch directory."""
    import shutil

    try:
        scratch = Path(media_path)
        if scratch.is_file():
            scratch.unlink()
    except OSError:
        pass
    for item in workdir.glob("source-*"):
        if item.is_dir():
            shutil.rmtree(item, ignore_errors=True)


_SERVICE: SongService | None = None


def service() -> SongService:
    global _SERVICE
    if _SERVICE is None:
        _SERVICE = SongService()
    return _SERVICE


def search(query: str, sources: Any = None, limit: int = 8) -> dict[str, Any]:
    return service().search(query, sources, limit)


def fetch(
    request: FetchRequest,
    workdir: Path,
    *,
    progress: StageReport | None = None,
    cancel: Callable[[], bool] | None = None,
) -> FetchResult:
    return service().fetch(request, workdir, progress=progress, cancel=cancel)
