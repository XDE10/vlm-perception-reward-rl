[English](README.md) | **简体中文**

# 多模态视觉感知奖励与去污 Shuffle-R1 后训练（`Qwen2.5-VL-3B`）

极简、零硬编码的多模态几何推理强化学习研究与复现仓库，基于 `Qwen/Qwen2.5-VL-3B-Instruct`，系统回答一个核心问题：**多模态 RL 涨分，究竟是学会了真正看图，还是在吃数据泄露与文本/格式捷径？**

> **给 AI 编程与部署 Agent 的提示**：请优先阅读 [`AGENTS.md`](AGENTS.md)，获取完整仓库地图、环境安装矩阵、零 GPU 预检命令、一键运行手册及工程红线。

---

## 项目全景（双路线互补 + 三方反事实探针合拢）

1. **路线一 · 协议 v3（可证伪视觉感知奖励）**：
   - 在严格 `<perception><think><answer>` 三段协议下冻结视觉塔（fail-closed 排除 `Qwen2.5-VL` ViT 同名 MLP）并仅训语言侧 LoRA（`r=16`）；
   - 设计 **v5.1 "Claims as Bets" 可证伪感知奖励**（`TP − α·FALSE − β·UNKNOWN`）、**平移/缩放不变 InterGPS 几何证伪器**（只反驳、不认证；默认对 4/12 种关系启用坐标证伪）、**D35 一致性门控** 与 **D66 Dr.GRPO 消偏配方**，覆盖 5 组受控对照（`rl_ans` / `rl_v4` / `rl_v5` / `rl_v5_placebo` / `rl_blind`）；
   - 自建 **CF-Geo**（158 题，基于无版权 RGBA 矩形补丁重构）：`cf_k1`（同值重绘伪影对照）与 `cf_k2`（长度数字 ×2 反事实改图）。
2. **路线二 · 单卡去污 Shuffle-R1 复现**：
   - 对固定版本 `XenoZLH/MMRL30k` 公开 `train` 分片（29,101 行）执行白底可见 RGB SHA-256 + `dHash/pHash` + `SSIM/Ink-IoU` + 人工复核三阶段审计：**Geometry3K 601 道测试题（533 张唯一原图）中有 300 道（49.9%）命中白底可见像素精确匹配，其余 301 道未命中精确像素匹配（其中 6 道经人工复核确认属重合图像家族，共 306 道）**；`K12` 有 **220/808（27.2%）**整题重合（历史归档另报告 `275/808` 图像命中）；
   - 在审计后去污数据（27,436 训练 + 256 内部 dev，训练集/dev/公开测试集之间精确可见像素交集为零）上，于**单张 96 GB GPU** 保留原八卡逻辑更新批次与目标归一化（`B512 / G128 / n16` + PTS + ABS，`max_steps=150` = 600 次优化器更新，训练像素上限 `1,000,000`），完成 **6 套公开基准（13,171 题 / 105,368 条作答，评测像素上限 `4,194,304`）** 全量评测。
3. **双路线合拢 · 三方同口径反事实与重合分层探针**：
   - 在统一贪心协议下同场对比 `base_3b`、官方未去污 `Shuffle-R1-Qwen-3B` 与本项目去污自训第 150 步（3 模型 × 6 条件 = 6,831 条推理，像素上限 `1,000,000`），并基于 **533/533 唯一图像可见像素 SHA-256** 做精确对齐与配对统计检验。

---

## 核心实测成果

### 1. 三方同口径 `CF-Geo` 与重合分层探针（`Qwen2.5-VL-3B`，同协议贪心判分）

