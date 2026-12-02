"""EasyRVC application package."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT / "vendor"
WEB = ROOT / "web"

# The vendored inference core is a trimmed copy of Applio's RVC package.
# Put it on sys.path before any ``rvc.*`` import happens.
if str(VENDOR) not in sys.path:
    sys.path.insert(0, str(VENDOR))

# Shared checkpoints live outside the package so they can be replaced without
# touching code. The values are read by the vendored loaders.
os.environ.setdefault("EASYRVC_ASSETS", str(ROOT / "assets" / "base"))
os.environ.setdefault("EASYRVC_PREDICTORS", str(ROOT / "assets" / "base" / "predictors"))
# Keep downloaded model weights inside the project. This avoids ACL issues in
# the user profile and makes the cache easy to inspect/remove.
os.environ.setdefault("TORCH_HOME", str(ROOT / ".cache" / "torch"))
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
