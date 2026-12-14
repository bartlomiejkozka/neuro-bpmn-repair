from __future__ import annotations

import json
from pathlib import Path

from pydantic import TypeAdapter

from app.repair.ops import AtomicEditOp, apply_edit_ops
from app.services.diagrams import parse_bpmn_bytes
from app.services.validation import validate_diagram
from experiments.run_e7 import _config, _issues_json
from experiments.target_oracle import dataset_root_of, load_seed, targets_remaining

SELECTION = Path("experiments/specs/runs/e7-repair-selection.json")


async def _remaining(truth, diagram, seed) -> int:
    result = await validate_diagram(
        diagram, include_t1=True, include_t2=True, include_semantic=False
    )
    return targets_remaining(truth, diagram, _issues_json(result.issues), seed)[0]


async def test_oracle_sees_every_target_before_repair_and_none_after_the_stored_repair():
    """negative and positive control: a blind model must not score, the stored repair must"""
    cases = json.loads(SELECTION.read_text(encoding="utf-8"))["cases"]
    adapter = TypeAdapter(list[AtomicEditOp])
    for case in cases:
        truth = json.loads(Path(case["truth_path"]).read_text(encoding="utf-8"))
        seed = load_seed(truth, dataset_root_of(case["truth_path"]))
        broken = parse_bpmn_bytes(Path(case["input_path"]).read_bytes())
        repaired, results = apply_edit_ops(adapter.validate_python(truth["repair"]), broken)
        assert all(row.applied for row in results), case["case_id"]
        assert await _remaining(truth, broken, seed) == len(truth["defects"]), case["case_id"]
        assert await _remaining(truth, repaired, seed) == 0, case["case_id"]


def test_end_to_end_t3_only_arm_switches_off_tiers_one_and_two():
    on = _config(tiers="all")
    off = _config(tiers="t3-only")
    assert (on.tiers_enabled.t1, on.tiers_enabled.t2, on.tiers_enabled.t3) == (True, True, True)
    assert (off.tiers_enabled.t1, off.tiers_enabled.t2, off.tiers_enabled.t3) == (False, False, True)