| 评测条件 / 分层切片 | 题数 | `base_3b` | `official_shuffle_3b`（官方未去污） | `project3_clean_step150`（去污自训） | `official − clean150` | 精确双向 McNemar `p` |
|---|---:|---:|---:|---:|---:|---:|
| `test_original`（Geometry3K 全量；533 张唯一原图） | 601 | 27.45% (165) | **41.10% (247)** | 36.44% (219) | +4.66 pp | `0.0104` |
| `test_original` · 命中 MMRL30k 精确像素匹配 | 300 | 27.33% (82) | **42.33% (127)** | 36.67% (110) | **+5.67 pp** | `0.0300` |
| `test_original` · 未命中精确像素匹配 *（含 6 题确认同图家族）* | 301 | 27.57% (83) | 39.87% (120) | 36.21% (109) | +3.65 pp | `0.1849` |
| `test_vn` · 视觉必需 × 命中精确像素匹配 | 166 | 28.92% (48) | **47.59% (79)** | 39.16% (65) | **+8.43 pp** | `0.0201` |
| `test_vn` · 视觉必需 × 未命中精确像素匹配 | 222 | 24.77% (55) | 38.29% (85) | 36.04% (80) | +2.25 pp | `0.5224` |
| `test_blind` / `test_swap`（无图盲答 / 错配换图） | 601 | 8.65% / 6.16% | 10.32% / 9.48% | 10.65% / 7.82% | −0.33 / +1.66 pp | — |
| `cf_original` → `cf_k1` → `cf_k2`（CF-Geo 全量） | 158 | 26.58% → 26.58% → 27.85% | 32.28% → 29.75% → 32.28% | 26.58% → 29.11% → **31.65%** | +5.70 → +0.63 → +0.63 pp | `1.0000` |
| `cf_k2` · 未命中 MMRL30k 精确像素子集 (`cf_clean_106`) | 106 | 28.30% (30) | **30.19% (32)** | **30.19% (32)** | **0.00 pp** | `1.0000` |
| **配对迁移 `both / k1_only / k2_only / neither` (`all3`)** | 158 | **36 / 6 / 8 / 108** (`34`) | 33 / 14 / 18 / 93 (`33`) | 34 / 12 / 16 / 96 (`31`) | `k1_only` 命中旧答案：`0/6`、`0/14`、`1/12` | — |

**核心结论与诚实边界**：
- **同协议主收益**：在同一贪心评测协议下，去污自训第 150 步在 Geometry3K 全量原图上较底座提升 **`+8.99 pp`**（`165 → 219 / 601`，533 个图像簇 95% CI `[+4.86, +13.09] pp`，置换 `p≈0.0001`）。该收益衡量当前提示、生成与判分协议下的端到端准确率（包含答案格式提取改善）。
- **重合与因果边界**：在固定版本 MMRL30k 公开 `train` 分片中，601 道测试题有 **300 道**命中白底可见像素精确匹配，其余 **301 道**未命中（其中 **6 道**经人工复核确认属重合图像家族，共 **306 道**），对应 **533 张**唯一原图。`test_vn`（388 题 / 362 个图像簇）分层比较属探索性结果（全量 601 题聚类 DiD 为 `+2.01 pp`，95% CI `[-5.03, +9.10] pp`，置换 `p=0.5805`），且官方权重与自训权重同时存在训练数据组成/样本量及运行实现差异。此外，本地单卡配置已核实为 `max_steps=150` 与 `max_pixels=1,000,000`，而上游公开 3B 启动脚本配置为 `total_episodes=20` 与 `max_pixels=4,194,304`（官方发布权重的实际训练预算与像素上限尚未独立核实）。**数据重合本身有直接证据，重合对模型差距的因果贡献尚未识别。**
- **反事实边界**：同一贪心协议下，去污模型在 Geometry3K 原图提高 `+8.99 pp`，但在 CF-Geo 的 158 道题中，同值重绘（`k1`）和改值（`k2`）均答对的题数分别为底座 **36**、去污模型 **34**（去污模型 `k1_only=12`、`k2_only=16`、`neither=96`，其中 `k1_only` 仅 `1/12` 命中旧参考答案）。这组结果促使我们在同一训练框架中检验，加入可证伪感知奖励是否能提高改值后的成对正确率。

