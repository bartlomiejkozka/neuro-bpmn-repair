"""Conversions between our process trees / logs and pm4py objects.

pm4py (Berti et al. 2019) is used as a tool only: reading XES/CSV logs,
token-based replay fitness and precision for discovered models, and as an
independent oracle (its own inductive miner) in tests.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.decomposition.tree import Operator, ProcessTree

CASE_COLUMNS = ("case:concept:name", "case_id", "caseid", "case", "case id", "trace_id")
ACTIVITY_COLUMNS = ("concept:name", "activity", "activity_name", "event", "task")
TIME_COLUMNS = ("time:timestamp", "timestamp", "time", "start_timestamp", "end_timestamp")


def to_pm4py_tree(tree: ProcessTree, labels: dict[str, str] | None = None):
    from pm4py.objects.process_tree.obj import Operator as PmOp
    from pm4py.objects.process_tree.obj import ProcessTree as PmTree

    def build(node: ProcessTree, parent) -> Any:
        op = node.operator
        if op == Operator.ACTIVITY:
            assert node.activity is not None
            return PmTree(parent=parent, label=(labels or {}).get(node.activity, node.activity))
        if op == Operator.TAU:
            return PmTree(parent=parent)
        if op == Operator.FALLTHROUGH:
            flower = ProcessTree(
                Operator.LOOP,
                [ProcessTree.tau(), ProcessTree(Operator.XOR, node.children)],
            )
            return build(flower, parent)
        if op == Operator.LOOP:
            body, *redo = node.children
            redo_node = redo[0] if len(redo) == 1 else ProcessTree(Operator.XOR, redo)
            out = PmTree(parent=parent, operator=PmOp.LOOP)
            out.children.extend([build(body, out), build(redo_node, out)])
            return out
        mapping = {
            Operator.SEQUENCE: PmOp.SEQUENCE,
            Operator.XOR: PmOp.XOR,
            Operator.PARALLEL: PmOp.PARALLEL,
        }
        out = PmTree(parent=parent, operator=mapping[op])
        out.children.extend(build(child, out) for child in node.children)
        return out

    return build(tree, None)


def read_traces(path: Path) -> tuple[list[list[str]], Any]:
    """activity sequences per case (ordered by timestamp when present) and the event dataframe"""
    import pandas as pd
    import pm4py

    suffix = path.suffix.lower()
    if suffix in (".xes", ".gz") or path.name.lower().endswith(".xes.gz"):
        df = pm4py.read_xes(str(path))
        if not isinstance(df, pd.DataFrame):
            df = pm4py.convert_to_dataframe(df)
    elif suffix == ".csv":
        df = pd.read_csv(path, sep=None, engine="python")
        df = _normalize_csv(df)
    else:
        raise ValueError(f"unsupported log format '{path.suffix}' (use .xes, .xes.gz or .csv)")

    if "case:concept:name" not in df.columns or "concept:name" not in df.columns:
        raise ValueError("the log needs a case id and an activity column")
    sort_cols = ["case:concept:name"]
    if "time:timestamp" in df.columns:
        sort_cols.append("time:timestamp")
    df = df.reset_index(drop=True)
    df["__order"] = range(len(df))
    df = df.sort_values([*sort_cols, "__order"], kind="stable")
    traces = [
        [str(a) for a in group["concept:name"].tolist()]
        for _case, group in df.groupby("case:concept:name", sort=False)
    ]
    return traces, df


def _normalize_csv(df):
    import pandas as pd

    lower = {c.lower().strip(): c for c in df.columns}

    def pick(candidates):
        return next((lower[c] for c in candidates if c in lower), None)

    case_col = pick(CASE_COLUMNS)
    act_col = pick(ACTIVITY_COLUMNS)
    time_col = pick(TIME_COLUMNS)
    if case_col is None or act_col is None:
        raise ValueError(
            "CSV log needs a case column (e.g. case_id) and an activity column (e.g. activity); "
            f"found: {list(df.columns)}"
        )
    rename = {case_col: "case:concept:name", act_col: "concept:name"}
    if time_col is not None:
        rename[time_col] = "time:timestamp"
    df = df.rename(columns=rename)
    df["case:concept:name"] = df["case:concept:name"].astype(str)
    if "time:timestamp" in df.columns:
        df["time:timestamp"] = pd.to_datetime(df["time:timestamp"], errors="coerce", utc=True)
    return df


def log_metrics(df, tree: ProcessTree, max_variants: int = 500) -> dict:
    """token-based replay fitness and precision of the discovered tree on the log"""
    import pm4py

    net, im, fm = pm4py.convert_to_petri_net(to_pm4py_tree(tree))
    variants = pm4py.get_variants(df)
    sample = df
    if len(variants) > max_variants:
        # replay the most frequent variants only; enough for a dashboard number
        top = sorted(variants.items(), key=lambda kv: -_count(kv[1]))[:max_variants]
        keep = {tuple(v) for v, _ in top}
        cases = [
            case
            for case, group in df.groupby("case:concept:name", sort=False)
            if tuple(group["concept:name"]) in keep
        ]
        sample = df[df["case:concept:name"].isin(cases)]
    fitness = pm4py.fitness_token_based_replay(sample, net, im, fm)
    precision = pm4py.precision_token_based_replay(sample, net, im, fm)
    return {
        "fitness": round(float(fitness.get("log_fitness", 0.0)), 4),
        "perc_fit_traces": round(float(fitness.get("perc_fit_traces", 0.0)), 2),
        "precision": round(float(precision), 4),
        "variants": len(variants),
        "replayed_variants": min(len(variants), max_variants),
    }


def _count(value) -> int:
    return value if isinstance(value, int) else len(value)
