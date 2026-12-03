# EasyRVC

**大肥鱼声音实验室** · 一个带 WebUI 的本地 RVC 声音工具，PyTorch + FastAPI 驱动。

> GitHub 主仓库：<https://github.com/IYeaSakura/EasyRVC>
>
> Gitee 镜像：<https://gitee.com/IYeaSakura/ez-rvc>

上传人声、整首歌，或者直接打字 / 对着麦克风说话，把声音变成 **大肥鱼（FeiyuVoice-RVC v2）**。所有推理在本机完成；每次任务都会记录耗时、RTF、F0/推理拆分、峰值显存等数据，适合做性能对比和实验记录。

![EasyRVC WebUI](docs/ui.png)

## 五种模式

| 模式 | 输入 | 处理链路 |
|---|---|---|
| **转换台 · 纯人声** | 干声 WAV/MP3/FLAC/OGG | RVC → WAV |
| **转换台 · 歌曲** | 带 BGM 的整首歌 | Demucs 分离人声/伴奏 → 逐段 RVC → 混回伴奏 → 立体声 WAV |
| **人声分离** | 歌曲 | Demucs → 人声 WAV + 伴奏 WAV（不做 RVC） |
| **TTS 文转声** | 文本 | Edge TTS / Windows SAPI 生成基础人声 → RVC → 大肥鱼语音 |
| **变声器** | 麦克风 | 实时分块 RVC → 耳机耳返（PortAudio） |

GPU / CPU 在转换台、TTS 和变声器里都可以切换；6GB 显存建议把 F0 提取放在 CPU。

## 核心能力

- **歌曲保留 BGM**：Demucs `htdemucs` 分离 vocals / no_vocals，只转换人声，再按原时间轴混回伴奏，输出 44.1 kHz 立体声。
- **长音频分段**：30 / 60 / 90 / 120 秒一段，优先在低能量处切开；可合并成一首，也可以同时输出每段结果。
- **人声分离**：只提取人声和伴奏，适合先拿干声或伴奏。
- **TTS 文转声**：优先 Edge TTS（自然停顿），失败自动回退 Windows SAPI（完全离线）；随后用 RVC 转成肥鱼音色。
- **实时变声器**：麦克风输入 + 耳机耳返，可选 120/200/300/400 ms 分段；实时电平、延迟、欠载统计。
- **GPU / CPU 切换**：任务级选择设备；模型加载耗时单独记录。
- **F0 设备可选**：6GB 显存默认 RMVPE 在 CPU，声码器在 GPU，实测峰值约 1.0 GB。
- **研究级记录**：RTF、Speed×、分离耗时、F0、推理、混音、模型加载、峰值显存、CPU 占用、分段数。
- **A/B 试听 / 分段下载 / CSV 导出 / 历史筛选**。
- **零前端构建**：原生 HTML/CSS/JS，无 CDN、无 Node 依赖。

## 快速开始

### 1. 环境

推荐 Python 3.12 + PyTorch 2.7–2.11。

```powershell
# 在项目根目录
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1

# 先装与驱动匹配的 PyTorch（示例：CUDA 12.8）
pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu128

pip install -r requirements.txt
```

如果本机已有可用 PyTorch 环境（例如 conda `net_sakurain`）：