### 2. 去污自训 Shuffle-R1 第 150 步：6 套公开基准八采样全量评测（105,368 条作答）

> **跨协议说明**：下表本地分数来自本地提取/判分与离线复核（离线复核**仅作用于去污自训模型**，未应用于论文基线），论文对照值来自 Shuffle-R1 论文（`Gemini 2.0 Flash 001` 判分）。因此主表并列展示本地原始严判分、本地离线复核分与论文参考值，**不再直接相减报告跨协议提升列**。

| 公开基准 | 题数（作答数） | 去污 150 步（本地严判） | 去污 150 步（本地离线复核） | 论文 3B Base *（参考）* | 论文 Shuffle-R1 3B *（参考）* |
|---|---:|---:|---:|---:|---:|
| **MathVerse** | 3,940 (31,520) | 40.75% | **42.61%** *(+587)* | 34.77% | 44.20% |
| **MathVision** | 3,040 (24,320) | 24.63% | **24.83%** *(+48)* | 21.94% | 26.80% |
| **MathVista** | 1,000 (8,000) | 69.20% | **69.20%** | 58.40% | 70.40% |
| **WeMath (Loose)** | 1,740 (13,920) | 58.56% | **58.58%** *(逐题 63.51%)* | 51.72% | 66.50% |
| **HallusionBench** | 951 (7,608) | 67.98% | **67.98%** | 59.83% | 69.20% |
| **ChartQA** | 2,500 (20,000) | 77.59% | **77.59%** | 73.08% | 79.90% |
| **六项宏平均** | **13,171 (105,368)** | **56.45%** | **56.80%** | 49.96% | 59.50% |

完整训练细节、三种像素上限（`1M / 4M / 1M`）、内部 dev 曲线（`33.6% → 第 25 步 58.2% → 第 150 步 59.0%`）以及协议 v3 的 S4/S5 实测和限制见 [`docs/results.md`](docs/results.md) 与 [`docs/training.md`](docs/training.md)。

### 路线一交叉提示评测（候选 A）

单种子实验的 **5,502 条预测**已验签。三个权重各用两套提示评测，图像、贪心解码和统一判分口径一致。

| 权重 | 提示 | Geometry3K 原图 | CF-Geo k1 | CF-Geo k2 | k1 与 k2 均答对 |
|---|---|---:|---:|---:|---:|
| V0 | 原生 | 163/601 | 45/158 | 44/158 | 31/158 |
| V0 | P1 | 55/601 | 11/158 | 11/158 | 5/158 |
| rl_ans/seed1 | 原生 | 156/601 | 45/158 | 45/158 | 32/158 |
| rl_ans/seed1 | P1 | 102/601 | 25/158 | 23/158 | 19/158 |
| rl_v5/seed1 | 原生 | 169/601 | 47/158 | 43/158 | 34/158 |
| rl_v5/seed1 | P1 | 139/601 | 32/158 | 27/158 | 21/158 |

