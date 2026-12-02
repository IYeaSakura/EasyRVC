# EasyRVC notices and attribution

EasyRVC is a small, local RVC voice-conversion lab. It is not affiliated with
the FeiyuVoice model authors, the RVC Project, or Applio.

## Model assets

- **FeiyuVoice-RVC v2 (W61)** by Esmerubphire and FeiyuVoice contributors:
  <https://huggingface.co/Esmerubphire/FeiyuVoice-RVC>
  (mirror: <https://modelscope.cn/models/Esmerubphire/FeiyuVoice-RVC>).
- The model repository's `NOTICE.md` states that **no blanket open-source or
  commercial-use license is granted for the model, retrieval index, character
  identity, source recordings, or locally authored material**. EasyRVC does not
  grant any additional rights. Treat the model as **personal, non-commercial
  use only** unless the publisher gives you other terms.
- The original voice source is Bilibili creator **星落落_oi**
  (<https://space.bilibili.com/30584746/>). Their authorization covers the
  model training, as documented in the model package's `COPYRIGHT.md`.
- The downloaded model files are kept under `models/feiyu/` together with the
  upstream `NOTICE.md`, `COPYRIGHT.md`, and `README.md`.

## Code and pretrained components

- **Applio** RVC inference code: MIT license, <https://github.com/IAHispano/Applio>.
  A trimmed copy lives in `vendor/rvc/`; the upstream license is in
  `vendor/LICENSE-Applio.txt`.
- **RVC Project**: <https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI>.
- **ContentVec** encoder: <https://github.com/auspicious3000/contentvec>.
- **RMVPE** pitch estimator: <https://github.com/yxlllc/RMVPE>.
- **FAISS**, **PyTorch**, **Transformers**, **FastAPI**, **miniaudio**, and
  **lameenc** retain their own licenses.
- **Demucs** separation code is MIT; the `htdemucs` pretrained weights are
  distributed by Meta for research/non-commercial use. EasyRVC uses them only
  for local, personal song separation; check the upstream Demucs model terms
  before commercial use.
- **Edge TTS** is a client for Microsoft's online speech service; **Windows
  SAPI** uses the locally installed Windows voices. Their service/voice terms
  apply in addition to this project's license.

The model weights and the code licenses are separate. An MIT-licensed runtime
does not make the voice model MIT-licensed.

## No warranty

This is a research and experimentation tool. Output quality depends on the
input recording, the model, pitch settings, and hardware. Do not use it to
impersonate people or to create deceptive audio. You are responsible for
obtaining consent from the voice owner and for complying with applicable law.