```powershell
C:\Users\Yae_S\.conda\envs\net_sakurain\python.exe -m venv --system-site-packages .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

验证：

```powershell
.\.venv\Scripts\python.exe -c "import torch; print(torch.__version__, torch.cuda.is_available(), torch.cuda.get_device_name(0))"
```

### 2. 下载模型

```powershell
.\.venv\Scripts\python.exe scripts\download_models.py --all
.\.venv\Scripts\python.exe scripts\download_models.py --check
```

| 文件 | 用途 | 大小 |
|---|---|---:|
| `models/feiyu/FeiyuVoice-RVC-v2.pth` | 大肥鱼 RVC v2 权重 | 52.6 MB |
| `models/feiyu/FeiyuVoice-RVC-v1.index` | 匹配的 FAISS 索引 | 30.5 MB |
| `assets/base/contentvec/pytorch_model.bin` | ContentVec（Transformers fp16，ModelScope） | 180.4 MB |
| `assets/base/predictors/rmvpe.pt` | RMVPE 音高模型 | 172.8 MB |
| `.cache/torch/hub/checkpoints/955717e8-8726e21a.th` | Demucs htdemucs 分离权重 | 80.2 MB |

`--model` / `--base` / `--separator` 可以只下载其中一部分。ContentVec 默认从 ModelScope 拉取，比 HuggingFace 378 MB 原版更小、更稳定；如果仍失败，可用 `scripts/convert_contentvec.py` 转换 190 MB 的 fairseq `hubert_base.pt`。

### 额外二次元女声模型（可选）

```powershell
.\.venv\Scripts\python.exe scripts\download_anime_models.py --list
.\.venv\Scripts\python.exe scripts\download_anime_models.py --all
```

从 ModelScope 的 `aihobbyist/RVC_Model_Collection` 精选 7 个 **48 kHz RVC v2** 中文女声：

| ID | 角色 | 来源作品 | 索引 |
|---|---|---|---|
| `furina` | 芙宁娜 · Furina | 原神 | 30 MB |
| `nahida` | 纳西妲 · Nahida | 原神 | 30 MB |
| `sparkle` | 花火 · Sparkle | 崩坏：星穹铁道 | 100 MB |
| `elysia` | 爱莉希雅 · Elysia | 崩坏3 | 129 MB |
| `march7` | 三月七 · March 7th | 崩坏：星穹铁道 | 30 MB |
| `hutao` | 胡桃 · Hu Tao | 原神 | 30 MB |
| `yae` | 八重神子 · Yae Miko | 原神 | 30 MB |

这些模型使用 **CC-BY-NC 4.0**，角色/语音版权归米哈游等原权利方，仅限个人非商业二次创作，禁止二次配布。下载后会自动写入 `models/anime/<id>/model.json`，刷新页面即可在转换台、TTS、变声器的模型下拉框中选择。

![EasyRVC model library](docs/models.png)

### 更多“自带参数”的模型

```powershell
.\.venv\Scripts\python.exe scripts\download_extra_models.py --list
.\.venv\Scripts\python.exe scripts\download_extra_models.py --all
```

| ID | 角色 | 来源 | 采样率 | 作者给出的参数 |
|---|---|---|---:|---|
| `maobailing` | 猫白灵 · Maobailing | 原创合成声线 | 40 kHz | 索引 0.60 / 保护 0.40 / RMS 0.50 / RMVPE |
| `shimeng` | 诗萌 · Shimeng | 《透明的她与真实的我》 | 40 kHz | 索引 0.75 / RMVPE |
| `liangzhirou` | 梁芷柔 · Liang Zhirou | 《候鸟》 | 40 kHz | 索引 0.75 / RMVPE |
| `yangyang` | 秧秧 · Yangyang | 《鸣潮》 | 40 kHz | 索引 0.75 / RMVPE |

四个模型均已下载并校验。`shimeng` / `liangzhirou` / `yangyang` 使用 Richopera Voice Model License v2.0（个人非商业、禁止二次配布）；`maobailing` 使用 Apache-2.0。

Richopera 模型发布作品时需按模型卡署名：诗萌 `角色cv：可可味`，梁芷柔 `角色cv：酒儿`，秧秧 `角色cv：虫虫`，语音模型均写 `Richopera`。各模型的 `README` / `PARAMS.md` / `LICENSE` 和 `NOTICE.md` 会一并下载到模型目录。

### 3. 启动

```powershell
.\scripts\run.ps1 -Open
# 或
.\scripts\run.bat
```

打开 <http://127.0.0.1:7860>。API 文档在 <http://127.0.0.1:7860/docs>。

## 使用说明

### 转换台（歌曲 / 纯人声）

1. 拖入音频；带 BGM 的歌选 **歌曲 · 保留伴奏**，干声选 **纯人声**。
2. 选择推理设备与 F0 设备；6GB 显存建议 F0 = CPU。
3. 长音频可选 **30 / 60 / 90 / 120 秒**分段；输出方式选“合并为一首”或“同时输出分段”。
4. 参数：
   - 切换模型时自动应用该模型的 `recommended` 参数；
   - 手动调整后会按模型分别记住，切回来仍然是你的配置；
   - 点 **模型推荐** 恢复该模型的起始值，点 **清晰优先** 使用 0.5 / 0.5 / 0.5；
   - 大肥鱼使用作者清单里的 0.30 / 0.33 / 1.00；二次元 48k 合集没有逐角色官方参数，默认值是起始预设，建议按素材微调。
5. 开始转换；歌曲模式会先显示“人声分离”，完成后输出立体声 + BGM。

### 每个模型的参数不一样吗？

是。`index_rate`、`protect`、`rms_mix` 和音高取决于训练集、索引密度、角色音色和输入素材：

- `index_rate` 越高越贴目标音色，但过高可能吞字；
- `protect` 越高越保留清辅音和呼吸，太高会保留过多原声；
- `rms_mix` 越高越贴固定响度，低一些更保留原始强弱；
- 男声转女声通常需要 +12 左右的音高，女声转女声一般 0。

EasyRVC 把推荐值和用户覆盖值都放在 `model.json` / 浏览器本地：切换模型自动带出，修改后按模型记忆。TTS 和实时变声也会读取同一套推荐值。

### 人声分离

![EasyRVC separation](docs/separation.png)

1. 打开 **人声分离** 标签，拖入歌曲；
2. 选 GPU / CPU，点击“开始分离”；
3. 完成后分别试听/下载 **人声 WAV** 和 **伴奏 WAV**，不会加载 RVC 模型。

### TTS 文转声


![EasyRVC TTS](docs/tts.png)

1. 输入最多 1200 字，选择 TTS 引擎和基础声线。
2. 选择音色转换设备（GPU/CPU）与 F0 设备。
3. 点击生成；Edge TTS 需要联网，SAPI 完全离线但机械感更强。
4. 生成完成后试听 / 下载 WAV 或 MP3。

### 变声器

![EasyRVC realtime](docs/realtime.png)

1. 选择麦克风和耳返输出设备（建议耳机/声卡，避免扬声器回授）。
2. 分段延迟默认 400 ms；追求更低延迟可试 200 ms，CPU 模式通常无法实时。
3. 点击“启动变声器”，首次会加载模型；说话时观察 MIC/OUT 电平。
4. 实时面板显示延迟、推理帧、欠载；停止后释放音频设备。

## 设备与性能建议

RTX 3060 Laptop 6GB 实测：

- 歌曲 266 s，Demucs + 5 段 RVC + 混音：总耗时 **46.3 s**，端到端 RTF **0.174**，峰值显存约 **1.0 GB**。
- 70 s 歌曲，3 段：总耗时 **12.8 s**，RTF **0.182**；其中分离 7.6 s、混音 0.3 s。
- 10 s TTS 转声：RVC 约 **1.2 s**，RTF **0.29**。
- 实时变声：400 ms 分段，实测端到端延迟约 **0.65–0.7 s**；GPU 推荐，CPU 可能跟不上。

6GB 省显存建议：

- F0 设备 = **CPU**；
- 先跑 10–30 秒片段确认参数；
- 关闭浏览器硬件加速、游戏和其他占显存程序；
- 长歌用 60 s 分段，避免单段激活过大。

## 研究数据

![EasyRVC research dashboard](docs/research.png)

每次任务写入 `data/easyrvc.db`，输出保存在 `data/jobs/<id>/`。

| 指标 | 含义 |
|---|---|
| `total_s` | 端到端耗时，含分离、分段 RVC、混音（不含模型加载） |
| `rtf` | `total_s / 音频时长`，越低越快 |
| `rvc_rtf` | 仅 RVC 推理的 RTF |
| `separation_s` | Demucs 人声/伴奏分离耗时 |
| `mix_s` | 人声与伴奏混音耗时 |
| `f0_s` | 音高提取耗时 |
| `inference_s` | ContentVec + FAISS + 声码器推理耗时 |
| `peak_vram_mb` | 单次 run 的 PyTorch 峰值 allocated 显存 |
| `model_load_s` | 模型加载耗时；缓存命中为 0 |
| `cpu_percent` | run 结束时的系统 CPU 占用 |

CSV：`GET /api/history.csv`，一次 run 一行。

## API

### 离线转换

```http
POST /api/convert
Content-Type: multipart/form-data

