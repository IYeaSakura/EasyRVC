# 参数说明（maobailing_rvc）

本文档记录 `maobailing_rvc` 模型的**全部生成/训练/推理参数**，作为上传 Hugging Face 的配套说明。

## 1. 模型元信息
| 项 | 值 |
|------|------|
| 模型名 | `maobailing_rvc` |
| `version` | **v2** |
| `f0` | **1**（使用 f0 条件输入）|
| `sr`（目标采样率）| **40000** |
| `n_spk` | **109**（emb_g 行数；训练实际用 speaker 0）|
| `gin_channels` | 256 |
| 权重张量数 | 457 |
| 训练精度 | torch.float16 |

## 2. 音频 / 预处理参数（`data`）
| 项 | 值 |
|------|------|
| `sampling_rate` | 40000 |
| `hop_length` | 400 |
| `filter_length` | 2048 |
| `win_length` | 2048 |
| `n_mel_channels` | 125 |
| `mel_fmin` | 0.0 |
| `mel_fmax` | null |
| `max_wav_value` | 32768.0 |

## 3. 模型架构（`model`）
| 项 | 值 |
|------|------|
| `inter_channels` | 192 |
| `hidden_channels` | 192 |
| `filter_channels` | 768 |
| `n_heads` | 2 |
| `n_layers` | 6 |
| `kernel_size` | 3 |
| `p_dropout` | 0 |
| `resblock` | "1" |
| `resblock_kernel_sizes` | [3, 7, 11] |
| `resblock_dilation_sizes` | [[1,3,5], [1,3,5], [1,3,5]] |
| `upsample_rates` | [10, 10, 2, 2] |
| `upsample_initial_channel` | 512 |
| `upsample_kernel_sizes` | [16, 16, 4, 4] |
| `use_spectral_norm` | false |
| `gin_channels` | 256 |
| `spk_embed_dim` | 109 |

## 4. 训练超参数（`train`）
| 项 | 值 |
|------|------|
| `learning_rate` | 1e-4 |
| `betas` | [0.8, 0.99] |
| `eps` | 1e-9 |
| `lr_decay` | 0.999875 |
| `segment_size` | 12800 |
| `batch_size` | 4 |
| `total_epoch` | **200** |
| `save_every_epoch` | 20 |
| `if_latest` | 1（只保留最新 G/D）|
| `save_every_weights` | 1（导出到 assets/weights）|
| `if_cache_data_in_gpu` | 0 |
| `seed` | 1234 |
| `log_interval` | 200 |
| `init_lr_ratio` | 1 |
| `warmup_epochs` | 0 |
| `c_mel` | 45 |
| `c_kl` | 1.0 |

## 5. 预训练底模
| 用途 | 路径 |
|------|------|
| 生成器 | `assets/pretrained_v2/f0G40k.pth` |
| 判别器 | `assets/pretrained_v2/f0D40k.pth` |
| HuBERT | `assets/hubert_base/`（Transformers 目录格式：config.json + pytorch_model.bin）|
| 音高 | `assets/rmvpe/rmvpe.pt` |

> 训练时预训练权重**全部键匹配成功**（`All keys matched successfully`）。

## 6. 数据处理
- **输入**：6 段中文女声 FLAC 干声（22.05kHz 单声道），约 29.4 分钟。
- **preprocess.py**：切片 163 段，`per=3.7s`、降噪/高通、40k/16k 重采样。
- **f0 提取**：RMVPE（GPU，half 精度）。
- **HuBERT 特征**：768 维（v2），每段输出形如 `(184, 768)`。

## 7. 索引（faiss）
- 算法：`IVF751_Flat_nprobe_1`（faiss-cpu 1.15.0）。
- 特征：`(29303, 768)`。
- 文件：
  - `maobailing_rvc.index`（~89 MB，来自 `added_IVF751_Flat_nprobe_1_...`）
  - `maobailing_rvc_trained.index`（~2.3 MB，来自 `trained_IVF751_Flat_nprobe_1_...`）

## 8. 推荐推理参数（e1）
| 项 | 值 | 说明 |
|------|------|------|
| `index_rate` | **0.60** | 索引特征占比；0.75→0.6 让模型更多借用原唱共鸣、减少“发瘪”|
| `rms_mix_rate` | **0.50** | 音量包络融合；0.5 平衡力度与低电子感（过高 0.9 易有金属/泵动）|
| `protect` | **0.40** | 清辅音保护；减少长音尾部沙哑 |
| `f0_method` | **rmvpe** | 音高提取（亦可用 fcpe，通常更干净）|
| `f0_up_key` | **0** | 变调；女声偏高/吃力可调 `-2` 或 `+2` |
| `resample_sr` | 0 | 使用模型原生 40k |

## 9. 环境与注意
- Python **3.12.13**；torch **2.7.1+cu118**；CUDA 11.8；驱动 595.71.05。
- 仓库版本要求 Python 3.12（依赖文件 `requirments_cu118_py312.txt`）。
- **onnxruntime-gpu 未启用**：依赖文件中的 `nvidia-cudnn-cu11==8.9.5.29` 在 PyPI/镜像不存在，且与 torch 的 cuDNN 9.1 冲突；该 onnx 路径仅在 Windows/DirectML 使用，Linux+CUDA 推理不依赖。
- **长音频**：建议 `RVC_CUDA_GRAPH=0`，并对整曲**分段处理**（如 30s/段 + 3s 重叠 + 交叉淡入）以避免 CUDA graph 越界/局部破音。
- 许可：Apache-2.0（见 LICENSE）。数据集/干声版权：仅作技术演示，请遵守相应授权。
