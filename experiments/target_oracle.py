"""Model-independent scoring of injected targets on a repaired diagram.

Repair-only runs (E7) can score a target as removed when the model's own finding
disappears. An end-to-end run cannot: a model that never reports a defect would look
as if it had fixed it. This module judges the repaired *diagram* instead, using only
deterministic signals:

- tier-1 targets (`R...`): the rule no longer fires on an overlapping element;
- soundness targets (deadlock, lack of synchronisation, improper completion): Woflan
  reports no soundness error on the repaired diagram (a binary verdict, so every
  soundness target in a case is judged together);
- semantic targets (`M01`-`M07`): the closed-vocabulary relation recorded in the
  ground-truth anchor holds again on the repaired diagram.

Semantic labels are compared leniently (normalised text, then token overlap), because a
repair may legitimately re-add a step under a different name. The check is therefore an
approximation and semantic outcomes still warrant manual review.
"""

from __future__ import annotations

import difflib
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from app.model.schema import BpmnDiagram
from app.services.diagrams import parse_bpmn_bytes

SOUNDNESS_CATEGORIES = {
    "deadlock",
    "lack_of_synchronisation",
    "improper_completion",
}
LABEL_SIMILARITY = 0.8


def _norm(text: str | None) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower()).split())


def _same_label(left: str | None, right: str | None) -> bool:
    a, b = _norm(left), _norm(right)
    if not a or not b:
        return False
    if a == b:
        return True
    if difflib.SequenceMatcher(None, a, b).ratio() >= LABEL_SIMILARITY:
        return True
    ta, tb = set(a.split()), set(b.split())
    return bool(ta and tb) and len(ta & tb) / len(ta | tb) >= LABEL_SIMILARITY


class _Graph:
    def __init__(self, diagram: BpmnDiagram) -> None:
        self.names: dict[str, str | None] = {}
        self.types: dict[str, str] = {}
        self.flows: list[Any] = []
        self.succ: dict[str, set[str]] = defaultdict(set)
        for process in diagram.processes:
            for node in process.flow_nodes:
                self.names[str(node.id)] = node.name
                self.types[str(node.id)] = str(getattr(node.type, "value", node.type))
            for flow in process.sequence_flows:
                self.flows.append(flow)
                self.succ[str(flow.source_ref)].add(str(flow.target_ref))

    def tasks(self, label: str | None) -> list[str]:
        return [
            node_id
            for node_id, name in self.names.items()
            if "ask" in self.types[node_id] and _same_label(name, label)
        ]

    def nodes(self, label: str | None) -> list[str]:
        return [
            node_id
            for node_id, name in self.names.items()
            if _same_label(name, label)
        ]

    def reaches(self, source: str, target: str) -> bool:
        seen, stack = {source}, [source]
        while stack:
            current = stack.pop()
            if current == target:
                return True
            for nxt in self.succ.get(current, ()):
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        return False

    def starts(self) -> list[str]:
        return [n for n, t in self.types.items() if t == "startEvent"]


def _arg(relation: dict[str, Any], role: str) -> dict[str, Any] | None:
    for argument in relation.get("arguments", []):
        if argument.get("role") == role:
            return argument
    return None


def relation_holds(
    relation: dict[str, Any], diagram: BpmnDiagram, seed: BpmnDiagram | None
) -> bool | None:
    """True/False when the relation can be checked, None when it cannot"""
    graph = _Graph(diagram)
    kind = relation.get("type")
    if kind == "exists_task":
        return bool(graph.tasks((_arg(relation, "task") or {}).get("label")))
    if kind == "precedes":
        before = graph.nodes((_arg(relation, "before") or {}).get("label"))
        after = graph.nodes((_arg(relation, "after") or {}).get("label"))
        return any(
            graph.reaches(b, a) and not graph.reaches(a, b)
            for b in before
            for a in after
            if a != b
        )
    if kind == "exists_path":
        entry = graph.nodes((_arg(relation, "path_entry") or {}).get("label"))
        step = graph.nodes((_arg(relation, "path_step") or {}).get("label"))
        return any(graph.reaches(e, s) for e in entry for s in step if e != s)
    if kind == "reaches":
        outcome = graph.nodes((_arg(relation, "outcome") or {}).get("label"))
        return any(graph.reaches(s, o) for s in graph.starts() for o in outcome)
    # `distinct_labels` and `branch_condition` are not checked: the self-check below
    # shows the label comparison does not hold on enough seeds to be trusted, so they
    # stay unscored instead of producing a misleading verdict.
    if kind == "additional_action":
        if seed is None:
            return None
        label = (_arg(relation, "action_template") or {}).get("label")
        return len(graph.tasks(label)) <= len(_Graph(seed).tasks(label))
    return None


