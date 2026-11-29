# 协议 v3 训练与评测指南

所有实验组从同一锁定底座 `Qwen/Qwen2.5-VL-3B-Instruct`（`66285546d2b821cf421d4f5eb2576359d3770cd3`）起步，通过 [`src/training/lora_language.py`](../src/training/lora_language.py) 显式冻结全部视觉/投影参数，仅训练语言侧 LoRA（`r=16, α=32`）。

## 1. 协议与奖励设计

- **统一输出格式**：`<perception>...</perception><think>...</think><answer>...</answer>`（[`src/training/protocol_v3.py`](../src/training/protocol_v3.py)）。
- **`v5.1` 可证伪感知奖励**（[`src/rewards/perception_v5.py`](../src/rewards/perception_v5.py)）：
  - 每条几何断言分为 `TRUE`（命中认证正事实）、`FALSE`（语法非法、与认证事实冲突或被平移/缩放不变 InterGPS 几何证伪器反驳）、`UNKNOWN`；
  - `R_v5 = clip((TP - alpha * FALSE - beta * UNKNOWN) / |G+|, -1, 1)`，默认 `alpha = 1.0, beta = 0.1, max_claims = 24`；
  - **D35 一致性门控**：若证伪器反驳了该图自身的认证正事实，自动对该图关闭对应检查家族，避免标注噪声误罚。
- **对照矩阵**（[`configs/experiments/arms.json`](../configs/experiments/arms.json)）：`rl_ans`（无感知奖励的答案与 `0.05` 格式对照）、`rl_v4`（旧版稀疏 F1，权重 `0.2`）、`rl_v5`（主实验，权重 `0.1`）、`rl_v5_placebo`（错配图伪标注对照）、`rl_blind`（无图盲训对照）。
- **历史判分归一化语义**（[`src/rewards/answer.py`](../src/rewards/answer.py)）：在冻结的历史判分协议中，`normalize_answer` 会剥离外层数学定界符、前置近似符号（`\approx` / `≈`）、简单变量赋值前缀（如 `y = 5` → `5`）以及度数/长度单位，未在此层添加额外数值容差；若用于对变量名、单位或精确/近似语义敏感的任务，应独立版本化收紧。

## 2. 本地一键检查与训练

```bash
# 1) CPU 零依赖自检
vlm-geo doctor
pytest -q

# 2) 校验 S4 任务登记表
python -m scripts.training.register_runs --check

# 3) 2 步 GPU 冒烟测试（需按 data/README.md 准备本地批准数据包）
bash scripts/run_train_v3.sh rl_v5 1 smoke

# 4) 启动正式登记任务（--model-path 会绑定本地权重/配置字节指纹）
bash scripts/run_train_v3.sh rl_v5 1 full --model-path ./models/Qwen2.5-VL-3B-Instruct
```

## 3. S4 / S5 当前实测状态与方法学红线

- **S4 训练**：12/12 正式任务全部完成 228 步并验签。
- **S5 终评**：已核验 **67/117** 个条件（剩余 50 个待续跑），因此当前仅报告首种子阶段性结果，不宣称九项预注册主比较已统计显著通过（正式 S5 保留预注册比较家族，缺失或未定义端点不得剔除后缩小家族重算）：
  - Geometry3K 原图（601 题）：P1 下 V0 `9.15%` → `rl_ans/seed1` `16.81%` → `rl_v5/seed1` **`22.80%`**（`seed2` `19.97%`）；**对照原生提示底座 `base_3b` = `27.45%`**（`rl_v5/seed1` 尚低 `-4.65 pp`）
  - 视觉必需子集 `test_vn`（388 题）：P1 下 V0 `7.73%` → `rl_ans/seed1` `18.30%` → `rl_v5/seed1` **`22.68%`**
  - `CF-Geo k=2`（158 题）：P1 下 V0 `8.86%` → `rl_ans/seed1` `14.56%` → `rl_v5/seed1` **`18.99%`**；**对照原生提示底座 `base_3b` = `27.85%`**（`rl_v5/seed1` 尚低 `-8.86 pp`）
  - `val82` 认证事实验证精度：P1 下 V0 `7.44%` → `rl_ans/seed1` `6.41%` → `rl_v5/seed1` **`23.70%`**
- **必须披露的方法学红线与已知边界**：
  1. **尚未超越原生提示底座**：已公布 P1 结果与原生提示探针之间存在提示模板、答案抽取与默认图像预处理等多项协议差异；目前证据仅表明 P1 协议内单种子阶段性提升，尚不能排除“训练主要在适应 P1 协议”的解释，需通过 `V0 / rl_ans / rl_v5 × 原生提示 / P1` 交叉提示对照验证训练收益能否走出 P1 协议。
  2. **组合奖励的首条 `UNKNOWN` 局部正激励**：在冻结的 S4/S5 权重下，[`format_reward`](../src/training/protocol_v3.py)（权重 `0.05`）要求 `<perception>` 至少含 1 条合法断言，而 [`score_v5`](../src/rewards/perception_v5.py)（权重 `0.1`，`β=0.1`）对 1 条 `UNKNOWN` 仅扣 `0.01/|G+|`。固定答案与其余文本时（如 `|G+|=5`），空块得 `0.000`，填 1 条未认证合法 `UNKNOWN` 得 `+0.048`（一般至少 `+0.04`），真实认证断言得 `+0.070`。该局部套利与 `rl_v5` 训练末段全 `UNKNOWN` 合规输出升至 `8.5%–23.2%` 现象吻合（新版本奖励需满足“把合法弃权替换为纯 `UNKNOWN` 不得增奖”的不变量）。
  3. **几何证伪器覆盖面与两处已知误证伪边界**：[`geometry_oracle.py`](../src/rewards/geometry_oracle.py) 默认配置仅对 **4/12** 种关系（`PointLiesOnLine`、`Parallel`、`Perpendicular`、`PointLiesOnCircle`）启用坐标型证伪（其余关系依赖点/圆存在、认证负例与常量冲突）；且存在两处已复现边界：① `Parallel` 的 `collinear_pair` 判据在近邻长短平行线上对无意义点名重标不变性失效（如 `AB=(0,0)→(100,0)`、`CD=(20,3)→(30,3)`）；② `PointLiesOnLine` 在短基线大外推下放大端点坐标噪声（如 `A=(0,0)`、`B=(1,0.01)`、`P=(100,0)` 误触发 `not_collinear`）。上述修订将在独立新版本中落地以保持历史 S4/S5 冻结口径。
  4. **续训采样流偏移**：`rl_v5/seed3` 第 114 步续训后存在采样流偏移，全量 S5 完结后需同步报告剔除 `seed3` 的敏感性分析。

Shuffle-R1 单卡训练与公开基准评测详见 [`shuffle_r1/README.md`](../shuffle_r1/README.md) 与 [`docs/results.md`](results.md)。
