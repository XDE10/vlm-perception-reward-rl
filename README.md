**English** | [简体中文](README.zh-CN.md)

# VLM Perception Reward RL & Decontaminated Shuffle-R1 (`Qwen2.5-VL-3B`)

Minimalist, zero-hardcoding multimodal reinforcement learning repository built on `Qwen/Qwen2.5-VL-3B-Instruct`, investigating whether multimodal RL gains reflect **genuine diagram perception** versus **dataset leakage and text/format shortcuts**.

> **For AI coding & deployment agents**: read [`AGENTS.md`](AGENTS.md) first for the repository map, environment setup matrix, zero-GPU preflight checks, one-click playbooks, and repository guardrails.

---

## Research Overview (Two Complementary Tracks + Unified Probe)

1. **Track 1 — Protocol v3 (Falsifiable Visual Perception Rewards)**:
   - Trains language-only LoRA (`r=16`, vision tower fail-closed frozen) under a strict `<perception><think><answer>` protocol with **v5.1 "Claims as Bets" perception reward** (`TP - α·FALSE - β·UNKNOWN`), a **translation- and scale-invariant InterGPS geometry oracle** (refutes only, never certifies), **D35 consistency gating**, and **D66 Dr.GRPO de-biasing** across 5 controlled arms (`rl_ans`, `rl_v4`, `rl_v5`, `rl_v5_placebo`, `rl_blind`).
   - Introduces **CF-Geo** (158 counterfactual geometry items reconstructed from copyright-free RGBA pixel patches): `cf_k1` (same-number redraw artifact control) and `cf_k2` (all length labels ×2 with recomputed answers).
2. **Track 2 — Decontaminated Single-GPU Shuffle-R1 Reproduction**:
   - Audits `XenoZLH/MMRL30k` (29,101 rows) via opaque-white visible RGB SHA-256 + `dHash/pHash` + `SSIM/Ink-IoU` + manual contact-sheet review, uncovering **49.9% (300/601)** exact-pixel overlap with `Geometry3K` and **27.2% (220/808)** exact item overlap with `K12`.
   - Reproduces the full 8-GPU logical batch (`B512 / G128 / n16`, PTS + ABS, 150 steps = 600 optimizer steps) on a **single 96 GB GPU** over strictly zero-leakage data (27,436 train + 256 dev), evaluated across **6 public benchmarks (13,171 problems / 105,368 generations)**.
3. **Unified Counterfactual & Leakage-Stratified Probe**:
   - Evaluates `base_3b`, official un-decontaminated `Shuffle-R1-Qwen-3B`, and our zero-leakage `step150` checkpoint under an identical greedy protocol (6 conditions × 3 models = 6,831 rollouts) with **533/533 unique-image cryptographic SHA-256 alignment**.

---

## Key Empirical Results

### 1. Unified CF-Geo & Visual-Dependence Probe (`Qwen2.5-VL-3B`, Greedy, Same Verifier)

| Condition / Stratified Slice | N | `base_3b` | `official_shuffle_3b` (Un-decontaminated) | `project3_clean_step150` (Zero-leakage) | `official − clean150` | Exact McNemar `p` |
|---|---:|---:|---:|---:|---:|---:|
| `test_original` (Geometry3K all) | 601 | 27.45% (165) | **41.10% (247)** | 36.44% (219) | +4.66 pp | `0.0104` |
| `test_original` · Official leaked images | 300 | 27.33% (82) | **42.33% (127)** | 36.67% (110) | **+5.67 pp** | **`0.0300`** |
| `test_original` · Strictly unseen images | 301 | 27.57% (83) | 39.87% (120) | 36.21% (109) | +3.65 pp | `0.1849` |
| `test_vn` · Visually-necessary × Leaked | 166 | 28.92% (48) | **47.59% (79)** | 39.16% (65) | **+8.43 pp** | **`0.0201`** |
| `test_vn` · Visually-necessary × Unseen | 222 | 24.77% (55) | 38.29% (85) | 36.04% (80) | **+2.25 pp** | **`0.5224`** |
| `test_blind` / `test_swap` (No image / Swapped) | 601 | 8.65% / 6.16% | 10.32% / 9.48% | 10.65% / 7.82% | −0.33 / +1.66 pp | — |
| `cf_original` → `cf_k1` → `cf_k2` (All CF-Geo) | 158 | 26.58% → 26.58% → 27.85% | 32.28% → 29.75% → 32.28% | 26.58% → 29.11% → **31.65%** | +5.70 → **+0.63** → **+0.63 pp** | `1.0000` |
| `cf_k2` · Strictly unseen CF-Geo slice | 106 | 28.30% (30) | **30.19% (32)** | **30.19% (32)** | **0.00 pp** | `1.0000` |
| **Paired consistency `both(cf_k1, cf_k2)` / `all3`** | 158 | **22.78%** / **21.52%** | 20.89% / 20.89% | 21.52% / 19.62% | `k1→k2` flips: 14 vs 28–32 | — |

**Key findings & honest boundaries**:
- On visually-necessary diagrams (`test_vn`), the official model's significant lead concentrates on images leaked in `MMRL30k` (**`+8.43 pp`, `p=0.0201`**), while on strictly unseen images (`vn_clean`) the gap drops to **`+2.25 pp` (`p=0.5224`)** and on unseen counterfactual edits (`cf_clean_106`) both models tie identically at **`30.19%` (32/106)**. *(Honest boundary: the full-601 cluster DiD interaction is `+2.01 pp`, 95% CI `[-5.03, +9.10] pp`, permutation `p=0.58`; sample size and ~1.6k extra training rows also contribute.)*
- Large-scale answer-only RL lifts regular-diagram accuracy by `+8.99 ~ +13.64 pp` and achieves `100%` format extraction (`0%` truncation on 5/6 conditions), **but does not improve paired counterfactual consistency** (`both(cf_k1, cf_k2)` stays at `20.9%–21.5%` vs `22.8%` base, with 2× higher item flip instability on `k1→k2`), directly motivating combining Shuffle-R1 with falsifiable visual perception supervision.

