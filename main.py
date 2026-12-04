#!/usr/bin/env python3
"""EasyRVC 单入口：一条命令同时起 WebUI 和 FastAPI 服务。

这个文件是启动的唯一入口，逻辑不再散落在 ``scripts/run.ps1`` / ``run.bat`` 里，
那些脚本现在只是"找到解释器，然后调用这里"。

常用用法::

    python main.py                      # http://127.0.0.1:7860，自动开浏览器
    python main.py --port 8000          # 换端口
    python main.py --no-open            # 不自动开浏览器（服务器/远程）
    python main.py --reload             # 开发模式：改代码自动重启
    python main.py --public --password 你的密码   # 公网模式：登录页 + API 密钥
    python main.py --data-dir D:/easyrvc-data    # 自定义数据目录

缺模型组件时启动器会把浏览器直接开到「设置 → 音色模型」，点一下就能下载。

等价于原来脚本里的::

    uvicorn app.main:app --host 127.0.0.1 --port 7860
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import sys
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 7860



# ---------------------------------------------------------------- command line
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="main.py",
        description="启动 EasyRVC：完整 WebUI + FastAPI（同一个进程、同一个端口）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("EASYRVC_HOST", DEFAULT_HOST),
        help=f"监听地址，默认 {DEFAULT_HOST}；要让局域网访问可用 0.0.0.0",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("EASYRVC_PORT", DEFAULT_PORT)),
        help=f"监听端口，默认 {DEFAULT_PORT}",
    )
    parser.add_argument(
        "--open",
        dest="open_browser",
        action="store_true",
        default=True,
        help="启动后打开浏览器（默认行为）",
    )
    parser.add_argument(
        "--no-open",
        dest="open_browser",
        action="store_false",
        help="不打开浏览器",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="开发模式：app/ web/ relay/ 变化时自动重启",
    )
    parser.add_argument(
        "--public",
        action="store_true",
        help="公网模式：开启登录页与 API 密钥（等同 EASYRVC_PUBLIC=1）",
    )
    parser.add_argument(
        "--password",
        default="",
        help="公网模式的管理员密码（等同 EASYRVC_ADMIN_PASSWORD）",
    )
    parser.add_argument(
        "--data-dir",
        default="",
        help="数据目录（SQLite / 任务 / 日志），等同 EASYRVC_DATA",
    )
    parser.add_argument(
        "--log-level",
        default="info",
        choices=("critical", "error", "warning", "info", "debug"),
        help="uvicorn 日志级别，默认 info",
    )
    return parser


def apply_env(args: argparse.Namespace) -> None:
    """环境变量必须在 import app 之前设好：配置模块在导入时读取它们。"""
    if args.public:
        os.environ["EASYRVC_PUBLIC"] = "1"
    if args.password:
        os.environ["EASYRVC_ADMIN_PASSWORD"] = args.password
    if args.data_dir:
        data_dir = Path(args.data_dir).expanduser().resolve()
        data_dir.mkdir(parents=True, exist_ok=True)
        os.environ["EASYRVC_DATA"] = str(data_dir)


# ------------------------------------------------------------------- preflight
def missing_dependencies() -> list[str]:
    wanted = (
        ("fastapi", "fastapi"),
        ("uvicorn", "uvicorn"),
        ("torch", "torch"),
        ("torchaudio", "torchaudio"),
    )
    return [label for module, label in wanted if importlib.util.find_spec(module) is None]


def missing_assets() -> list[str]:
    """推荐组件清单与 WebUI 共用一份（app/downloads.py）。"""
    from app.downloads import ASSETS, is_installed

    return [asset.label for asset in ASSETS if not is_installed(asset)]


def warn_missing_models() -> list[str]:
    missing = missing_assets()
    if missing:
        print(f"[!] 推荐组件未安装：{'、'.join(missing)}")
        print("    打开 WebUI → 设置 → 音色模型，点「下载缺失项」即可（约 500 MB，断点续传）。")
        print("    命令行等价：python scripts/download_models.py --all")
    return missing


def print_banner(host: str, port: int) -> str:
    shown = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    url = f"http://{shown}:{port}"
    print()
    print(f"  EasyRVC  ->  {url}")
    print(f"  数据目录  ->  {os.environ.get('EASYRVC_DATA') or (ROOT / 'data')}")
    if host in ("0.0.0.0", "::") and not os.environ.get("EASYRVC_PUBLIC"):
        print("  [!] 正在监听所有网卡但未开启公网模式（--public），局域网内任何人都能调用。")
    print()
    return url


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    # 用相对路径的模型/数据配置都在 root 下，切过去免得依赖调用者的 cwd。
    os.chdir(ROOT)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    apply_env(args)

    missing = missing_dependencies()
    if missing:
        print("[x] 缺少依赖：" + "、".join(missing))
        print("    安装：pip install -r requirements.txt")
        print("    PyTorch 需按显卡单独装：https://pytorch.org/get-started/locally/")
        return 1

    missing = warn_missing_models()
    url = print_banner(args.host, args.port)
    if args.open_browser:
        # 缺组件时直接落到设置页，省得用户找「下载」按钮
        webbrowser.open(f"{url}/#settings" if missing else url)

    import uvicorn

    try:
        uvicorn.run(
            "app.main:app",
            host=args.host,
            port=args.port,
            reload=args.reload,
            reload_dirs=[str(ROOT / name) for name in ("app", "web", "relay")] if args.reload else None,
            log_level=args.log_level,
        )
    except KeyboardInterrupt:
        print("\n已停止。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
