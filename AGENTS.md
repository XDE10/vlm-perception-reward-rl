# AGENTS.md

Operational guide for autonomous AI coding and deployment agents working in `vlm-perception-reward-rl`.

## 1. Project Summary

- **Goal**: Minimalist, zero-hardcoding multimodal RL repository built on `Qwen/Qwen2.5-VL-3B-Instruct` (`rev: 66285546d2b821cf421d4f5eb2576359d3770cd3`) combining:
  1. **Protocol v3** — falsifiable visual perception reward (`v5.1` "Claims as Bets" + InterGPS geometry oracle + D35 consistency gate) and language-only LoRA GRPO;
  2. **CF-Geo & Visual-Dependence Probe** — copyright-free RGBA pixel-patch counterfactual evaluation (`cf_k1` redraw control, `cf_k2` ×2 edit, plus `test_original` / `test_blind` / `test_swap`);
  3. **Decontaminated Single-GPU Shuffle-R1** — image-family decontaminated training (27,436 rows; `max_pixels=1,000,000`, `max_steps=150`) preserving 8-GPU logical update batches & objective normalization (`B512/G128/n16`, PTS + ABS) on a single 96 GB GPU.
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
| `shuffle_r1/` | Pinned single-GPU Shuffle-R1 `source.bundle`, `train.yaml`, `split_manifest.json`, `network_isolation.py`, `export_step150.py`, `evaluate.py` |
| `configs/` | `public_sources_ledger.json`, `evaluation/cfgeo.json`, `evaluation/eval_sets.json`, `experiments/arms.json`, `rl_v3*.json`, `runtime_frozen_20261109.json`, `s4_runs_20261110.json` |
| `tests/` | Fast zero-GPU unit & release tests (`test_perception_v5.py`, `test_geometry_oracle.py`, `test_geometry_expressions.py`, `test_cfgeo.py`, `test_eval_stats.py`, `test_release_smoke.py`, `test_p0_hardening.py`, `test_cpu_audit_fixes.py`) |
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

`run_cfgeo_probe.py` honors `VLM_GEO_DATA_DIR` / `VLM_GEO_OUTPUT_DIR`, downloads pinned `hiyouga/geometry3k` (`validation` & `test` parquets verified against `configs/public_sources_ledger.json`), preflights file-level `run_meta.json` identity **before** loading GPU weights (pass `--overwrite` to replace a mismatched cache), and publishes predictions atomically.

### 5.2 Paired Statistical Comparison (CPU Only)

```bash
vlm-geo score-probe outputs/cfgeo_probe/official_shuffle_3b outputs/cfgeo_probe/base_3b
# Strict formal gating (fail on missing run_meta.json or unresolved verifier errors):
vlm-geo score-probe outputs/cfgeo_probe/model_a outputs/cfgeo_probe/model_b --require-metadata --strict
```

Outputs per-condition accuracy, point difference, 95% cluster-bootstrap CI, cluster permutation `p`, exact two-sided McNemar `p`, and (when `cf_k1`/`cf_k2` are requested) full CF-Geo transition tables (`both / k1_only / k2_only / neither / all3`).

### 5.3 Protocol v3 GRPO Training

```bash
# Requires local approved dataset packet under ./data/ (see data/README.md)
bash scripts/run_train_v3.sh rl_v5 1 smoke
bash scripts/run_train_v3.sh rl_v5 1 full --model-path ./models/Qwen2.5-VL-3B-Instruct
```

### 5.4 Single-GPU Shuffle-R1 Restore, Train, and Archival Step-150 Export

```bash
bash scripts/run_shuffle_r1.sh prepare
bash scripts/run_shuffle_r1.sh train --inputs ./data/shuffle_r1 --stop-after 150

# Historical archival verifier/exporter ONLY (pinned to the maintainer's archived step-150 manifest SHA-256;
# fresh user-trained checkpoints cannot use export_step150.py directly):
python3 shuffle_r1/export_step150.py --source <archived_ckpt150_dir> --manifest <archived_ckpt150_dir>/manifest.json --out <hf_out_dir>
```

## 6. Critical Guardrails for Agents

1. **Zero Hardcoding**: Never introduce machine-local absolute paths, Colab workspace paths, personal rclone remote names, or personal emails into tracked files. `test_zero_hardcodes_across_repo` in `tests/test_release_smoke.py` enforces this in CI.
2. **Transparent PNG Rendering**: Geometry3K / CF-Geo paths (`public_sources.py`, `project3_audit.py`, `cfgeo.py`, `run_cfgeo_probe.py`) always composite RGBA/LA/transparent-palette canvases onto an opaque white RGB background (`(255, 255, 255)`) while keeping CF-Geo patch alpha as the paste mask. Note that historical 6-benchmark generation (`shuffle_r1/evaluation_prompts.py`) preserves the original 150-step preprocessing (file-path branch drops alpha via `.convert("RGB")`; in-memory `PIL.Image` branch bypasses `load_image()`) and must not be silently mutated without versioning.
3. **Never Enable `vision_cache` Without Re-Verification**: Frozen ViT caching was rejected after GPU preflight measured `max |Δlogp| = 0.405` between single-image and batched ViT features. Keep `vision_cache: false`.
4. **Never Align `Geometry3K` Splits by Row Index**: `hiyouga/geometry3k` and `XenoZLH/MMRL30k` have different row orderings on `test` (only `1/601` index match). Always join by opaque-white visible RGB SHA-256 (`533/533` exact match).
5. **Scientific Honesty Boundaries**:
   - **Track 1 (Protocol v3)**: S5 stands at `67/117` verified conditions (formal S5 retains its pre-registered family; never drop missing/undefined endpoints to shrink Holm). Disclose that `rl_v5/seed1` under P1 (`22.80%` Geometry3K / `18.99%` CF-Geo `k2`) has not yet surpassed native-prompt `base_3b` (`27.45%` / `27.85%`), that `v5.1 + format_reward` has a reproducible `+0.048` first-`UNKNOWN` local incentive, that default `geometry_oracle` applies coordinate refutation to 4/12 relations (with two known refutation edge cases), and that historical `AnswerVerifier` strips `\approx`/`≈`, variable prefixes, and units.
   - **Track 2 & Unified Probe**: Never report the cross-protocol `+6.84 pp` gain column on the 6 public benchmarks (offline adjudication `+587 / +48` applied only to `Clean Step-150`). Anchor same-protocol gains strictly to Geometry3K `test_original` (`+8.99 pp`, 533 clusters) and internal dev (`33.6% → 59.0%`, noting only `+0.8 pp` from step 25 to 150). Report overlap as `300/601` exact visible-pixel matches, `306/601` including manually confirmed same-image-family items, across `533` unique original images; treat stratified `test_vn` differences (`+8.43 pp` vs `+2.25 pp`, 362 clusters) as exploratory and disclose `1M / 4M / 1M` pixel caps and execution differences from upstream.
6. **Repository Hygiene**: Keep large datasets (`data/`), model weights (`models/`), checkpoints, and probe outputs (`outputs/`, `runs/`) untracked via `.gitignore`.
