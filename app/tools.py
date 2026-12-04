"""External dependencies: where they live, whether they work, how to install them.

FFmpeg used to be a handful of hardcoded paths inside :mod:`app.audio`, which
made a working setup depend on whoever wrote that list. This module turns it
into a small registry: every tool declares candidate locations, an optional
override saved in ``data/tools.json``, a probe, and - where it is reasonable -
a one-click download that unpacks the binary into ``data/tools/bin``.

Resolution order (first one that actually runs wins)::

    saved override → EASYRVC_* env var → data/tools/bin → ./bin → PATH → known locations
"""

from __future__ import annotations

import importlib
import importlib.metadata as metadata
import os
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import requests

from .config import DATA_DIR, ROOT
from .logging_setup import LOGGER

TOOLS_DIR = DATA_DIR / "tools"
BIN_DIR = TOOLS_DIR / "bin"
CACHE_DIR = TOOLS_DIR / "cache"
CONFIG_PATH = DATA_DIR / "tools.json"

CHUNK = 1024 * 1024
#: A resolved binary is trusted for this long, so a per-file decode does not
#: spawn ``-version`` every time while a system-wide install still gets picked up.
CACHE_TTL_S = 30.0
#: A miss is retried sooner: a binary can appear (or a transient exec failure
#: clear up) without the user having to restart the app.
MISS_TTL_S = 5.0
PLATFORM = sys.platform
EXE = ".exe" if PLATFORM.startswith("win") else ""

WINDOWS = PLATFORM.startswith("win")
MACOS = PLATFORM == "darwin"
LINUX = PLATFORM.startswith("linux")


def human_bytes(size: float) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit in ("B", "KB") else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


@dataclass(frozen=True)
class Tool:
    """One external dependency, plus everything needed to install it."""

    id: str
    label: str
    note: str
    kind: str = "binary"  # binary | python
    env: str = ""
    exe: str = ""
    #: Extra binaries unpacked by the same archive (ffprobe next to ffmpeg).
    extra: tuple[str, ...] = ()
    #: platform → archive url; ``{platform}`` reasoning lives in the manager.
    archives: dict[str, str] = field(default_factory=dict)
    #: Python distribution name for ``kind="python"``.
    package: str = ""
    #: What to do by hand when there is no automatic route.
    help: str = ""

    def binary_names(self) -> tuple[str, ...]:
        names = (self.exe,) + tuple(self.extra)
        return tuple(f"{name}{EXE}" for name in names if name)


@dataclass
class InstallState:
    state: str = "idle"  # idle | downloading | extracting | installing | done | error | cancelled
    bytes_done: int = 0
    total: int = 0
    speed_bps: float = 0.0
    message: str = ""
    error: str = ""

    def public(self) -> dict[str, Any]:
        percent = 0.0
        if self.total > 0:
            percent = max(0.0, min(100.0, self.bytes_done / self.total * 100))
        return {
            "state": self.state,
            "percent": round(percent, 1),
            "bytes_done": self.bytes_done,
            "total": self.total,
            "speed_label": f"{human_bytes(self.speed_bps)}/s" if self.speed_bps else "",
            "message": self.message,
            "error": self.error,
        }


ASSETS_ENV = "EASYRVC_FFMPEG"
TOOLS: tuple[Tool, ...] = (
    Tool(
        id="ffmpeg",
        label="FFmpeg",
        note="取歌抽音频、MP3 转码、Demucs 解码都依赖它；缺了就只能处理 wav/mp3/flac/ogg。",
        env=ASSETS_ENV,
        exe="ffmpeg",
        extra=("ffprobe",),
        archives={
            "win32": "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
            "linux": "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz",
        },
        help="Windows/macOS 可用 winget install ffmpeg 或 brew install ffmpeg；也可以在下面填已有 ffmpeg 的绝对路径。",
    ),
    Tool(
        id="yt-dlp",
        label="yt-dlp",
        note="B 站与任意视频链接取音频用；缺了这两个音源会显示不可用。",
        kind="python",
        package="yt-dlp",
        help="pip install -U yt-dlp，或点右侧「自动安装」让服务自己装。",
    ),
)

TOOLS_BY_ID: dict[str, Tool] = {tool.id: tool for tool in TOOLS}


