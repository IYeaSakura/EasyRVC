#!/usr/bin/env python
"""Download and verify the public EasyRVC model assets.

Usage:
    python scripts/download_models.py --all
    python scripts/download_models.py --model
    python scripts/download_models.py --base
    python scripts/download_models.py --check

The manifest lives in ``app/downloads.py`` — the same one the Settings page
uses — so mirror fixes and sizes stay in sync. Downloads resume partial files
and verify SHA-256.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Iterable

import requests

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.downloads import (  # noqa: E402
    ASSETS_BY_ID,
    Asset,
    hf_endpoint,
    human_bytes as human,
    sha256_file,
)

MODEL_KEYS = ("pth", "index")
SEPARATOR_KEYS = ("separator", "separator_roformer", "separator_melband")
BASE_KEYS = ("contentvec", "rmvpe")
ALL_KEYS = ("pth", "index", "contentvec", "rmvpe", "separator")


def _display(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def valid(asset: Asset) -> bool:
    path = asset.path
    if not path.is_file() or path.stat().st_size != asset.size:
        return False
    if asset.sha256 is None:
        print(f"  checking {path.name} size ... OK")
        return True
    print(f"  checking {path.name} ...", end="", flush=True)
    ok = sha256_file(path) == asset.sha256
    print(" OK" if ok else " MISMATCH")
    return ok


def _stream(url: str, dest: Path, offset: int, total: int, timeout: int = 90) -> int:
    headers = {"Range": f"bytes={offset}-", "Accept-Encoding": "identity"}
    with requests.get(url, headers=headers, stream=True, timeout=(30, timeout)) as response:
        if response.status_code == 416:
            return offset
        if response.status_code not in (200, 206):
            raise RuntimeError(f"HTTP {response.status_code}")
        if response.status_code == 200 and offset:
            offset = 0
            dest.write_bytes(b"")
        mode = "ab" if offset else "wb"
        written = offset
        with dest.open(mode) as handle:
            for block in response.iter_content(chunk_size=4 * 1024 * 1024):
                if not block:
                    continue
                handle.write(block)
                written += len(block)
                if written % (16 * 1024 * 1024) < len(block):
                    print(f"\r  {human(written)} / {human(total)}", end="", flush=True)
    return written


def download(asset: Asset, force: bool = False) -> None:
    path = asset.path
    path.parent.mkdir(parents=True, exist_ok=True)
    if not force and valid(asset):
        print(f"[OK] {_display(path)}")
        return
    if force:
        path.unlink(missing_ok=True)
    part = path.with_suffix(path.suffix + ".part")
    if part.exists() and part.stat().st_size > asset.size:
        part.unlink()
    print(f"Download {path.name} ({human(asset.size)})")
    errors: list[str] = []
    for _ in range(2):
        for url in asset.urls():
            try:
                offset = part.stat().st_size if part.exists() else 0
                while offset < asset.size:
                    before = offset
                    offset = _stream(url, part, offset, asset.size)
                    print(f"\r  {human(offset)} / {human(asset.size)}", end="", flush=True)
                    if offset <= before:
                        raise RuntimeError("no progress")
                print()
                if part.stat().st_size != asset.size:
                    raise RuntimeError(
                        f"size mismatch: {part.stat().st_size} != {asset.size}"
                    )
                if asset.sha256:
                    digest = sha256_file(part)
                    if digest != asset.sha256:
                        raise RuntimeError(f"SHA256 mismatch: {digest}")
                part.replace(path)
                print(f"[OK] {_display(path)}")
                return
            except Exception as exc:
                errors.append(f"{url}: {exc}")
                print(f"\n  ! {exc}")
                if part.exists() and part.stat().st_size > asset.size:
                    part.unlink()
                time.sleep(2)
        if part.exists() and part.stat().st_size == asset.size:
            part.unlink()
    raise SystemExit("download failed:\n" + "\n".join(errors))


def write_support_files() -> None:
    from app.config import BASE_ASSETS

    config = BASE_ASSETS / "contentvec" / "config.json"
    if not config.exists():
        raise SystemExit(
            "missing assets/base/contentvec/config.json; restore it from the repository"
        )


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="Download EasyRVC model assets")
    parser.add_argument("--all", action="store_true", help="model + index + ContentVec + RMVPE + Demucs")
    parser.add_argument("--model", action="store_true", help="Feiyu weights and index only")
    parser.add_argument("--base", action="store_true", help="ContentVec and RMVPE only")
    parser.add_argument("--separator", action="store_true", help="Demucs htdemucs weights only")
    parser.add_argument(
        "--separator-full",
        action="store_true",
        help="Demucs + BS-RoFormer + Mel-Band RoFormer weights (large download)",
    )
    parser.add_argument("--check", action="store_true", help="verify existing files only")
    parser.add_argument("--force", action="store_true", help="re-download")
    args = parser.parse_args()

    write_support_files()
    if args.model:
        keys: Iterable[str] = MODEL_KEYS
    elif args.base:
        keys = BASE_KEYS
    elif args.separator:
        keys = ("separator",)
    elif args.separator_full:
        keys = SEPARATOR_KEYS
    else:
        keys = ALL_KEYS

    print(f"EasyRVC model downloader | endpoint {hf_endpoint()}")
    assets = [ASSETS_BY_ID[key] for key in keys]
    if args.check:
        ok = True
        for asset in assets:
            good = valid(asset)
            print(("[OK]   " if good else "[MISS] ") + _display(asset.path))
            ok = ok and good
        raise SystemExit(0 if ok else 1)

    for asset in assets:
        download(asset, force=args.force)
    print("\nAll assets are ready. Start with python main.py")


if __name__ == "__main__":
    main()
