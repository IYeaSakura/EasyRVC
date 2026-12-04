# EasyRVC

<p>
  <img src="docs/logo.png" width="76" alt="EasyRVC">
</p>

**本地 RVC 声音工作台**：声音转换、人声分离、取歌、TTS，以及可选的公网 API 与中转节点。

[![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110%2B-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![PyTorch](https://img.shields.io/badge/PyTorch-2.7%2B-EE4C2C?logo=pytorch&logoColor=white)](https://pytorch.org/)
[![License](https://img.shields.io/badge/License-MIT-3DA639)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20Linux-4B5563)](#本地安装)
[![No build step](https://img.shields.io/badge/WebUI-%E9%9B%B6%E6%9E%84%E5%BB%BA-8A2BE2)](web/)

简体中文 · [English](README.md)

> GitHub：<https://github.com/IYeaSakura/EasyRVC>
>
> Gitee 镜像：<https://gitee.com/IYeaSakura/ez-rvc>
>
> 作者主页：<https://sakurain.net>

![EasyRVC 浅色界面](docs/ui.png)

深色主题可随时切换，偏好保存在浏览器里：

![EasyRVC 深色界面](docs/ui-dark.png)

## 目录

- [能力](#能力)
- [两种远程方案](#两种远程方案)
- [本地安装](#本地安装)
- [模型下载](#模型下载)
- [本地使用](#本地使用)
- [方案 A：公网 EasyRVC 直接调用](#方案-a公网-easyrvc-直接调用)
- [方案 B：本地算力节点 + 公网 Relay](#方案-b本地算力节点--公网-relay)
- [算力节点设置页](#算力节点设置页)
- [Relay 对外 API](#relay-对外-api)
- [本地 API](#本地-api)
- [日志与研究数据](#日志与研究数据)
- [配置项速查](#配置项速查)
- [安全清单](#安全清单)
- [常见问题](#常见问题)
- [目录结构](#目录结构)
- [模型与授权](#模型与授权)

## 能力

| 模式 | 输入 | 处理 |
|---|---|---|
| **声音转换 · 纯人声** | 干声 | RVC → WAV |
| **声音转换 · 歌曲** | 带 BGM 的歌 | Demucs 分离 → 逐段 RVC → 混回伴奏 |
| **人声分离** | 歌曲 | 只输出人声 WAV + 伴奏 WAV，不加载 RVC |
| **取歌** | 歌名 / 歌手 / 链接 | B 站、网易云、QQ 音乐、酷狗搜索下载 → ffmpeg 抽取 44.1k 立体声 WAV |
| **TTS** | 文本 | Edge TTS / Windows SAPI → RVC 音色转换 |

其他能力：

- GPU / CPU 切换，F0 可单独放 CPU；
- 长音频默认 **60 秒分段并合并**，也可同时输出分段；
- 每个模型有推荐参数，手动调整后按模型记忆；
- A/B 试听、WAV/MP3、分段下载；
- 任务耗时、RTF、F0/推理拆分、峰值显存、结构化日志；
- 取歌结果一键「用于翻唱」，不需要重新上传；
- 取歌失败自动换源重试（如网易云 VIP 曲目 → B 站同曲视频）；
- 浅色 / 深色主题；
- 公网登录、API 密钥；
- 公网 Relay + 本地主动轮询，不需要给本地开入站端口。

> **实时变声已回归。** 新实现是窗口化流式管线：喂大上下文、只输出中段、用 SOLA 对齐接缝，
> 不再是旧版「400 ms 原始块直接塞进离线管线」的噪音路径。算法与延迟模型见
> [算法说明 Learning](web/learning.html#realtime)。

## 两种远程方案

```text
方案 A：公网直接部署

  API 客户端 / 浏览器
          │ HTTPS + 登录 / API Key
          ▼
  公网 EasyRVC（GPU 机器）
  登录页 + /api + 模型 + 音频设备


方案 B：本地算力节点 + 公网 Relay（推荐）

  API 客户端
      │ HTTPS + Relay API Key
      ▼
  公网 Relay（轻量，无模型）
      ▲
      │ 本地 Agent 主动 HTTPS 长轮询（出站）
      │
  本地 EasyRVC（GPU 机器，127.0.0.1）

  本地无需开放任何入站端口。
```

| 对比 | A 公网 EasyRVC | B 本地 + Relay |
|---|---|---|
| 显卡/模型位置 | 公网机器 | 本地 |
| 公网暴露 | 完整 EasyRVC | 轻量 Relay |
| 本地入站端口 | 需要 | 不需要 |
| 登录/密钥 | 内置登录 + 密钥 | Relay API Key |
| 适合 | 云 GPU 服务器 | 家里/公司 GPU |

---

## 本地安装

### 环境

- Python 3.12
- PyTorch 2.7–2.11
- Windows 10/11 或 Linux
- GPU 可选；CPU 也能跑，但慢

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1

# 根据驱动选择 CUDA 版本；下面以 CUDA 12.8 为例
pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu128

pip install -r requirements.txt
```

如果已有可用的 PyTorch 环境：

```powershell
C:\Users\Yae_S\.conda\envs\net_sakurain\python.exe -m venv --system-site-packages .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

验证：

```powershell
.\.venv\Scripts\python.exe -c "import torch; print(torch.__version__, torch.cuda.is_available(), torch.cuda.get_device_name(0))"
```

### 启动

```bash
python main.py
```

默认起在 <http://127.0.0.1:7860>，WebUI 和 `/api` 是同一个进程、同一个端口。

常用参数：

| 参数 | 作用 |
|---|---|
| `--port 8000` | 换端口 |
| `--no-open` | 不自动打开浏览器（服务器 / 远程） |
| `--reload` | 改代码自动重启（开发用） |
| `--public --password xxx` | 公网模式：登录页 + API 密钥 |
| `--data-dir D:/easyrvc-data` | 换数据目录 |

`scripts/run.ps1` 和 `scripts/run.bat` 仍然可用，它们只负责找到解释器再调用 `main.py`。

---

## 模型下载

```powershell
# 基础模型 + 大肥鱼 + Demucs
.\.venv\Scripts\python.exe scripts\download_models.py --all
.\.venv\Scripts\python.exe scripts\download_models.py --check

# 7 个 48 kHz 二次元女声（可选）
.\.venv\Scripts\python.exe scripts\download_anime_models.py --all

# 自带参数的 40 kHz 模型（可选）
.\.venv\Scripts\python.exe scripts\download_extra_models.py --all
```

模型权重不提交到 Git；下载后会出现在 `models/`，刷新页面即可在「音色模型」中选择。

---

## 导入自己的模型

打开 **关于 → 模型导入**，填写：

| 字段 | 说明 |
|---|---|
| 模型 ID | 2–32 位小写字母、数字、`-`、`_`，例如 `my-voice` |
| 显示名称 | 转换台/TTS 下拉框显示的名字 |
| RVC 权重 `.pth` | 必填，RVC v2/v1 均可，导入时读取采样率与版本 |
| 索引 `.index` | 可选，FAISS 256/768 维 |
| 描述 / 授权说明 | 本地展示与自己留存 |

导入后会写入：

```text
models/imported/<model-id>/model.pth
models/imported/<model-id>/model.index
models/imported/<model-id>/model.json
```

导入完成会出现在「音色模型」下拉框。默认参数是 `index 0.30 / protect 0.33 / RMS 1.00`，可手动调整并按模型记忆。

对应 API：

```http
POST /api/models/import
Content-Type: multipart/form-data

pth=@model.pth
index=@model.index        # 可选
model_id=my-voice
name=我的音色
description=本地导入
license=个人非商业
```

公网模式下该接口需要 `admin` 权限。

## 本地使用

### 转换

1. 「声音转换」选择模型、GPU/CPU、F0 设备；
2. 纯干声选 **纯人声**，整首歌选 **歌曲 · 保留伴奏**；
3. 长音频默认 **60 秒分段 / 合并为一首**；
4. 参数默认来自模型的 `recommended`，手动改过会按模型记忆；
5. 开始转换，完成后在进度区查看日志，在结果区试听/下载。

### 实时变声

选好麦克风与耳返设备、音色模型和延迟档，点 **开始变声** 即可。请戴耳机——这是实时耳返，
扬声器会立刻啸叫。流式链路会保留 0.6–1.6 秒的过去音频作为上下文，每次只输出 200–384 毫秒的
中段，用 SOLA 对齐接缝；推理跟不上时丢掉最旧的块，而不是让队列越堆越长。静音门会拦住环境底噪，
状态区实时显示输入输出电平、推理耗时、队列深度、欠载次数与 SOLA 偏移。
默认档位按“稳定性优先”调过：块长 320 ms、look-ahead 160 ms、交叉淡化 48 ms、偏移惩罚 0.02，
麦克风侧用有状态高通替代离线管线的零相位滤波（消除块边界瞬变），
并做广播式响度控制与 F0 范围自适应、倍频保护、索引检索时序平滑。
输出侧还有一条可关闭的后处理链（70 Hz 高通 → 软压缩 → 高频柔化 → tanh 限幅），
噪声门会跟踪噪声底并按“底噪 + 裕度”自动抬门限，
帧级清音保护让呼吸与气声少被换声；F0 后端另备 FCPE（需安装 `torchfcpe` 并提供权重）。
状态区会实时显示噪声底、门限与 SOLA 接缝相关度，方便量化接缝质量。
### 人声分离：五种算法可选

专业模式可以选择分离器：`HT-Demucs`（默认，快）、`HT-Demucs FT`（Demucs 内置的 4 模型融合，
**本项目内置的最优选项**）、`MDX Extra / MDX Extra (量化) / MDX`、`HT-Demucs 6 轨`、
`BS-RoFormer`（时频双轴注意力，人声 SDR 12.98，已内置权重与配置，实测可用）、以及
**`Ensemble`**——自动挑选可用成员并平均人声轨，不同架构的残差互不相关，因此能互相抵消。
分离器之外还提供**残留伴奏抑制**（维纳掩码，合成实验误差 −58%）与**人声降噪**（过抑制谱减）。
RoFormer 的模型代码按 `vendor/` 模式内置（MIT，见 `vendor/bs_roformer/README.md` 与
`vendor/bs_roformer_legacy/README.md`），权重与其同名 yaml 配置由
`scripts/download_models.py --separator-full` 下载；网络结构由 yaml 驱动，
加载时会自动在「当前版 / 2024 版」两份实现中挑能严格匹配权重的那一份。
`Mel-Band RoFormer` 的官方权重与现有公开实现均不匹配（其 linear attention
结构变动频繁），因此标为不可用并说明原因，而不是在分离到一半时崩溃。

### 代码结构

转换引擎已从 900 行的单文件拆成按职责分层的包：

```text
app/engine/          types（契约与异常）· loader（模型生命周期）· planner（分段与长度）
                     runner（作业执行顺序）· metrics（硬件采样）· __init__（RVCEngine 门面）
app/dsp.py           离线与实时共用的纯 DSP（高通 / 响度 / 压缩 / 后处理链）
app/realtime/        实时变声（配置 · DSP · 设备 · 转换 · 会话 · 管理）
app/separator.py     分离后端（Demucs 家族 / RoFormer / Ensemble）与后处理
vendor/rvc/          内置的 RVC 推理核心（沿用上游许可）
vendor/bs_roformer/  内置的 RoFormer 模型代码（MIT）
```

依赖方向单向：`runner → loader / planner`，`engine` 不依赖 `realtime`，`app/dsp.py` 被两者共用。

离线转换同样提供这批增强开关（F0 范围裁剪、倍频保护、索引检索时序平滑、帧级清音保护、
输出后处理链、响度归一化），在「专业模式 → 高级参数」里逐项开关；默认按离线推荐
（只开去伪音类、关闭会改变素材手感的后处理与响度），推荐值由 `GET /api/convert/recommended` 提供。
以上增强全部是**开关**而不是写死行为：新手档使用后端推荐的完整配置，专业档可以逐项关闭
（有状态滤波、响度归一化、F0 范围裁剪、倍频保护、检索平滑、自适应噪声门、清音保护、
输出后处理、SOLA 偏移惩罚），用于 A/B 对照；推荐配置由 `GET /api/realtime/recommended` 提供，
前后端共用同一份定义。算法说明页（`/learning.html`）的公式渲染使用**自托管**的 KaTeX
（`web/vendor/katex/`），因此离线部署也能正常排版。
Windows 下同一个设备会被多种音频接口（WASAPI / MME / DirectSound / WDM-KS）重复列出，
设备列表会按名称自动去重，只保留一项并标出接口数量。麦克风与耳返的采样率不必一致：
两端能共用且属于同一音频接口时走单条双工流，否则自动拆成两条独立流并在耳返侧重采样，
状态区会显示实际的两端采样率。WDM-KS 接口启动时常报 `PaErrorCode -9999`，此时会自动
按 WASAPI → MME → DirectSound → WDM-KS 轮换接口重试，仍失败则回退到系统默认设备并在
状态区标注，全部失败会提示改选设备或关闭占用程序。

要让别人听到，需要用虚拟声卡（VB-Cable / VoiceMeeter）把耳返设备接成麦克风。
`EASYRVC_ENABLE_REALTIME=0` 会隐藏标签页并让所有 `/api/realtime/*` 返回 404，适合没有音频硬件的部署。

### 人声分离

![EasyRVC 人声分离](docs/separation.png)

1. 打开「人声分离」；
2. 拖入歌曲；
3. 选择 GPU/CPU；
4. 完成后分别下载 **人声 WAV** 和 **伴奏 WAV**。

这一步不会加载 RVC 模型，只运行 Demucs。

### 取歌

1. 打开「取歌」；
2. 输入歌名 / 歌手 / 或直接粘贴链接，回车或点「搜索」；
3. 勾选音源（B 站 / 网易云 / QQ 音乐 / 酷狗 / 任意链接），默认全选；
4. 需要片段时填「片段起点」「片段时长」（秒），0 表示从头 / 整首；
5. 在结果里点某一条 → 节点开始下载并用 ffmpeg 抽取音频；
6. 完成后可试听、下载 WAV/MP3，或点「用于翻唱」直接进转换队列。

要点：

- 取歌在**算力节点**完成；中转节点只把任务转发给 Agent，自己不做网络请求；
- 搜索结果按标题相似度排序，翻唱 / 伴奏 / 曲谱 / AI 修复等版本会被降权；
- 取流失败会自动换下一个音源（最多 4 个候选），过程记录在任务日志里；
- 输出统一为 44.1 kHz 立体声 WAV（RVC 需要），另附 MP3；
- 网易云 / QQ 音乐的 VIP 曲目可能拿不到直链，此时会自动回退到 B 站；
- B 站需要 `yt-dlp`；
- 取歌任务不进「记录」页的统计和 CSV，只在「取歌 → 最近取歌」里保留。

#### 登录凭据（取 VIP 曲目）

取歌页搜索栏右侧的 **登录凭据** 会跳到 **设置 → 取歌音源**，那里是一张表单，可以给每个音源单独填 Cookie：

| 音源 | 能解决什么 |
|---|---|
| B 站 | 412 风控、需要登录的高码率音轨 |
| QQ 音乐 | VIP / 数字专辑曲目拿不到直链 |
| 网易云 | 会员音质；`MUSIC_U` 失效后普通曲目也会变差 |
| 酷狗 | 部分会员曲目 |
| 取歌代理 | 整个取歌链路走指定代理 |

填法有两种，二选一即可：

- 直接粘贴浏览器 DevTools 里复制的 `k=v; k2=v2` 字符串；
- 填浏览器插件导出的 `cookies.txt` 路径。

每行右侧都有 **测试**：它用平台自己的接口验一次（B 站 `/x/web-interface/nav`、网易云
`/api/nuser/account/get`；QQ 与酷狗则用一次真实搜索加 Cookie 字段检查），几秒内告诉你
「已登录 / Cookie 过期 / 缺少 qm_keyst / 代理不可达」。**测试不会保存**，确认有效再点保存，
「测试全部」会逐个跑一遍。

凭据保存在 `data/song_credentials.json`，只在本机，不会上传；保存后立即生效，不用重启。
表单里能单独清除某一项，也可以「全部清空」回退到环境变量。

同样的东西也可以用环境变量配置（适合容器 / 无 UI 场景）：
`EASYRVC_BILI_COOKIES`、`EASYRVC_QQ_COOKIES`、`EASYRVC_NETEASE_COOKIES`、
`EASYRVC_KUGOU_COOKIES`、`EASYRVC_SONG_PROXY`。**WebUI 保存的值优先于环境变量。**

### TTS

![EasyRVC TTS](docs/tts.png)

边缘 TTS 需要联网；Windows SAPI 完全离线。TTS 生成基础语音后，再走所选模型的 RVC 音色转换。

### 记录与历史

记录页列出所有已完成任务。点开某条后，详情对话框最前面是**试听区**：左边原始输入、右边转换结果，
各自带播放器，WAV / MP3 下载按钮就在旁边 —— 先听后看，不用滚到底部再往上找。再往下才是
时长、RTF、F0 / 推理耗时、显存峰值、参数和完整结构化日志。

每行带复选框和单行删除，所以清理要么「勾选 → 批量删除」，要么用「立即清理」按
**设置 → 存储与清理** 的限额扫一遍。删除会同时删掉记录、任务目录和散落文件；排队中或运行中的
任务会被跳过，而不是悄悄杀掉。

### 主题

右上角太阳/月亮按钮切换浅色/深色；首次跟随系统，之后记住选择。

### 设置与界面档位

![EasyRVC 设置](docs/settings.png)

所有配置都收在「设置」里，左侧是分区导航，右侧只显示当前分区：

| 分区 | 内容 |
|---|---|
| 起步 | 界面档位、当前状态（模型 / 设备 / 分离 / 音源）、三步上手 |
| 音色模型 | `models/` 扫描结果、导入 `.pth` + 可选 `.index`、**推荐组件**下载 |
| 取歌音源 | 各平台状态，以及带「测试」按钮的 Cookie / 代理表单 |
| 中转节点 | Relay 地址、Agent Token、启动 / 停止 / 测试 |
| 运行环境 | GPU、CUDA、PyTorch、FAISS 检测与 API 密钥 |
| 存储与清理 | 按天数 / 大小保留、当前占用、立即清理 |
| 外部工具 | FFmpeg / yt-dlp：自定义路径、测试、一键安装 |
| 接口与调试 | 接口清单与调试日志（仅专业档可见） |
| 关于 | 版本、仓库地址、模型授权 |

顶栏的 **新手 / 专业** 开关控制信息密度：

- **新手**：转换台只留音高与索引率，其余参数沿用模型推荐值；F0 算法、分段策略、保护率、
  音量包络全部折叠，设置里的「接口与调试」也会隐藏；
- **专业**：全部参数可见，高级参数默认展开。

档位和上次停留的分区都记在 `localStorage`，刷新页面不会跳回去。

### 推荐组件

![EasyRVC 设置](docs/settings.png)

**设置 → 音色模型 → 推荐组件** 列出本项目真正会用到的 5 个文件，标注大小与安装状态：

| id | 是什么 | 大小 |
|---|---|---|
| `pth` | 大肥鱼 RVC v2 权重 | 52.6 MB |
| `index` | 大肥鱼检索索引 | 30.5 MB |
| `contentvec` | ContentVec 编码器（缺了无法转换） | 180.4 MB |
| `rmvpe` | RMVPE 音高提取（最佳 F0 算法） | 172.8 MB |
| `separator` | Demucs `htdemucs` 分离权重 | 80.2 MB |

「下载缺失组件」会在后台起一条线程：断点续传、按顺序换镜像（先 `hf-mirror.com`，再
ModelScope；设 `EASYRVC_HF_ENDPOINT=https://huggingface.co` 可直连），每个文件下载完都校验
SHA-256 才算装好。页面打开时轮询 `GET /api/models/assets` 显示进度、速度与当前镜像；关掉标签页
不会中断下载。命令行 `python scripts/download_models.py` 用的是同一份清单。

### 存储与清理

**设置 → 存储与清理** 避免历史目录无限膨胀：

- **最长保存**（默认 **7 天**）与 **最大占用**（默认 **1 GB**），谁先触发就按最久远的先删；
- 其中一项填 `0` 表示不限制该项；
- 后台每 10 分钟扫一次，每个任务结束后也会扫；「立即清理」可以手动触发；
- 排队中 / 运行中的任务不会被删，只清理已完成记录及其目录。

### 外部工具

FFmpeg、yt-dlp 不再写死在代码里。**设置 → 外部工具** 会逐个显示：有没有找到、版本号、来源，
并允许填自定义路径或直接点「自动安装」：

| 工具 | 用在哪 | 自动安装 |
|---|---|---|
| FFmpeg | 音频解码兜底、取歌抽取与 MP3、Demucs | Windows：gyan.dev 的 zip；Linux：johnvansickle 静态 tar.xz |
| yt-dlp | B 站与任意链接音源 | 在当前 Python 环境里 `pip install -U yt-dlp` |

查找顺序（第一个能真正跑起来的生效）：

1. WebUI 里保存的路径（`data/tools.json`）；
2. 环境变量 `EASYRVC_FFMPEG`（容器场景用）；
3. `data/tools/bin/`：自动安装就放这儿，含 `ffmpeg` 与 `ffprobe`；
4. 项目旁的 `./bin/`；
5. 系统 `PATH`；
6. 常见位置：WinGet / Chocolatey / Scoop / `C://ffmpeg//bin`、B 站客户端自带的 ffmpeg、
   `/usr/bin`、`/usr/local/bin`、`/opt/homebrew/bin`。

「测试」不会保存，路径填错也不会弄坏正在跑的任务。安装是后台线程，支持断点续传与进度，
只写 `data/tools/bin`；启动时该目录会被加到 `PATH` 最前面，所以 Demucs、yt-dlp 的子进程也能找到。

---

## 方案 A：公网 EasyRVC 直接调用

适合把 EasyRVC 部署在云 GPU 机器上，让 API 客户端直接调用。

### 1. 启动公网模式

```powershell
$env:EASYRVC_PUBLIC="1"
$env:EASYRVC_ADMIN_PASSWORD="换成一个足够长的随机密码"
$env:EASYRVC_COOKIE_SECURE="auto"
.\scripts\run.ps1
```

- `EASYRVC_PUBLIC=1` 且缺少管理员密码时，服务会拒绝启动；
- `EASYRVC_COOKIE_SECURE=auto`：HTTPS 下自动启用 Secure cookie；
- 建议只监听 `127.0.0.1`，由 Caddy/Nginx 终止 HTTPS。

### 2. 登录与 API 密钥

浏览器打开首页会显示登录页。登录后：

**关于 → API 密钥 → 生成密钥**

密钥只在生成时显示一次，格式：

```text
ezrvc_xxxxxxxxxxxxxxxxx
```

也可以命令行生成：

```powershell
.\.venv\Scripts\python.exe scripts\create_api_key.py --name my-script --scopes read,convert
```

权限：

| Scope | 能力 |
|---|---|
| `read` | 状态、模型、任务、历史、下载 |
| `convert` | 转换、TTS、人声分离、取消任务 |
| `admin` | 管理密钥；自动拥有全部权限 |

### 3. 客户端认证

```http
Authorization: Bearer ezrvc_xxxxxxxxx
```

或：

```http
X-API-Key: ezrvc_xxxxxxxxx
```

浏览器登录使用 HttpOnly session cookie；脚本/服务建议用 API Key。

### 4. 调用示例

```bash
export EASYRVC_KEY="ezrvc_xxx"

curl -H "Authorization: Bearer $EASYRVC_KEY" \
  https://voice.example.com/api/system

curl -H "Authorization: Bearer $EASYRVC_KEY" \
  -F "file=@song.mp3" \
  -F "model_id=feiyu" \
  -F "device=gpu" \
  -F "keep_accompaniment=true" \
  https://voice.example.com/api/convert
```

返回 job 后轮询：

```bash
curl -H "Authorization: Bearer $EASYRVC_KEY" \
  https://voice.example.com/api/jobs/JOB_ID
```

完成后下载：

```bash
curl -H "Authorization: Bearer $EASYRVC_KEY" \
  -o result.wav \
  https://voice.example.com/api/jobs/JOB_ID/audio
```

### 5. Caddy 反向代理

```caddyfile
voice.example.com {
    reverse_proxy 127.0.0.1:7860
}
```

Nginx：

```nginx
server {
    listen 443 ssl http2;
    server_name voice.example.com;
    client_max_body_size 100m;

    location / {
        proxy_pass http://127.0.0.1:7860;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;
    }
}
```

代理没有传 `X-Forwarded-Proto` 时，显式设置：

```powershell
$env:EASYRVC_COOKIE_SECURE="1"
```

### 6. WebUI 的全部 API

公网模式与本地模式路由一致，只是 `/api/*` 外层加了认证：

```text
POST /api/convert
POST /api/separate
POST /api/tts
GET  /api/jobs/{id}
GET  /api/jobs/{id}/audio
GET  /api/jobs/{id}/audio?format=mp3
GET  /api/jobs/{id}/segments/{index}/audio
GET  /api/jobs/{id}/stems/{name}
GET  /api/jobs/{id}/logs
POST /api/jobs/{id}/cancel
GET  /api/system
GET  /api/models
GET  /api/history
GET  /api/history.csv
GET  /api/auth/status
POST /api/auth/login
POST /api/auth/logout
GET  /api/auth/keys
POST /api/auth/keys
DELETE /api/auth/keys/{id}
```

**实时变声**

```text
GET  /api/realtime/presets
GET  /api/realtime/devices
GET  /api/realtime/status
GET  /api/realtime/engine
POST /api/realtime/start
POST /api/realtime/stop
```

`POST /api/realtime/start` 的 JSON 体包括 `model_id`、`device`、`f0_device`、`input_device`、
`output_device`、`preset`，以及可选的窗口参数覆盖。公网模式下两个写接口需要 `admin`；
节点模式下只有 Agent 令牌能调用。`GET /api/realtime/devices` 只读取设备列表，不会打开音频流。

---

## 方案 B：本地算力节点 + 公网 Relay

这是推荐的个人部署方式：公网只暴露一个轻量 Relay，显卡和模型留在本地。

### 1. 公网 Relay 机器

Relay 只需要 Python + FastAPI，不需要 PyTorch、模型或显卡。

```bash
git clone https://github.com/IYeaSakura/EasyRVC.git
cd EasyRVC

python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-relay.txt
```

生成两把密钥：

```bash
python scripts/relay_keys.py
```

输出示例：

```text
RELAY_API_KEYS=relay_xxx
RELAY_AGENT_TOKEN=agent_xxx
```

启动：

```bash
export RELAY_API_KEYS="relay_xxx"
export RELAY_AGENT_TOKEN="agent_xxx"
export RELAY_PUBLIC_URL="https://relay.example.com"
export RELAY_DATA="./data/relay"

python -m uvicorn relay.server:app --host 0.0.0.0 --port 8080
```

Windows：

```powershell
$env:RELAY_API_KEYS="relay_xxx"
$env:RELAY_AGENT_TOKEN="agent_xxx"
$env:RELAY_PUBLIC_URL="https://relay.example.com"
.\scripts\run_relay.ps1
```

数据目录：

```text
data/relay/relay.db
data/relay/jobs/<job-id>/input.*
data/relay/jobs/<job-id>/output.wav
data/relay/jobs/<job-id>/output.mp3
data/relay/jobs/<job-id>/stem-*.wav
```

### 2. Relay 的 HTTPS

Caddy：

```caddyfile
relay.example.com {
    reverse_proxy 127.0.0.1:8080
    request_body {
        max_size 100MB
    }
}
```

Nginx：

```nginx
server {
    listen 443 ssl http2;
    server_name relay.example.com;
    client_max_body_size 100m;

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

防火墙只开放 `443`；`8080` 只监听本机或内网。

### 3. Linux systemd（Relay）

`/etc/systemd/system/easyrvc-relay.service`：

```ini
[Unit]
Description=EasyRVC Relay
After=network.target

[Service]
User=easyrvc
WorkingDirectory=/opt/EasyRVC
Environment=RELAY_API_KEYS=relay_xxx
Environment=RELAY_AGENT_TOKEN=agent_xxx
Environment=RELAY_PUBLIC_URL=https://relay.example.com
Environment=RELAY_DATA=/opt/EasyRVC/data/relay
ExecStart=/opt/EasyRVC/.venv/bin/python -m uvicorn relay.server:app --host 127.0.0.1 --port 8080
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now easyrvc-relay
sudo systemctl status easyrvc-relay
```

### 4. Relay 保持轻量

Relay 不需要 EasyRVC 的 WebUI、PyTorch、模型、Demucs 或音频设备。镜像只包含：

```text
relay/server.py
relay/config.py
relay/store.py
requirements-relay.txt
```

使用 Docker（推荐，公网机器无需装 Python）：

```bash
cp docker-compose.relay.yml docker-compose.yml
# 修改 relay 的 RELAY_API_KEYS / RELAY_AGENT_TOKEN
docker compose up -d --build
```

或手动：

```bash
docker build -f Dockerfile.relay -t easyrvc-relay .
docker run -d --name easyrvc-relay \
  -p 127.0.0.1:8080:8080 \
  -v easyrvc-relay-data:/data \
  -e RELAY_API_KEYS=relay_xxx \
  -e RELAY_AGENT_TOKEN=agent_xxx \
  easyrvc-relay
```

- 镜像基于 `python:3.12-slim`，装 `fastapi + uvicorn + multipart`；
- 只暴露任务/文件转发接口；
- 不需要 GPU；
- 公网只需 Caddy/Nginx 终止 HTTPS，8080 保持本机监听。

### 5. 本地算力节点

本地照常安装 EasyRVC、下载模型、启动：

```powershell
.\scripts\run.ps1
```

然后打开 **关于 → 中转节点**，填写：

| 字段 | 示例 | 说明 |
|---|---|---|
| **Relay 地址** | `https://relay.example.com` 或 `http://1.2.3.4:8080` | 只需域名或 IP:端口，不要带 `/api` |
| **Agent Token** | `agent_xxx` | Relay 的 `RELAY_AGENT_TOKEN` |
| **Agent ID** | `local-gpu` | 多台算力节点时保证唯一 |
| **显示名称** | `本地 3060` | Relay 状态里显示 |
| **本地 EasyRVC 地址** | `http://127.0.0.1:7860` | 本地服务端口；可点“使用当前页面地址” |
| **本地 API Key** | `ezrvc_xxx` | 仅当本地也开启 `EASYRVC_PUBLIC=1` 时填写 |
| **保存后自动启动 Agent** | 勾选 | 下次启动 EasyRVC 自动轮询 |
| **算力节点模式** | 勾选 | 锁定本地手动操作，只显示节点状态 / 当前任务 / 进度 / 最近任务 |

按钮：

- **保存**：写入 `data/relay_node.json`；勾选自动启动会立即检查本地 `/api/health` 并启动 Agent；
- **测试连接**：先保存，再检查本地 `/api/health` 并向 Relay 注册一次，显示延迟和上报模型数；
- **启动 / 停止**：手动控制本地 Agent 子进程；
- 下方显示 Agent 日志末尾和错误信息。

Agent 是 EasyRVC 启动的 **子进程**，通过出站 HTTPS 访问 Relay；不会在本地打开公网端口。

### 6. 命令行方式（可选）

不使用设置页时，也可以单独运行：

```powershell
$env:RELAY_URL="https://relay.example.com"
$env:RELAY_AGENT_TOKEN="agent_xxx"
.\.venv\Scripts\python.exe -m relay.agent --relay $env:RELAY_URL --token $env:RELAY_AGENT_TOKEN
```

或：

```powershell
.\scripts\run_agent.ps1
```

### 7. 用 Relay 的 API 调用

Relay 的客户端 API 与 EasyRVC 基本一致：

```bash
export RELAY_KEY="relay_xxx"

curl -H "Authorization: Bearer $RELAY_KEY" \
  -F "file=@song.mp3" \
  -F "model_id=feiyu" \
  https://relay.example.com/api/convert
```

TTS：

```bash
curl -H "Authorization: Bearer $RELAY_KEY" \
  -F "text=你好，今天也辛苦啦。" \
  -F "tts_engine=auto" \
  -F "model_id=nahida" \
  https://relay.example.com/api/tts
```

人声分离：

```bash
curl -H "Authorization: Bearer $RELAY_KEY" \
  -F "file=@song.mp3" \
  -F "device=gpu" \
  https://relay.example.com/api/separate
```

轮询任务和下载：

```bash
curl -H "Authorization: Bearer $RELAY_KEY" \
  https://relay.example.com/api/jobs/JOB_ID

curl -H "Authorization: Bearer $RELAY_KEY" \
  -o result.wav \
  https://relay.example.com/api/jobs/JOB_ID/audio
```

### 8. Relay 协议

Agent → Relay：

```text
POST /agent/register
GET  /agent/poll?wait=20
GET  /agent/jobs/{id}/input
POST /agent/jobs/{id}/heartbeat
POST /agent/jobs/{id}/progress
POST /agent/jobs/{id}/result
POST /agent/jobs/{id}/complete
POST /agent/jobs/{id}/fail
```

`/result` 回传 JSON（`song_search` 用它），`/complete` 回传文件（WAV / MP3 / 分段）。

Agent Token 放在：

```http
X-Agent-Token: agent_xxx
X-Agent-Id: local-gpu
```

客户端 → Relay：

```text
POST /api/convert
POST /api/separate
POST /api/tts
GET  /api/jobs/{id}
GET  /api/jobs/{id}/audio
GET  /api/jobs/{id}/segments/{index}
GET  /api/jobs/{id}/stems/{name}
POST /api/jobs/{id}/cancel
GET  /api/system
GET  /api/models
GET  /api/history
GET  /api/stats
```

Relay API Key 放在：

```http
Authorization: Bearer relay_xxx
```

### 9. 断线、重试与取消

- Agent 领取任务后每 **20 秒**上报一次心跳（下载输入、推理、上传结果期间都不中断）；
- 超过 `RELAY_AGENT_STALE_S`（默认 **120 秒**）没有心跳，`claimed` 或 `running` 的任务都会自动回到 `queued`，由下一个空闲 Agent 领取；
- 任务被重新分配后，原 Agent 的进度/完成请求会收到 HTTP 409，本地任务同时被取消，避免继续占用显卡；
- 客户端取消后，Agent 的完成请求同样会被拒绝（409）；
- `POST /agent/jobs/{id}/complete` 受 `RELAY_MAX_RESULT_MB` 限制，超限返回 413 并删除半截文件；
- Relay 数据在 `RELAY_DATA`，迁移时复制整个目录即可。

### 10. Relay 公网密钥管理

当前 Relay 的客户端密钥来自环境变量 `RELAY_API_KEYS`，适合个人/小团队：

```text
RELAY_API_KEYS=relay_key_1,relay_key_2
```

需要多租户、配额、Web 管理时，建议在 Relay 前加一层 API 网关，或后续扩展 Relay 的密钥表。

---

## 算力节点模式

![EasyRVC compute node](docs/node.png)

设置页勾选 **算力节点模式** 并保存后，WebUI 会切换成专用的节点面板：

- 隐藏转换、TTS、分离、历史等手动操作；
- 只显示 Relay 连接、Agent 心跳、队列、当前远端任务、转换/上传进度、日志和最近任务；
- 最近任务可点开试听、下载 WAV/MP3、查看该本地任务日志；
- 手动调用转换/TTS/分离/模型导入等本地接口会被拒绝（HTTP 423），只有内置 Agent 携带内部令牌可以执行；
- 顶部提供“退出节点模式”，退出后恢复正常 WebUI。

适合把机器交给远端调度时使用，避免误操作。

## 算力节点设置页

本地 EasyRVC 的 **设置 → 中转节点** 就是算力节点的通信设置页。它解决的是“我不想改环境变量、不想手写 agent 命令”的问题。

保存后配置文件：

```text
data/relay_node.json
```

Agent 日志：

```text
data/relay-agent.log
```

设置页会显示：

- Relay 地址（域名或 IP:端口）
- Token 是否已保存（不会回显明文）
- Agent 是否运行、PID
- 最近一次错误
- 最近 18 行 Agent 日志

保存后如果勾选自动启动，EasyRVC 下次启动会自动拉起 Agent；手动「停止」会关闭自动启动标记。

---

## 本地 API

### 转换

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
keep_accompaniment=true|false
segment_seconds=0|30|60|90|120
segment_action=merge|separate
vocal_gain_db=0
accompaniment_gain_db=0
model_id=feiyu
```

默认分段是 **60 秒 / merge**。`merge` 只输出合并后的整首；`separate` 在整首之外再写出每段文件（`metrics.segment_files` / `/api/jobs/{id}/segments/{index}/audio`）。

### 人声分离

```http
POST /api/separate
Content-Type: multipart/form-data

file=@song.mp3
device=gpu|cpu
```

完成后 `job.stems` 提供：

```text
/api/jobs/{id}/stems/vocals
/api/jobs/{id}/stems/accompaniment
```

### TTS

```http
POST /api/tts
Content-Type: multipart/form-data

text=你好
device=gpu
f0_device=cpu
pitch=0
tts_engine=auto|edge|sapi
voice=zh-CN-XiaoxiaoNeural
model_id=feiyu
```

### 中转节点设置 API

```text
GET  /api/relay/status
GET  /api/relay/config
PUT  /api/relay/config
POST /api/relay/start
POST /api/relay/stop
POST /api/relay/test
```

公网模式下，`GET` 需要 `read`，修改/启动/测试需要 `admin`。

### 模型

```text
GET  /api/models
POST /api/models/import
GET  /api/models/assets
POST /api/models/assets/download
POST /api/models/assets/cancel
```

`GET /api/models/assets` 返回推荐组件清单，带 `installed` 标记与实时下载进度；
`POST /api/models/assets/download` 接 `{"ids":["contentvec","rmvpe"]}`（空数组 = 所有缺失项），
在后台线程里下载；`cancel` 停止。公网模式下这三个接口都需要 `admin`。

### 任务与历史

```text
GET  /api/jobs/{id}
GET  /api/jobs/{id}/input
GET  /api/jobs/{id}/audio
GET  /api/jobs/{id}/audio?format=mp3
GET  /api/jobs/{id}/segments/{index}/audio
GET  /api/jobs/{id}/stems/{name}
GET  /api/jobs/{id}/logs
POST /api/jobs/{id}/cancel
POST /api/jobs/{id}/convert
GET  /api/history
GET  /api/stats
GET  /api/history.csv
DELETE /api/history/{job_id}
POST /api/history/delete
POST /api/history/cleanup
GET  /api/settings/retention
PUT  /api/settings/retention
```

`POST /api/jobs/{id}/convert` 用一条已完成任务（取歌结果、分离结果都行）作为输入新建转换，
不需要重新上传音频，参数与 `/api/convert` 相同（表单）。

历史维护：

```bash
# 单条删除（连目录一起删）
curl -X DELETE http://127.0.0.1:7860/api/history/3f2a91c0
# -> {"ok":true,"id":"3f2a91c0","freed_bytes":1823421}

# 批量删除；不存在或还在跑的 id 会被跳过，不会整体失败
curl -X POST http://127.0.0.1:7860/api/history/delete \
  -H "Content-Type: application/json" -d '{"ids":["3f2a91c0","8b71d4e2"]}'
# -> {"ok":true,"removed":2,"skipped":0,"freed_bytes":3646842}

# 当前限额与占用
curl http://127.0.0.1:7860/api/settings/retention
# -> {"ok":true,"days":7.0,"max_mb":1024.0,"jobs":42,"bytes":334178304}

# 保存限额，谁先触发谁生效；填 0 表示该项不限制；保存后立即扫一次
curl -X PUT http://127.0.0.1:7860/api/settings/retention \
  -H "Content-Type: application/json" -d '{"days":7,"max_mb":1024}'
# -> {"ok":true,"days":7.0,"max_mb":1024.0,"jobs":12,"bytes":98765432,
#     "sweep":{"removed":30,"freed_bytes":235412872,"kept":12,...}}

# 手动触发一次清理（规则与后台一致）
curl -X POST http://127.0.0.1:7860/api/history/cleanup
```

### 取歌

```text
GET  /api/songs/sources
POST /api/songs/search
POST /api/songs/fetch
GET  /api/songs/history
GET  /api/songs/credentials
PUT  /api/songs/credentials
DELETE /api/songs/credentials
POST /api/songs/credentials/test
```

搜索：

```bash
curl -X POST http://127.0.0.1:7860/api/songs/search \
  -H "Content-Type: application/json" \
  -d '{"query":"起风了","sources":["netease","bilibili"],"limit":8}'
```

返回 `{"ok":true,"search":{"id":"...","status":"done","results":[...],"errors":{...}}}`。

取歌（返回 job，和转换任务一样轮询 `GET /api/jobs/{id}`）：

```bash
curl -X POST http://127.0.0.1:7860/api/songs/fetch \
  -H "Content-Type: application/json" \
  -d '{"url":"https://music.163.com/song?id=1330348068","platform":"netease",
       "title":"起风了","query":"起风了","start":0,"duration":60}'
```

`start` / `duration` 为秒，`0` 表示整首；`fallback` 默认 `true`（失败自动换源）。

凭据（只回掩码，不回明文；公网模式下需要 `admin`）：

```bash
curl -X PUT http://127.0.0.1:7860/api/songs/credentials \
  -H "Content-Type: application/json" \
  -d '{"qq":"uin=123456; qm_keyst=xxx"}'

# 传空字符串 = 清除该项，回退到环境变量
curl -X PUT http://127.0.0.1:7860/api/songs/credentials \
  -H "Content-Type: application/json" -d '{"qq":""}'

# 只测试不保存：省略 value 就测当前生效的值
curl -X POST http://127.0.0.1:7860/api/songs/credentials/test \
  -H "Content-Type: application/json" -d '{"id":"netease","value":"MUSIC_U=xxx"}'
# → {"ok":true,"result":{"ok":true,"level":"vip","message":"网易云已登录：…","elapsed_ms":475}}
```

---

### 外部工具

```text
GET  /api/tools
PUT  /api/tools
POST /api/tools/test
POST /api/tools/install
POST /api/tools/cancel
```

```bash
# 每个依赖的当前状态
curl http://127.0.0.1:7860/api/tools

# 只测一个候选路径，不保存
curl -X POST http://127.0.0.1:7860/api/tools/test \
  -H "Content-Type: application/json" -d '{"id":"ffmpeg","path":"D:/ffmpeg/bin/ffmpeg.exe"}'

# 保存覆盖路径（空字符串表示清除）
curl -X PUT http://127.0.0.1:7860/api/tools \
  -H "Content-Type: application/json" -d '{"paths":{"ffmpeg":"D:/ffmpeg/bin/ffmpeg.exe"}}'

# 后台下载并解压 ffmpeg，或对 yt-dlp 执行 pip install
curl -X POST http://127.0.0.1:7860/api/tools/install \
  -H "Content-Type: application/json" -d '{"id":"ffmpeg"}'
```

`GET /api/tools` 会返回每个工具的 `status`（路径 / 版本 / 来源）与实时 `install` 进度。
公网模式下除 `GET` 外都需要 `admin`。

## 日志与研究数据

每个任务都有结构化日志：

```json
{
  "t": "2026-12-03T19:07:06.123+00:00",
  "elapsed_s": 12.3456,
  "stage": "inference",
  "level": "info",
  "message": "第 1/1 段 · 第 1/1 次：声码器推理 100%"
}
```

查看：

- WebUI 转换进度下方的「运行日志」；
- 记录页点击任务 → 详情 → 运行日志；
- `GET /api/jobs/{id}/logs`；
- CSV 的 `log_count`、`last_log`。

SQLite：`data/easyrvc.db`，一次 run 一行 CSV。

### DEBUG 排障日志

```powershell
$env:EASYRVC_LOG_LEVEL = "DEBUG"
.\scripts\run.ps1
```

日志文件：`data/easyrvc.log`（自动轮转，最多 3 份）。记录：

- HTTP 方法、路径、状态码、耗时、来源 IP
- 任务创建、阶段切换、参数、模型加载、分段、失败堆栈
- Demucs 命令与分离流程
- 模型导入、Relay 配置与 Agent 启停

查看：

- **关于 → 调试日志**（刷新 / 下载）
- `GET /api/debug/logs?lines=400`
- `GET /api/debug/logs/download`

公网模式下这些接口需要管理员权限。

Relay 单独设置 `RELAY_LOG_LEVEL=DEBUG`，日志写入 `RELAY_DATA/relay.log`。

---

## 配置项速查

### EasyRVC

| 变量 | 默认 | 说明 |
|---|---|---|
| `EASYRVC_PUBLIC` | `0` | `1` 开启登录/密钥 |
| `EASYRVC_ADMIN_PASSWORD` | 空 | 公网模式必填 |
| `EASYRVC_COOKIE_SECURE` | `auto` | `auto`/`1`/`0` |
| `EASYRVC_SESSION_HOURS` | `24` | 登录会话有效期 |
| `EASYRVC_DATA` | `./data` | 数据目录 |
| `EASYRVC_MODELS` | `./models` | 模型目录 |
| `EASYRVC_MAX_UPLOAD_MB` | `80` | 上传上限 |
| `EASYRVC_MAX_DURATION` | `600` | 音频时长上限 |
| `EASYRVC_ENABLE_REALTIME` | `1` | `0` 隐藏实时变声标签页并让 `/api/realtime/*` 返回 404 |
| `EASYRVC_SONG_FETCH` | `1` | `0` 关闭取歌 |
| `EASYRVC_SONG_SOURCES` | `bilibili,netease,qq,kugou` | 启用的音源 |
| `EASYRVC_SONG_DOWNLOAD_MB` | `200` | 单次取歌下载上限（字节预算） |
| `EASYRVC_SONG_PROXY` | 空 | 取歌走的 HTTP 代理，如 `http://127.0.0.1:7890` |
| — | — | 以上 5 项都能在「设置 → 取歌音源」里改，保存到 `data/song_credentials.json` 且优先于环境变量 |
| `EASYRVC_BILI_COOKIES` | 空 | B 站 Cookie（`cookies.txt` 路径或 `SESSDATA=...`） |
| `EASYRVC_QQ_COOKIES` | 空 | QQ 音乐 Cookie，VIP 曲目需要 |
| `EASYRVC_NETEASE_COOKIES` | 空 | 网易云 Cookie（`MUSIC_U` 等），会员音质需要 |
| `EASYRVC_KUGOU_COOKIES` | 空 | 酷狗 Cookie，部分会员曲目需要 |
| `EASYRVC_LOG_LEVEL` | `INFO` | `DEBUG` 输出详细排障日志 |
| `EASYRVC_RETENTION_DAYS` | `7` | 历史保留天数初始值，`0` 表示不限 |
| `EASYRVC_RETENTION_MB` | `1024` | 历史占用上限初始值（MB），`0` 表示不限 |
| `EASYRVC_FFMPEG` | 空 | ffmpeg 路径覆盖；WebUI「外部工具」里保存的值优先 |
| `EASYRVC_HF_ENDPOINT` | `https://hf-mirror.com` | 组件下载的镜像根地址 |
| `TORCH_HOME` | `./.cache/torch` | Demucs 缓存 |

两个保留值只是**初始**策略；在「设置 → 存储与清理」保存过之后，以 `data/retention.json` 为准。

### Relay

完整模板见 [`docs/remote.env.example`](docs/remote.env.example)。

| 变量 | 说明 |
|---|---|
| `RELAY_API_KEYS` | 客户端密钥，逗号分隔 |
| `RELAY_AGENT_TOKEN` | Agent 注册/领取令牌 |
| `RELAY_PUBLIC_URL` | 对外 URL |
| `RELAY_DATA` | SQLite 与任务文件目录 |
| `RELAY_MAX_UPLOAD_MB` | 客户端上传上限 |
| `RELAY_MAX_RESULT_MB` | Agent 回传结果上限（默认 400，10 分钟立体声 WAV 约 106MB） |
| `RELAY_AGENT_STALE_S` | Agent 心跳超时秒数，超时后任务重新排队（默认 120） |
| `RELAY_SEARCH_WAIT_S` | 搜索请求等待 Agent 的秒数，超时返回 pending 由前端轮询（默认 15） |
| `RELAY_SEARCH_TTL_S` | 搜索结果保留秒数，之后由清理任务删除（默认 1800） |
| `RELAY_MAX_CLIP_S` | 取歌片段时长上限，节点另有自己的上限（默认 600） |
| `RELAY_LOG_LEVEL` | `INFO` / `DEBUG`，写入 relay.log |
| `RELAY_CORS_ORIGINS` | 可选，逗号分隔 |

### 本地 Agent

| 变量/字段 | 说明 |
|---|---|
| `RELAY_URL` / 设置页 Relay 地址 | 域名或 IP:端口 |
| `RELAY_AGENT_TOKEN` / Agent Token | Relay 令牌 |
| `RELAY_AGENT_ID` / Agent ID | 节点唯一 ID |
| `EASYRVC_URL` / 本地 EasyRVC 地址 | 默认 `http://127.0.0.1:7860` |
| `EASYRVC_API_KEY` / 本地 API Key | 本地公网模式时使用 |

---

## 安全清单

- 公网必须 HTTPS；
- `EASYRVC_ADMIN_PASSWORD` 用长随机密码，不要用默认值；
- API Key 只放在服务端环境变量，不写前端；
- `RELAY_AGENT_TOKEN` 和 `RELAY_API_KEYS` 不要提交 Git；
- 本地 EasyRVC 保持 `127.0.0.1`，不要直接映射到公网；
- Relay 只开放 443，8080 只监听本机/内网；
- 反向代理传 `X-Forwarded-Proto`；
- 定期轮换密钥；吊销旧 key；
- 实时变声的 `start` / `stop` 仅 admin 可用，算力节点模式下会被锁；WebUI 保持本机监听，
  对外传声请用虚拟声卡而不是远程开麦克风；
- 模型和生成的音频可能涉及角色/声音版权，仅用于合法、非商业的个人创作。

---

## 常见问题

### 登录后仍然 401

- 检查是否 HTTPS；`EASYRVC_COOKIE_SECURE=1` 时 HTTP 不会发送 cookie；
- 本地 HTTP 测试可设 `EASYRVC_COOKIE_SECURE=0`；
- 反向代理没传 `X-Forwarded-Proto` 时手动设 `EASYRVC_COOKIE_SECURE=1`；
- API 脚本请用 `Authorization: Bearer ezrvc_...`，不要依赖 cookie。

### 公网 Relay 返回 401

```text
Authorization: Bearer relay_xxx
```

确认 Relay 的 `RELAY_API_KEYS` 包含这个值，且没有多余空格。

### 设置页“测试连接”失败

- Relay 地址不要带 `/api`；
- 检查域名解析、端口、防火墙；
- 检查 Agent Token 与 Relay 的 `RELAY_AGENT_TOKEN` 一致；
- 如果是自签证书，客户端需要信任证书。

### Agent 启动了但 Relay 看不到模型

- 本地 EasyRVC 是否运行在设置页填写的地址；
- 本地如果开了公网模式，填写本地 API Key；
- 查看「中转节点」下方 Agent 日志；
- 等下一次 heartbeat（最长约 30 秒）。

### 任务一直 queued

- Agent 是否在线；
- Agent 日志是否有 poll 错误；
- Relay 的 `data/relay/jobs` 是否可写。

### 任务一直 claimed / running

Agent 每 20 秒发一次心跳；超过 `RELAY_AGENT_STALE_S`（默认 120 秒）没有心跳，claimed 和 running 的任务都会自动重新排队。若仍卡住，检查 Agent 日志、本地转换队列以及 Relay 的时钟。

### CUDA OOM

- 显存较小时把 F0 设为 CPU；
- 长歌用 60 秒分段；
- 关闭其他显存占用程序；
- 必要时切 CPU。

### Demucs 很慢 / 失败

- 确认 `scripts/download_models.py --separator` 已执行；
- 首次加载会慢；
- `HF_HUB_OFFLINE=1` 已由代码设置，避免联网重试。

---

## 测试

`tests/` 覆盖音频读写、分段规划、Relay 队列状态机（含心跳超时回收）、取歌的标题排序与换源规则、
Relay 取歌转发（搜索 / 结果通道 / 历史隔离 / 清理）、音源凭据的优先级与掩码、转换参数校验，
不需要 GPU、模型权重或网络：

```bash
python -m pytest tests -q
```

---

## 目录结构

```text
main.py              启动入口：python main.py 起 WebUI + API
app/                 FastAPI 后端
  main.py            应用装配：lifespan / 中间件 / 静态文件（约 200 行）
  api/               HTTP 层，一个关注点一个路由模块
    deps.py          AppState 依赖容器、鉴权、错误映射
    auth_routes.py   登录 / 密钥
    system_routes.py 健康检查 / 系统信息 / 调试日志
    model_routes.py  模型列表与导入
    relay_routes.py  中转节点控制
    realtime_routes.py 流式变声接口
    convert_routes.py 转换 / 分离 / TTS / 用结果再转换
    song_routes.py   取歌搜索、取歌、取歌历史、凭据探测
    job_routes.py    任务查询、文件下载、记录统计与保留策略
    tool_routes.py   外部工具状态 / 覆盖 / 探测 / 安装
  services/          业务服务层
    conversion.py    ConversionSettings：唯一的转换参数校验入口
    uploads.py       UploadService：流式落盘 + 时长校验
    errors.py        ServiceError（带 HTTP 状态码）
  jobs/              任务队列
    base.py          TaskRunner ABC + TaskContext
    tasks.py         ConvertTask / SeparateTask / FetchTask
    manager.py       JobManager：default(GPU) / io 两条队列
  songfetch/         取歌（只在算力节点运行）
    base.py          Source ABC、Candidate、标题排序规则
    registry.py      SourceRegistry：新增平台 = 一个子类 + 一次注册
    bilibili.py netease.py qq.py kugou.py link.py
    media.py         ffmpeg 抽取 44.1k WAV / 切片 / MP3
    http.py ytdlp.py 网络与 Cookie 工具
    credentials.py   音源 Cookie / 代理（WebUI 可改，优先于环境变量）
    probe.py         凭据有效性探测（设置页「测试」按钮的后端）
    service.py       SongService：搜索排序、下载、换源、转码
  auth.py            登录 / API Key
  relay_node.py      算力节点 Relay 配置与 Agent 子进程
  tools.py           外部工具：发现 / 覆盖 / 探测 / 自动安装（ffmpeg、yt-dlp）
  engine.py          RVC / 分离 / 分段 / 混音
  realtime/          流式变声（分层 OOP）
    config.py        校验后的不可变参数 + 延迟档
    dsp.py           环形缓冲、静音门、SOLA 拼接、重采样、限幅
    devices.py       PortAudio 设备发现与双工流工厂
    converter.py     可复用的模型 / FAISS 单窗口适配器
    session.py       音频回调 + 推理线程 + 运行指标
    manager.py       供 HTTP 层使用的生命周期管理
web/                 WebUI（原生 HTML/CSS/JS，零构建，ES 模块）
  js/main.js         入口：绑定各功能并决定首屏
  js/nav.js          标签页路由与进入钩子
  js/core/           dom / format / api / toast / state / waveform / logs
  js/features/       theme auth system models controls prefs level convert
                     separate songs tts realtime relay research settings
                     credentials assets tools 登录凭据 / 组件下载 / 外部工具
learning.html        算法说明页（含图表，页脚有入口）
  theme.css          浅色/深色主题层
relay/               公网 Relay 与本地 Agent
  server.py          Relay 装配（中间件 / 生命周期）
  api/               client / job / song / agent 四组路由 + deps
  store.py           Relay SQLite（含 result / 能力列与按 kind 过滤）
  agent.py           本地轮询 Agent（编排：领取 → 处理 → 回传）
  handlers.py        TaskHandler ABC，每种任务一个处理器
  local_api.py       本机节点 HTTP 客户端
  uploader.py        结果回传（wav / mp3 / stems / segments）
vendor/rvc/          Applio RVC 推理核心
scripts/             模型/启动/推送/密钥脚本
models/              模型权重与 model.json
assets/base/         ContentVec、RMVPE
docs/                截图与示例环境变量
tests/               单元测试（pytest，无需 GPU）
data/                SQLite、任务、日志（运行时生成）
```

---

## 路线图

- **音色训练**：预留 `TrainingJob` 任务封装，覆盖素材质检、HuBERT/F0 特征缓存、训练子进程、
  检查点导出与质量门禁（SECS / CER / F0CORR）。目前尚未接入 UI，设计见
  [算法说明](web/learning.html#training)。
- **更快的 F0**：FCPE 权重作为可下载资产发布后，可在同一 `F0Backend` 接口下替换 RMVPE。
- **备选引擎**：`ChunkConverter` 是接入 Seed-VC 等零样本引擎的接缝，不影响会话与 DSP 层。
- **更好的分离**：`SeparationBackend` 后续可加 BS-RoFormer 后端。

## 模型与授权

EasyRVC 是一个本地小工具，与 FeiyuVoice 模型作者、RVC Project、Applio 均无隶属关系，除下列条款外
也不额外授予任何权利。

### 音色模型

当前可用：

- 大肥鱼 FeiyuVoice
- 芙宁娜、纳西妲、花火、爱莉希雅、三月七
- 胡桃、八重神子
- 猫白灵、诗萌、梁芷柔、秧秧

模型权重**不提交 Git**，由 `python scripts/download_models.py` 或设置页「推荐组件」下载。授权：

- **FeiyuVoice-RVC v2（W61）**，作者 Esmerubphire 与 FeiyuVoice 贡献者
  （[Hugging Face](https://huggingface.co/Esmerubphire/FeiyuVoice-RVC)、
  [ModelScope](https://modelscope.cn/models/Esmerubphire/FeiyuVoice-RVC)）：模型仓库自带的
  `NOTICE.md` 明确声明**不对权重、检索索引、角色形象、原始录音或本地创作材料授予任何开源或商用
  许可**。因此该模型**仅限个人非商业使用**。原始声音来自 B 站 UP 主 **星落落_oi**
  （<https://space.bilibili.com/30584746/>），其授权覆盖模型训练，见模型包内 `COPYRIGHT.md`。
  下载后的文件位于 `models/feiyu/`，与上游 `NOTICE.md`、`COPYRIGHT.md`、`README.md` 放在一起；
- 二次元模型：CC-BY-NC 4.0，角色/语音版权归原权利方；
- Richopera 模型：个人非商业，禁止二次配布，发布作品需按模型卡署名；
- Demucs `htdemucs` 权重按上游研究/非商业条款使用。

### 代码与预训练组件

- **EasyRVC 应用代码**：MIT，见 [LICENSE](LICENSE)；
- **Applio** RVC 推理代码：MIT，<https://github.com/IAHispano/Applio>；精简副本在 `vendor/rvc/`，
  上游许可在 `vendor/LICENSE-Applio.txt`；
- **RVC Project**：<https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI>；
- **ContentVec** 编码器：<https://github.com/auspicious3000/contentvec>；
- **RMVPE** 音高提取：<https://github.com/yxlllc/RMVPE>；
- **FAISS**、**PyTorch**、**Transformers**、**FastAPI**、**miniaudio**、**lameenc**、**yt-dlp**
  各自遵循其自身许可；
- **Demucs** 分离代码为 MIT，`htdemucs` 预训练权重由 Meta 以研究/非商业用途发布，商用前请自行
  核对上游条款；
- **Edge TTS** 是微软在线语音服务的客户端，**Windows SAPI** 使用本机已安装的语音；其服务与
  语音条款叠加适用于本项目许可。

权重许可与代码许可是两件事：MIT 的运行时不会让音色模型变成 MIT。

各模型细则见 `models/feiyu/NOTICE.md`、`models/anime/NOTICE.md`、`models/extra/*/NOTICE.md`。

### 免责

这是一个研究与实验工具，输出质量取决于输入录音、模型、音高参数与硬件。**请勿用于冒充他人或
制造误导性音频**；取得声音权利方同意并遵守当地法律由使用者自行负责。
