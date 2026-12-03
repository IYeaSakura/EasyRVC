# 候鸟 梁芷柔 中配 RVC v2（Applio）

[English](README.md)

## 模型概述

这是一个基于 RVC v2 架构训练的中文歌声/语音转换（SVC）模型。

注意，它与我上传的[梁芷柔 GPT-SoVITS 模型](https://huggingface.co/Richopera/LiangZhirou-zh-gpt-sovits-v2proplus)不同——

**它与 GPT-SoVITS 模型的本质区别**：GPT-SoVITS 是"文字进、语音出"（TTS）；本模型是"人声进、换音色出"（SVC）——不接受文字输入，而是把一段已有的人声音频，转换为本角色的音色。最常见的场景是**歌声翻唱**：输入任意歌手的演唱，输出梁芷柔演唱的版本。

**本模型的特别之处**：训练集除角色语音外，还包含 CV 亲唱的主题曲片段（约占切片的 2%）。少量真实歌唱素材对长音与连贯性有明显帮助——长音段落的音质更扎实，转音密集的段落改善尤其明显。

## 模型信息

| 项目 | 内容 |
|---|---|
| 角色 / 作品 | 梁芷柔 ·[《候鸟》](https://store.steampowered.com/app/1765350)（Migrant，中配） |
| 任务类型 | 歌声/音色转换（SVC） |
| 模型架构 | RVC v2 · 40kHz · HiFi-GAN |
| 预训练底模 | RVC 官方 v2 底模 |
| 训练框架 | [Applio](https://github.com/IAHispano/Applio) |
| 音高提取 | rmvpe |
| 特征嵌入 | ContentVec |
| 训练轮数 / 步数 | 200 epochs / 87,200 steps（batch 8） |
| 训练数据 | 1,820 个文件 · 110.9 分钟 · 3,493 个切片 |
| 训练日期 | 2026-09-19 |
| 版本 | v1.0.0 |

## 文件说明

| 文件 | 大小 | 说明 |
|---|---|---|
| `ZhirouPro_<轮次>e_<步数>s.pth` × 20 | ≈55 MB / 个 | 全部训练快照：10e、20e … 200e，每 10 轮一个 |
| `ZhirouPro.index` | 1036 MB | **全量检索索引（推荐）**，328,009 帧细粒度检索，20 个快照通用 |
| `ZhirouPro_compressed.index` | 31.6 MB | 压缩索引（1 万质心），体积小、加载快；转音/过渡处的瑕疵比全量版更多 |

> **用哪个快照？** 没有"200e 一定最好"的结论。建议从 200e 和 150e 各转一版对比，不满意再往下试 100e / 120e。索引对所有快照通用，换快照不用换索引。
>
> **两个索引怎么选？** 音质优先用 `ZhirouPro.index`（全量）；磁盘或显存紧张、只做快速试听时可用 `ZhirouPro_compressed.index`。两者不混用、不需要同时加载。

## 如何使用

### 部署步骤（以 Applio 为例）

1. 在 Applio 根目录下新建文件夹 `logs\ZhirouPro\`
2. 把要试的快照 `.pth`（可以全部 20 个）和至少一个 `.index` 复制进去——`ZhirouPro.index` 为全量（推荐），`ZhirouPro_compressed.index` 为压缩备用
3. 索引与快照放在同一目录。Applio 可能按文件名前缀自动配对；两个索引都在时，确认选中了想用的那个。
4. 启动 WebUI → 打开「推理（Inference）」标签页 → 点「刷新模型与 indexes（Refresh models and indexes）」→ 在「声音模型（Voice Model）」下拉里选快照

然后在推理页设置：

- 「索引文件（Index File）」建议确认选中的是 `ZhirouPro.index`（全量）；若自动配到了 `ZhirouPro_compressed.index`，手动改选
- 「音高提取算法（Pitch extraction algorithm）」选 `rmvpe`
- 「特征检索比例（Search Feature Ratio）」设 `0.75`
- 「音高（Pitch）」参考下方变调指南

### 输入素材

上传**已分离的人声干声**（例如用 UVR / MSST 等工具从歌曲中提取的人声轨）。带伴奏的原始歌曲会严重劣化效果。

## 推荐参数与变调指南

| 参数（英文界面 / 中文界面） | 推荐值 | 说明 |
|---|---|---|
| Search Feature Ratio / 特征检索比例 | 0.75 | 0.5–0.75 之间按听感微调 |
| Pitch extraction algorithm / 音高提取算法 | rmvpe | 默认即可 |
| Formant Shifting / 共振峰移位 | 关 | 模型自带目标共振峰 |
| Split Audio / 分割音频 | 开 | 长音频必需 |

**模型音高统计**（训练集 RMVPE 逐帧实测）：中位音高为 **247 Hz**，第 10 到第 90 百分位为 **185–364 Hz**。这是训练集的音高分布，不是适唱音域的硬性上下限。

**建议从 `0` 半音开始**，先各试一小段主歌和副歌。低音发闷或出气泡音，可以升 1–2 个半音；高音挤卡或带电音，可以降 1–2 个半音。男声不要默认升 `+12`，大幅变调可能劣化音质。

**实测变调参考**（听感验证过的曲目）：

| 曲目 | 原唱 | 推荐 Pitch |
|---|---|---|
| 裂心 | 王力宏 | 0 |
| 身骑白马 | 徐佳莹 | −3 |
| 谁知爱是什么 | 方大同 | +8 |
| 非人哉 | 洛天依 | −4 |
| City of Stars (Humming) | Emma Stone | −2 |

> 以上为实测起点，实际请以 ±1–2 半音试听为准。

## 模型效果

每首歌都提供干声和带伴奏的混音，方便对比。播放混音时，建议先将音量调到 **50%**。

括号内是对应试听实际使用的 Pitch（单位：半音）。

| 曲目 | 原唱 | 干声 | 带伴奏混音 |
|---|---|---|---|
| Тонкий снег | Chengcheng Tang | [试听](https://img.imgbed.dev/file/1795179207688_thin_snow_zhirou_minus2_vocals.m4a)（−2） | [试听](https://img.imgbed.dev/file/1795179206106_thin_snow_zhirou_minus2_mix.m4a)（−2） |
| 身骑白马 | 徐佳莹 | [试听](https://img.imgbed.dev/file/1795179193926_riding_a_white_horse_zhirou_minus3_vocals.m4a)（−3） | [试听](https://img.imgbed.dev/file/1795179198577_riding_a_white_horse_zhirou_minus3_mix.m4a)（−3） |
| 一荤一素 | 毛不易 | [试听](https://img.imgbed.dev/file/1795179199520_moms_cooking_zhirou_plus8_vocals.m4a)（+8）、[试听](https://img.imgbed.dev/file/1795179200739_moms_cooking_zhirou_plus9_vocals.m4a)（+9） | [试听](https://img.imgbed.dev/file/1795179198692_moms_cooking_zhirou_mix.m4a)（+8 和 +9） |
| 裂心 | 王力宏 | [试听](https://img.imgbed.dev/file/1795179195142_lie_xin_zhirou_0_vocals.m4a)（0） | [试听](https://img.imgbed.dev/file/1795179062203_lie_xin_zhirou_0_mix.m4a)（0） |
| 她的梦 | Sawako碎花 | [试听](https://img.imgbed.dev/file/1795179203851_ta_de_meng_zhirou_minus2_vocals.m4a)（−2） | [试听](https://img.imgbed.dev/file/1795179203965_ta_de_meng_zhirou_mix.m4a)（−2） |

## 训练数据

- 音源：玩家自发整理的高质量音频（游戏原生语音）
- 规模：1,820 个文件 · 110.9 分钟 · 自动切片后 3,493 段
- 其中的主题曲片段约占 2%，是长音与连贯性改善的直接来源

## 训练细节

| 项 | 值 |
|---|---|
| 采样率 | 40,000 Hz |
| 声码器 | HiFi-GAN |
| 批处理大小 | 8 |
| 总轮数 | 200 epochs（87,200 步） |
| 最终 loss_gen | 30.58 |
| 训练环境 | 云实例 · RTX 3090 24GB / Intel Xeon E5-2683 v4 8 vCPU / 43GB（CPU 瓶颈，GPU 利用率约 35%） |
| 总耗时 | 约 10 小时 35 分（稳态 3:25–3:30/轮） |
| 训练日期 | 2026-09-19 |

## 已知限制

1. **训练集以语音为主**：歌唱能力来自 RVC v2 底模与那 2% 主题曲素材，长音表现优于纯语音模型，转音密集的歌曲上吐字会明显劣化。
2. **不擅长低音**：低音女声曲目会发闷、出气泡音。
3. **必须使用干声**：输入带伴奏或强混响的音频，输出会出现明显杂音与音色崩坏。
4. **不建议做去和声二轮处理**：去混响即可，再去和声会糊掉辅音，也可能吃掉高音强音。
5. **转音/颤音仍是 RVC 通病**：抒情慢歌表现最好。

## 更新日志

- **v1.0.0**（2026-09-19）：首发。200 epochs / 87,200 steps；公开全部 20 个训练快照 + 全量索引（1036MB）+ 压缩索引（31.6MB）

## 引用与致谢

- [RVC (Retrieval-based-Voice-Conversion)](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI)
- [Applio](https://github.com/IAHispano/Applio)
- [RMVPE](https://github.com/yxlllc/DDSP-SVC)
- [酒儿老师](https://space.bilibili.com/207804)
- 《候鸟》开发与配音团队

## 使用限制

本模型采用 **Richopera 语音模型使用许可 v2.0**（[简体中文](LICENSE.md) · [English](LICENSE_en.md)）。

- 仅限个人非商业使用；转换后的音视频可按要求署名后非商业发布。
- 未经事先书面许可，不得再分发原始权重，也不得发布或分发衍生权重。
- 使用时请注明模型名称与来源。
- 建议自行确认原始音频、角色形象和配音表演在【当前】的授权范围。
- 本模型与任何相关权利方（包括游戏开发方与配音演员）无官方关联。
- 请勿将本模型用于违法、侵权、欺诈或冒充他人的用途。

## 发布署名要求

当你利用本模型生成音频，将它用于视频、音频创作并发布，你必须在显著位置保留以下署名：
```text
角色cv：酒儿
语音模型：Richopera
```

如果是发布在 cv 老师或我已入驻的平台，建议直接 @ 对应账号以规避重名或歧义。

## 如有问题，联系：

邮箱： richopera@outlook.com （邮箱不一定及时看见，请见谅）

微信：RichoperaTA
