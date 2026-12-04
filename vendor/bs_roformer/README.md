# bs_roformer (vendored)

Source: <https://github.com/lucidrains/BS-RoFormer> — packaged as
`BS-RoFormer` 1.4.2 on PyPI. Author: Phil Wang. License: **MIT**
(see `LICENSE` in this directory).

## Why it is vendored

The separation pipeline depends on the BS-RoFormer and Mel-Band RoFormer
architectures. Keeping the model code inside the project (the same way
`vendor/rvc` holds the RVC inference core) means:

- the separator works without a second, optional `pip install` step;
- the project does not silently change behaviour when PyPI releases a new
  version of the package;
- the exact architecture that the published checkpoints were trained with is
  pinned to this repository.

## Local changes

None of the model code was modified. `app/separator.py` only imports
`bs_roformer.bs_roformer.BSRoformer` and
`bs_roformer.mel_band_roformer.MelBandRoformer`; the chunked inference loop
(masking, overlap-add, taper) lives in the project, not here.

## Weights

The checkpoints are **not** in the repository. Download them into
`assets/base/separators/`:

| File | Source | Reported vocal SDR |
| --- | --- | --- |
| `bs_roformer.ckpt` | `1Mohammad/model_bs_roformer` on Hugging Face (`model_bs_roformer_ep_317_sdr_12.9755.ckpt`) | 12.98 |
| `mel_band_roformer.ckpt` | `empz/mel_band_roformers` on Hugging Face (`mel_band_roformer_vocals.ckpt`) | 10.98 |

`scripts/download_models.py --separator` fetches both the Demucs and the
RoFormer weights.

## Remaining third-party requirements

`einops`, `einx`, `beartype`, `hyper-connections` and `librosa` stay as
ordinary pip dependencies — they are general purpose and not specific to
this project.
