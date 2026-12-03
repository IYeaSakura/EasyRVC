---
license: other
license_name: richopera-voice-model-license-v2.0
license_link: LICENSE.md
pipeline_tag: audio-to-audio
base_model: IAHispano/Applio
base_model_relation: finetune
language:
  - zh
tags:
  - rvc
  - svc
  - voice-conversion
  - applio
---

# 鸣潮 秧秧 中配 RVC v2（Applio）

[English](README.md)

## 模型概述

这是一个基于 RVC v2 架构训练的中文歌声/语音转换（SVC）模型。

注意，它与我上传的 [秧秧 GPT-SoVITS 模型](https://huggingface.co/Richopera/Yangyang-gpt-sovits-v2proplus)不同——

**它与 GPT-SoVITS 模型的本质区别**：GPT-SoVITS 是"文字进、语音出"（TTS）；本模型是"人声进、换音色出"（SVC）——不接受文字输入，而是把一段已有的人声音频，转换为本角色的音色。最常见的场景是**歌声翻唱**：输入任意歌手的演唱，输出秧秧演唱的版本。

## 模型信息

| 项目 | 内容 |
|---|---|
| 角色 / 作品 | 秧秧 ·[《鸣潮》](https://mc.kurogames.com/main/)（中配） |
| 角色配音 | 虫虫 |
| 任务类型 | 歌声/音色转换（SVC） |
| 模型架构 | RVC v2 · 40kHz · HiFi-GAN |
| 预训练底模 | RVC 官方 v2 底模 |
| 训练框架 | [Applio](https://github.com/IAHispano/Applio) |
| 音高提取 | rmvpe |
| 特征嵌入 | ContentVec |
| 训练轮数 / 步数 | 200 epochs / 82,400 steps（batch 8） |
| 训练数据 | 1,269 个文件 · 119.6 分钟 · 约 3,294 个切片 |
| 训练日期 | 2026-09-22 |
| 版本 | v1.0.0 |

## 文件说明

| 文件 | 大小 | 说明 |
|---|---|---|
| `Yangyang_<轮次>e_<步数>s.pth` × 20 | ≈55 MB / 个 | 全部训练快照：10e、20e … 200e，每 10 轮一个 |
| `Yangyang.index` | 991 MB | **全量检索索引（推荐）**，313,847 帧细粒度检索，20 个快照通用 |
| `Yangyang_compressed.index` | 31.6 MB | 压缩索引（1 万质心），体积小、加载快；转音/过渡处的瑕疵比全量版更多 |

> **用哪个快照？** 本模型在 **80e** 出现训练过程的最低 loss（16.473），之后进入平台期。建议先对比 **200e、150e、80e** 三档，听见差别再定。
>
> **两个索引怎么选？** 音质优先用 `Yangyang.index`（全量）；磁盘或显存紧张、只做快速试听时可用 `Yangyang_compressed.index`。两个索引都适用于全部快照，每次只加载一个。

## 如何使用

### 部署步骤（以 Applio 为例）

1. 在 Applio 根目录下新建文件夹 `logs\Yangyang\`
2. 把要试的快照 `.pth`（可以全部 20 个）和**其中一个索引**复制进去——`Yangyang.index` 为全量（推荐），`Yangyang_compressed.index` 为压缩备用
3. 索引与快照放在同一目录——Applio 会按文件名前缀自动配对，换快照不用重选索引
4. 启动 WebUI → 打开「推理（Inference）」标签页 → 点「刷新模型与 indexes（Refresh models and indexes）」→ 在「声音模型（Voice Model）」下拉里选快照

然后在推理页设置：

- 「索引文件（Index File）」建议确认选中的是 `Yangyang.index`（全量）；若自动配到了 `Yangyang_compressed.index`，手动改选
- 「音高提取算法（Pitch extraction algorithm）」选 `rmvpe`
- 「特征检索比例（Search Feature Ratio）」设 `0.75`
- 「音高（Pitch）」参考下方变调指南

### 输入素材

上传**已分离的人声干声**（例如用 UVR / MSST 等工具从歌曲中提取的人声轨）。带伴奏的原始歌曲会严重劣化效果。需要混音时，请在转换完成后再加伴奏。

## 推荐参数与变调指南

| 参数（英文界面 / 中文界面） | 推荐值 | 说明 |
|---|---|---|
| Search Feature Ratio / 特征检索比例 | 0.75 | 0.5–0.75 之间按听感微调 |
| Pitch extraction algorithm / 音高提取算法 | rmvpe | 默认即可 |
| Formant Shifting / 共振峰移位 | 关 | 模型自带目标共振峰 |
| Split Audio / 分割音频 | 开 | 长音频必需 |

**模型音高统计**（训练集 rmvpe 逐帧实测）：

| 指标 | 数值 |
|---|---|
| 中位（基准线） | 238 Hz |
| 窗口 p10–p90 | 188–310 Hz |
| 歌唱舒适区（基准 +4.5 半音估算） | ≈309 Hz |

上面的 p10–p90 是训练数据统计，不是歌唱的硬性范围。建议从 Pitch 0 开始，分别试听主歌和副歌，再按听感以 1–2 个半音微调，不要套用“男转女 +12”。

- 女声中音区原唱通常填 **−2 ~ −4**
- 男声原唱通常 **+5 ~ +8**，**不要默认 +12**
- 低于 188 Hz 会发闷、出气泡音；高于 310 Hz 较多时副歌容易挤卡、带电音

**实测变调参考**（按窗口测算并经试听校准）：

| 曲目 | 原唱 | 推荐 Pitch |
|---|---|---|
| 身骑白马 | 徐佳莹 | −4 |
| 非人哉 | 洛天依 | −4 |
| 谁知爱是什么 | 方大同 | +7 |

> 以上为起点，实际请以 ±1–2 半音试听为准。秧秧的窗口偏窄，高音区余量有限，副歌强的歌建议多试低半音。

## 模型效果

### 干声

| 曲目 | 原唱 | Pitch（半音） | 试听 |
|---|---|---:|---|
| 身骑白马 | 徐佳莹 | −4 | [试听](https://img.imgbed.dev/file/1795205693456_riding_a_white_horse_yangyang_minus4_vocals.m4a) |

## 训练数据

- 音源：玩家自发整理的高质量音频，覆盖剧情语音与角色档案
- 规模：1,269 个文件 · 119.6 分钟 · 自动切片后约 3,294 段
- 训练集是本项目规模最大的单人语音数据集之一，覆盖场景与情绪较全

## 训练细节

| 项 | 值 |
|---|---|
| 采样率 | 40,000 Hz |
| 声码器 | HiFi-GAN |
| 批处理大小 | 8 |
| 总轮数 | 200 epochs（82,400 步） |
| 最终 loss_gen | 25.572（80e 时最低 16.473） |
| 训练环境 | 云实例 · RTX 5090 24GB |
| 总耗时 | 约 3 小时 20 分（稳定 1 分钟/轮） |

## 已知限制

1. **窗口偏窄**：188–310 Hz，比多数同项目模型窄，副歌特别高的歌需要向下降调，音色会随之偏移。
2. **高音区余量有限**：越过 310 Hz 较多时会出现挤卡、电音；身骑白马这类歌在 −2/−3 档有 17–33% 的帧越上沿。
3. **必须使用干声**：输入带伴奏或强混响的音频，输出会出现明显杂音与音色崩坏。
4. **转音/颤音仍是 RVC 通病**：转音密集的歌咬字会明显劣化；抒情慢歌表现最好。
5. **训练集为语音素材**：歌唱能力来自 RVC v2 底模，长音与高音表现受底模决定。

## 更新日志

- **v1.0.0**（2026-09-22）：首发。200 epochs / 82,400 steps；公开全部 20 个训练快照 + 全量索引（991MB）

## 引用与致谢

- [RVC (Retrieval-based-Voice-Conversion)](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI)
- [Applio](https://github.com/IAHispano/Applio)
- [RMVPE](https://github.com/yxlllc/DDSP-SVC)
- [虫虫老师](https://space.bilibili.com/1981409)

## 使用限制

本模型采用 **Richopera Voice Model License v2.0**（[简体中文](LICENSE.md) · [English](LICENSE_en.md)）。允许个人非商业使用，并允许按要求署名后非商业发布生成作品。未经事先书面许可，不得再分发原始权重或衍生权重。
- 建议自行确认原始音频、角色形象和配音表演在【当前】的授权范围。
- 本模型与任何相关权利方（包括库洛游戏与配音演员）无官方关联。
- 请勿将本模型用于违法、侵权、欺诈或冒充他人的用途。

## 发布署名要求

当你利用本模型生成音频，将它用于视频、音频创作并发布，你必须在显著位置保留以下署名：
```text
角色cv：虫虫
语音模型：Richopera
```

如果是发布在 cv 老师或我已入驻的平台，建议直接 @ 对应账号以规避重名或歧义。

## 如有问题，联系：

邮箱： richopera@outlook.com （邮箱不一定及时看见，请见谅）

微信：RichoperaTA
