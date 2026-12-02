#!/usr/bin/env python
"""Download and verify the public EasyRVC model assets.

Usage:
    python scripts/download_models.py --all
    python scripts/download_models.py --model
    python scripts/download_models.py --base
    python scripts/download_models.py --check

The downloader resumes partial files and verifies SHA-256. It also accepts the
190 MB fairseq checkpoint converted by scripts/convert_contentvec.py, which is
useful when the 378 MB Hugging Face file cannot be downloaded reliably.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Iterable

import requests

ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT / "models" / "feiyu"
BASE = ROOT / "assets" / "base"
HF = os.environ.get("EASYRVC_HF_ENDPOINT", "https://hf-mirror.com").rstrip("/")
TORCH_CACHE = Path(
    os.environ.get("TORCH_HOME", str(ROOT / ".cache" / "torch"))
) / "hub" / "checkpoints"

FILES: dict[str, dict] = {
    "pth": {
        "path": MODELS / "FeiyuVoice-RVC-v2.pth",
        "urls": [
            f"{HF}/Esmerubphire/FeiyuVoice-RVC/resolve/main/FeiyuVoice-RVC-v2.pth",
            "https://modelscope.cn/models/Esmerubphire/FeiyuVoice-RVC/resolve/master/FeiyuVoice-RVC-v2.pth",
        ],
        "size": 55172901,
        "sha256": "53a0b3aa0482a327e01281a91566a3ffc04ca8dd8c9b1d2d82b4927cfb981445",
    },
    "index": {
        "path": MODELS / "FeiyuVoice-RVC-v1.index",
        "urls": [
            f"{HF}/Esmerubphire/FeiyuVoice-RVC/resolve/main/FeiyuVoice-RVC-v1.index",
            "https://modelscope.cn/models/Esmerubphire/FeiyuVoice-RVC/resolve/master/FeiyuVoice-RVC-v1.index",
        ],
        "size": 32004419,
        "sha256": "3821de84cf7ad3e2be40475ee06c261da03be25b0583e571f568da2658a0732a",
    },
    "contentvec": {
        "path": BASE / "contentvec" / "pytorch_model.bin",
        "urls": [
            "https://modelscope.cn/models/baicai1145/usvc-pretrained/resolve/master/contentvec/pytorch_model.bin",
            f"{HF}/IAHispano/Applio/resolve/main/Resources/embedders/contentvec/pytorch_model.bin",
        ],
        "size": 189206647,
        "sha256": "ffb0dc37941f6ff2b209eb7a90ca6702afb826d4669ffb05afcd54d734854824",
    },
    "rmvpe": {
        "path": BASE / "predictors" / "rmvpe.pt",
        "urls": [
            f"{HF}/IAHispano/Applio/resolve/main/Resources/predictors/rmvpe.pt",
        ],
        "size": 181184272,
        "sha256": "6d62215f4306e3ca278246188607209f09af3dc77ed4232efdd069798c4ec193",
    },
    "separator": {
        "path": TORCH_CACHE / "955717e8-8726e21a.th",
        "urls": [
            "https://dl.fbaipublicfiles.com/demucs/hybrid_transformer/955717e8-8726e21a.th",
        ],
        "size": 84141911,
        "sha256": None,
    },
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if abs(n) < 1024 or unit == "GB":
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def _display(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def valid(item: dict) -> bool:
    path: Path = item["path"]
    if not path.is_file() or path.stat().st_size != item["size"]:
        return False
    if item.get("sha256") is None:
        print(f"  checking {path.name} size ... OK")
        return True
    print(f"  checking {path.name} ...", end="", flush=True)
    ok = sha256(path) == item["sha256"]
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


def download(item: dict, force: bool = False) -> None:
    path: Path = item["path"]
    path.parent.mkdir(parents=True, exist_ok=True)
    if not force and valid(item):
        print(f"[OK] {_display(path)}")
        return
    if force:
        path.unlink(missing_ok=True)
    part = path.with_suffix(path.suffix + ".part")
    if part.exists() and part.stat().st_size > item["size"]:
        part.unlink()
    print(f"Download {path.name} ({human(item['size'])})")
    errors: list[str] = []
    for _ in range(2):
        for url in item["urls"]:
            try:
                offset = part.stat().st_size if part.exists() else 0
                while offset < item["size"]:
                    before = offset
                    offset = _stream(url, part, offset, item["size"])
                    print(f"\r  {human(offset)} / {human(item['size'])}", end="", flush=True)
                    if offset <= before:
                        raise RuntimeError("no progress")
                print()
                if part.stat().st_size != item["size"]:
                    raise RuntimeError(
                        f"size mismatch: {part.stat().st_size} != {item['size']}"
                    )
                digest = sha256(part)
                if digest != item["sha256"]:
                    raise RuntimeError(f"SHA256 mismatch: {digest}")
                part.replace(path)
                print(f"[OK] {_display(path)}")
                return
            except Exception as exc:
                errors.append(f"{url}: {exc}")
                print(f"\n  ! {exc}")
                if part.exists() and part.stat().st_size > item["size"]:
                    part.unlink()
                time.sleep(2)
        if part.exists() and part.stat().st_size == item["size"]:
            part.unlink()
    raise SystemExit("download failed:\n" + "\n".join(errors))


def write_support_files() -> None:
    config = BASE / "contentvec" / "config.json"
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
    parser.add_argument("--check", action="store_true", help="verify existing files only")
    parser.add_argument("--force", action="store_true", help="re-download")
    args = parser.parse_args()

    write_support_files()
    if args.model:
        keys: Iterable[str] = ("pth", "index")
    elif args.base:
        keys = ("contentvec", "rmvpe")
    elif args.separator:
        keys = ("separator",)
    else:
        keys = ("pth", "index", "contentvec", "rmvpe", "separator")

    print(f"EasyRVC model downloader | endpoint {HF}")
    if args.check:
        ok = True
        for key in keys:
            item = FILES[key]
            good = valid(item)
            print(("[OK]   " if good else "[MISS] ") + _display(item["path"]))
            ok = ok and good
        raise SystemExit(0 if ok else 1)

    for key in keys:
        download(FILES[key], force=args.force)
    print("\nAll assets are ready. Start with scripts\\run.ps1")


if __name__ == "__main__":
    main()
