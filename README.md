**English** | [简体中文](README.zh-CN.md)

# VLM Perception Reward RL & Decontaminated Shuffle-R1 (`Qwen2.5-VL-3B`)

Minimalist, zero-hardcoding multimodal reinforcement learning repository built on `Qwen/Qwen2.5-VL-3B-Instruct`, investigating whether multimodal RL gains reflect **genuine diagram perception** versus **dataset leakage and text/format shortcuts**.

> **For AI coding & deployment agents**: read [`AGENTS.md`](AGENTS.md) first for the repository map, environment setup matrix, zero-GPU preflight checks, one-click playbooks, and repository guardrails.

---

## Research Overview (Two Complementary Tracks + Unified Probe)

1. **Track 1 — Protocol v3 (Falsifiable Visual Perception Rewards)**:
   - Trains language-only LoRA (`r=16`, vision tower fail-closed frozen) under a strict `<perception><think><answer>` protocol with **v5.1 "Claims as Bets" perception reward** (`TP - α·FALSE - β·UNKNOWN`), a **translation- and scale-invariant InterGPS geometry oracle** (refutes only, never certifies; default coordinate checks active on 4/12 relations), **D35 consistency gating**, and **D66 Dr.GRPO de-biasing** across 5 controlled arms (`rl_ans`, `rl_v4`, `rl_v5`, `rl_v5_placebo`, `rl_blind`).
   - Introduces **CF-Geo** (158 counterfactual geometry items reconstructed from copyright-free RGBA pixel patches): `cf_k1` (same-number redraw artifact control) and `cf_k2` (all length labels ×2 with recomputed answers).
2. **Track 2 — Decontaminated Single-GPU Shuffle-R1 Reproduction**:
   - Audits the pinned `XenoZLH/MMRL30k` public `train` split (29,101 rows) via opaque-white visible RGB SHA-256 + `dHash/pHash` + `SSIM/Ink-IoU` + manual contact-sheet review: across **601 Geometry3K test items (533 unique original diagrams)**, **300 items (49.9%)** match an exact opaque-white visible pixel digest in `MMRL30k` train, and **306 items** match when including 6 manually confirmed same-image-family items; on `K12`, **220/808 (27.2%)** match as full items (historical archive also notes 275/808 diagram matches).
   - Preserves the 8-GPU logical update batch and objective normalization (`B512 / G128 / n16`, PTS + ABS, `max_steps=150` = 600 optimizer steps, `max_pixels=1,000,000`) on a **single 96 GB GPU** over decontaminated data (27,436 train + 256 dev; zero exact visible-pixel intersection across audited train/dev/public test), and evaluates 6 public benchmarks (**13,171 problems / 105,368 generations**, `max_pixels=4,194,304`).
3. **Unified Counterfactual & Overlap-Stratified Probe**:
   - Evaluates `base_3b`, official un-decontaminated `Shuffle-R1-Qwen-3B`, and our decontaminated `step150` checkpoint under an identical greedy protocol (6 conditions × 3 models = 6,831 rollouts, `max_pixels=1,000,000`) with **533/533 unique-image cryptographic SHA-256 alignment**.

---

## Key Empirical Results

### 1. Unified CF-Geo & Visual-Dependence Probe (`Qwen2.5-VL-3B`, Greedy, Same Verifier)

| Condition / Stratified Slice | N | `base_3b` | `official_shuffle_3b` (Un-decontaminated) | `project3_clean_step150` (Decontaminated) | `official − clean150` | Exact McNemar `p` |
|---|---:|---:|---:|---:|---:|---:|
| `test_original` (Geometry3K all; 533 unique images) | 601 | 27.45% (165) | **41.10% (247)** | 36.44% (219) | +4.66 pp | `0.0104` |
| `test_original` · Exact pixel match in MMRL30k train | 300 | 27.33% (82) | **42.33% (127)** | 36.67% (110) | **+5.67 pp** | `0.0300` |
| `test_original` · No exact pixel match *(incl. 6 confirmed-family)* | 301 | 27.57% (83) | 39.87% (120) | 36.21% (109) | +3.65 pp | `0.1849` |
| `test_vn` · Visually-necessary × Exact pixel match | 166 | 28.92% (48) | **47.59% (79)** | 39.16% (65) | **+8.43 pp** | `0.0201` |
| `test_vn` · Visually-necessary × No exact pixel match | 222 | 24.77% (55) | 38.29% (85) | 36.04% (80) | +2.25 pp | `0.5224` |
| `test_blind` / `test_swap` (No image / Swapped) | 601 | 8.65% / 6.16% | 10.32% / 9.48% | 10.65% / 7.82% | −0.33 / +1.66 pp | — |
| `cf_original` → `cf_k1` → `cf_k2` (All CF-Geo) | 158 | 26.58% → 26.58% → 27.85% | 32.28% → 29.75% → 32.28% | 26.58% → 29.11% → **31.65%** | +5.70 → +0.63 → +0.63 pp | `1.0000` |
| `cf_k2` · No exact pixel match in MMRL30k train (`cf_clean_106`) | 106 | 28.30% (30) | **30.19% (32)** | **30.19% (32)** | **0.00 pp** | `1.0000` |
| **Paired transitions `both / k1_only / k2_only / neither` (`all3`)** | 158 | **36 / 6 / 8 / 108** (`34`) | 33 / 14 / 18 / 93 (`33`) | 34 / 12 / 16 / 96 (`31`) | `k1_only` old-ans: `0/6`, `0/14`, `1/12` | — |

