#!/usr/bin/env python
"""Create an EasyRVC API key without opening the WebUI."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.auth import AuthStore  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", default="cli")
    parser.add_argument("--scopes", default="read,convert")
    args = parser.parse_args()
    store = AuthStore()
    created = store.create_key(args.name, [s.strip() for s in args.scopes.split(",")])
    store.close()
    print("API key (shown only once):")
    print(created["key"])
    print(f"id={created['id']} scopes={','.join(created['scopes'])}")


if __name__ == "__main__":
    main()
