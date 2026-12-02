#!/usr/bin/env python
"""Download curated CC-BY-NC anime/game female RVC v2 voices.

Source collection: aihobbyist/RVC_Model_Collection on ModelScope.
Each selected character has a 48 kHz RVC v2 checkpoint and a matching FAISS
index. The script verifies SHA-256 and writes an EasyRVC model.json next to
the weights. Character voices/images remain the property of their rights
holders; these models are for non-commercial fan creation only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
ANIME = ROOT / "models" / "anime"
MANIFEST = ANIME / "voices.json"
BASE = "https://modelscope.cn/models/aihobbyist/RVC_Model_Collection/resolve/master/"

_print_lock = threading.Lock()


def log(message: str) -> None:
    with _print_lock:
        print(message, flush=True)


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


def url_for(remote_path: str) -> str:
    return BASE + urllib.parse.quote(remote_path, safe="")


def file_ok(path: Path, size: int, digest: str) -> bool:
    return path.is_file() and path.stat().st_size == size and sha256(path) == digest


def fetch(remote_path: str, local_path: Path, size: int, digest: str) -> None:
    if file_ok(local_path, size, digest):
        log(f"[OK]   {local_path.relative_to(ROOT)}")
        return
    local_path.parent.mkdir(parents=True, exist_ok=True)
    part = local_path.with_suffix(local_path.suffix + ".part")
    if part.exists() and part.stat().st_size > size:
        part.unlink()
    url = url_for(remote_path)
    log(f"[GET]  {local_path.relative_to(ROOT)}  ({human(size)})")
    errors = []
    for attempt in range(5):
        offset = part.stat().st_size if part.exists() else 0
        headers = {"Range": f"bytes={offset}-", "Accept-Encoding": "identity"}
        try:
            with requests.get(url, stream=True, headers=headers, timeout=(30, 120)) as response:
                if response.status_code == 416:
                    break
                response.raise_for_status()
                if response.status_code == 200 and offset:
                    offset = 0
                    part.write_bytes(b"")
                mode = "ab" if offset else "wb"
                written = offset
                last = time.monotonic()
                with part.open(mode) as handle:
                    for block in response.iter_content(chunk_size=4 * 1024 * 1024):
                        if not block:
                            continue
                        handle.write(block)
                        written += len(block)
                        if time.monotonic() - last > 4:
                            log(f"       {local_path.name}: {human(written)} / {human(size)}")
                            last = time.monotonic()
            if part.stat().st_size == size and sha256(part) == digest:
                part.replace(local_path)
                log(f"[OK]   {local_path.relative_to(ROOT)}")
                return
            errors.append(f"size/hash mismatch after attempt {attempt + 1}")
            if part.exists() and part.stat().st_size > size:
                part.unlink()
        except Exception as exc:
            errors.append(str(exc))
            log(f"       retry {local_path.name}: {exc}")
            time.sleep(2)
    raise RuntimeError(f"download failed: {local_path}\\n" + "\\n".join(errors))


def model_json(item: dict) -> dict:
    model_id = item["id"]
    return {
        "id": model_id,
        "name": item["display_name"],
        "short_name": item["display_name"].split(" · ")[0],
        "version": "RVC v2 · 48 kHz",
        "description": item["description"],
        "language": item["language"],
        "sample_rate": 48000,
        "rvc_version": "v2",
        "pth": f"{model_id}.pth",
        "index": f"{model_id}.index",
        "sha256": {
            "pth": item["pth_sha256"],
            "index": item["index_sha256"],
        },
        "source": "https://modelscope.cn/models/aihobbyist/RVC_Model_Collection",
        "author": "、".join(item.get("credit") or []),
        "credit": item.get("credit") or [],
        "game": item.get("game", ""),
        "license": "CC-BY-NC 4.0；角色/语音版权归原权利方，仅限非商业二次创作，不得二次配布。",
        "license_url": "https://creativecommons.org/licenses/by-nc/4.0/deed.zh-hans",
        "tags": ["48 kHz", "RVC v2", "Anime", "Female", item["language"], "CC-BY-NC"],
        "recommended": item.get("recommended")
        or {
            "pitch": 0,
            "index_rate": 0.45,
            "protect": 0.45,
            "rms_mix": 0.6,
            "f0_method": "rmvpe",
            "f0_device": "cpu",
        },
        "preset_note": item.get("preset_note", "合集起始预设；建议按素材微调"),
    }


def write_notice(manifest: dict) -> None:
    text = f"""# Anime / game voice models

Curated from **{manifest['collection']}** on ModelScope:
<{manifest['source']}>

- License of the model files: **CC-BY-NC 4.0**.
- Character voices, images and names belong to their respective rights holders
  (miHoYo, HoYoverse, Kuro Games, Hypergryph, NEXON, SHIFT UP, etc.).
- Allowed for non-commercial fan creation only. Do not redistribute the model
  files separately or use them commercially.
- Training credits: {", ".join(manifest.get("credit", []))}.

See the collection README for the full attribution table and terms.
"""
    (ANIME / "NOTICE.md").write_text(text, encoding="utf-8")


def main() -> None:
    try:
        import sys

        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="Download curated anime RVC v2 voices")
    parser.add_argument("--all", action="store_true", help="download all selected models")
    parser.add_argument("--only", action="append", default=[], help="model id (repeatable)")
    parser.add_argument("--list", action="store_true", help="list selected models")
    args = parser.parse_args()

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if args.list:
        for item in manifest["models"]:
            print(f"{item['id']:10} {item['display_name']}  pth={human(item['pth_size'])}  index={human(item['index_size'])}")
        return
    selected = [item for item in manifest["models"] if not args.only or item["id"] in args.only]
    if not selected:
        raise SystemExit("no matching model id; use --list")
    if not args.all and not args.only:
        raise SystemExit("use --all or --only <id>")

    write_notice(manifest)
    jobs = []
    for item in selected:
        directory = ANIME / item["id"]
        directory.mkdir(parents=True, exist_ok=True)
        jobs.append((item, "pth", directory / f"{item['id']}.pth", item["pth_size"], item["pth_sha256"]))
        jobs.append((item, "index", directory / f"{item['id']}.index", item["index_size"], item["index_sha256"]))

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {
            pool.submit(
                fetch,
                f"{item['root']}/{item['pth_name'] if kind == 'pth' else item['index_name']}",
                path,
                size,
                digest,
            ): (item, kind)
            for item, kind, path, size, digest in jobs
        }
        for future in as_completed(futures):
            future.result()
            item, kind = futures[future]
            if kind == "index":
                (ANIME / item["id"] / "model.json").write_text(
                    json.dumps(
                        model_json({**item, "credit": manifest.get("credit", [])}),
                        ensure_ascii=False,
                        indent=2,
                    )
                    + "\n",
                    encoding="utf-8",
                )
    log("\\nAll selected anime voice models are ready.")


if __name__ == "__main__":
    main()
