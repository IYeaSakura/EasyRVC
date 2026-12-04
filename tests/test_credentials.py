"""Credential store: saved values win over env vars, secrets are never echoed."""

from __future__ import annotations

import json

import pytest

from app.songfetch import credentials


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(credentials, "DATA_DIR", tmp_path)
    monkeypatch.setattr(credentials, "_FALLBACKS", dict.fromkeys(credentials.FIELD_IDS, ""))
    credentials._CACHE["stamp"] = None
    credentials._CACHE["values"] = {}
    return tmp_path


def test_defaults_are_empty(store):
    fields = {row["id"]: row for row in credentials.summary()}
    assert set(fields) == set(credentials.FIELD_IDS)
    assert all(row["configured"] is False for row in fields.values())
    assert all(row["source"] == "" for row in fields.values())


def test_saved_value_wins_and_is_persisted(store):
    credentials.update({"qq": "uin=1; qm_keyst=abc"})
    assert credentials.value("qq") == "uin=1; qm_keyst=abc"
    assert credentials.source_of("qq") == "saved"
    stored = json.loads((store / credentials.FILENAME).read_text(encoding="utf-8"))
    assert stored == {"qq": "uin=1; qm_keyst=abc"}


def test_empty_string_clears_and_falls_back_to_env(store, monkeypatch):
    monkeypatch.setitem(credentials._FALLBACKS, "netease", "MUSIC_U=env")
    credentials.update({"netease": "MUSIC_U=ui"})
    assert credentials.source_of("netease") == "saved"

    credentials.update({"netease": ""})
    assert credentials.value("netease") == "MUSIC_U=env"
    assert credentials.source_of("netease") == "env"


def test_unknown_keys_and_absent_keys_are_ignored(store):
    credentials.update({"qq": "uin=1"})
    credentials.update({"not-a-source": "whatever"})
    assert credentials.value("not-a-source") == ""
    # 未出现在 payload 里的字段保持不变
    assert credentials.value("qq") == "uin=1"


def test_preview_masks_cookies_but_not_proxies(store):
    credentials.update({"bilibili": "SESSDATA=super-secret-value", "proxy": "http://127.0.0.1:7890"})
    rows = {row["id"]: row for row in credentials.summary()}
    assert "super-secret-value" not in rows["bilibili"]["preview"]
    assert rows["bilibili"]["preview"].startswith("SESSDA")
    assert rows["proxy"]["preview"] == "http://127.0.0.1:7890"


def test_reset_drops_the_file(store):
    credentials.update({"kugou": "token=abc"})
    credentials.reset()
    assert not (store / credentials.FILENAME).exists()
    assert credentials.value("kugou") == ""


def test_cookie_string_is_parsed(store):
    from app.songfetch.http import cookie_jar, parse_cookie_string

    jar = parse_cookie_string("SESSDATA=abc; bili_jct=def")
    assert jar == {"SESSDATA": "abc", "bili_jct": "def"}
    # 直接粘贴的字符串和 cookies.txt 路径都能用
    assert cookie_jar("SESSDATA=abc; bili_jct=def") == jar
    assert cookie_jar("") == {}
