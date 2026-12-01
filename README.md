[简体中文](#zh-cn) · [English](#english)

<a id="zh-cn"></a>

# 多模态视觉感知奖励与 Shuffle-R1

基于 Qwen2.5-VL-3B-Instruct 的多模态强化学习项目，包含可证伪的几何感知奖励、CF-Geo 反事实几何评测，以及去污后的单卡 Shuffle-R1 复现。

## 快速上手

从新检出开始，使用 Python 3.10 或更高版本运行 CPU 自检。配置和源码包随仓库交付，自检无需下载模型权重或数据集。

```bash
git clone https://github.com/XDE10/vlm-perception-reward-rl.git
cd vlm-perception-reward-rl
python -m pip install -e .
vlm-geo doctor
```

要运行公开 CF-Geo 探针，先安装与 CUDA 匹配的 PyTorch 和 GPU 依赖，再运行 16 题冒烟评测。探针会自动下载并校验锁定版本的 Geometry3K 输入。

```bash
python -m pip install -r requirements/train-gpu.txt
vlm-geo eval-probe --model base_3b --conditions cf_original,cf_k2 --max-items 16
```

探针支持 `base_3b`、`official_shuffle_3b`、Hugging Face 模型 ID 和本地 checkpoint。用相同条件跑第二个内置模型后，可在 CPU 上严格比对。

```bash
vlm-geo eval-probe --model official_shuffle_3b --conditions cf_original,cf_k2 --max-items 16
vlm-geo score-probe outputs/cfgeo_probe/official_shuffle_3b outputs/cfgeo_probe/base_3b --conditions cf_original,cf_k2 --require-metadata --strict
```

全量原图、盲图和换图各评测 600 道可判题。排除清单锁定不可判的 `test:376`。从旧版缓存协议切换时，使用新输出名或 `--overwrite`。[排除清单](configs/evaluation/probe_ungradable.json)

## 训练与结果

- **协议 v3** 使用语言侧 LoRA 与 InterGPS 几何证伪器。训练指南列出冒烟和正式运行需要的批准数据。[训练指南](docs/training.md) · [数据要求](data/README.md)
- **候选 A** 验签了 5,502 条预测。原生提示下，感知奖励组相对答案对照组的 CF-Geo 成对正确率差为 **+1.27 个百分点**（95% CI **[−3.14, +5.56]**），预设判定为 **`inconclusive`**。[六格实测和离线复核](docs/training.md#candidate-a)
- **Shuffle-R1** 在 27,436 条去污数据上完成 150 个逻辑步。历史同协议探针中，去污第 150 步模型在 601 道原图题上比底座高 **8.99 个百分点**。成对 CF-Geo 表现、重合统计和因果归因边界见详细结果。[实验结果](docs/results.md) · [Shuffle-R1 配置](shuffle_r1/README.md)

公开探针使用公开输入。完整训练需要数据指南中列出的冻结数据包。历史人工复核与重合标签另行归档。[数据与复现指南](data/README.md)

## 许可与署名

本仓库自有代码采用 [MIT 许可证](LICENSE)（Copyright (c) 2026 XDE10）发布；[`shuffle_r1/`](shuffle_r1/) 中适配自上游 [xiaomi-research/shuffle-r1](https://github.com/xiaomi-research/shuffle-r1) 的组件保留 Apache-2.0 [上游许可证](shuffle_r1/UPSTREAM-LICENSE)。

[贡献指南](.github/CONTRIBUTING.md) · [行为准则](.github/CODE_OF_CONDUCT.md) · [安全政策](.github/SECURITY.md)

<a id="english"></a>

# VLM Perception Rewards and Shuffle-R1

A multimodal reinforcement learning project based on Qwen2.5-VL-3B-Instruct. It includes a falsifiable geometry perception reward, the CF-Geo counterfactual benchmark, and a single-GPU Shuffle-R1 reproduction with decontaminated training data.

## Quick start

From a new checkout with Python 3.10 or newer, run the CPU setup check. It uses the repository's shipped configuration and source bundle without downloading model weights or datasets.

```bash
git clone https://github.com/XDE10/vlm-perception-reward-rl.git
cd vlm-perception-reward-rl
python -m pip install -e .
vlm-geo doctor
```

For the public CF-Geo probe, install CUDA-matched PyTorch and the GPU dependencies, then run a 16-item evaluation. The probe downloads and verifies the pinned Geometry3K inputs automatically.

```bash
python -m pip install -r requirements/train-gpu.txt
vlm-geo eval-probe --model base_3b --conditions cf_original,cf_k2 --max-items 16
```

The probe accepts `base_3b`, `official_shuffle_3b`, a Hugging Face model ID, or a local checkpoint. To compare the two built-in models, run the matching smoke evaluation for the second model and score the two outputs on CPU.

```bash
vlm-geo eval-probe --model official_shuffle_3b --conditions cf_original,cf_k2 --max-items 16
vlm-geo score-probe outputs/cfgeo_probe/official_shuffle_3b outputs/cfgeo_probe/base_3b --conditions cf_original,cf_k2 --require-metadata --strict
```

Full original, blind, and swapped-image probes score 600 items per condition. The exclusion registry pins `test:376` as ungradable. Use a new output name or `--overwrite` when switching from an earlier cache protocol. [Exclusion registry](configs/evaluation/probe_ungradable.json)

## Training and results

- **Protocol v3** uses language-only LoRA and an InterGPS geometry oracle. The training guide covers the approved data required for smoke and formal runs. [Training guide](docs/training.md) · [Data requirements](data/README.md)
- **Candidate A** used 5,502 archived predictions. Under the native prompt, the perception reward arm led the answer-only arm by **1.27 percentage points** on paired CF-Geo accuracy (95% CI **[−3.14, +5.56]**). The prespecified decision was **inconclusive**. [Six-cell results and offline recheck](docs/training.md#candidate-a)
- **Shuffle-R1** completed 150 logical steps on 27,436 decontaminated training rows. The historical same-protocol probe measured **+8.99 percentage points** over the base model on the 601 original-image questions. See the results for paired CF-Geo performance, overlap counts, and the limits of the causal interpretation. [Results](docs/results.md) · [Shuffle-R1 setup](shuffle_r1/README.md)

The public probe uses public inputs. Full training requires the frozen data packets described in the data guide. Historical adjudication and overlap annotations are maintained separately. [Data and reproduction guide](data/README.md)

## License and attribution

Original code in this repository is released under the [MIT License](LICENSE) (Copyright (c) 2026 XDE10). Adapted Shuffle-R1 components in [`shuffle_r1/`](shuffle_r1/) from upstream [xiaomi-research/shuffle-r1](https://github.com/xiaomi-research/shuffle-r1) retain their Apache-2.0 [upstream license](shuffle_r1/UPSTREAM-LICENSE).

[Contributing](.github/CONTRIBUTING.md) · [Code of conduct](.github/CODE_OF_CONDUCT.md) · [Security](.github/SECURITY.md)
