#!/usr/bin/env python
"""Download additional RVC v2 voices that ship with author documentation.

Three curated voices:
- maobailing: Apache-2.0, PARAMS.md contains explicit inference settings
- shimeng / yangyang: Richopera v2 license, model cards recommend index 0.75 + RMVPE

The public HuggingFace mirror is used because direct huggingface.co is often
blocked here. Files are fetched with parallel byte ranges and SHA-256 checks.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
DEST = ROOT / "models" / "extra"
MIRROR = "https://hf-mirror.com"

MODELS = [
    {
        "id": "maobailing",
        "name": "猫白灵 · Maobailing",
        "short_name": "猫白灵",
        "origin": "原创 / index-tts 2 合成声线",
        "description": "40 kHz 中文女声声线克隆；作者在 PARAMS.md 给出了完整推荐推理参数。",
        "repo": "maotianchen/maobailing_rvc",
        "sample_rate": 40000,
        "license": "Apache-2.0",
        "license_url": "https://www.apache.org/licenses/LICENSE-2.0",
        "credit": ["maotianchen", "index-tts 2"],
        "recommended": {
            "pitch": 0,
            "index_rate": 0.60,
            "protect": 0.40,
            "rms_mix": 0.50,
            "f0_method": "rmvpe",
            "f0_device": "cpu",
        },
        "preset_note": "PARAMS.md 推荐推理参数（e1）",
        "files": [
            {"remote": "maobailing_rvc.pth", "local": "maobailing.pth", "size": 55225035, "sha256": "c386a153eace55a15cc50b02d102732fa08c1c6a144184be3424c2188a46867c"},
            {"remote": "maobailing_rvc.index", "local": "maobailing.index", "size": 92566459, "sha256": "a9a17b93dc6d7d078d413dacf4c855e02685fa3000d5b64bf2bb1faa82ba43fa"},
            {"remote": "PARAMS.md", "local": "PARAMS.md", "size": 4139, "sha256": ""},
            {"remote": "LICENSE", "local": "LICENSE", "size": 11305, "sha256": ""},
            {"remote": "README.md", "local": "README.md", "size": 2959, "sha256": ""},
        ],
    },
    {
        "id": "shimeng",
        "name": "诗萌 · Shimeng",
        "short_name": "诗萌",
        "origin": "《透明的她与真实的我》/《妹控计划》中配",
        "description": "40 kHz 中文女声；模型卡推荐索引 0.75、RMVPE，长音和连贯性较好。",
        "repo": "Richopera/Shimeng-rvc-v2",
        "sample_rate": 40000,
        "license": "Richopera Voice Model License v2.0（个人非商业，禁止二次配布）",
        "license_url": "https://huggingface.co/Richopera/Shimeng-rvc-v2",
        "credit": ["Richopera", "角色cv：可可味"],
        "recommended": {
            "pitch": 0,
            "index_rate": 0.75,
            "protect": 0.33,
            "rms_mix": 1.0,
            "f0_method": "rmvpe",
            "f0_device": "cpu",
        },
        "preset_note": "模型卡推荐索引 0.75 / RMVPE；protect/RMS 采用 RVC 默认",
        "files": [
            {"remote": "Shimeng_200e_275000s.pth", "local": "shimeng.pth", "size": 55175216, "sha256": "e5fa570adfc49118cbd98620878324343b2512dbd0af1af6be468dc8635d1ea3"},
            {"remote": "Shimeng_compressed.index", "local": "shimeng.index", "size": 31588619, "sha256": "9f86e22721f4a033500571848be4d0fac75b08242a47891a599a336311c80588"},
            {"remote": "LICENSE.md", "local": "LICENSE.md", "size": 3621, "sha256": ""},
            {"remote": "README_zh.md", "local": "README.md", "size": 9341, "sha256": ""},
        ],
    },
    {
        "id": "liangzhirou",
        "name": "梁芷柔 · Liang Zhirou",
        "short_name": "梁芷柔",
        "origin": "《候鸟》中配",
        "description": "40 kHz 中文女声；模型卡推荐索引 0.75、RMVPE，含少量 CV 亲唱素材，长音更稳。",
        "repo": "Richopera/LiangZhirou-rvc-v2",
        "sample_rate": 40000,
        "license": "Richopera Voice Model License v2.0（个人非商业，禁止二次配布）",
        "license_url": "https://huggingface.co/Richopera/LiangZhirou-rvc-v2",
        "credit": ["Richopera", "角色cv：酒儿"],
        "recommended": {
            "pitch": 0,
            "index_rate": 0.75,
            "protect": 0.33,
            "rms_mix": 1.0,
            "f0_method": "rmvpe",
            "f0_device": "cpu",
        },
        "preset_note": "模型卡推荐索引 0.75 / RMVPE；protect/RMS 采用 RVC 默认",
        "files": [
            {"remote": "ZhirouPro_200e_87200s.pth", "local": "liangzhirou.pth", "size": 55175679, "sha256": "d85818a7368d2968cb93f47963ed5e68b6c18839955efba8d39359eff3a2ba6e"},
            {"remote": "ZhirouPro_compressed.index", "local": "liangzhirou.index", "size": 31588619, "sha256": "91d71b69913952ad44e551d036fd1cd7df65d238676437603a4671b08842a245"},
            {"remote": "LICENSE.md", "local": "LICENSE.md", "size": 3621, "sha256": ""},
            {"remote": "README_zh.md", "local": "README.md", "size": 9093, "sha256": ""},
        ],
    },
    {
        "id": "yangyang",
        "name": "秧秧 · Yangyang",
        "short_name": "秧秧",
        "origin": "《鸣潮》中配",
        "description": "40 kHz 中文女声；模型卡推荐索引 0.75、RMVPE，音域偏窄，适合抒情慢歌。",
        "repo": "Richopera/Yangyang-rvc-v2",
        "sample_rate": 40000,
        "license": "Richopera Voice Model License v2.0（个人非商业，禁止二次配布）",
        "license_url": "https://huggingface.co/Richopera/Yangyang-rvc-v2",
        "credit": ["Richopera", "角色cv：虫虫"],
        "recommended": {
            "pitch": 0,
            "index_rate": 0.75,
            "protect": 0.33,
            "rms_mix": 1.0,
            "f0_method": "rmvpe",
            "f0_device": "cpu",
        },
        "preset_note": "模型卡推荐索引 0.75 / RMVPE；protect/RMS 采用 RVC 默认",
        "files": [
            {"remote": "Yangyang_200e_82400s.pth", "local": "yangyang.pth", "size": 55175216, "sha256": "6f25a29c5aff123938b3527fd7a9be401c70a4427334898a728aaff10b0480f4"},
            {"remote": "Yangyang_compressed.index", "local": "yangyang.index", "size": 31588619, "sha256": "67f005d138d9f22333a6ef4235cf803b0089640218809bcb47db03884427d7d2"},
            {"remote": "LICENSE.md", "local": "LICENSE.md", "size": 2473, "sha256": ""},
            {"remote": "README_zh.md", "local": "README.md", "size": 7883, "sha256": ""},
        ],
    },
]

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


def is_ok(path: Path, size: int, digest: str) -> bool:
    return path.is_file() and path.stat().st_size == size and (not digest or sha256(path) == digest)


def fetch_chunk(url: str, chunk_path: Path, start: int, end: int, progress: list[int]) -> None:
    expected = end - start + 1
    if chunk_path.is_file() and chunk_path.stat().st_size == expected:
        progress[0] += expected
        return
    headers = {"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"}
    last_error = None
    for attempt in range(6):
        try:
            with requests.get(url, headers=headers, timeout=(30, 90)) as response:
                if response.status_code != 206:
                    raise RuntimeError(f"HTTP {response.status_code}, expected 206")
                data = response.content
                if len(data) != expected:
                    raise RuntimeError(f"short range: {len(data)} != {expected}")
                temp = chunk_path.with_suffix(".tmp")
                temp.write_bytes(data)
                temp.replace(chunk_path)
                progress[0] += len(data)
                return
        except Exception as exc:
            last_error = exc
            time.sleep(2 + attempt * 2)
    raise RuntimeError(f"chunk {start}-{end} failed: {last_error}")


def fetch_small(url: str, path: Path, size: int, digest: str) -> None:
    response = requests.get(url, timeout=(30, 90))
    response.raise_for_status()
    data = response.content
    if len(data) != size or (digest and hashlib.sha256(data).hexdigest() != digest):
        raise RuntimeError(f"verify failed for {path.name}")
    path.write_bytes(data)


def download(item: dict, remote: str, local: str, size: int, digest: str, workers: int = 8) -> None:
    path = DEST / item["id"] / local
    if is_ok(path, size, digest):
        log(f"[OK]   {path.relative_to(ROOT)}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    url = f"{MIRROR}/{item['repo']}/resolve/main/{urllib_quote(remote)}"
    log(f"[GET]  {path.relative_to(ROOT)}  ({human(size)})")
    if size < 2 * 1024 * 1024:
        path.unlink(missing_ok=True)
        fetch_small(url, path, size, digest)
        log(f"[OK]   {path.relative_to(ROOT)}")
        return

    # Keep each byte range in its own file. A stalled connection can be
    # retried without throwing away the ranges that already completed.
    chunk_dir = path.parent / f".{path.name}.chunks"
    chunk_dir.mkdir(exist_ok=True)
    count = 16 if size > 50 * 1024 * 1024 else 8
    chunk_size = math.ceil(size / count)
    ranges = [(i * chunk_size, min(size - 1, (i + 1) * chunk_size - 1)) for i in range(count) if i * chunk_size < size]
    progress = [0]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {}
        for i, (start, end) in enumerate(ranges):
            chunk_path = chunk_dir / f"chunk-{i:03d}"
            futures[pool.submit(fetch_chunk, url, chunk_path, start, end, progress)] = (start, end, chunk_path)
        last = time.monotonic()
        for future in as_completed(futures):
            future.result()
            if time.monotonic() - last > 5:
                log(f"       {local}: {human(progress[0])} / {human(size)}")
                last = time.monotonic()
    part = path.with_suffix(path.suffix + ".part")
    with part.open("wb") as handle:
        for i, (_, _, chunk_path) in enumerate(sorted(futures.values(), key=lambda item: item[0])):
            handle.write(chunk_path.read_bytes())
    actual = sha256(part)
    if part.stat().st_size != size or (digest and actual != digest):
        part.unlink(missing_ok=True)
        raise RuntimeError(f"verify failed for {local}: size={part.stat().st_size}, sha={actual}")
    part.replace(path)
    for _, _, chunk_path in futures.values():
        chunk_path.unlink(missing_ok=True)
    try:
        chunk_dir.rmdir()
    except OSError:
        pass
    log(f"[OK]   {path.relative_to(ROOT)}")


def urllib_quote(value: str) -> str:
    from urllib.parse import quote

    return quote(value, safe="")


def model_json(item: dict) -> dict:
    return {
        "id": item["id"],
        "name": item["name"],
        "short_name": item["short_name"],
        "version": f"RVC v2 · {item['sample_rate'] // 1000} kHz",
        "description": item["description"],
        "language": "zh",
        "sample_rate": item["sample_rate"],
        "rvc_version": "v2",
        "pth": f"{item['id']}.pth",
        "index": f"{item['id']}.index",
        "sha256": {
            "pth": next(f["sha256"] for f in item["files"] if f["local"].endswith(".pth")),
            "index": next(f["sha256"] for f in item["files"] if f["local"].endswith(".index")),
        },
        "source": f"https://huggingface.co/{item['repo']}",
        "author": " / ".join(item["credit"]),
        "credit": item["credit"],
        "game": item["origin"],
        "license": item["license"],
        "license_url": item["license_url"],
        "tags": [f"{item['sample_rate'] // 1000} kHz", "RVC v2", "Female", "中文", "自带参数"],
        "recommended": item["recommended"],
        "preset_note": item["preset_note"],
    }


def write_notice(item: dict) -> None:
    directory = DEST / item["id"]
    text = f"""# {item['name']}