def _overlap(left: list[str], right: list[str]) -> bool:
    return bool(set(left) & set(right))


def targets_remaining(
    truth: dict[str, Any],
    diagram: BpmnDiagram,
    deterministic_issues: list[dict[str, Any]],
    seed: BpmnDiagram | None,
) -> tuple[int, list[dict[str, Any]]]:
    """number of injected targets still present, with one status row per target"""
    soundness_open = any(
        issue.get("source") == "woflan" and issue.get("severity") == "error"
        for issue in deterministic_issues
    )
    status: list[dict[str, Any]] = []
    for defect in truth.get("defects", []):
        finding = str(defect.get("expected_finding", ""))
        elements = [str(e) for e in defect.get("expected_elements", [])]
        anchor = defect.get("anchor") or truth.get("anchor") or {}
        method, removed = "unscored", None
        if finding in SOUNDNESS_CATEGORIES:
            method, removed = "woflan_sound", not soundness_open
        elif re.fullmatch(r"R\d+", finding):
            method = "rule_absent"
            def _refs(issue: dict[str, Any]) -> list[str]:
                return [str(r) for r in issue.get("element_refs", [])] + (
                    [str(issue["element_id"])] if issue.get("element_id") else []
                )

            # a process-level finding (no element, e.g. R001) is matched by rule alone
            removed = not any(
                issue.get("rule_id") == finding
                and (not _refs(issue) or _overlap(_refs(issue), elements))
                for issue in deterministic_issues
            )
        elif isinstance(anchor.get("relation"), dict):
            method = f"relation:{anchor['relation'].get('type')}"
            holds = relation_holds(anchor["relation"], diagram, seed)
            removed = None if holds is None else holds
        status.append(
            {
                "operator": defect.get("operator"),
                "finding": finding,
                "method": method,
                "removed": removed,
            }
        )
    # an uncheckable target is conservatively counted as still present
    remaining = sum(1 for row in status if row["removed"] is not True)
    return remaining, status


def load_seed(truth: dict[str, Any], dataset_root: Path) -> BpmnDiagram | None:
    path = dataset_root / "seeds" / f"{truth.get('seed')}.bpmn"
    return parse_bpmn_bytes(path.read_bytes()) if path.exists() else None


def dataset_root_of(truth_path: str) -> Path:
    parts = Path(truth_path).parts
    return Path(*parts[: parts.index("ground_truth")])


def self_check(dataset_root: Path) -> dict[str, Any]:
    """each semantic relation must hold on the seed and fail on the variant"""
    tally: dict[str, dict[str, int]] = defaultdict(
        lambda: {"records": 0, "seed_holds": 0, "variant_fails": 0, "both": 0}
    )
    for path in sorted((dataset_root / "ground_truth").rglob("*.json")):
        truth = json.loads(path.read_text(encoding="utf-8"))
        if truth.get("class") != "SEM" or truth.get("multiplicity") != 1:
            continue
        relation = (truth.get("anchor") or {}).get("relation")
        if not isinstance(relation, dict):
            continue
        variant_id = truth["variant_id"]
        variant = parse_bpmn_bytes(
            (dataset_root / "variants" / f"{variant_id}.bpmn").read_bytes()
        )
        seed = load_seed(truth, dataset_root)
        if seed is None:
            continue
        on_seed = relation_holds(relation, seed, seed)
        on_variant = relation_holds(relation, variant, seed)
        row = tally[relation["type"]]
        row["records"] += 1
        row["seed_holds"] += bool(on_seed)
        row["variant_fails"] += on_variant is False
        row["both"] += bool(on_seed) and on_variant is False
    return dict(tally)


if __name__ == "__main__":
    import sys

    print(json.dumps(self_check(Path(sys.argv[1])), indent=2))