file=@input.mp3
device=gpu|cpu
f0_device=cpu|gpu
pitch=0
index_rate=0.3
protect=0.33
rms_mix=1.0
f0_method=rmvpe|yin
runs=1|3|5
keep_accompaniment=true|false
segment_seconds=0|30|60|90|120
segment_action=merge|separate
vocal_gain_db=0
accompaniment_gain_db=0
```

### 人声分离（仅提取音轨）

```http
POST /api/separate
Content-Type: multipart/form-data

file=@song.mp3
device=gpu|cpu
```

返回普通 job；完成后 `job.stems` 提供 `vocals` / `accompaniment` 下载地址。

### TTS

```http
POST /api/tts
Content-Type: multipart/form-data

text=你好，我是大肥鱼。
device=gpu
f0_device=cpu
pitch=0
tts_engine=auto|edge|sapi
voice=zh-CN-XiaoxiaoNeural
```

### 实时变声

```http
GET  /api/realtime/devices
POST /api/realtime/start
Content-Type: application/json
{ "device":"gpu", "f0_device":"cpu", "input_device":1, "output_device":6,
  "chunk_ms":400, "monitor_gain":1.0, "pitch":0, "index_rate":0.3, "protect":0.33 }

GET  /api/realtime/status
POST /api/realtime/stop
```

任务接口：

- `GET /api/jobs/{id}` → 状态 / 进度 / metrics / segments
- `GET /api/jobs/{id}/audio` → WAV
- `GET /api/jobs/{id}/audio?format=mp3` → MP3
- `GET /api/jobs/{id}/segments/{index}/audio` → 分段 WAV
- `POST /api/jobs/{id}/cancel`
- `GET /api/system` / `GET /api/stats` / `GET /api/history` / `GET /api/history.csv`

## 架构

```
web/ (vanilla HTML/CSS/JS)
        │ fetch / FormData
        ▼
