"""Credential probes: each platform answers with a level the form can colour."""

from __future__ import annotations

import pytest

from app.songfetch import credentials, probe


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(credentials, "DATA_DIR", tmp_path)
    monkeypatch.setattr(credentials, "_FALLBACKS", dict.fromkeys(credentials.FIELD_IDS, ""))
    monkeypatch.setattr(probe, "_json", _unset)
    credentials._CACHE["stamp"] = None
    credentials._CACHE["values"] = {}
    return tmp_path


def _unset(*args, **kwargs):  # pragma: no cover - replaced per test
    raise AssertionError("test forgot to stub probe._json")


def stub(monkeypatch, payload=None, *, ms=24, error=None):
    """Replace the network call and remember what it was given."""
    seen = {}

    def fake(url, params=None, **kwargs):
        seen["url"] = url
        seen["params"] = params or {}
        seen["cookie"] = kwargs.get("cookie", "")
        seen["proxy"] = kwargs.get("proxy", "")
        if error is not None:
            raise error
        return payload, ms

    monkeypatch.setattr(probe, "_json", fake)
    return seen


# --------------------------------------------------------------- bilibili
def test_bilibili_vip_account(store, monkeypatch):
    stub(
        monkeypatch,
        {"code": 0, "data": {"isLogin": True, "uname": "小明", "level_info": {"current_level": 5}, "vipStatus": 1}},
    )
    result = probe.test("bilibili", "SESSDATA=abc; bili_jct=def")
    assert result["ok"] is True
    assert result["level"] == "vip"
    assert "小明" in result["message"] and "Lv5" in result["message"]
    assert result["elapsed_ms"] == 24


def test_bilibili_expired_cookie_is_anonymous_not_error(store, monkeypatch):
    stub(monkeypatch, {"code": -101, "message": "账号未登录"})
    result = probe.test("bilibili", "SESSDATA=stale")
    assert result["ok"] is False
    assert result["level"] == "anonymous"
    assert "过期" in result["message"]


def test_bilibili_risk_control_is_an_error(store, monkeypatch):
    stub(monkeypatch, {"code": -352, "message": "风控校验失败"})
    result = probe.test("bilibili", "SESSDATA=abc")
    assert result["level"] == "error"
    assert "代理" in result["message"]


# ---------------------------------------------------------------- netease
def test_netease_member(store, monkeypatch):
    stub(monkeypatch, {"code": 200, "profile": {"nickname": "阿岚", "vipType": 11}})
    result = probe.test("netease", "MUSIC_U=token")
    assert (result["ok"], result["level"]) == (True, "vip")
    assert "阿岚" in result["message"] and "黑胶" in result["message"]


def test_netease_without_profile(store, monkeypatch):
    stub(monkeypatch, {"code": 200, "profile": None})
    result = probe.test("netease", "MUSIC_U=stale")
    assert result["level"] == "anonymous"
    assert "MUSIC_U" in result["message"]


# --------------------------------------------------------------------- qq
def test_qq_needs_uin_and_qm_keyst(store, monkeypatch):
    stub(monkeypatch, {"code": 0, "data": {"song": {"list": [{"mid": "a"}]}}})
    missing_uin = probe.test("qq", "qqmusic_key=only-key")
    assert missing_uin["level"] == "anonymous"
    assert "uin" in missing_uin["message"]

    missing_key = probe.test("qq", "uin=123456")
    assert missing_key["level"] == "anonymous"
    assert "qm_keyst" in missing_key["message"]

    complete = probe.test("qq", "uin=123456; qm_keyst=abc")
    assert complete["ok"] is True
    assert "123456" in complete["message"]


def test_qq_search_failure_is_an_error(store, monkeypatch):
    stub(monkeypatch, {"code": 1000, "message": "参数错误"})
    result = probe.test("qq", "uin=1; qm_keyst=2")
    assert result["level"] == "error"
    assert "1000" in result["message"]


# ------------------------------------------------------------------ kugou
def test_kugou_requires_token_and_userid(store, monkeypatch):
    stub(monkeypatch, {"status": 1, "data": {"info": []}})
    result = probe.test("kugou", "token=abc")
    assert result["level"] == "anonymous"
    assert "userid" in result["message"]

    ok = probe.test("kugou", "token=abc; userid=42")
    assert ok["ok"] is True


# ------------------------------------------------------------------ proxy
def test_proxy_needs_a_scheme(store, monkeypatch):
    stub(monkeypatch, {"code": -101})
    result = probe.test("proxy", "127.0.0.1:7890")
    assert result["level"] == "error"
    assert "http://" in result["message"]


def test_proxy_reports_latency(store, monkeypatch):
    seen = stub(monkeypatch, {"code": -101}, ms=310)
    result = probe.test("proxy", "http://127.0.0.1:7890")
    assert result["ok"] is True
    assert "310 ms" in result["message"]
    # 被测代理就是输入框里的值，不能拿已保存的那个
    assert seen["proxy"] == "http://127.0.0.1:7890"


# ------------------------------------------------------------------- 通用
def test_unconfigured_field_says_so(store):
    result = probe.test("kugou")
    assert result["ok"] is False
    assert result["level"] == "anonymous"
    assert "未配置" in result["message"]
    assert result["pending"] is False


def test_saved_value_is_used_and_typed_value_is_flagged(store, monkeypatch):
    credentials.update({"kugou": "token=saved; userid=7"})
    seen = stub(monkeypatch, {"status": 1, "data": {"info": []}})

    effective = probe.test("kugou")
    assert effective["pending"] is False
    assert "token=saved" in seen["cookie"]

    typed = probe.test("kugou", "token=typed; userid=8")
    assert typed["pending"] is True
    assert "token=typed" in seen["cookie"]


def test_unreadable_value_is_a_clear_error(store, monkeypatch):
    stub(monkeypatch, {"code": 0})
    result = probe.test("netease", "D:/nope/cookies.txt")
    assert result["level"] == "error"
    assert "Cookie" in result["message"]


def test_network_failure_never_escapes(store, monkeypatch):
    stub(monkeypatch, error=probe.ProbeError("连接超时"))
    result = probe.test("kugou", "token=a; userid=1")
    assert result["level"] == "error"
    assert "连接超时" in result["message"]


def test_unknown_source_raises(store):
    with pytest.raises(KeyError):
        probe.test("spotify")
