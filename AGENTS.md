# AGENTS.md

Operational guide for autonomous AI coding and deployment agents working in `vlm-perception-reward-rl`.

## 1. Project Summary

- **Goal**: Minimalist, zero-hardcoding multimodal RL repository built on `Qwen/Qwen2.5-VL-3B-Instruct` (`rev: 66285546d2b821cf421d4f5eb2576359d3770cd3`) combining:
  1. **Protocol v3** — falsifiable visual perception reward (`v5.1` "Claims as Bets" + InterGPS geometry oracle + D35 consistency gate) and language-only LoRA GRPO;
  2. **CF-Geo & Visual-Dependence Probe** — copyright-free RGBA pixel-patch counterfactual evaluation (`cf_k1` redraw control, `cf_k2` ×2 edit, plus `test_original` / `test_blind` / `test_swap`);
  3. **Decontaminated Single-GPU Shuffle-R1** — image-family zero-leakage training (27,436 rows) restoring full 8-GPU logical batches (`B512/G128/n16`, PTS + ABS) on a single 96 GB GPU.
- **CLI Entrypoint**: `vlm-geo` (`src/cli.py`).
- **Workspace Overrides**: `VLM_GEO_DATA_DIR` (default `./data`), `VLM_GEO_OUTPUT_DIR` (default `./outputs`), `VLM_GEO_SHUFFLE_WORK_DIR` (default `./outputs/shuffle_r1`), `HF_ENDPOINT` (optional Hugging Face mirror).

## 2. Repository Map

| Path | Role |
|---|---|
| `src/cli.py` | Unified CLI (`doctor`, `eval-probe`, `score-probe`, `train-v3`, `prepare-shuffle`, `train-shuffle`) + zero-hardcoding check |
| `src/rewards/perception_v5.py` | `v5.1` "Claims as Bets" reward (`score_v5`) + D35 `consistency_gate` |
| `src/rewards/geometry_oracle.py` | Translation/scale-invariant InterGPS refutation oracle (refutes only, never certifies) |
| `src/rewards/claims.py` | Strict AST parser for `<perception>` semicolon-separated geometry facts |
| `src/rewards/answer.py` | Process-isolated deterministic `AnswerVerifier` |
| `src/evaluation/cfgeo.py` | Reconstructs `cf_k1`/`cf_k2` images from base64 RGBA patches with before/after pixel SHA-256 checks |
| `src/evaluation/harness.py` | Unified evaluation harness across `original`, `blind`, `swap`, `cf_k1`, `cf_k2` |
| `src/evaluation/stats.py` | Cluster bootstrap (`paired_ratio`), cluster permutation test, Holm step-down correction, exact two-sided McNemar |
| `src/training/protocol_v3.py` | Frozen `<perception><think><answer>` prompt templates & format reward |
| `src/training/lora_language.py` | Fail-closed language-only LoRA (excludes Qwen2.5-VL ViT `gate_proj/up_proj/down_proj`, sorts targets for determinism) |
| `src/training/rl_entry.py` | Unified TRL GRPO training entry for all Protocol v3 arms |
| `src/training/rl_rewards.py` | `RewardBank` computing answer, format, and perception heads once per batch |
| `scripts/run_cfgeo_probe.py` | Portable CF-Geo + visual-dependence probe (auto-downloads `hiyouga/geometry3k` via HF Hub) |
| `scripts/run_probe.sh` | One-click bash wrapper for `run_cfgeo_probe.py` |
| `scripts/run_train_v3.sh` | One-click bash wrapper for Protocol v3 GRPO (`smoke` or `full`) |
| `scripts/run_shuffle_r1.sh` | One-click bash wrapper for `shuffle_r1/run.py` (`prepare` or `train`) |
| `shuffle_r1/` | Pinned single-GPU Shuffle-R1 `source.bundle`, `train.yaml`, `split_manifest.json`, `export_step150.py`, `evaluate.py` |
| `configs/` | `evaluation/cfgeo.json`, `evaluation/eval_sets.json`, `experiments/arms.json`, `rl_v3*.json`, `runtime_frozen_20261109.json`, `s4_runs_20261110.json` |
| `tests/` | Fast zero-GPU unit & release tests (`test_perception_v5.py`, `test_geometry_oracle.py`, `test_cfgeo.py`, `test_eval_stats.py`, `test_release_smoke.py`) |
| `.github/workflows/ci.yml` | CPU CI: `vlm-geo doctor`, `pytest -q`, Shuffle-R1 bundle prepare smoke check |

## 3. Environment Setup Matrix

Python `>= 3.10` is required. Keep `shuffle_r1` in its own virtual environment because `vLLM` / `verl` pin specific `torch` and `transformers` versions.

