"""yt-dlp wrapper shared by the Bilibili source and the generic link source."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from ..logging_setup import LOGGER
from .base import DownloadedMedia, FetchCancelled, SourceError
from .http import USER_AGENT, proxies

AUDIO_SUFFIXES = {".m4a", ".mp3", ".wav", ".flac", ".aac", ".opus", ".webm", ".ogg"}


class _Logger:
    """Route yt-dlp's chatter into the job log instead of stdout."""

    def debug(self, message: str) -> None:
        if not str(message).startswith("[debug] "):
            LOGGER.debug("yt-dlp %s", message)

    def info(self, message: str) -> None:
        LOGGER.debug("yt-dlp %s", message)

    def warning(self, message: str) -> None:
        LOGGER.debug("yt-dlp %s", message)

    def error(self, message: str) -> None:
        LOGGER.warning("yt-dlp %s", message)


def _load_ytdlp():
    try:
        import yt_dlp  # type: ignore

        return yt_dlp
    except Exception as exc:  # pragma: no cover - depends on the install
        raise SourceError(
            "缺少 yt-dlp，无法从视频站取音频：pip install yt-dlp"
        ) from exc


def download(
    url: str,
    workdir: Path,
    *,
    referer: str = "",
    cookies_path: str = "",
    on_progress: Callable[[int, int], None] | None = None,
    cancel: Callable[[], bool] | None = None,
) -> DownloadedMedia:
    """Download the best audio stream for *url* into *workdir*."""
    yt_dlp = _load_ytdlp()
    workdir.mkdir(parents=True, exist_ok=True)

    def hook(status: dict[str, Any]) -> None:
        if cancel is not None and cancel():
            raise FetchCancelled("用户取消")
        if on_progress is None:
            return
        if status.get("status") == "downloading":
            done = int(status.get("downloaded_bytes") or 0)
            total = int(
                status.get("total_bytes") or status.get("total_bytes_estimate") or 0
            )
            on_progress(done, max(total, done))
        elif status.get("status") == "finished":
            size = int(status.get("total_bytes") or status.get("downloaded_bytes") or 1)
            on_progress(size, size)

    options: dict[str, Any] = {
        "format": "bestaudio/best",
        "outtmpl": str(workdir / "source.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": _Logger(),
        "noplaylist": True,
        "socket_timeout": 30,
        "retries": 3,
        "progress_hooks": [hook],
        "http_headers": {"User-Agent": USER_AGENT, **({"Referer": referer} if referer else {})},
    }
    proxy = proxies()
    if proxy:
        options["proxy"] = proxy["http"]
    if cookies_path:
        # A cookies.txt path or a pasted "SESSDATA=...; bili_jct=..." string.
        expanded = Path(cookies_path).expanduser()
        if expanded.is_file():
            options["cookiefile"] = str(expanded)
        elif "=" in cookies_path:
            options["http_headers"]["Cookie"] = cookies_path.strip()

    try:
        with yt_dlp.YoutubeDL(options) as downloader:
            info = downloader.extract_info(url, download=True) or {}
            path = _produced_path(downloader, info, workdir)
    except FetchCancelled:
        raise
    except Exception as exc:  # yt-dlp wraps hook errors in DownloadError
        if _carries_cancel(exc):
            raise FetchCancelled("用户取消") from exc
        raise SourceError(_explain(exc)) from exc

    return DownloadedMedia(
        path=str(path),
        title=str(info.get("title") or "").strip(),
        artist=str(info.get("uploader") or info.get("artist") or "").strip(),
        duration=float(info.get("duration") or 0),
        source_url=url,
        thumbnail=str(info.get("thumbnail") or ""),
    )


def _produced_path(downloader, info: dict[str, Any], workdir: Path) -> Path:
    requested = info.get("requested_downloads") or []
    if requested and isinstance(requested[0], dict):
        candidate = requested[0].get("filepath")
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    candidate = Path(downloader.prepare_filename(info))
    if candidate.is_file():
        return candidate
    leftovers = sorted(
        (
            item
            for item in workdir.iterdir()
            if item.is_file() and item.suffix.lower() in AUDIO_SUFFIXES
        ),
        key=lambda item: item.stat().st_size,
        reverse=True,
    )
    if leftovers:
        return leftovers[0]
    raise SourceError("下载完成但没有得到音频文件")


def _carries_cancel(exc: BaseException) -> bool:
    seen = 0
    current: BaseException | None = exc
    while current is not None and seen < 6:
        if isinstance(current, FetchCancelled):
            return True
        current = current.__cause__ or current.__context__
        seen += 1
    return False


def _explain(exc: Exception) -> str:
    text = str(exc).strip().replace("\n", " ")
    lowered = text.lower()
    if "412" in text or "risk" in lowered or "风控" in text:
        return (
            "B 站返回 412 风控：在「取歌 → 音源凭据」填入 B 站 Cookie"
            "（或 cookies.txt 路径），也可以配置取歌代理后重试"
        )
    if "403" in text:
        return "源站拒绝访问（403）：可能需要登录 Cookie 或代理"
    if "private" in lowered or "not available" in lowered:
        return "视频不可访问：可能已删除、仅会员可见或地区限制"
    if "unsupported url" in lowered:
        return "这个链接暂不支持，请换一个视频或歌曲页面"
    return f"视频下载失败：{text[:240]}"


def available() -> bool:
    try:
        import yt_dlp  # noqa: F401

        return True
    except Exception:
        return False


def version() -> str:
    try:
        import yt_dlp

        return str(getattr(yt_dlp.version, "__version__", ""))
    except Exception:
        return ""


__all__ = ["download", "available", "version", "AUDIO_SUFFIXES"]
