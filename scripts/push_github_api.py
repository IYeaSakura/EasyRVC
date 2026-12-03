#!/usr/bin/env python
"""Bootstrap/mirror the current Git tree to GitHub through the REST API.

This is a fallback for networks where ``git push`` to GitHub is reset while
api.github.com still works. It creates one commit containing the exact tree of
the current local HEAD. Use normal ``git push`` for day-to-day updates once the
network allows it.

Token lookup order:
1. GITHUB_TOKEN environment variable
2. the credential already stored for https://github.com (git credential fill)

The token is never printed.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
API = "https://api.github.com"


def token() -> str:
    value = os.environ.get("GITHUB_TOKEN", "").strip()
    if value:
        return value
    result = subprocess.run(
        ["git", "credential", "fill"],
        input="protocol=https\nhost=github.com\n\n",
        text=True,
        capture_output=True,
        check=True,
        cwd=ROOT,
    )
    for line in result.stdout.splitlines():
        if line.startswith("password="):
            return line.split("=", 1)[1]
    raise SystemExit("No GitHub token found in GITHUB_TOKEN or git credentials")


class GitHub:
    def __init__(self, repo: str, token_value: str):
        self.repo = repo
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {token_value}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "EasyRVC-push",
            }
        )

    def call(self, method: str, path: str, payload: dict | None = None) -> dict:
        last: Exception | None = None
        for attempt in range(4):
            try:
                response = self.session.request(
                    method, API + path, json=payload, timeout=(60, 240)
                )
                if response.status_code >= 400:
                    raise RuntimeError(
                        f"{method} {path}: {response.status_code} {response.text[:500]}"
                    )
                return response.json() if response.content else {}
            except (requests.ConnectionError, requests.Timeout) as exc:
                last = exc
                print(f"[retry {attempt + 1}] {method} {path}: {exc}", flush=True)
                time.sleep(2 + attempt * 3)
        raise RuntimeError(f"{method} {path} failed after retries: {last}")

    def repo_info(self) -> dict:
        return self.call("GET", f"/repos/{self.repo}")

    def ref(self, branch: str) -> dict | None:
        response = self.session.get(
            f"{API}/repos/{self.repo}/git/ref/heads/{branch}", timeout=30
        )
        if response.status_code in (404, 409):
            return None
        response.raise_for_status()
        return response.json()

    def create_blob(self, content: bytes) -> str:
        payload = {"content": base64.b64encode(content).decode("ascii"), "encoding": "base64"}
        return self.call("POST", f"/repos/{self.repo}/git/blobs", payload)["sha"]

    def create_tree(self, entries: list[dict]) -> str:
        return self.call("POST", f"/repos/{self.repo}/git/trees", {"tree": entries})["sha"]

    def create_commit(self, message: str, tree: str, parents: list[str]) -> str:
        payload = {"message": message, "tree": tree, "parents": parents}
        return self.call("POST", f"/repos/{self.repo}/git/commits", payload)["sha"]

    def initialize_empty(self, branch: str) -> None:
        """The Git Data API returns 409 on a repo with no commits; seed it."""
        payload = {
            "message": "chore: initialize EasyRVC repository",
            "content": base64.b64encode(b"EasyRVC bootstrap\n").decode("ascii"),
            "branch": branch,
        }
        self.call("PUT", f"/repos/{self.repo}/contents/.bootstrap", payload)

    def update_ref(self, branch: str, sha: str, exists: bool) -> None:
        if exists:
            self.call(
                "PATCH",
                f"/repos/{self.repo}/git/refs/heads/{branch}",
                {"sha": sha, "force": True},
            )
        else:
            self.call(
                "POST",
                f"/repos/{self.repo}/git/refs",
                {"ref": f"refs/heads/{branch}", "sha": sha},
            )


def local_tree() -> list[tuple[str, str, str, str]]:
    raw = subprocess.check_output(["git", "ls-tree", "-r", "-z", "HEAD"], cwd=ROOT)
    result = []
    for item in raw.split(b"\0"):
        if not item:
            continue
        meta, path = item.split(b"\t", 1)
        mode, kind, sha = meta.decode("ascii").split(" ")
        result.append((mode, kind, sha, path.decode("utf-8")))
    return result


def blob_content(sha: str) -> bytes:
    return subprocess.check_output(["git", "cat-file", "blob", sha], cwd=ROOT)


def build_tree(gh: GitHub, files: list[tuple[str, str, str, str]]) -> str:
    root: dict[str, object] = {}
    for mode, _kind, sha, path in files:
        node = root
        parts = path.split("/")
        for part in parts[:-1]:
            node = node.setdefault(part, {})  # type: ignore[assignment]
        node[parts[-1]] = (mode, sha)

    blob_cache: dict[str, str] = {}

    def walk(node: dict[str, object]) -> str:
        entries: list[dict] = []
        for name, value in sorted(node.items()):
            if isinstance(value, dict):
                entries.append(
                    {"path": name, "mode": "040000", "type": "tree", "sha": walk(value)}
                )
            else:
                mode, sha = value  # type: ignore[misc]
                if sha not in blob_cache:
                    print(f"[blob] {sha[:10]}", flush=True)
                    blob_cache[sha] = gh.create_blob(blob_content(sha))
                entries.append(
                    {
                        "path": name,
                        "mode": "100755" if mode == "100755" else "100644",
                        "type": "blob",
                        "sha": blob_cache[sha],
                    }
                )
        return gh.create_tree(entries)

    return walk(root)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", default="IYeaSakura/EasyRVC")
    parser.add_argument("--branch", default="main")
    parser.add_argument("--message", default="")
    args = parser.parse_args()

    gh = GitHub(args.repo, token())
    info = gh.repo_info()
    print(f"repo: {info.get('full_name')} private={info.get('private')} branch={info.get('default_branch')}")
    files = local_tree()
    print(f"files: {len(files)}")
    existing = gh.ref(args.branch)
    if existing is None:
        print("empty repo: creating bootstrap commit")
        gh.initialize_empty(args.branch)
        existing = gh.ref(args.branch)
    tree = build_tree(gh, files)
    parent = existing["object"]["sha"] if existing else None
    message = args.message or subprocess.check_output(
        ["git", "log", "-1", "--pretty=%B"], cwd=ROOT, text=True
    ).strip()
    commit = gh.create_commit(message, tree, [parent] if parent else [])
    gh.update_ref(args.branch, commit, existing is not None)
    print(f"commit: {commit}")
    print(f"url: https://github.com/{args.repo}/commit/{commit}")


if __name__ == "__main__":
    main()
