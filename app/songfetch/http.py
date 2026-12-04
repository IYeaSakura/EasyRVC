"""HTTP, cookie and download helpers for the song sources."""

from __future__ import annotations

import time
import warnings
from pathlib import Path
from typing import Any, Callable

import requests
from urllib3.exceptions import InsecureRequestWarning

from . import credentials
from .base import FetchCancelled, SongError, SourceError

# The unofficial CDNs below ship broken chains often enough that we retry
# without verification; the warning adds nothing for the caller.
warnings.filterwarnings("ignore", category=InsecureRequestWarning)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
Progress = Callable[[int, int], None]


def proxies() -> dict[str, str] | None:
    proxy = credentials.value("proxy")
    if not proxy:
        return None
    return {"http": proxy, "https": proxy}


def headers(referer: str = "", cookies: str = "") -> dict[str, str]:
    values = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    if referer:
        values["Referer"] = referer
    if cookies and "=" in cookies:
        values["Cookie"] = cookies
    return values


def request(
    url: str,
    params: dict[str, Any] | None = None,
    *,
    referer: str = "",
    timeout: float = 15.0,
    tries: int = 2,
    insecure: bool = False,
    session: requests.Session | None = None,
    cookies: str = "",
) -> requests.Response:
    """GET with one retry; SSL failures fall back to an unverified connection.

    Several of these CDNs serve an incomplete chain (Kugou in particular), and
    a hard failure there would cost the user a whole source.
    """
    verify = not insecure
    last: Exception | None = None
    for attempt in range(max(1, tries)):
        try:
            caller = session or requests
            response = caller.get(
                url,
                params=params,
                headers=headers(referer, cookies),
                timeout=timeout,
                verify=verify,
                proxies=proxies(),
            )
            response.raise_for_status()
            return response
        except requests.exceptions.SSLError as exc:
            last = exc
            verify = False
            continue
        except requests.RequestException as exc:
            last = exc
            if attempt + 1 < max(1, tries):
                time.sleep(0.5)
    raise SourceError(f"请求失败：{_short(last)}")


def get_json(
    url: str,
    params: dict[str, Any] | None = None,
    *,
    referer: str = "",
    timeout: float = 15.0,
    tries: int = 2,
    insecure: bool = False,
    session: requests.Session | None = None,
    cookies: str = "",
) -> Any:
    response = request(
        url,
        params,
        referer=referer,
        timeout=timeout,
        tries=tries,
        insecure=insecure,
        session=session,
        cookies=cookies,
    )
    try:
        return response.json()
    except ValueError as exc:
        raise SourceError(f"接口返回的不是 JSON：{_short(exc)}") from exc


def download(
    url: str,
    target: Path,
    *,
    referer: str = "",
    timeout: float = 60.0,
    max_bytes: int = 0,
    on_progress: Progress | None = None,
    cancel: Callable[[], bool] | None = None,
    cookies: str = "",
) -> int:
    """Stream *url* into *target*, enforcing ``max_bytes`` while writing."""
    written = 0
    try:
        with requests.get(
            url,
            headers=headers(referer, cookies),
            stream=True,
            timeout=timeout,
            proxies=proxies(),
        ) as response:
            response.raise_for_status()
            total = int(response.headers.get("content-length") or 0)
            if max_bytes and total and total > max_bytes:
                raise SourceError(
                    f"文件 {total // (1024 * 1024)}MB 超过下载上限 "
                    f"{max_bytes // (1024 * 1024)}MB"
                )
            with target.open("wb") as handle:
                for chunk in response.iter_content(256 * 1024):
                    if cancel is not None and cancel():
                        raise FetchCancelled("用户取消")
                    if not chunk:
                        continue
                    written += len(chunk)
                    if max_bytes and written > max_bytes:
                        raise SourceError(
                            f"下载超过 {max_bytes // (1024 * 1024)}MB 上限"
                        )
                    handle.write(chunk)
                    if on_progress is not None:
                        on_progress(written, max(total, written))
    except requests.RequestException as exc:
        target.unlink(missing_ok=True)
        raise SourceError(f"下载失败：{_short(exc)}") from exc
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return written


_COOKIE_CACHE: dict[str, tuple[tuple[int, int], dict[str, str]]] = {}


def parse_netscape_cookies(text: str) -> dict[str, str]:
    """Parse a browser-exported ``cookies.txt`` into a name → value jar."""
    jar: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_") :]
        elif not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 7 and parts[5]:
            jar[parts[5]] = parts[6]
    return jar


def parse_cookie_string(text: str) -> dict[str, str]:
    """Parse ``k=v; k2=v2`` as copied from the browser devtools."""
    jar: dict[str, str] = {}
    for chunk in (text or "").split(";"):
        name, sep, value = chunk.partition("=")
        if sep and name.strip():
            jar[name.strip()] = value.strip()
    return jar


def cookie_jar(path_value: str) -> dict[str, str]:
    """Cookies from a Netscape file *or* a pasted ``k=v; k2=v2`` string."""
    path_value = (path_value or "").strip()
    if not path_value:
        return {}
    if "\n" not in path_value and "\t" not in path_value and "=" in path_value:
        key = "raw:" + path_value
        cached = _COOKIE_CACHE.get(key)
        if cached:
            return cached[1]
        jar = parse_cookie_string(path_value)
        _COOKIE_CACHE[key] = ((0, 0), jar)
        return jar
    path = Path(path_value).expanduser()
    try:
        stat = path.stat()
    except OSError:
        return {}
    stamp = (stat.st_mtime_ns, stat.st_size)
    cached = _COOKIE_CACHE.get(str(path))
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        jar = parse_netscape_cookies(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return {}
    _COOKIE_CACHE[str(path)] = (stamp, jar)
    return jar


def _short(exc: Exception | None) -> str:
    if exc is None:
        return "未知错误"
    text = str(exc).strip().replace("\n", " ")
    return (text or type(exc).__name__)[:240]


def require_ffmpeg():
    """Return the ffmpeg binary, raising a user-facing error when missing."""
    from ..audio import ffmpeg_executable

    binary = ffmpeg_executable()
    if binary is None:
        raise SongError(
            "没有可用的 ffmpeg：请安装 ffmpeg 或在 EASYRVC_FFMPEG 指定路径"
        )
    return binary