同一 V0 权重在原生提示下答对 163/601，在 P1 下答对 55/601，显示评分对提示及其输出约定敏感。预设判定为 **`inconclusive`（证据不足）**。原生提示下 `rl_v5/seed1` 相对 `rl_ans/seed1` 的 CF-Geo 成对正确率差为 **+1.27 个百分点**（95% CI **[−3.14, +5.56] 个百分点**），低于扩训所需的 **+5 个百分点**点估计门槛。详见训练文档中的[完整判定规则](docs/training.md#candidate-a)。

---

## 快速开始（下载即可一键运行）

> 所有路径默认相对仓库根目录 `./data/` 与 `./outputs/`（支持通过环境变量 `VLM_GEO_DATA_DIR`、`VLM_GEO_OUTPUT_DIR`、`HF_ENDPOINT` 覆盖），零本机/云盘硬编码。

### 1. 安装与零 GPU 自检

```bash
git clone https://github.com/XDE10/vlm-perception-reward-rl.git
cd vlm-perception-reward-rl

pip install -e ".[dev]"
vlm-geo doctor
pytest -q
```

### 2. 一键运行 `CF-Geo` 与视觉依赖探针（自动下载 `Geometry3K`）

```bash
# 先安装匹配 CUDA 的 PyTorch，再安装评测/训练依赖
pip install -r requirements/train-gpu.txt && pip install -e . --no-deps

# 一键评测原生 3B、官方 Shuffle-R1-3B 或任意本地/HF 权重：
bash scripts/run_probe.sh base_3b
bash scripts/run_probe.sh official_shuffle_3b
bash scripts/run_probe.sh /path/to/your-checkpoint my_model

# 16 题快速冒烟验证：
vlm-geo eval-probe --model base_3b --conditions cf_original,cf_k2 --max-items 16

# CPU 端一键计算两模型配对 McNemar 与聚类 Bootstrap 显著性：
vlm-geo score-probe outputs/cfgeo_probe/official_shuffle_3b outputs/cfgeo_probe/base_3b
```

原图、盲图和换图三种全量探针各评测 600 道 Geometry3K 题。固定排除清单将 `test:376` 登记为不可判，缓存和严格比对都会核对这份清单。已有缓存沿用旧协议，可使用新输出名或 `--overwrite` 按当前协议重新生成。 [排除清单](configs/evaluation/probe_ungradable.json)

### 3. 路线一：协议 v3 GRPO 训练

```bash
# 2 步冒烟检查（需先按 data/README.md 放入本地数据包）
bash scripts/run_train_v3.sh rl_v5 1 smoke

# 正式登记任务
bash scripts/run_train_v3.sh rl_v5 1 full --model-path ./models/Qwen2.5-VL-3B-Instruct
```

### 4. 路线二：单卡 Shuffle-R1 源码还原与训练

```bash
# 从仓库自带 Git bundle 还原锁定版单卡源码（CPU 即可运行）
bash scripts/run_shuffle_r1.sh prepare

# 启动单卡训练（建议 96 GB GPU；详见 shuffle_r1/README.md）
bash scripts/run_shuffle_r1.sh train --inputs ./data/shuffle_r1 --stop-after 150
```

---

## 目录结构

```text
src/
  cli.py                   统一命令行入口（`vlm-geo doctor | eval-probe | score-probe | train-v3 | ...`）
  data/                    批准数据门控、InterGPS 几何索引、规范化几何表达式
  rewards/                 v5.1 可证伪感知奖励、InterGPS 几何证伪器、AnswerVerifier
  evaluation/              CF-Geo RGBA 补丁重构器、统一评测引擎、聚类 Bootstrap / Holm / McNemar
  training/                协议 v3 提示词、语言侧 LoRA 视觉塔隔离守卫、GRPO 入口与 RewardBank
scripts/
  run_cfgeo_probe.py       便携式 CF-Geo 与视觉依赖一键评测脚本（自动拉取 Geometry3K）
  run_probe.sh             一键探针包装脚本
  run_train_v3.sh          一键协议 v3 GRPO 训练脚本
  run_shuffle_r1.sh        一键 Shuffle-R1 还原与训练脚本
  data/                    CF-Geo / 评测集构建与 v5 校准脚本
  training/                协议 v3 训练与任务登记入口
shuffle_r1/                单卡 Shuffle-R1 源码 bundle、train.yaml、去污清单、权重导出器与公开评测脚本
configs/                   冻结实验配置、对照矩阵、CF-Geo 补丁与评测集定义
docs/                      实验结果与训练说明
requirements/              精简 CPU 开发与 GPU 训练/评测依赖清单
tests/                     快速零 GPU 核心回归测试集（v5.1、几何证伪、CF-Geo、统计、CLI 与零硬编码守卫）
```

## 开源协议

本项目采用 [Apache License 2.0](LICENSE) 开源；`shuffle_r1/` 中上游衍生组件遵循 [`shuffle_r1/UPSTREAM-LICENSE`](shuffle_r1/UPSTREAM-LICENSE)。
