# EasyRVC

**大肥鱼声音实验室** · 一个带 WebUI 的本地 RVC 音频转换工具，PyTorch + FastAPI 驱动。

> 仓库：<https://gitee.com/IYeaSakura/ez-rvc>

上传一段干净人声，选择 **GPU** 或 **CPU**，把声音转换成 **大肥鱼（FeiyuVoice-RVC v2）**。所有推理在本机完成；每次转换都会记录耗时、RTF、F0/推理拆分、峰值显存等数据，适合做性能对比和实验记录。

![EasyRVC WebUI](docs/ui.png)

## 功能

- **本地 RVC 推理**：ContentVec 内容特征 + RMVPE 音高 + FAISS 索引 + HiFi-GAN 声码器。
- **GPU / CPU 可切换**：WebUI 顶部直接选设备，任务级生效；切换时自动重载模型并单独记录加载耗时。
- **F0 设备可选**：6GB 显存默认把 RMVPE 放在 CPU，vocoder 留在 GPU，显著降低显存峰值。
- **研究级记录**：RTF、Speed×、F0 耗时、推理耗时、模型加载、峰值显存、CPU 占用、段数，全部持久化到 SQLite。
- **重复运行基准**：同一输入可跑 1 / 3 / 5 次，输出每次的明细与均值。
- **A/B 试听**：原声与大肥鱼结果并排波形 + 播放器，支持 WAV / MP3 下载。
- **历史与 CSV**：按设备/状态筛选，一键导出每次 run 的 CSV。
- **零前端构建**：原生 HTML/CSS/JS，无 CDN、无 Node 依赖。
- **轻量依赖**：音频解码走 miniaudio，不要求系统安装 FFmpeg。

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

如果本机已有可用的 PyTorch 环境（例如 conda `net_sakurain`），可以复用：

```powershell
C:\Users\Yae_S\.conda\envs\net_sakurain\python.exe -m venv --system-site-packages .venv
.\.venv\Scripts\python.exe -m pip install miniaudio lameenc faiss-cpu psutil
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

会下载并校验：

| 文件 | 用途 | 大小 |
|---|---|---:|
| `models/feiyu/FeiyuVoice-RVC-v2.pth` | 大肥鱼 RVC v2 权重 | 52.6 MB |
| `models/feiyu/FeiyuVoice-RVC-v1.index` | 匹配的 FAISS 索引 | 30.5 MB |
| `assets/base/contentvec/pytorch_model.bin` | ContentVec 编码器 | 360.8 MB |
| `assets/base/predictors/rmvpe.pt` | RMVPE 音高模型 | 172.8 MB |

下载器支持断点续传与 SHA-256 校验；`--model` / `--base` 可只下其中一部分。若 Hugging Face 直连不稳定，默认使用 `hf-mirror.com`，可用 `EASYRVC_HF_ENDPOINT` 覆盖。

如果 378MB 的 ContentVec 下载反复中断，可以改用 190MB 的 fairseq 检查点：

```powershell
# 下载 hubert_base.pt 后转换为 Transformers 格式
.\.venv\Scripts\python.exe scripts\convert_contentvec.py assets\base\contentvec\hubert_base.pt
.\.venv\Scripts\python.exe scripts\download_models.py --check
```

转换结果会写入 `assets/base/contentvec/pytorch_model.bin`，并生成 `converted.json` 校验标记；`--check` 会识别这条路径。

### 3. 启动

```powershell
.\scripts\run.ps1 -Open
# 或
.\scripts\run.bat
```

打开 <http://127.0.0.1:7860>。API 文档在 <http://127.0.0.1:7860/docs>。

## 使用

1. 拖入或选择一段 **干净人声**（WAV / MP3 / FLAC / OGG；建议 10–60 秒，最长 10 分钟）。
2. 选择推理设备：
   - **GPU**：快，适合批量/长音频；
   - **CPU**：无需显卡，速度较慢但完全可用。
3. 选择 F0 设备：6GB 显存建议 **CPU**（省显存）；显存充足可选 GPU。
4. 按需调整音高、索引率、保护、RMS 混合；选择 RMVPE 或轻量 YIN。
5. 点击 **开始转换**，等待进度完成；试听、下载或去“研究数据”导出记录。

### 6GB 显存建议

RTX 3060 Laptop 6GB 做非实时翻唱完全够用。优先：

- F0 设备 = **CPU**；
- 先跑 10–30 秒片段确认参数；
- 关闭浏览器硬件加速、游戏和其他占显存程序；
- 如遇 OOM：缩短输入、切 CPU 模式，或降低并发（本工具默认单任务串行）。

## 研究数据

![EasyRVC research dashboard](docs/research.png)

每次任务写入 `data/easyrvc.db`，同时保留输出文件在 `data/jobs/<id>/`。

| 指标 | 含义 |
|---|---|
| `elapsed_s` | 单次 run 的墙钟耗时（不含模型加载） |
| `rtf` | `elapsed_s / 音频时长`，越低越快；0.5 表示 10 秒音频用 5 秒 |
| `speed_x` | 音频时长 / 耗时 |
| `f0_s` | 音高提取耗时 |
| `inference_s` | ContentVec + FAISS + 声码器推理耗时 |
| `index_s` | FAISS 索引读取/检索耗时 |
| `peak_vram_mb` | 单次 run 的 PyTorch 峰值 allocated 显存（含已加载模型） |
| `model_load_s` | 设备切换/模型加载耗时；缓存命中为 0 |
| `cpu_percent` | run 结束时的系统 CPU 占用（psutil） |

`RTF` 不计模型加载；页面的“总耗时”也不含加载，加载单独展示。这样比较 1/3/5 次 run 时不会被首次加载污染。

CSV：`GET /api/history.csv`，一次 run 一行，方便 pandas / Excel 分析。

## API

```http
POST /api/convert
Content-Type: multipart/form-data

