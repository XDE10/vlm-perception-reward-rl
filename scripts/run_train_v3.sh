#!/usr/bin/env bash
# One-click Protocol v3 GRPO training (supports smoke test or full run).
# Usage:
#   bash scripts/run_train_v3.sh rl_v5 1 smoke
#   bash scripts/run_train_v3.sh rl_v5 1 full
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ARM="${1:-rl_v5}"
SEED="${2:-1}"
MODE="${3:-smoke}"
shift $(( $# >= 3 ? 3 : $# )) || true

cd "$ROOT"
if [ "$MODE" = "smoke" ]; then
  exec python3 -m scripts.training.train_rl \
    --arm "$ARM" \
    --seed "$SEED" \
    --smoke max_steps=2,num_generations=2,prompts_per_step=2,per_device_train_batch_size=2 \
    --output-dir "./outputs/smoke_${ARM}_s${SEED}" \
    "$@"
else
  exec python3 -m scripts.training.train_rl \
    --registered configs/experiments/s4_runs_20261110.json \
    --arm "$ARM" \
    --seed "$SEED" \
    "$@"
fi
