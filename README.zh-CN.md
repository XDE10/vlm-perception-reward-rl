[English](README.md) | **简体中文**

# 多模态视觉感知奖励与去污 Shuffle-R1 后训练（`Qwen2.5-VL-3B`）

极简、零硬编码的多模态几何推理强化学习研究与复现仓库，基于 `Qwen/Qwen2.5-VL-3B-Instruct`，系统回答一个核心问题：**多模态 RL 涨分，究竟是学会了真正看图，还是在吃数据泄露与文本/格式捷径？**

> **给 AI 编程与部署 Agent 的提示**：请优先阅读 [`AGENTS.md`](AGENTS.md)，获取完整仓库地图、环境安装矩阵、零 GPU 预检命令、一键运行手册及工程红线。

---

## 项目全景（双路线互补 + 三方反事实探针合拢）

1. **路线一 · 协议 v3（可证伪视觉感知奖励）**：
   - 在严格 `<perception><think><answer>` 三段协议下冻结视觉塔（fail-closed 排除 `Qwen2.5-VL` ViT 同名 MLP）并仅训语言侧 LoRA（`r=16`）；
   - 设计 **v5.1 "Claims as Bets" 可证伪感知奖励**（`TP − α·FALSE − β·UNKNOWN`）、**平移/缩放不变 InterGPS 几何证伪器**（只反驳、不认证）、**D35 一致性门控** 与 **D66 Dr.GRPO 消偏配方**，覆盖 5 组受控对照（`rl_ans` / `rl_v4` / `rl_v5` / `rl_v5_placebo` / `rl_blind`）；
   - 自建 **CF-Geo**（158 题，基于无版权 RGBA 矩形补丁重构）：`cf_k1`（同值重绘伪影对照）与 `cf_k2`（长度数字 ×2 反事实改图）。
2. **路线二 · 单卡去污 Shuffle-R1 复现**：
   - 对公开训练集 `XenoZLH/MMRL30k`（29,101 行）执行白底可见 RGB SHA-256 + `dHash/pHash` + `SSIM/Ink-IoU` + 人工复核三阶段审计，**首次揭露其与 `Geometry3K` 有 49.9%（300/601）原图完全像素重合、与 `K12` 有 27.2%（220/808）整题重合**；
   - 在严格零像素泄露数据（27,436 训练 + 256 内部 dev）上，于**单张 96 GB GPU** 数学等价还原多卡大逻辑批次（`B512 / G128 / n16` + PTS + ABS，150 步 = 600 次优化器更新），完成 **6 套公开基准（13,171 题 / 105,368 条作答）** 全量评测。
3. **双路线合拢 · 三方同口径反事实与泄露分层探针**：
   - 在统一贪心协议下同场对比 `base_3b`、官方未去污 `Shuffle-R1-Qwen-3B` 与本项目去污自训第 150 步（3 模型 × 6 条件 = 6,831 条推理），并基于 **533/533 唯一图像可见像素 SHA-256** 做精确加密分层与配对显著性检验。

---

## 核心实测成果

### 1. 三方同口径 `CF-Geo` 与泄露分层探针（`Qwen2.5-VL-3B`，同协议贪心判分）