{ item['description'] }

- Source: <https://huggingface.co/{item['repo']}>
- Origin: {item['origin']}
- License: {item['license']}
- Credits: {", ".join(item['credit'])}

The model card / PARAMS.md is stored beside this notice. Weights are not
committed to Git. Personal, non-commercial use only; do not redistribute the
original or derived model files without permission.
"""
    (directory / "NOTICE.md").write_text(text, encoding="utf-8")


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="Download extra documented RVC voices")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--only", action="append", default=[])
    args = parser.parse_args()
    if args.list:
        for item in MODELS:
            print(f"{item['id']:10} {item['name']}  {item['preset_note']}")
        return
    selected = [item for item in MODELS if not args.only or item["id"] in args.only]
    if not selected:
        raise SystemExit("no matching id; use --list")
    if not args.all and not args.only:
        raise SystemExit("use --all or --only <id>")
    for item in selected:
        directory = DEST / item["id"]
        directory.mkdir(parents=True, exist_ok=True)
        for file in item["files"]:
            download(item, file["remote"], file["local"], file["size"], file["sha256"])
        (directory / "model.json").write_text(
            json.dumps(model_json(item), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        write_notice(item)
        log(f"[MODEL] {item['id']} ready")
    log("All extra voices are ready.")


if __name__ == "__main__":
    main()
