#!/usr/bin/env bash
# One-click CF-Geo + visual-dependence probe for any Qwen2.5-VL checkpoint.
# Usage:
#   bash scripts/run_probe.sh base_3b
#   bash scripts/run_probe.sh official_shuffle_3b
#   bash scripts/run_probe.sh /path/to/local-checkpoint my_model
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODEL="${1:-base_3b}"
NAME="${2:-}"
shift $(( $# >= 2 ? 2 : $# )) || true

ARGS=(--model "$MODEL")
if [ -n "$NAME" ]; then
  ARGS+=(--name "$NAME")
fi

exec python3 "$ROOT/scripts/run_cfgeo_probe.py" "${ARGS[@]}" "$@"