### 2. Decontaminated Shuffle-R1 Step-150 on 6 Public Benchmarks (8 Draws, 105,368 Rollouts)

| Benchmark | Items (Draws) | Clean Step-150 | Paper 3B Base | Paper Shuffle-R1 3B | vs Base |
|---|---:|---:|---:|---:|---:|
| **MathVerse** | 3,940 (31,520) | **42.61%** | 34.77% | 44.20% | **+7.84 pp** |
| **MathVision** | 3,040 (24,320) | **24.83%** | 21.94% | 26.80% | **+2.89 pp** |
| **MathVista** | 1,000 (8,000) | **69.20%** | 58.40% | 70.40% | **+10.80 pp** |
| **WeMath (Loose)** | 1,740 (13,920) | **58.58%** *(per-item 63.51%)* | 51.72% | 66.50% | **+6.86 pp** |
| **HallusionBench** | 951 (7,608) | **67.98%** | 59.83% | 69.20% | **+8.15 pp** |
| **ChartQA** | 2,500 (20,000) | **77.59%** | 73.08% | 79.90% | **+4.51 pp** |
| **6-Benchmark Mean** | **13,171 (105,368)** | **56.80%** | **49.96%** | **59.50%** | **+6.84 pp** |

See [`docs/results.md`](docs/results.md) and [`docs/training.md`](docs/training.md) for full details and Track 1 S4/S5 status.

---

## Quick Start (Clone & One-Click Run)

> All paths default to repository-relative `./data/` and `./outputs/` (configurable via `VLM_GEO_DATA_DIR`, `VLM_GEO_OUTPUT_DIR`, and `HF_ENDPOINT`). Zero hardcoded local or cloud paths.

### 1. Install & Zero-GPU Self-Check

```bash
git clone https://github.com/XDE10/vlm-perception-reward-rl.git
cd vlm-perception-reward-rl

pip install -e ".[dev]"
vlm-geo doctor
pytest -q
```

### 2. One-Click CF-Geo & Visual-Dependence Probe (Auto-Fetches `Geometry3K`)

```bash
# Install GPU eval dependencies (after CUDA-matched torch)
pip install -r requirements/train-gpu.txt && pip install -e . --no-deps

# Evaluate base Qwen2.5-VL-3B, official Shuffle-R1-3B, or any local/HF checkpoint:
bash scripts/run_probe.sh base_3b
bash scripts/run_probe.sh official_shuffle_3b
bash scripts/run_probe.sh /path/to/your-checkpoint my_model

# Quick 16-item smoke test:
vlm-geo eval-probe --model base_3b --conditions cf_original,cf_k2 --max-items 16

# CPU paired McNemar + cluster bootstrap comparison between two evaluated models:
vlm-geo score-probe outputs/cfgeo_probe/official_shuffle_3b outputs/cfgeo_probe/base_3b
```

### 3. Protocol v3 GRPO Training (Track 1)

```bash
# 2-step smoke check (requires approved local dataset in ./data/, see data/README.md)
bash scripts/run_train_v3.sh rl_v5 1 smoke

# Formal registered run
bash scripts/run_train_v3.sh rl_v5 1 full --model-path ./models/Qwen2.5-VL-3B-Instruct
```

### 4. Single-GPU Shuffle-R1 Preparation & Training (Track 2)

```bash
# Restore pinned single-GPU source bundle (works on CPU)
bash scripts/run_shuffle_r1.sh prepare

# Launch single-GPU training (96 GB GPU recommended; see shuffle_r1/README.md)
bash scripts/run_shuffle_r1.sh train --inputs ./data/shuffle_r1 --stop-after 150
```

---

## Repository Structure

```text
src/
  cli.py                   Unified CLI (`vlm-geo doctor | eval-probe | score-probe | train-v3 | ...`)
  data/                    Approved data gates, InterGPS index, canonical geometry expressions
  rewards/                 v5.1 falsifiable perception reward, InterGPS oracle, AnswerVerifier
  evaluation/              CF-Geo RGBA patch rebuilder, unified harness, cluster bootstrap / Holm / McNemar
  training/                Protocol v3 prompts, language-only LoRA ViT guard, GRPO entry & RewardBank
scripts/
  run_cfgeo_probe.py       Portable CF-Geo & visual-dependence evaluation script (auto-downloads Geometry3K)
  run_probe.sh             One-click probe wrapper
  run_train_v3.sh          One-click Protocol v3 GRPO training wrapper
  run_shuffle_r1.sh        One-click Shuffle-R1 prepare/train wrapper
  data/                    CF-Geo / eval-set builders & v5 calibration scripts
  training/                Protocol v3 training & run registration entrypoints
shuffle_r1/                Single-GPU Shuffle-R1 source bundle, train.yaml, split manifest, exporter, evaluator
configs/                   Frozen experiment configs, arms, CF-Geo patches, and eval-set specs
docs/                      Full results & training guides
requirements/              Clean CPU dev & GPU train/eval dependency files
tests/                     Fast zero-GPU regression tests (perception v5, oracle, CF-Geo, stats, CLI)
```

## License

Licensed under the [Apache License 2.0](LICENSE). Upstream Shuffle-R1 components retain their original license in [`shuffle_r1/UPSTREAM-LICENSE`](shuffle_r1/UPSTREAM-LICENSE).
