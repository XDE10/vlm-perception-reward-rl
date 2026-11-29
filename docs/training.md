# 协议 v3 训练与评测指南

所有实验组从同一锁定底座 `Qwen/Qwen2.5-VL-3B-Instruct`（`66285546d2b821cf421d4f5eb2576359d3770cd3`）起步，通过 [`src/training/lora_language.py`](../src/training/lora_language.py) 显式冻结全部视觉/投影参数，仅训练语言侧 LoRA（`r=16, α=32`）。

## 1. 协议与奖励设计

- **统一输出格式**：`<perception>...</perception><think>...</think><answer>...</answer>`（[`src/training/protocol_v3.py`](../src/training/protocol_v3.py)）。
- **`v5.1` 可证伪感知奖励**（[`src/rewards/perception_v5.py`](../src/rewards/perception_v5.py)）：
  - 每条几何断言分为 `TRUE`（命中认证正事实）、`FALSE`（语法非法、与认证事实冲突或被平移/缩放不变 InterGPS 几何证伪器反驳）、`UNKNOWN`；
  - `R_v5 = clip((TP - alpha * FALSE - beta * UNKNOWN) / |G+|, -1, 1)`，默认 `alpha = 1.0, beta = 0.1, max_claims = 24`；
  - **D35 一致性门控**：若证伪器反驳了该图自身的认证正事实，自动对该图关闭对应检查家族，避免标注噪声误罚。
- **对照矩阵**（[`configs/experiments/arms.json`](../configs/experiments/arms.json)）：`rl_ans`（纯答案）、`rl_v4`（旧版稀疏 F1）、`rl_v5`（主实验）、`rl_v5_placebo`（错配图伪标注对照）、`rl_blind`（无图盲训对照）。

## 2. 本地一键检查与训练

```bash
# 1) CPU 零依赖自检
vlm-geo doctor
pytest -q

# 2) 校验 S4 任务登记表
python -m scripts.training.register_runs --check

# 3) 2 步 GPU 冒烟测试（需按 data/README.md 准备本地批准数据包）
bash scripts/run_train_v3.sh rl_v5 1 smoke

# 4) 启动正式登记任务
bash scripts/run_train_v3.sh rl_v5 1 full --model-path ./models/Qwen2.5-VL-3B-Instruct
```

## 3. S4 / S5 当前实测状态（诚实边界）

- **S4 训练**：12/12 正式任务全部完成 228 步并验签。
- **S5 终评**：已核验 **67/117** 个条件（剩余 50 个待续跑），因此当前仅报告首种子正向趋势，不宣称九项主比较已统计显著通过：
  - Geometry3K 原图（601 题）：V0 `9.15%` → `rl_ans/seed1` `16.81%` → `rl_v5/seed1` **`22.80%`**（`seed2` `19.97%`）
  - 视觉必需子集 `test_vn`（388 题）：V0 `7.73%` → `rl_ans/seed1` `18.30%` → `rl_v5/seed1` **`22.68%`**
  - `CF-Geo k=2`（158 题）：V0 `8.86%` → `rl_ans/seed1` `14.56%` → `rl_v5/seed1` **`18.99%`**
  - `val82` 认证事实验证精度：V0 `7.44%` → `rl_ans/seed1` `6.41%` → `rl_v5/seed1` **`23.70%`**
- **方法学审计披露**：`rl_v5` 训练末段全 UNKNOWN 合规输出占比升至 `8.5%–23.2%`，且 `rl_v5/seed3` 第 114 步续训后存在采样流偏移，全量 S5 完结后需同步报告剔除 `seed3` 的敏感性分析。

Shuffle-R1 单卡训练与公开基准评测详见 [`shuffle_r1/README.md`](../shuffle_r1/README.md) 与 [`docs/results.md`](results.md)。