file=@input.wav
device=gpu|cpu
f0_device=cpu|gpu
pitch=0
index_rate=0.3
protect=0.33
rms_mix=1.0
f0_method=rmvpe|yin
runs=1|3|5
model_id=feiyu
```

返回 `job`；轮询 `GET /api/jobs/{id}`，完成后：

- `GET /api/jobs/{id}/audio` → WAV
- `GET /api/jobs/{id}/audio?format=mp3` → MP3
- `GET /api/jobs/{id}/input` → 原音频
- `POST /api/jobs/{id}/cancel` → 取消
- `GET /api/system` → GPU、模型、资源状态
- `GET /api/stats` / `GET /api/history` / `GET /api/history.csv`

## 架构

```
web/ (vanilla HTML/CSS/JS)
        │  fetch / FormData
        ▼
app/main.py  FastAPI routes / static files
        │
        ├── app/jobs.py     单 worker 队列、进度、取消、结果 URL
        ├── app/engine.py   设备切换、模型加载、计时、显存统计
        ├── app/audio.py    miniaudio 解码 / WAV 写入 / 波形 / MP3
        ├── app/db.py       SQLite jobs 表 + CSV 数据
        └── app/config.py   模型清单、路径、限制
                │
                ▼
vendor/rvc/  Applio RVC 精简推理核心（MIT）
   ├── ContentVec (transformers HubertModelWithFinalProj)
   ├── RMVPE / YIN 音高
   ├── FAISS 索引检索
   └── Synthesizer (HiFi-GAN, 40 kHz, RVC v2)
```

## 目录

```
app/                 FastAPI 后端
web/                 WebUI
vendor/rvc/          RVC 推理核心 + Applio LICENSE
vendor/wheels/       离线安装用的 wheel（可选）
scripts/             下载、启动脚本
models/feiyu/        大肥鱼权重、索引、模型 NOTICE
assets/base/         ContentVec、RMVPE
data/                SQLite、上传与输出（运行时生成）
docs/                截图
```

## 已验证

本机：**RTX 3060 Laptop 6GB / i7-12700H / 16GB RAM / PyTorch 2.11.0+cu128**。

| 模式 | 输入 | 模型加载 | 转换（均值） | RTF | 峰值显存 |
|---|---|---:|---:|---:|---:|
| GPU + RMVPE(CPU)，3 runs | 10.1 s | 7.1 s | 0.839 s | **0.083** | 1034 MB |
| CPU + RMVPE(CPU)，1 run | 10.1 s | 0.9 s | 5.895 s | **0.583** | — |

GPU 三次 run 分别为 `1.237 s / 0.637 s / 0.643 s`；第一次包含 cuDNN/workspace 预热，后两次稳定在约 0.64 s。GPU 相对 CPU 的实测加速比约 **6–7×**（同输入、同模型、F0 都在 CPU；会随预热和后台负载浮动）。

内容保真抽查：用 Windows 中文听写引擎识别原声与转换结果，原声得到“你好欢迎来到大沸宇的声音实验室”，转换结果得到“你好欢迎来到大随意的声音实验室”——句子主体与节奏保留，目标专名受音色转换影响出现偏差。这是 ASR 的粗略抽查，不是音质评分；请以实际试听为准。

## 限制与注意

- 模型仅限 **个人、非商业用途**；详见 `models/feiyu/NOTICE.md` 与 `NOTICE.md`。
- 这是离线、非实时工具，不包含实时变声/直播链路。
- 输入越干净、越接近目标音域，效果越好；伴奏、混响、多人声会明显降低质量。
- 索引 `.index` 需要 `faiss-cpu`；未安装时仍可转换，但索引检索关闭，音色相似度会下降。
- 不要用本工具冒充他人或制作欺骗性音频；请取得声音权利人的同意。

## 许可

EasyRVC 应用代码：MIT（见 `LICENSE`）。
RVC 推理核心：Applio MIT（见 `vendor/LICENSE-Applio.txt`）。
大肥鱼模型、索引、角色身份与原始录音：按模型仓库 NOTICE/COPYRIGHT，**不随 MIT 代码授权**。
