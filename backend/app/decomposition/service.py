"""Orchestration: BPMN model or event log → process tree → hierarchy payload."""

from __future__ import annotations

import hashlib
import re
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter

from app.decomposition.dfg import Dfg, dfg_from_traces
from app.decomposition.hierarchy import (
    DEFAULT_LEVEL,
    LEVELS,
    Hierarchy,
    LeafSource,
    build_hierarchy,
    full_diagram,
)
from app.decomposition.imd import discover
from app.decomposition.model_dfg import is_activity, main_process, model_dfg
from app.decomposition.tree import Operator, ProcessTree
from app.model.formats.pydantic_ir import PydanticConverter
from app.model.schema import BpmnDiagram, FlowNodeType


@dataclass
class Decomposition:
    tree: ProcessTree
    source: LeafSource
    dfg: Dfg
    dfg_source: str
    warning: str | None
    seconds: float


_CACHE: OrderedDict[str, Decomposition] = OrderedDict()
_CACHE_SIZE = 32


def decompose_model(diagram: BpmnDiagram) -> Decomposition:
    key = hashlib.sha256(diagram.model_dump_json().encode("utf-8")).hexdigest()
    cached = _CACHE.get(key)
    if cached is not None:
        _CACHE.move_to_end(key)
        return cached
    started = perf_counter()
    computed = model_dfg(diagram)
    tree = discover(computed.dfg, skip_oracle=computed.skip_oracle)
    process = main_process(diagram)
    nodes = {node.id: node for node in process.flow_nodes if is_activity(node)}
    source = LeafSource(
        mode="model",
        labels={node_id: (node.name or node_id) for node_id, node in nodes.items()},
        element_of={node_id: node_id for node_id in nodes},
        types={node_id: node.type for node_id, node in nodes.items()},
        diagram=diagram,
        process=process,
    )
    result = Decomposition(
        tree=tree,
        source=source,
        dfg=computed.dfg,
        dfg_source=computed.source,
        warning=computed.warning,
        seconds=perf_counter() - started,
    )
    _CACHE[key] = result
    if len(_CACHE) > _CACHE_SIZE:
        _CACHE.popitem(last=False)
    return result


def decompose_traces(traces: list[list[str]], noise_threshold: float = 0.0) -> Decomposition:
    started = perf_counter()
    dfg = dfg_from_traces(traces)
    tree = discover(
        dfg, noise_threshold=noise_threshold, skip_oracle=trace_skip_oracle(traces, noise_threshold)
    )
    labels = sorted(dfg.activities)
    element_of = {label: f"Activity_{index + 1}" for index, label in enumerate(labels)}
    source = LeafSource(
        mode="log",
        labels={label: label for label in labels},
        element_of=element_of,
        types={label: FlowNodeType.TASK for label in labels},
    )
    return Decomposition(
        tree=tree,
        source=source,
        dfg=dfg,
        dfg_source="log",
        warning=None,
        seconds=perf_counter() - started,
    )


def trace_skip_oracle(traces: list[list[str]], noise_threshold: float = 0.0):
    """a parallel branch is optional when enough cases touch its siblings but not it"""
    from collections import Counter

    sets = Counter(frozenset(trace) for trace in traces)

    def oracle(branch: set[str], siblings: set[str]) -> bool:
        touching = without = 0
        for activities, count in sets.items():
            if activities & siblings:
                touching += count
                if not activities & branch:
                    without += count
        if without == 0:
            return False
        return noise_threshold <= 0 or without >= noise_threshold * touching

    return oracle


def hierarchy_payload(
    decomposition: Decomposition,
    level: int = DEFAULT_LEVEL,
    names: dict[str, str] | None = None,
) -> dict:
    started = perf_counter()
    hierarchy = build_hierarchy(decomposition.tree, decomposition.source, level, names)
    converter = PydanticConverter()
    blocks = {}
    for block in hierarchy.blocks.values():
        blocks[block.id] = {
            "id": block.id,
            "node_id": block.node_id,
            "operator": block.operator,
            "parent": block.parent,
            "depth": block.depth,
            "children": block.children,
            "activity_ids": block.activity_ids,
            "activity_names": block.activity_names,
            "element_ids": block.element_ids,
            "is_fallthrough": block.is_fallthrough,
            "fallback_title": block.fallback_title,
            "title": (names or {}).get(block.id) or block.fallback_title,
            "signature": block.signature,
            "structure": block.structure,
            "view_items": block.view_items,
            "xml": converter.serialize(block.diagram).decode("utf-8"),
        }
    stats = hierarchy.stats()
    stats.update(_input_stats(decomposition))
    stats["decompose_ms"] = round(decomposition.seconds * 1000, 1)
    stats["layout_ms"] = round((perf_counter() - started) * 1000, 1)
    return {
        "root": hierarchy.root_id,
        "level": hierarchy.level,
        "levels": {str(k): v for k, v in LEVELS.items()},
        "max_items": hierarchy.max_items,
        "blocks": blocks,
        "tree": decomposition.tree.to_string(decomposition.source.labels),
        "dfg_source": decomposition.dfg_source,
        "warning": decomposition.warning,
        "stats": stats,
    }


def _input_stats(decomposition: Decomposition) -> dict:
    tree = decomposition.tree
    out = {
        "tree_depth": tree.depth(),
        "dfg_edges": len(decomposition.dfg.edges),
    }
    process = decomposition.source.process
    if process is not None:
        out["original_nodes"] = len(process.flow_nodes)
        out["original_flows"] = len(process.sequence_flows)
        out["original_gateways"] = sum(
            1 for node in process.flow_nodes if "Gateway" in node.type.value
        )
    out["operators"] = {
        str(op): sum(1 for n in tree.walk() if n.operator == op)
        for op in (Operator.SEQUENCE, Operator.XOR, Operator.PARALLEL, Operator.LOOP, Operator.FALLTHROUGH)
    }
    return out


def discovered_model(decomposition: Decomposition, name: str) -> BpmnDiagram:
    """the full BPMN model of a log's process tree, ready for the editor"""
    diagram = full_diagram(decomposition.tree, decomposition.source, name=name)
    process = diagram.processes[0]
    safe = re.sub(r"[^A-Za-z0-9_]", "_", name)[:40] or "log"
    process.id = f"Process_{safe}"
    diagram.definitions_id = f"Definitions_{safe}"
    return diagram


def read_log(path: Path):
    from app.decomposition.pm4py_bridge import read_traces

    return read_traces(path)
