"""Credential probes: is this Cookie still accepted by the platform?

The form can only check the *shape* of what was pasted. Whether the platform
still honours it is a different question, so every "测试" button asks the
platform one cheap question and answers with a level the UI can colour:

    vip        logged in, and the membership covers paid tracks
    login      logged in, no membership (or one we cannot see)
    anonymous  the platform answered, but the Cookie did nothing
    error      the platform could not be reached, or answered nonsense

Nothing here writes to the credential store: a probe either tests the value
currently in effect or a value the user has typed but not saved yet.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable

import requests

from . import credentials
from .http import USER_AGENT, cookie_jar
from .qq import account_uin

LEVEL_VIP = "vip"
LEVEL_LOGIN = "login"
LEVEL_ANONYMOUS = "anonymous"
LEVEL_ERROR = "error"
LEVEL_OK = "ok"

BILI_NAV = "https://api.bilibili.com/x/web-interface/nav"
NETEASE_ACCOUNT = "https://music.163.com/api/nuser/account/get"
QQ_SEARCH = "https://c.y.qq.com/soso/fcgi-bin/client_search_cp"
KUGOU_SEARCH = "https://mobilecdn.kugou.com/api/v3/search/song"
#: A tiny JSON endpoint that is reachable from mainland networks, so "the proxy
#: works" is proven by an answer we already know how to read.
PROXY_TARGET = BILI_NAV
PROBE_QUERY = "晴天"


class ProbeError(RuntimeError):
    """The probe itself could not run (bad value, network down, ...)."""


@dataclass
class ProbeResult:
    ok: bool
    level: str
    message: str
    id: str = ""
    elapsed_ms: int = 0
    #: True when the tested value has not been saved yet.
    pending: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "ok": self.ok,
            "level": self.level,
            "message": self.message,
            "elapsed_ms": self.elapsed_ms,
            "pending": self.pending,
        }


def _proxies(proxy: str) -> dict[str, str] | None:
    proxy = (proxy or "").strip()
    return {"http": proxy, "https": proxy} if proxy else None


def _short(exc: Exception) -> str:
    text = str(exc).strip().replace("\n", " ")
    return (text or type(exc).__name__)[:240]


def _json(
    url: str,
    params: dict[str, Any] | None = None,
    *,
    cookie: str = "",
    proxy: str = "",
    referer: str = "",
    timeout: float = 10.0,
    insecure: bool = False,
) -> tuple[dict[str, Any], int]:
    """GET *url*, returning ``(payload, elapsed_ms)``.

    Kept separate from ``http.get_json`` because probes must not inherit the
    caller's retries: the form wants an answer, and it wants it before the user
    gives up on the button.
    """
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    if referer:
        headers["Referer"] = referer
    if cookie:
        headers["Cookie"] = cookie
    started = time.perf_counter()
    try:
        response = requests.get(
            url,
            params=params,
            headers=headers,
            timeout=timeout,
            verify=not insecure,
            proxies=_proxies(proxy),
        )
    except requests.exceptions.SSLError:
        # Same reasoning as http.request: these CDNs ship broken chains.
        try:
            response = requests.get(
                url,
                params=params,
                headers=headers,
                timeout=timeout,
                verify=False,
                proxies=_proxies(proxy),
            )
        except requests.RequestException as exc:
            raise ProbeError(_short(exc)) from exc
    except requests.RequestException as exc:
        raise ProbeError(_short(exc)) from exc
    elapsed = int((time.perf_counter() - started) * 1000)
    try:
        payload = response.json()
    except ValueError as exc:
        raise ProbeError(f"接口返回的不是 JSON（HTTP {response.status_code}）") from exc
    if not isinstance(payload, dict):
        raise ProbeError("接口返回的 JSON 结构不对")
    return payload, elapsed


def _cookie_text(value: str) -> tuple[str, dict[str, str]]:
    """Normalise a pasted string or a ``cookies.txt`` path into a header."""
    jar = cookie_jar(value)
    if not jar:
        raise ProbeError("看不出这是 Cookie：既不是 k=v; k2=v2，也不是可读的 cookies.txt")
    return "; ".join(f"{name}={item}" for name, item in jar.items()), jar


# --------------------------------------------------------------- per platform
def probe_bilibili(value: str, proxy: str) -> ProbeResult:
    cookie, _ = _cookie_text(value)
    payload, ms = _json(
        BILI_NAV, cookie=cookie, proxy=proxy, referer="https://www.bilibili.com/"
    )
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    if data.get("isLogin"):
        vip = int((data.get("vip") or {}).get("status") or data.get("vipStatus") or 0) == 1
        name = str(data.get("uname") or "").strip() or "已登录账号"
        rank = (data.get("level_info") or {}).get("current_level")
        suffix = "，大会员" if vip else ""
        label = f"{name}（Lv{rank}{suffix}）" if isinstance(rank, int) else f"{name}{suffix}"
        return ProbeResult(
            ok=True,
            level=LEVEL_VIP if vip else LEVEL_LOGIN,
            message=f"B 站已登录：{label}",
            elapsed_ms=ms,
        )
    code = payload.get("code")
    if code == -101:
        return ProbeResult(
            ok=False,
            level=LEVEL_ANONYMOUS,
            message="B 站不认这个 Cookie：未登录或 SESSDATA 已过期",
            elapsed_ms=ms,
        )
    if code in (-352, -412, -799):
        return ProbeResult(
            ok=False,
            level=LEVEL_ERROR,
            message=f"B 站风控拦截（{code}）：换网络或配置取歌代理后重试",
            elapsed_ms=ms,
        )
    return ProbeResult(
        ok=False,
        level=LEVEL_ANONYMOUS,
        message=f"B 站仍是匿名状态（{payload.get('message') or code}）",
        elapsed_ms=ms,
    )


def probe_netease(value: str, proxy: str) -> ProbeResult:
    cookie, _ = _cookie_text(value)
    payload, ms = _json(
        NETEASE_ACCOUNT, cookie=cookie, proxy=proxy, referer="https://music.163.com/"
    )
    profile = payload.get("profile") if isinstance(payload.get("profile"), dict) else {}
    if profile:
        vip = int(profile.get("vipType") or 0) > 0
        name = str(profile.get("nickname") or "").strip() or "已登录账号"
        return ProbeResult(
            ok=True,
            level=LEVEL_VIP if vip else LEVEL_LOGIN,
            message=f"网易云已登录：{name}{'（黑胶 VIP）' if vip else ''}",
            elapsed_ms=ms,
        )
    if int(payload.get("code") or 200) != 200:
        return ProbeResult(
            ok=False,
            level=LEVEL_ERROR,
            message=f"网易云接口异常：{payload.get('message') or payload.get('code')}",
            elapsed_ms=ms,
        )
    return ProbeResult(
        ok=False,
        level=LEVEL_ANONYMOUS,
        message="网易云不认这个 Cookie：MUSIC_U 可能已过期",
        elapsed_ms=ms,
    )


def probe_qq(value: str, proxy: str) -> ProbeResult:
    cookie, jar = _cookie_text(value)
    payload, ms = _json(
        QQ_SEARCH,
        {"w": PROBE_QUERY, "format": "json", "n": 1, "p": 1, "new_json": 1, "cr": 1},
        cookie=cookie,
        proxy=proxy,
        referer="https://y.qq.com/",
    )
    if int(payload.get("code") or 0) != 0:
        raise ProbeError(
            f"QQ 音乐搜索返回 {payload.get('code')}：{payload.get('message') or ''}".strip("：")
        )
    rows = ((payload.get("data") or {}).get("song") or {}).get("list") or []
    hits = len(rows) if isinstance(rows, list) else 0
    uin = account_uin(jar)
    if not uin:
        return ProbeResult(
            ok=False,
            level=LEVEL_ANONYMOUS,
            message="Cookie 里没有 uin：QQ 音乐不会把它当登录态（重新登录后复制完整 Cookie）",
            elapsed_ms=ms,
        )
    if not jar.get("qm_keyst"):
        return ProbeResult(
            ok=False,
            level=LEVEL_ANONYMOUS,
            message=f"账号 {uin}：缺少 qm_keyst，VIP 曲目仍然拿不到直链",
            elapsed_ms=ms,
        )
    return ProbeResult(
        ok=True,
        level=LEVEL_LOGIN,
        message=f"账号 {uin}：Cookie 已带上（搜索 {hits} 条命中），VIP 权益要实际取流才能确认",
        elapsed_ms=ms,
    )


def probe_kugou(value: str, proxy: str) -> ProbeResult:
    cookie, jar = _cookie_text(value)
    payload, ms = _json(
        KUGOU_SEARCH,
        {"format": "json", "keyword": PROBE_QUERY, "page": 1, "pagesize": 1},
        cookie=cookie,
        proxy=proxy,
        referer="https://www.kugou.com/",
        insecure=True,
    )
    if int(payload.get("status") or 0) != 1:
        raise ProbeError(
            f"酷狗搜索失败：errcode={payload.get('errcode')} {payload.get('error') or ''}".strip()
        )
    missing = [name for name in ("token", "userid") if not jar.get(name)]
    if missing:
        return ProbeResult(
            ok=False,
            level=LEVEL_ANONYMOUS,
            message=f"Cookie 缺少 {'、'.join(missing)}：酷狗不认为你已登录",
            elapsed_ms=ms,
        )
    return ProbeResult(
        ok=True,
        level=LEVEL_LOGIN,
        message="Cookie 已带上（token / userid 都在），会员曲目要实际取流才能确认",
        elapsed_ms=ms,
    )


def probe_proxy(value: str, proxy: str) -> ProbeResult:  # noqa: ARG001 — see below
    """Test *value* itself as the proxy; the effective proxy is irrelevant."""
    target = (value or "").strip()
    if "://" not in target:
        raise ProbeError("代理地址要带协议，例如 http://127.0.0.1:7890")
    _, ms = _json(
        PROXY_TARGET, proxy=target, referer="https://www.bilibili.com/", timeout=12.0
    )
    return ProbeResult(
        ok=True,
        level=LEVEL_OK,
        message=f"代理可用：{ms} ms 内拿到 B 站响应",
        elapsed_ms=ms,
    )


PROBES: dict[str, Callable[[str, str], ProbeResult]] = {
    "bilibili": probe_bilibili,
    "netease": probe_netease,
    "qq": probe_qq,
    "kugou": probe_kugou,
    "proxy": probe_proxy,
}

_EMPTY = {
    "proxy": "未配置：取歌走直连",
    "netease": "未配置：匿名也能取普通曲目，VIP 曲目会没有直链",
}


def test(name: str, value: str | None = None) -> dict[str, Any]:
    """Probe *name* without saving anything.

    ``value=None``  → test whatever is in effect (saved file, then env var).
    ``value="..."`` → test that string, which is what the form does before the
    user commits it.
    """
    probe = PROBES.get(name)
    if probe is None:
        raise KeyError(name)
    saved = credentials.value(name)
    text = saved if value is None else str(value).strip()
    pending = text != saved
    if not text:
        return ProbeResult(
            ok=False,
            level=LEVEL_ANONYMOUS,
            message=_EMPTY.get(name, "未配置：目前按匿名方式访问，部分曲目取不到"),
            id=name,
            pending=False,
        ).as_dict()
    try:
        result = probe(text, credentials.value("proxy"))
    except ProbeError as exc:
        result = ProbeResult(ok=False, level=LEVEL_ERROR, message=str(exc))
    except Exception as exc:  # a probe must never take the form down
        result = ProbeResult(
            ok=False, level=LEVEL_ERROR, message=f"测试失败：{type(exc).__name__}: {exc}"
        )
    result.id = name
    result.pending = pending
    return result.as_dict()


__all__ = ["PROBES", "ProbeError", "ProbeResult", "probe_bilibili", "test"]