app/main.py  FastAPI routes / static files
        │
        ├── app/jobs.py      单 worker 队列、进度、取消、分段结果
        ├── app/engine.py    设备切换、分离/分段/混音编排、计时、显存
        ├── app/separator.py Demucs 分离 + 人声/伴奏混音
        ├── app/tts.py       Edge TTS / Windows SAPI
        ├── app/realtime.py  麦克风 PortAudio 实时变声 + 耳返
        ├── app/audio.py     miniaudio 解码 / 立体声 WAV / 波形 / MP3
        ├── app/db.py        SQLite jobs 表 + CSV 数据
        └── app/config.py    模型清单、路径、限制
                │
                ▼
vendor/rvc/  Applio RVC 精简推理核心（MIT）
```

## 目录

```
app/                 FastAPI 后端
web/                 WebUI
vendor/rvc/          RVC 推理核心 + Applio LICENSE
scripts/             下载、二次元/自带参数模型、ContentVec 转换、启动脚本
models/feiyu/        大肥鱼权重、索引、模型 NOTICE
assets/base/         ContentVec、RMVPE
docs/                截图
data/                SQLite、上传与输出（运行时生成）
```

## 已知限制

- RVC 只转换人声，不“理解”音乐；歌曲模式必须先分离，否则 BGM 会被当成内容，导致发音模糊且 BGM 消失。现在默认歌曲模式会自动分离并混回。
- 歌唱咬字受原唱、音域、模型训练集影响。清晰度优先时可试“清晰优先”参数，或降低 `index_rate`。
- 实时变声是分块推理，默认 400 ms 分段约有 0.65–0.7 s 延迟；CPU 模式通常无法实时。请戴耳机避免啸叫。
- TTS 的 Edge 引擎需要联网；SAPI 离线但机械感更强。两者的 GPU/CPU 选择作用于后续 RVC 音色转换。
- 模型仅限 **个人、非商业用途**；Demucs `htdemucs` 权重同样按上游研究/非商业条款使用。详见 `models/feiyu/NOTICE.md` 与 `NOTICE.md`。

## 许可

EasyRVC 应用代码：MIT（见 `LICENSE`）。
RVC 推理核心：Applio MIT（见 `vendor/LICENSE-Applio.txt`）。
大肥鱼模型、索引、角色身份与原始录音：按模型仓库 NOTICE/COPYRIGHT，**不随 MIT 代码授权**。

## 远程调用

EasyRVC 提供两种远程方式，详见 [docs/REMOTE.md](docs/REMOTE.md)：

1. **公网 EasyRVC**：设置 `EASYRVC_PUBLIC=1` 和 `EASYRVC_ADMIN_PASSWORD`，WebUI 登录后可在「设置 → API 密钥」生成 `ezrvc_...` 密钥；整个 `/api` 都支持用 `Authorization: Bearer` 调用。
2. **本地 + 公网 Relay**：公网运行 `relay.server`，本地运行 `relay.agent` 主动轮询。Relay 对外提供 `/api/convert`、`/api/tts`、`/api/jobs/...`，本地不需要开放入站端口。

```powershell
# 生成 Relay 密钥
.\.venv\Scripts\python.exe scripts\relay_keys.py
# 公网 Relay
.\.venv\Scripts\python.exe -m uvicorn relay.server:app --host 0.0.0.0 --port 8080
# 本地 Agent（另开一个终端）
.\.venv\Scripts\python.exe -m relay.agent --relay https://relay.example.com --token agent_xxx
```

实时变声器现在使用单一的 duplex 音频流，按模型实际目标采样率重采样（48 kHz 模型不再被错误地按 40 kHz 处理），并加入 120 ms 上下文和 30 ms 边界交叉淡化。默认 400 ms 分段；降低到 200/300 ms 会减少延迟但增加欠载风险。

