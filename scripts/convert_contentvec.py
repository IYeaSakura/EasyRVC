#!/usr/bin/env python
"""Convert a fairseq ContentVec/HuBERT checkpoint to a Transformers state dict.

EasyRVC's RVC core uses Hugging Face ``HubertModelWithFinalProj``. The public
190 MB ``hubert_base.pt`` checkpoint is a fairseq checkpoint with older key
names (``self_attn`` / ``fc1`` / weight-norm parameters), so it needs a small
key remap before Transformers can load it.

Usage:
    python scripts/convert_contentvec.py assets/base/contentvec/hubert_base.pt
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import torch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "vendor"))
sys.path.insert(0, str(ROOT))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path, nargs="?", default=ROOT / "assets/base/contentvec/hubert_base.pt")
    parser.add_argument("--output", type=Path, default=ROOT / "assets/base/contentvec/pytorch_model.bin")
    args = parser.parse_args()

    # The fairseq checkpoint pickles its Dictionary class. We only need the
    # tensor payload, so provide a tiny stand-in instead of installing fairseq.
    import types

    for name in ("fairseq", "fairseq.data", "fairseq.data.dictionary"):
        if name not in sys.modules:
            sys.modules[name] = types.ModuleType(name)
    class _Dictionary:  # noqa: N801 - matches the pickled class name
        def __init__(self, *args, **kwargs):
            pass

        def __setstate__(self, state):
            self.__dict__.update(state or {})

    sys.modules["fairseq.data.dictionary"].Dictionary = _Dictionary
    sys.modules["fairseq"].data = sys.modules["fairseq.data"]
    sys.modules["fairseq.data"].dictionary = sys.modules["fairseq.data.dictionary"]

    from transformers import HubertConfig
    from rvc.lib.utils import get_hubert_model_class

    ckpt = torch.load(args.source, map_location="cpu", weights_only=False)
    state = ckpt.get("model", ckpt)
    if not isinstance(state, dict):
        raise SystemExit("unexpected checkpoint layout")

    config = HubertConfig.from_pretrained(ROOT / "assets" / "base" / "contentvec")
    model = get_hubert_model_class()(config)

    # Hugging Face 4.5x stores the position conv through a weight-norm
    # parametrization; map fairseq's weight_g/weight_v directly into it.

    target = model.state_dict()
    mapped: dict[str, torch.Tensor] = {}
    missing_source: list[str] = []

    def cast(value):
        return value.detach().float() if isinstance(value, torch.Tensor) else value

    for key, tensor in target.items():
        source_key = key
        if key.startswith("feature_extractor.conv_layers."):
            parts = key.split(".")
            index = parts[2]
            if parts[3] == "conv":
                source_key = f"feature_extractor.conv_layers.{index}.0.weight"
            elif parts[3] == "layer_norm":
                source_key = f"feature_extractor.conv_layers.{index}.2.{parts[4]}"
        elif key == "feature_projection.projection.weight":
            source_key = "post_extract_proj.weight"
        elif key == "feature_projection.projection.bias":
            source_key = "post_extract_proj.bias"
        elif key == "feature_projection.layer_norm.weight":
            source_key = "layer_norm.weight"
        elif key == "feature_projection.layer_norm.bias":
            source_key = "layer_norm.bias"
        elif key == "encoder.pos_conv_embed.conv.bias":
            source_key = "encoder.pos_conv.0.bias"
        elif key == "encoder.pos_conv_embed.conv.parametrizations.weight.original0":
            source_key = "encoder.pos_conv.0.weight_g"
        elif key == "encoder.pos_conv_embed.conv.parametrizations.weight.original1":
            source_key = "encoder.pos_conv.0.weight_v"
        elif ".attention." in key:
            source_key = key.replace(".attention.", ".self_attn.")
        elif ".feed_forward.intermediate_dense." in key:
            source_key = key.replace(".feed_forward.intermediate_dense.", ".fc1.")
        elif ".feed_forward.output_dense." in key:
            source_key = key.replace(".feed_forward.output_dense.", ".fc2.")
        elif key.startswith("encoder.layers.") and ".layer_norm." in key:
            source_key = key.replace(".layer_norm.", ".self_attn_layer_norm.")

        if source_key in state and tuple(state[source_key].shape) == tuple(tensor.shape):
            mapped[key] = cast(state[source_key])
        elif key in state and tuple(state[key].shape) == tuple(tensor.shape):
            mapped[key] = cast(state[key])
        else:
            missing_source.append(key)

    result = model.load_state_dict(mapped, strict=False)
    print(f"mapped {len(mapped)}/{len(target)} tensors")
    print("missing (kept random):", len(missing_source))
    for key in missing_source[:12]:
        print("  ·", key)
    if result.unexpected_keys:
        print("unexpected:", result.unexpected_keys[:8])

    model.eval()
    with torch.no_grad():
        probe = torch.zeros(1, 16000)
        features = model(probe).last_hidden_state
    print("feature probe:", tuple(features.shape), float(features.mean()), float(features.std()))
    if not torch.isfinite(features).all():
        raise SystemExit("feature probe produced non-finite values")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    torch.save(model.state_dict(), args.output)
    print("saved", args.output, args.output.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
