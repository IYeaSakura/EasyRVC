"""External tool discovery: overrides win, probes tell the truth, install is opt-in."""

from __future__ import annotations

import json
import sys

import pytest

from app import tools


@pytest.fixture()
def manager(tmp_path, monkeypatch):
    """A manager with its own config file and an empty bin/ directory."""
    config = tmp_path / "tools.json"
    monkeypatch.setattr(tools, "BIN_DIR", tmp_path / "bin")
    monkeypatch.setattr(tools, "CONFIG_PATH", config)
    fresh = tools.ToolManager()
    monkeypatch.setattr(tools, "_MANAGER", fresh)
    monkeypatch.delenv("EASYRVC_FFMPEG", raising=False)
    return fresh


def test_override_is_saved_and_beats_the_rest(manager, tmp_path):
    binary = tmp_path / "custom-ffmpeg"
    binary.write_text("", encoding="utf-8")

    saved = manager.save_paths({"ffmpeg": str(binary)})
    assert saved == {"ffmpeg": str(binary)}
    assert json.loads(tools.CONFIG_PATH.read_text(encoding="utf-8")) == {"paths": saved}

    first = manager.candidates("ffmpeg")[0]
    assert first[0] == "自定义路径"
    assert first[1] == binary


def test_empty_value_clears_the_override(manager, tmp_path):
    manager.save_paths({"ffmpeg": str(tmp_path / "a")})
    assert manager.save_paths({"ffmpeg": ""}) == {}
    assert json.loads(tools.CONFIG_PATH.read_text(encoding="utf-8")) == {"paths": {}}


def test_env_var_sits_between_override_and_download(manager, tmp_path, monkeypatch):
    env_binary = tmp_path / "env-ffmpeg"
    monkeypatch.setenv("EASYRVC_FFMPEG", str(env_binary))

    labels = [label for label, _path in manager.candidates("ffmpeg")[:2]]
    assert labels == ["环境变量 EASYRVC_FFMPEG", "已下载"]


def test_unknown_tool_is_rejected(manager):
    with pytest.raises(KeyError):
        manager.save_paths({"nope": "/tmp/x"})


def test_probe_reports_a_missing_file(manager, tmp_path):
    result = manager.probe("ffmpeg", str(tmp_path / "ghost"))
    assert result["ok"] is False
    assert result["level"] == "error"
    assert "不存在" in result["message"]


def test_probe_runs_the_binary_it_is_given(manager):
    """``sys.executable -version`` exits non-zero but proves the probe executes."""
    result = manager.probe("ffmpeg", sys.executable)
    assert "path" in result and result["source"] == "自定义路径"


def test_python_tool_reports_a_version(manager):
    result = manager.probe("yt-dlp")
    assert isinstance(result["ok"], bool)
    assert result["source"] == "Python 环境"


def test_snapshot_lists_every_tool_with_status(manager):
    snapshot = manager.snapshot()
    assert snapshot["ok"] is True
    ids = [entry["id"] for entry in snapshot["tools"]]
    assert ids == [tool.id for tool in tools.TOOLS]
    for entry in snapshot["tools"]:
        assert set(entry) >= {"id", "label", "status", "install", "can_install"}
        assert set(entry["status"]) == {"ok", "path", "version", "source", "message"}


def test_install_state_percent_is_bounded():
    state = tools.InstallState(state="downloading", bytes_done=50, total=200)
    assert state.public()["percent"] == 25.0
    state.bytes_done = 400
    assert state.public()["percent"] == 100.0
    assert tools.InstallState().public()["percent"] == 0.0


def test_install_refuses_while_another_run_is_active(manager, monkeypatch):
    monkeypatch.setattr(manager, "_running", "ffmpeg")
    with pytest.raises(RuntimeError):
        manager.install("yt-dlp")


def test_apply_path_prepends_the_download_dir(manager, monkeypatch):
    monkeypatch.setattr(manager, "resolve", lambda _tool_id: None)
    monkeypatch.setenv("PATH", "C:/existing")
    manager.apply_path()
    import os

    parts = os.environ["PATH"].split(os.pathsep)
    assert parts[0] == str(tools.BIN_DIR)
    assert "C:/existing" in parts
