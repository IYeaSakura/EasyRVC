# bs_roformer (legacy, 0.4.1)

Source: <https://github.com/lucidrains/BS-RoFormer> — packaged as
`BS-RoFormer` 0.4.1 (released 2024-04-21). Author: Phil Wang.
License: **MIT** (see `vendor/bs_roformer/LICENSE`).

## Why two copies

The published checkpoints of 2024 (`model_bs_roformer_ep_317_sdr_12.9755`,
`model_mel_band_roformer_ep_3005_sdr_11.4360`) were trained with the model
of that time. Later releases of the library restructured the attention
block (`branch`, gated XSA) and introduced hyper-connections, which changes
the parameter names — a newer implementation cannot load these weights.

`app/separator.py` therefore keeps both:

* `vendor/bs_roformer` — the current release, for recent checkpoints;
* `vendor/bs_roformer_legacy` — 0.4.1, for the 2024 checkpoints.

The loader picks the right one by looking at the parameter names inside the
checkpoint, so nothing has to be configured by hand.

## Local changes

None. The inference loop (chunking, masking, overlap-add) lives in the
project, not here.