def _windows_hints(names: Iterable[str]) -> list[Path]:
    local = os.environ.get("LOCALAPPDATA", "")
    roaming = os.environ.get("APPDATA", "")
    profile = os.environ.get("USERPROFILE", "")
    roots = [
        Path(local) / "Microsoft/WinGet/Links" if local else None,
        Path(r"C:\ProgramData\chocolatey\bin"),
        Path(profile) / "scoop/shims" if profile else None,
        Path(r"C:\ffmpeg\bin"),
        # The Bilibili desktop client ships an ffmpeg build; get-song users
        # often already have one there.
        Path(roaming) / "bilibili/ffmpeg" if roaming else None,
    ]
    return [root / name for root in roots if root for name in names]


def _posix_hints(names: Iterable[str]) -> list[Path]:
    roots = ["/usr/bin", "/usr/local/bin", "/opt/homebrew/bin", "/snap/bin", "/opt/local/bin"]
    return [Path(root) / name for root in roots for name in names]


class ToolManager:
    """Resolve, probe, save overrides and install the binaries in :data:`TOOLS`."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._state: dict[str, InstallState] = {}
        self._running = ""
        self._thread: threading.Thread | None = None
        self._memo: dict[str, tuple[float, Path | None, str]] = {}
        self._paths: dict[str, str] | None = None

    # ------------------------------------------------------------- config
    def tool(self, tool_id: str) -> Tool:
        try:
            return TOOLS_BY_ID[tool_id]
        except KeyError:
            raise KeyError(f"未知组件：{tool_id}") from None

    def paths(self) -> dict[str, str]:
        """User overrides, ``{tool_id: absolute path}``; empty strings removed."""
        if self._paths is None:
            self._paths = self._load_paths()
        return self._paths

    def _load_paths(self) -> dict[str, str]:
        try:
            import json

            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except Exception:
            LOGGER.warning("tools.json unreadable, ignoring overrides", exc_info=True)
            return {}
        raw = data.get("paths") if isinstance(data, dict) else None
        if not isinstance(raw, dict):
            return {}
        return {
            str(key): str(value).strip()
            for key, value in raw.items()
            if str(key) in TOOLS_BY_ID and str(value).strip()
        }

    def save_paths(self, updates: dict[str, Any]) -> dict[str, str]:
        """Merge ``{id: path}``; an empty value clears that override."""
        current = dict(self.paths())
        for key, value in updates.items():
            tool_id = str(key)
            if tool_id not in TOOLS_BY_ID:
                raise KeyError(tool_id)
            text = str(value or "").strip()
            if text:
                current[tool_id] = text
            else:
                current.pop(tool_id, None)
        payload = {"paths": current}
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        import json

        CONFIG_PATH.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        self._paths = current
        self.invalidate()
        return current

    def invalidate(self) -> None:
        with self._lock:
            self._memo.clear()

    # -------------------------------------------------------- discovery
    def candidates(self, tool_id: str) -> list[tuple[str, Path]]:
        """Every place worth trying, best guess first, with a human label."""
        tool = self.tool(tool_id)
        if tool.kind != "binary":
            return []
        override = self.paths().get(tool_id)
        found: list[tuple[str, Path]] = []
        if override:
            found.append(("自定义路径", Path(override).expanduser()))
        env_value = os.environ.get(tool.env, "").strip() if tool.env else ""
        if env_value:
            found.append((f"环境变量 {tool.env}", Path(env_value).expanduser()))
        for name in tool.binary_names():
            found.append(("已下载", BIN_DIR / name))
        for name in tool.binary_names():
            found.append(("项目 bin/", ROOT / "bin" / name))
        for name in tool.binary_names():
            which = shutil.which(name)
            if which:
                found.append(("系统 PATH", Path(which)))
        hints = _windows_hints(tool.binary_names()) if WINDOWS else _posix_hints(tool.binary_names())
        found.extend(("常见安装位置", path) for path in hints)
        # de-duplicate while keeping order
        seen: set[str] = set()
        unique: list[tuple[str, Path]] = []
        for source, path in found:
            key = str(path).lower()
            if key in seen:
                continue
            seen.add(key)
            unique.append((source, path))
        return unique

    def resolve(self, tool_id: str) -> Path | None:
        """First candidate that actually runs (``-version`` exits 0)."""
        memo = self._memo.get(tool_id)
        now = time.monotonic()
        ttl = CACHE_TTL_S if memo and memo[1] is not None else MISS_TTL_S
        if memo and now - memo[0] < ttl:
            return memo[1]
        path: Path | None = None
        source = ""
        for label, candidate in self.candidates(tool_id):
            if not candidate.is_file():
                continue
            if self._runs(candidate):
                path, source = candidate, label
                break
        with self._lock:
            self._memo[tool_id] = (now, path, source)
        return path

    def source_of(self, tool_id: str) -> str:
        memo = self._memo.get(tool_id)
        if memo and time.monotonic() - memo[0] < CACHE_TTL_S:
            return memo[2]
        self.resolve(tool_id)
        return self._memo.get(tool_id, (0.0, None, ""))[2]

    @staticmethod
    def _runs(path: Path) -> bool:
        try:
            result = subprocess.run(
                [str(path), "-version"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=20,
            )
            return result.returncode == 0
        except Exception:
            return False

    # ------------------------------------------------------------- probe
    def probe(self, tool_id: str, path: str | None = None) -> dict[str, Any]:
        """Check one candidate (or whatever is in effect) and report the version."""
        tool = self.tool(tool_id)
        started = time.perf_counter()
        target = str(path or "").strip()
        if tool.kind == "python":
            return self._probe_python(tool, started)
        binary = Path(target).expanduser() if target else self.resolve(tool_id)
        if binary is None:
            return {
                "ok": False,
                "level": "error",
                "path": "",
                "version": "",
                "source": "",
                "message": "没有找到可用的可执行文件",
                "elapsed_ms": 0,
            }
        if not binary.is_file():
            return {
                "ok": False,
                "level": "error",
                "path": str(binary),
                "version": "",
                "source": "自定义路径" if target else self.source_of(tool_id),
                "message": "文件不存在",
                "elapsed_ms": 0,
            }
        try:
            result = subprocess.run(
                [str(binary), "-version"],
                capture_output=True,
                text=True,
                timeout=15,
            )
        except Exception as exc:
            return {
                "ok": False,
                "level": "error",
                "path": str(binary),
                "version": "",
                "source": "自定义路径" if target else self.source_of(tool_id),
                "message": f"无法执行：{exc}"[:200],
                "elapsed_ms": round((time.perf_counter() - started) * 1000),
            }
        first = (result.stdout or result.stderr or "").strip().splitlines()
        head = first[0] if first else ""
        match = re.search(r"version\s+([^\s,]+)", head, re.IGNORECASE)
        if result.returncode != 0:
            return {
                "ok": False,
                "level": "error",
                "path": str(binary),
                "version": "",
                "source": "自定义路径" if target else self.source_of(tool_id),
                "message": (head or "执行失败")[:200],
                "elapsed_ms": round((time.perf_counter() - started) * 1000),
            }
        return {
            "ok": True,
            "level": "ok",
            "path": str(binary),
            "version": match.group(1) if match else (head[:40] or "可用"),
            "source": "自定义路径" if target else self.source_of(tool_id),
            "message": head[:200],
            "elapsed_ms": round((time.perf_counter() - started) * 1000),
        }

    def _probe_python(self, tool: Tool, started: float) -> dict[str, Any]:
        try:
            importlib.invalidate_caches()
            module = importlib.import_module(tool.package.replace("-", "_"))
            version = getattr(module, "version", None)
            version = getattr(version, "__version__", "") or getattr(module, "__version__", "")
            if not version:
                try:
                    version = metadata.version(tool.package)
                except Exception:
                    version = "可用"
            return {
                "ok": True,
                "level": "ok",
                "path": getattr(module, "__file__", "") or "",
                "version": str(version),
                "source": "Python 环境",
                "message": f"已安装 {tool.package} {version}",
                "elapsed_ms": round((time.perf_counter() - started) * 1000),
            }
        except Exception as exc:
            return {
                "ok": False,
                "level": "error",
                "path": "",
                "version": "",
                "source": "Python 环境",
                "message": f"未安装：{exc}"[:200],
                "elapsed_ms": round((time.perf_counter() - started) * 1000),
            }

    # ----------------------------------------------------------- snapshot
    def status(self, tool: Tool) -> dict[str, Any]:
        if tool.kind == "python":
            probe = self._probe_python(tool, time.perf_counter())
        else:
            path = self.resolve(tool.id)
            if path is not None:
                probe = self.probe(tool.id)
            else:
                stuck = [
                    candidate
                    for _source, candidate in self.candidates(tool.id)
                    if candidate.is_file()
                ]
                probe = {
                    "ok": False,
                    "path": str(stuck[0]) if stuck else "",
                    "version": "",
                    "source": "",
                    "message": (
                        f"文件存在但无法执行：{stuck[0]}" if stuck else "未找到可执行文件"
                    ),
                    "elapsed_ms": 0,
                }
        return {
            "ok": bool(probe.get("ok")),
            "path": str(probe.get("path") or ""),
            "version": str(probe.get("version") or ""),
            "source": str(probe.get("source") or ""),
            "message": str(probe.get("message") or ""),
        }

    def snapshot(self) -> dict[str, Any]:
        entries = []
        for tool in TOOLS:
            state = self._state.get(tool.id) or InstallState()
            entries.append(
                {
                    "id": tool.id,
                    "label": tool.label,
                    "note": tool.note,
                    "kind": tool.kind,
                    "env": tool.env,
                    "help": tool.help,
                    "can_install": bool(tool.archives.get(PLATFORM) or tool.kind == "python"),
                    "status": self.status(tool),
                    "install": state.public(),
                }
            )
        return {
            "ok": True,
            "running": bool(self._running),
            "current": self._running,
            "platform": PLATFORM,
            "bin_dir": str(BIN_DIR),
            "paths": self.paths(),
            "tools": entries,
        }

    # ---------------------------------------------------------- install
    def install(self, tool_id: str) -> dict[str, Any]:
        tool = self.tool(tool_id)
        if self._running:
            raise RuntimeError("已有组件正在安装，请等它结束")
        if tool.kind != "python" and not tool.archives.get(PLATFORM):
            raise RuntimeError(tool.help or f"{PLATFORM} 上没有自动安装通道")
        self._cancel.clear()
        self._running = tool_id
        self._state[tool_id] = InstallState(state="starting", message="准备中…")
        target = self._install_python if tool.kind == "python" else self._install_binary
        self._thread = threading.Thread(
            target=self._run, args=(tool, target), name=f"easyrvc-tool-{tool_id}", daemon=True
        )
        self._thread.start()
        return self.snapshot()

    def cancel(self) -> dict[str, Any]:
        self._cancel.set()
        return self.snapshot()

    def _run(self, tool: Tool, worker) -> None:
        try:
            worker(tool)
        except _Cancelled:
            self._set(tool.id, state="cancelled", message="已取消")
        except Exception as exc:
            LOGGER.warning("tool install failed id=%s err=%s", tool.id, exc)
            self._set(tool.id, state="error", error=str(exc)[:300], message="安装失败")
        finally:
            self._running = ""
            self.invalidate()

    def _set(self, tool_id: str, **fields: Any) -> None:
        state = self._state.setdefault(tool_id, InstallState())
        for key, value in fields.items():
            setattr(state, key, value)

    def _install_python(self, tool: Tool) -> None:
        self._set(tool.id, state="installing", message="pip install -U …", error="")
        command = [
            sys.executable,
            "-m",
            "pip",
            "install",
            "-U",
            "--disable-pip-version-check",
            tool.package,
        ]
        LOGGER.info("tool install id=%s command=%s", tool.id, " ".join(command))
        process = subprocess.run(command, capture_output=True, text=True, timeout=900)
        if self._cancel.is_set():
            raise _Cancelled()
        tail = (process.stdout or "").strip().splitlines()
        if process.returncode != 0:
            detail = (process.stderr or process.stdout or "").strip().splitlines()
            raise RuntimeError((detail[-1] if detail else f"pip 退出码 {process.returncode}")[:300])
        self._set(
            tool.id,
            state="done",
            message=(tail[-1] if tail else "已安装")[:200],
            error="",
        )

    def _install_binary(self, tool: Tool) -> None:
        url = tool.archives[PLATFORM]
        archive = CACHE_DIR / f"{tool.id}-{Path(url).name}"
        total = self._probe_size(url)
        self._set(
            tool.id,
            state="downloading",
            bytes_done=archive.stat().st_size if archive.exists() else 0,
            total=total,
            error="",
            message="下载中…",
        )
        self._download(tool, url, archive)
        if self._cancel.is_set():
            raise _Cancelled()
        self._set(tool.id, state="extracting", message="解压中…", speed_bps=0.0)
        names = self._extract(tool, archive)
        if not names:
            raise RuntimeError(f"压缩包里没有找到 {tool.exe}")
        BIN_DIR.mkdir(parents=True, exist_ok=True)
        installed: list[str] = []
        for source in names:
            target = BIN_DIR / source.name
            shutil.copy2(source, target)
            if not WINDOWS:
                target.chmod(0o755)
            installed.append(str(target))
        shutil.rmtree(CACHE_DIR / f"{tool.id}-unpack", ignore_errors=True)
        archive.unlink(missing_ok=True)
        self.apply_path()
        self.invalidate()
        probe = self.probe(tool.id, installed[0])
        if not probe.get("ok"):
            raise RuntimeError(f"解压完成但无法执行：{probe.get('message')}")
        self._set(
            tool.id,
            state="done",
            message=f"已安装 {probe.get('version') or ''}".strip(),
            error="",
            bytes_done=total or self._state[tool.id].bytes_done,
        )

    def _probe_size(self, url: str) -> int:
        try:
            response = requests.head(url, allow_redirects=True, timeout=20)
            return int(response.headers.get("content-length") or 0)
        except Exception:
            return 0

    def _download(self, tool: Tool, url: str, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_suffix(dest.suffix + ".part")
        offset = part.stat().st_size if part.exists() else 0
        headers = {"Range": f"bytes={offset}-", "Accept-Encoding": "identity"}
        started = time.perf_counter()
        last_bytes, last_at = offset, started
        with requests.get(url, headers=headers, stream=True, timeout=(30, 120)) as response:
            if response.status_code == 416:
                part.replace(dest)
                return
            if response.status_code not in (200, 206):
                raise RuntimeError(f"下载失败：HTTP {response.status_code}")
            if response.status_code == 200 and offset:
                offset = 0
                part.unlink(missing_ok=True)
            done = offset
            self._set(tool.id, bytes_done=done)
            with part.open("ab" if offset else "wb") as handle:
                for block in response.iter_content(chunk_size=CHUNK):
                    if self._cancel.is_set():
                        raise _Cancelled()
                    if not block:
                        continue
                    handle.write(block)
                    done += len(block)
                    now = time.perf_counter()
                    if now - last_at >= 0.5:
                        instant = (done - last_bytes) / (now - last_at)
                        self._set(tool.id, bytes_done=done, speed_bps=instant)
                        last_bytes, last_at = done, now
        part.replace(dest)
        self._set(tool.id, bytes_done=done, speed_bps=0.0, total=max(done, self._state[tool.id].total))

    def _extract(self, tool: Tool, archive: Path) -> list[Path]:
        """Unpack only the wanted binaries into ``data/tools/cache/<id>/``."""
        wanted = {name.lower() for name in tool.binary_names()}
        staging = CACHE_DIR / f"{tool.id}-unpack"
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True, exist_ok=True)
        found: list[Path] = []
        suffix = archive.suffix.lower()
        if suffix in (".zip",):
            with zipfile.ZipFile(archive) as bundle:
                for member in bundle.infolist():
                    name = Path(member.filename).name.lower()
                    if name not in wanted or member.is_dir():
                        continue
                    target = staging / name
                    with bundle.open(member) as source, target.open("wb") as handle:
                        shutil.copyfileobj(source, handle)
                    found.append(target)
        elif suffix in (".xz", ".gz", ".tar") or archive.name.endswith(".tar.xz"):
            with tarfile.open(archive, mode="r:*") as bundle:
                for member in bundle.getmembers():
                    if not member.isfile():
                        continue
                    name = Path(member.name).name.lower()
                    if name not in wanted:
                        continue
                    extracted = bundle.extractfile(member)
                    if extracted is None:
                        continue
                    target = staging / name
                    with extracted, target.open("wb") as handle:
                        shutil.copyfileobj(extracted, handle)
                    found.append(target)
        else:
            raise RuntimeError(f"不认识的压缩格式：{archive.name}")
        # ``ffmpeg.exe`` before ``ffprobe.exe`` so the primary binary comes first
        order = {name.lower(): index for index, name in enumerate(tool.binary_names())}
        found.sort(key=lambda path: order.get(path.name.lower(), 99))
        return found

    # -------------------------------------------------------------- misc
    def apply_path(self) -> None:
        """Make an auto-installed binary visible to subprocesses (Demucs, yt-dlp)."""
        entries: list[str] = []
        binary = self.resolve("ffmpeg")
        if binary is not None:
            entries.append(str(binary.parent))
        entries.append(str(BIN_DIR))
        current = os.environ.get("PATH", "")
        parts = [part for part in current.split(os.pathsep) if part]
        lowered = {part.lower() for part in parts}
        added = [entry for entry in entries if entry.lower() not in lowered]
        if added:
            os.environ["PATH"] = os.pathsep.join(added + parts)


class _Cancelled(RuntimeError):
    pass


_MANAGER = ToolManager()


def manager() -> ToolManager:
    return _MANAGER


def ffmpeg() -> Path | None:
    return _MANAGER.resolve("ffmpeg")


__all__ = [
    "BIN_DIR",
    "CONFIG_PATH",
    "InstallState",
    "PLATFORM",
    "TOOLS",
    "TOOLS_BY_ID",
    "TOOLS_DIR",
    "Tool",
    "ToolManager",
    "ffmpeg",
    "human_bytes",
    "manager",
]
