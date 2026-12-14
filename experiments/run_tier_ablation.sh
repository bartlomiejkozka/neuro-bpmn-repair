#!/usr/bin/env bash
# End-to-end tier ablation on the frozen E7 panel.
#   ON : Tier 1 + Tier 2 + Tier 3  (the full pipeline)
#   OFF: Tier 3 only               (the model sees the broken diagram and the description)
# Both arms are scored by an independent Tier 1 + Woflan oracle and the diagram-level
# target checks in experiments/target_oracle.py.
#
# usage: experiments/run_tier_ablation.sh <label> <provider> <model> <reasoning|unset> [temperature]
set -euo pipefail
label=$1; provider=$2; model=$3; effort=$4; temperature=${5:-}
cd "$(dirname "$0")/.."
# ARMS selects which arms to run, e.g. ARMS=t3-only to reuse existing ON results
for tiers in ${ARMS:-all t3-only}; do
  out="experiments/results/e10-tier-ablation/${label}-${tiers}"
  args=(--end-to-end --tiers "$tiers" --provider "$provider" --model "$model"
        --reasoning-effort "$effort" --concurrency 1)
  [[ -n "$temperature" ]] && args+=(--temperature "$temperature")
  PYTHONPATH=backend:. .venv/bin/python experiments/run_e7.py run \
    experiments/specs/runs/e7-repair-selection.json --out "$out" "${args[@]}" > "$out.log" 2>&1 || true
  PYTHONPATH=backend:. .venv/bin/python experiments/run_e7.py analyze \
    "$out/results.jsonl" experiments/specs/runs/e7-repair-selection.json > /dev/null
  echo "done $label $tiers"
done
