"""Evaluate the hierarchical decomposition on the repo's models and demo logs.

Produces the before/after tables for the Process Mining project report:

models (data/eval/v1.0/seeds, BPMN input):
  tasks and BPMN nodes before, items in the top view after (per level),
  number of subprocesses, hierarchy depth, largest view, share of tasks in
  unstructured regions, whether the redrawn tree has exactly the model's DFG
  (Leemans 2018 Thm. 1) or over-approximates it, runtime
logs (data/logs, event-log input):
  cases, variants, activities, fitness and precision of the discovered model
  for IMd and IMfD, runtime

Usage (repo root):
    PYTHONPATH=backend uv run python experiments/decomposition_eval.py
"""

from __future__ import annotations

import argparse
import csv
import time
import warnings
from pathlib import Path

from app.decomposition.hierarchy import LEVELS, build_hierarchy, full_diagram
from app.decomposition.model_dfg import model_dfg
from app.decomposition.pm4py_bridge import log_metrics, read_traces
from app.decomposition.service import decompose_model, decompose_traces
from app.decomposition.tree import Operator
from app.model.formats.pydantic_ir import PydanticConverter

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "experiments" / "results" / "decomposition"


def evaluate_models(paths: list[Path]) -> list[dict]:
    rows = []
    for path in paths:
        diagram = PydanticConverter().parse(path.read_bytes())
        started = time.perf_counter()
        decomposition = decompose_model(diagram)
        seconds = time.perf_counter() - started
        tree = decomposition.tree
        process = decomposition.source.process
        assert process is not None
        unstructured = any(n.operator == Operator.FALLTHROUGH for n in tree.walk())
        if unstructured:
            dfg_check = "n/a (unstructured)"
        else:
            redrawn = model_dfg(full_diagram(tree, decomposition.source)).dfg
            original = decomposition.dfg
            if set(redrawn.edges) == set(original.edges) and set(redrawn.start) == set(original.start) and set(redrawn.end) == set(original.end):
                dfg_check = "equal"
            elif set(original.edges) <= set(redrawn.edges):
                extra = len(set(redrawn.edges) - set(original.edges))
                dfg_check = f"superset (+{extra} edges)"
            else:
                dfg_check = "MISSING EDGES"
        row = {
            "model": path.name,
            "tasks": len(decomposition.dfg.activities),
            "bpmn_nodes": len(process.flow_nodes),
            "gateways": sum(1 for n in process.flow_nodes if "Gateway" in n.type.value),
            "dfg_source": decomposition.dfg_source,
            "tree_depth": tree.depth(),
            "dfg_check": dfg_check,
            "decompose_ms": round(seconds * 1000, 1),
        }
        for level in sorted(LEVELS):
            stats = build_hierarchy(tree, decomposition.source, level).stats()
            row[f"L{level}_top_items"] = stats["root_view_items"]
            row[f"L{level}_subprocesses"] = stats["subprocesses"]
            row[f"L{level}_depth"] = stats["depth"]
            row[f"L{level}_max_view"] = stats["max_view_items"]
        row["unstructured_share"] = build_hierarchy(tree, decomposition.source, 3).stats()["fallthrough_share"]
        rows.append(row)
        print(f"{path.name}: {row['tasks']} tasks, L5 top view {row['L5_top_items']}, {dfg_check}")
    return rows


def evaluate_logs(paths: list[Path]) -> list[dict]:
    rows = []
    for path in paths:
        traces, df = read_traces(path)
        for h in (0.0, 0.2):
            started = time.perf_counter()
            decomposition = decompose_traces(traces, h)
            seconds = time.perf_counter() - started
            metrics = log_metrics(df, decomposition.tree)
            stats = build_hierarchy(decomposition.tree, decomposition.source, 3).stats()
            row = {
                "log": path.name.replace(".xes.gz", ""),
                "algorithm": "IMd" if h == 0 else f"IMfD h={h}",
                "cases": len(traces),
                "variants": metrics["variants"],
                "activities": len(decomposition.dfg.activities),
                "fitness": metrics["fitness"],
                "precision": metrics["precision"],
                "L3_top_items": stats["root_view_items"],
                "L3_subprocesses": stats["subprocesses"],
                "unstructured_share": stats["fallthrough_share"],
                "discover_ms": round(seconds * 1000, 1),
            }
            rows.append(row)
            print(f"{row['log']} {row['algorithm']}: fitness {row['fitness']} precision {row['precision']}")
    return rows


def write(rows: list[dict], name: str) -> None:
    if not rows:
        return
    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT / f"{name}.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    header = "| " + " | ".join(rows[0]) + " |"
    sep = "|" + "---|" * len(rows[0])
    lines = [header, sep] + ["| " + " | ".join(str(v) for v in row.values()) + " |" for row in rows]
    (OUT / f"{name}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", type=Path, default=ROOT / "data" / "eval" / "v1.0" / "seeds")
    parser.add_argument("--logs", type=Path, default=ROOT / "data" / "logs")
    args = parser.parse_args()
    warnings.filterwarnings("ignore")
    write(evaluate_models(sorted(args.models.glob("*.bpmn"))), "models")
    write(evaluate_logs(sorted(args.logs.glob("*.xes.gz"))), "logs")
    print(f"written to {OUT}")


if __name__ == "__main__":
    main()
