"""Generate demo event logs (XES.gz + CSV) from BPMN models already in the repo.

The repo holds models but no logs. For the hierarchical-decomposition feature
(and the thesis' log-conformance part) we need logs whose ground-truth model
is known, so every log here is simulated from a sound model:

    BPMN → Petri net (pm4py, same translation as tier-2 validation)
         → random playout (fixed seed) → XES/CSV with timestamps

A noisy variant (events dropped/swapped in a share of the cases) exercises
IMfD's noise filter, and one large synthetic process tree covers the
"large log" case.

Usage (repo root):
    PYTHONPATH=backend uv run python experiments/generate_demo_logs.py
"""

from __future__ import annotations

import argparse
import gzip
import random
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

import pandas as pd
import pm4py
from pm4py.algo.simulation.playout.petri_net import algorithm as playout
from pm4py.objects.conversion.bpmn import converter as bpmn_converter

from app.model.formats.pydantic_ir import PydanticConverter
from app.services.diagrams import parse_bpmn_bytes
from app.validation.checkers import run_woflan

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "logs"

# (output name, source model, cases, short description)
MODELS = [
    ("complaint_handling", "data/eval/v1.0/seeds/13.bpmn", 300, "small: choices and optional steps"),
    ("insurance_claim_small", "data/eval/v1.0/seeds/50.bpmn", 300, "small: loop in a sequence"),
    ("customer_inquiry", "data/eval/v1.0/seeds/01.bpmn", 500, "small: parallel + nested optional"),
    ("room_service", "data/eval/v1.0/seeds/20.bpmn", 800, "medium: nested parallelism"),
    ("marketing_campaign_unstructured", "data/eval/v1.0/seeds/04.bpmn", 800, "medium: non-block-structured region"),
    ("course_registration", "data/eval/v1.0/seeds/18.bpmn", 1500, "large: 26 tasks, deep nesting"),
    ("helpdesk_tickets", "data/eval/v1.0/seeds/17.bpmn", 1500, "large: 25 tasks, many optional parts"),
    ("medical_probe_procedure", "data/eval/v1.0/seeds/55.bpmn", 1500, "large: 29 tasks, long sequence"),
]
NOISY = [("room_service_noisy", "room_service", 0.08)]
SYNTHETIC = ("synthetic_large_60", 60, 3000)


def model_net(path: Path):
    diagram = parse_bpmn_bytes(path.read_bytes())
    if run_woflan(diagram):
        raise SystemExit(f"{path} is not sound; refusing to simulate it")
    xml = PydanticConverter().serialize(diagram)
    with NamedTemporaryFile(suffix=".bpmn") as handle:
        handle.write(xml)
        handle.flush()
        graph = pm4py.read_bpmn(handle.name)
    return bpmn_converter.apply(graph)


def simulate(net, im, fm, cases: int, seed: int) -> list[list[str]]:
    random.seed(seed)
    log = playout.apply(
        net,
        im,
        final_marking=fm,
        variant=playout.Variants.BASIC_PLAYOUT,
        parameters={
            "noTraces": cases,
            "maxTraceLength": 80,
            "add_only_if_fm_is_reached": True,
        },
    )
    return [[event["concept:name"] for event in trace] for trace in log]


def add_noise(traces: list[list[str]], share: float, seed: int) -> list[list[str]]:
    rng = random.Random(seed)
    out = []
    for trace in traces:
        trace = list(trace)
        if len(trace) > 2 and rng.random() < share:
            i = rng.randrange(len(trace))
            if rng.random() < 0.5:
                del trace[i]
            else:
                j = min(len(trace) - 1, i + 1)
                trace[i], trace[j] = trace[j], trace[i]
        out.append(trace)
    return out


def to_frame(traces: list[list[str]], prefix: str, seed: int) -> pd.DataFrame:
    rng = random.Random(seed)
    rows = []
    clock = datetime(2026, 1, 5, 8, 0, tzinfo=UTC)
    for index, trace in enumerate(traces, start=1):
        clock += timedelta(minutes=rng.randint(5, 90))
        t = clock
        for activity in trace:
            t += timedelta(minutes=rng.randint(2, 240))
            rows.append({"case_id": f"{prefix}-{index:05d}", "activity": activity, "timestamp": t})
    return pd.DataFrame(rows)


