#!/usr/bin/env bash
# One-click single-GPU Shuffle-R1 preparation or training.
# Usage:
#   bash scripts/run_shuffle_r1.sh prepare
#   bash scripts/run_shuffle_r1.sh train --inputs ./data/shuffle_r1 --stop-after 150
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CMD="${1:-prepare}"
shift || true

WORK_DIR="${VLM_GEO_SHUFFLE_WORK_DIR:-$ROOT/outputs/shuffle_r1}"
exec python3 "$ROOT/shuffle_r1/run.py" "$CMD" --work-dir "$WORK_DIR" "$@"