**Key findings & honest boundaries**:
- **Primary same-protocol gain**: On Geometry3K `test_original` (601 items / 533 image clusters), our decontaminated `step150` improves over `base_3b` by **`+8.99 pp`** (`165 → 219 / 601`, 95% cluster-bootstrap CI `[+4.86, +13.09] pp`, permutation `p≈0.0001`). This is an end-to-end gain under the greedy probe protocol (including format-extraction improvements).
- **Overlap & causal attribution boundary**: In the pinned `MMRL30k` public `train` split, **300/601** test items match exact visible pixels (**306/601** including 6 manually confirmed same-image-family items; 533 unique original images). Stratified `test_vn` slices are exploratory (`+8.43 pp` vs `+2.25 pp`, `test_vn` has 362 unique image clusters; full-601 cluster DiD is `+2.01 pp`, 95% CI `[-5.03, +9.10] pp`, `p=0.5805`), and the two checkpoints also differ in training data composition/row count and runtime implementation. Separately, our local single-GPU run is verified at `max_steps=150` and `max_pixels=1,000,000`, whereas the public upstream 3B launcher script specifies `total_episodes=20` and `max_pixels=4,194,304` (the exact training budget and pixel cap used to produce the released official weights are not independently verified). **Data overlap is directly verified; its causal share of the model gap is not yet identified.**
- **Counterfactual boundary**: Under the same greedy protocol, our decontaminated `step150` lifts Geometry3K `test_original` accuracy by `+8.99 pp`, while paired counterfactual accuracy `both(cf_k1, cf_k2)` on 158 CF-Geo items is **36/158 (`base_3b`) vs 34/158 (`step150`)** (`k1_only=12`, `k2_only=16`, `neither=96`; only `1/12` of `k1_only` matches the old answer). This motivates testing within the same training framework whether adding falsifiable perception rewards improves paired accuracy under diagram edits.

### 2. Decontaminated Shuffle-R1 Step-150 on 6 Public Benchmarks (8 Draws, 105,368 Rollouts)

> **Cross-protocol notice**: Local scores below use our local extractor/grader and offline adjudication (applied **only** to `Clean Step-150`, not to paper baselines), whereas paper columns come from the Shuffle-R1 paper (`Gemini 2.0 Flash 001` grader). We therefore report local strict, local adjudicated, and paper reference numbers side by side **without** subtracting a cross-protocol gain column.

| Benchmark | Items (Draws) | Clean Step-150 (Local Strict) | Clean Step-150 (Local Adjudicated) | Paper 3B Base *(ref)* | Paper Shuffle-R1 3B *(ref)* |
|---|---:|---:|---:|---:|---:|
| **MathVerse** | 3,940 (31,520) | 40.75% | **42.61%** *(+587)* | 34.77% | 44.20% |
| **MathVision** | 3,040 (24,320) | 24.63% | **24.83%** *(+48)* | 21.94% | 26.80% |
| **MathVista** | 1,000 (8,000) | 69.20% | **69.20%** | 58.40% | 70.40% |
| **WeMath (Loose)** | 1,740 (13,920) | 58.56% | **58.58%** *(per-item 63.51%)* | 51.72% | 66.50% |
| **HallusionBench** | 951 (7,608) | 67.98% | **67.98%** | 59.83% | 69.20% |
| **ChartQA** | 2,500 (20,000) | 77.59% | **77.59%** | 73.08% | 79.90% |
| **6-Benchmark Macro Mean** | **13,171 (105,368)** | **56.45%** | **56.80%** | 49.96% | 59.50% |

See [`docs/results.md`](docs/results.md) and [`docs/training.md`](docs/training.md) for full details, resolution limits (`1M / 4M / 1M`), the internal dev curve (`33.6% → 58.2% at step25 → 59.0% at step150`), and Track 1's S4/S5 evidence and limitations.

### Track 1 cross-prompt evaluation (Candidate A)

The verified single-seed run contains **5,502 predictions**. Each checkpoint was evaluated under both prompts using the same images, greedy decoding, and common answer grading.

| Checkpoint | Prompt | Geometry3K original | CF-Geo k1 | CF-Geo k2 | Both k1 and k2 correct |
|---|---|---:|---:|---:|---:|
| V0 | Native | 163/601 | 45/158 | 44/158 | 31/158 |
| V0 | P1 | 55/601 | 11/158 | 11/158 | 5/158 |
| rl_ans/seed1 | Native | 156/601 | 45/158 | 45/158 | 32/158 |
| rl_ans/seed1 | P1 | 102/601 | 25/158 | 23/158 | 19/158 |
| rl_v5/seed1 | Native | 169/601 | 47/158 | 43/158 | 34/158 |
| rl_v5/seed1 | P1 | 139/601 | 32/158 | 27/158 | 21/158 |

The same V0 checkpoint scored 163/601 with the native prompt and 55/601 with P1. This measures sensitivity to the prompt and its output contract under the fixed evaluation setup. The prespecified decision was **inconclusive**. Under the native prompt, `rl_v5/seed1` exceeded `rl_ans/seed1` by **+1.27 percentage points** on CF-Geo pair accuracy (95% CI **[−3.14, +5.56] pp**), below the **+5 pp** point-estimate threshold for expansion. The training guide records the [full decision criteria](docs/training.md#candidate-a).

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

Full original, blind, and swap probes score 600 Geometry3K questions each. The pinned exclusion registry records `test:376` as ungradable and is included in cache and comparison metadata. Existing caches use the earlier protocol. Use a new output name or `--overwrite` to regenerate them under the current protocol. [Exclusion registry](configs/evaluation/probe_ungradable.json)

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