def write(name: str, traces: list[list[str]], seed: int) -> dict:
    df = to_frame(traces, name[:3].upper(), seed)
    df.to_csv(OUT / f"{name}.csv", index=False)
    xes = pm4py.format_dataframe(
        df.copy(), case_id="case_id", activity_key="activity", timestamp_key="timestamp"
    )
    plain = OUT / f"{name}.xes"
    pm4py.write_xes(xes, str(plain))
    # gzip keeps the repo small; pm4py and the app read .xes.gz directly
    with plain.open("rb") as src, gzip.open(OUT / f"{name}.xes.gz", "wb", compresslevel=9) as dst:
        shutil.copyfileobj(src, dst)
    plain.unlink()
    return {
        "cases": len(traces),
        "events": sum(len(t) for t in traces),
        "variants": len({tuple(t) for t in traces}),
        "activities": len({a for t in traces for a in t}),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)

    rows = []
    clean: dict[str, list[list[str]]] = {}
    for offset, (name, rel, cases, note) in enumerate(MODELS):
        net, im, fm = model_net(ROOT / rel)
        traces = simulate(net, im, fm, cases, args.seed + offset)
        clean[name] = traces
        rows.append((name, rel, note, "0%", write(name, traces, args.seed + offset)))
        print(f"{name}: {rows[-1][-1]}")

    for name, base, share in NOISY:
        traces = add_noise(clean[base], share, args.seed)
        source = next(rel for n, rel, *_ in MODELS if n == base)
        rows.append((name, source, f"{base} + noise", f"{share:.0%}", write(name, traces, args.seed + 99)))
        print(f"{name}: {rows[-1][-1]}")

    name, activities, cases = SYNTHETIC
    random.seed(args.seed)
    from pm4py.algo.simulation.tree_generator import algorithm as tree_generator

    tree = tree_generator.apply(
        parameters={
            "mode": activities, "min": activities - 5, "max": activities + 5,
            "sequence": 0.5, "choice": 0.3, "parallel": 0.1, "loop": 0.1,
            "or": 0.0, "silent": 0.1, "duplicate": 0.0,
        }
    )
    net, im, fm = pm4py.convert_to_petri_net(tree)
    traces = simulate(net, im, fm, cases, args.seed + 500)
    labels = sorted({a for t in traces for a in t})
    rename = {label: f"Step {i + 1:02d}" for i, label in enumerate(labels)}
    traces = [[rename[a] for a in t] for t in traces]
    rows.append((name, "pm4py.generate_process_tree (seeded)", "large synthetic tree", "0%", write(name, traces, args.seed + 500)))
    print(f"{name}: {rows[-1][-1]}")

    lines = [
        "# Demo event logs",
        "",
        "Simulated with `experiments/generate_demo_logs.py` (seed "
        f"{args.seed}) from sound models in this repo, so the generating model is the ground truth.",
        "Every log is available as gzipped XES (`.xes.gz`) and as CSV (`case_id, activity, timestamp`).",
        "Import either into the app with **Import → Event log**; the discovered BPMN model opens in the",
        "editor and its subprocess hierarchy in the **Hierarchy** tab.",
        "",
        "| Log | Source model | Character | Noise | Cases | Events | Variants | Activities |",
        "|---|---|---|---|---:|---:|---:|---:|",
    ]
    for name, rel, note, noise, s in rows:
        lines.append(
            f"| `{name}` | `{rel}` | {note} | {noise} | {s['cases']} | {s['events']} | {s['variants']} | {s['activities']} |"
        )
    lines += [
        "",
        "Noise: in the given share of cases one event is dropped or swapped with its successor;",
        "use a noise threshold of about 0.2 when importing to see IMfD filter it out.",
        "",
    ]
    (OUT / "INFO.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    main()