| 评测条件 / 分层切片 | 题数 | `base_3b` | `official_shuffle_3b`（官方未去污） | `project3_clean_step150`（零泄露自训） | `official − clean150` | 精确双向 McNemar `p` |
|---|---:|---:|---:|---:|---:|---:|
| `test_original`（Geometry3K 全量原图） | 601 | 27.45% (165) | **41.10% (247)** | 36.44% (219) | +4.66 pp | `0.0104` |
| `test_original` · 官方训练集泄露原图 | 300 | 27.33% (82) | **42.33% (127)** | 36.67% (110) | **+5.67 pp** | **`0.0300`（显著）** |
| `test_original` · 严格未泄露全新图 | 301 | 27.57% (83) | 39.87% (120) | 36.21% (109) | +3.65 pp | `0.1849`（不显著） |
| `test_vn` · 视觉必需 × 官方泄露原图 | 166 | 28.92% (48) | **47.59% (79)** | 39.16% (65) | **+8.43 pp** | **`0.0201`（显著）** |
| `test_vn` · 视觉必需 × 未泄露全新图 | 222 | 24.77% (55) | 38.29% (85) | 36.04% (80) | **+2.25 pp** | **`0.5224`（不可区分）** |
| `test_blind` / `test_swap`（无图盲答 / 错配换图） | 601 | 8.65% / 6.16% | 10.32% / 9.48% | 10.65% / 7.82% | −0.33 / +1.66 pp | — |
| `cf_original` → `cf_k1` → `cf_k2`（CF-Geo 全量） | 158 | 26.58% → 26.58% → 27.85% | 32.28% → 29.75% → 32.28% | 26.58% → 29.11% → **31.65%** | +5.70 → **+0.63** → **+0.63 pp** | `1.0000` |
| `cf_k2` · 严格未泄露子集 (`cf_clean_106`) | 106 | 28.30% (30) | **30.19% (32)** | **30.19% (32)** | **0.00 pp（完全持平）** | `1.0000` |
| **配对一致性 `both(cf_k1, cf_k2)` / `all3`** | 158 | **22.78%** / **21.52%** | 20.89% / 20.89% | 21.52% / 19.62% | `k1→k2` 翻转：14 vs 28–32 题 | — |

**核心结论与诚实边界**：
- 在最纯粹的视觉必需题（`test_vn`）上，官方权重的显著领先集中在 `MMRL30k` 泄露原图（**`+8.43 pp`，`p=0.0201`**）；一到未泄露新图差距骤降至 **`+2.25 pp`（`p=0.5224`）**，在未泄露反事实改图 `cf_clean_106` 上双方更是精确打成 **`30.19% vs 30.19%`（32 vs 32）**。*（诚实边界：全量 601 题聚类 DiD 点估计为 `+2.01 pp`，95% CI `[-5.03, +9.10] pp`，置换 `p=0.58`，样本量限制下交互项未达 5% 显著，且官方多 ~1.6k 训练样本也贡献少量差异。）*
- 大规模纯答案 RL 虽能将常规原图拉升 `+8.99 ~ +13.64 pp`、格式抽取率提至 `100%`（5/6 条件 `0%` 截断），但**并未提升同题改图前后的因果配对一致性**（`both(cf_k1, cf_k2)` 停在 `20.9%–21.5%`，且 `k1→k2` 逐题翻转抖动翻倍），直接印证了“Shuffle-R1 + 可证伪感知监督”的融合必要性。

### 2. 去污自训 Shuffle-R1 第 150 步：6 套公开基准八采样全量评测（105,368 条作答）

| 公开基准 | 题数（作答数） | 去污 150 步主分 | 论文 3B Base | 论文 Shuffle-R1 3B | 相对 Base 提升 |
|---|---:|---:|---:|---:|---:|
| **MathVerse** | 3,940 (31,520) | **42.61%** | 34.77% | 44.20% | **+7.84 pp** |
| **MathVision** | 3,040 (24,320) | **24.83%** | 21.94% | 26.80% | **+2.89 pp** |
| **MathVista** | 1,000 (8,000) | **69.20%** | 58.40% | 70.40% | **+10.80 pp** |
| **WeMath (Loose)** | 1,740 (13,920) | **58.58%** *(逐题 63.51%)* | 51.72% | 66.50% | **+6.86 pp** |
| **HallusionBench** | 951 (7,608) | **67.98%** | 59.83% | 69.20% | **+8.15 pp** |
| **ChartQA** | 2,500 (20,000) | **77.59%** | 73.08% | 79.90% | **+4.51 pp** |
| **六项均值** | **13,171 (105,368)** | **56.80%** | **49.96%** | **59.50%** | **+6.84 pp** |

完整训练细节、协议 v3 的 S4/S5 阶段性实测与离线复核说明见 [`docs/results.md`](docs/results.md) 与 [`docs/training.md`](docs/training.md)。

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