| Target Workflow | Hardware | Install Commands |
|---|---|---|
| **CPU Dev / Tests / Paired Scoring** | CPU only | `pip install -e ".[dev]"` |
| **CF-Geo & Visual-Dependence Probe** | 1× GPU (≥16 GB bf16; A100-40GB runs all 6 conditions in ~20–35 min) | Install CUDA-matched `torch`, then `pip install -r requirements/train-gpu.txt && pip install -e . --no-deps` |
| **Protocol v3 GRPO Training** | 1× GPU (≥40 GB VRAM recommended) | Same as above (optional colocated vLLM requires CUDA-matched `vllm`) |
| **Single-GPU Shuffle-R1 Training** | 1× 96 GB GPU + ≥128 GB Host RAM | `bash shuffle_r1/install.sh` inside a dedicated Linux venv (see `shuffle_r1/README.md`) |

> Behind restricted networks or in mainland China, set `export HF_ENDPOINT=https://hf-mirror.com` before downloading `Qwen/Qwen2.5-VL-3B-Instruct`, `XenoZLH/Shuffle-R1-Qwen-3B`, or `hiyouga/geometry3k`.

## 4. Preflight Verification (Always Run First)

Run these zero-GPU checks immediately after cloning and before committing any change:

```bash
vlm-geo doctor
pytest -q
```

Expected: `vlm-geo doctor` exits `0` with `"core_imports_ok": true`, `"configs_ok": true`, `"zero_hardcodes_ok": true`, and `pytest -q` passes 100% on CPU.

## 5. One-Click Execution & Deployment Playbooks

### 5.1 Run CF-Geo & Visual-Dependence Probe on Any Model

```bash
# Built-in pinned aliases: base_3b, official_shuffle_3b
bash scripts/run_probe.sh base_3b
bash scripts/run_probe.sh official_shuffle_3b

# Any Hugging Face repo ID or local safetensors directory
bash scripts/run_probe.sh /path/to/checkpoint my_custom_tag

# Fast 16-item GPU smoke test
vlm-geo eval-probe --model base_3b --conditions cf_original,cf_k2 --max-items 16
```

`run_cfgeo_probe.py` automatically downloads `hiyouga/geometry3k` (`validation` & `test` parquets) into `./data/project3_sources/geometry3k/` if absent, caches completed conditions per model under `./outputs/cfgeo_probe/<tag>/`, and is safely resumable.

### 5.2 Paired Statistical Comparison (CPU Only)

```bash
vlm-geo score-probe outputs/cfgeo_probe/official_shuffle_3b outputs/cfgeo_probe/base_3b
```

Outputs per-condition accuracy, point difference, 95% cluster-bootstrap CI, cluster permutation `p`, and exact two-sided McNemar `p`.

### 5.3 Protocol v3 GRPO Training

```bash
# Requires local approved dataset packet under ./data/ (see data/README.md)
bash scripts/run_train_v3.sh rl_v5 1 smoke
bash scripts/run_train_v3.sh rl_v5 1 full --model-path ./models/Qwen2.5-VL-3B-Instruct
```

### 5.4 Single-GPU Shuffle-R1 Restore, Train, and Safe Export

```bash
bash scripts/run_shuffle_r1.sh prepare
bash scripts/run_shuffle_r1.sh train --inputs ./data/shuffle_r1 --stop-after 150

# Safe FSDP DTensor -> HF safetensors export with tied-storage clone & 825-tensor bit-exact verification:
python3 shuffle_r1/export_step150.py --source <ckpt_dir> --manifest <ckpt_dir>/manifest.json --out <hf_out_dir>
```

## 6. Critical Guardrails for Agents

1. **Zero Hardcoding**: Never introduce machine-local absolute paths, Colab workspace paths, personal rclone remote names, or personal emails into tracked files. `test_zero_hardcodes_across_repo` in `tests/test_release_smoke.py` enforces this in CI.
2. **Transparent PNG Rendering**: Always composite RGBA/LA/palette images onto an opaque white RGB background (`(255, 255, 255)`) **before** resizing, hashing, or feeding to `Qwen2.5-VL`. Direct `.convert("RGB")` turns transparent diagrams black.
3. **Never Enable `vision_cache` Without Re-Verification**: Frozen ViT caching was rejected after GPU preflight measured `max |Δlogp| = 0.405` between single-image and batched ViT features. Keep `vision_cache: false`.
4. **Never Align `Geometry3K` Splits by Row Index**: `hiyouga/geometry3k` and `XenoZLH/MMRL30k` have different row orderings on `test` (only `1/601` index match). Always join by opaque-white visible RGB SHA-256 (`533/533` exact match).
5. **Scientific Honesty Boundaries**:
   - Protocol v3 S5 stands at `67/117` verified conditions (positive seed-1 trend only; do not claim full 9-endpoint statistical significance until `117/117` completes).
   - On the 601-item probe, report both the significant stratified `test_vn` leaked gap (`+8.43 pp, p=0.0201`) vs unseen (`+2.25 pp, p=0.5224`) AND the non-significant full-601 cluster DiD (`+2.01 pp`, 95% CI `[-5.03, +9.10] pp`, `p=0.5805`).
6. **Repository Hygiene**: Keep large datasets (`data/`), model weights (`models/`), checkpoints, and probe outputs (`outputs/`, `runs/`) untracked via `.gitignore`.
