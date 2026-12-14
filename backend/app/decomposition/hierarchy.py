"""Process tree → hierarchy of subprocess views (own contribution).

The process tree from IMd already is a hierarchy of single-entry single-exit
blocks; what it lacks is a notion of "how much fits on one screen". Given a
simplification level (max items per view), every view expands its node's
children inline as long as the view stays within the budget and collapses the
rest into BPMN subprocesses, each of which becomes a view of its own.

Two additions on top of the tree:

- chunking: an operator with more children than the budget (a 29-task
  sequence, a 12-way choice) is split into consecutive groups; any
  consecutive run of a →, × or ∧ block is itself a valid block
- for a BPMN input an unstructured (fall-through) region is shown as the
  original fragment; for a log it is the paper's flower model
"""

from __future__ import annotations

import hashlib
import heapq
import math
from dataclasses import dataclass, field

from app.decomposition.fragment import block_element_ids, fragment_diagram
from app.decomposition.layout import Item, ViewBuilder
from app.decomposition.tree import Operator, ProcessTree
from app.model.schema import BpmnDiagram, BpmnProcess, FlowNodeType

# simplification level → max items (tasks + collapsed subprocesses) per view
LEVELS: dict[int, int] = {1: 40, 2: 20, 3: 12, 4: 8, 5: 5}
DEFAULT_LEVEL = 3


@dataclass
class LeafSource:
    """how the tree's activities map onto BPMN elements"""

    mode: str  # "model" | "log"
    labels: dict[str, str]
    element_of: dict[str, str]
    types: dict[str, FlowNodeType]
    diagram: BpmnDiagram | None = None
    process: BpmnProcess | None = None

    def label(self, activity: str) -> str:
        return self.labels.get(activity) or activity


@dataclass
class Block:
    id: str
    node_id: str
    operator: str
    parent: str | None
    depth: int
    children: list[str]
    activity_ids: list[str]
    activity_names: list[str]
    element_ids: list[str]
    is_fallthrough: bool
    fallback_title: str
    signature: str
    structure: str
    diagram: BpmnDiagram
    view_items: int


@dataclass
class Hierarchy:
    root_id: str
    level: int
    max_items: int
    blocks: dict[str, Block] = field(default_factory=dict)
    # activities inside unstructured regions, whether collapsed or drawn inline
    unstructured: set[str] = field(default_factory=set)

    def stats(self) -> dict:
        root = self.blocks[self.root_id]
        fallthrough = self.unstructured
        return {
            "blocks": len(self.blocks),
            "subprocesses": len(self.blocks) - 1,
            "depth": max(b.depth for b in self.blocks.values()),
            "activities": len(root.activity_ids),
            "root_view_items": root.view_items,
            "max_view_items": max(b.view_items for b in self.blocks.values()),
            "fallthrough_activities": len(fallthrough),
            "fallthrough_share": round(len(fallthrough) / max(1, len(root.activity_ids)), 3),
        }


def block_id(node: ProcessTree) -> str:
    return "Block_" + node.id.replace(".", "_")


def build_hierarchy(
    tree: ProcessTree,
    source: LeafSource,
    level: int = DEFAULT_LEVEL,
    names: dict[str, str] | None = None,
) -> Hierarchy:
    max_items = LEVELS.get(level, LEVELS[DEFAULT_LEVEL])
    names = names or {}
    root = prepare(tree, source.mode, max_items)
    hierarchy = Hierarchy(root_id=block_id(root), level=level, max_items=max_items)
    hierarchy.unstructured = {
        source.element_of.get(a, a)
        for n in root.walk()
        if n.operator == Operator.FALLTHROUGH or n.flower
        for a in n.activities()
    }

    def title_of(node: ProcessTree) -> str:
        return names.get(block_id(node)) or fallback_title(node, source)

    pending: list[tuple[ProcessTree, str | None, int]] = [(root, None, 0)]
    while pending:
        node, parent, depth = pending.pop(0)
        collapsed = _collapsed_children(node, source.mode, max_items)
        collapsed_ids = {c.id for c in collapsed}
        bid = block_id(node)
        activities = node.activities()
        element_ids = [source.element_of.get(a, a) for a in activities]
        fallthrough = node.operator == Operator.FALLTHROUGH or node.flower

        if source.mode == "model" and node.operator == Operator.FALLTHROUGH:
            assert source.diagram is not None and source.process is not None
            if parent is None:
                # nothing structured at all: the root view is the model itself
                view = source.diagram.model_copy(
                    deep=True, update={"processes": [source.process.model_copy(deep=True)]}
                )
            else:
                members = block_element_ids(source.process, set(element_ids))
                view = fragment_diagram(source.diagram, source.process, members, bid)
            view_items = len(activities)
        else:
            def item_of(n: ProcessTree, _collapsed=collapsed_ids) -> Item | None:
                if n.operator == Operator.ACTIVITY:
                    assert n.activity is not None
                    return Item(
                        source.element_of.get(n.activity, n.activity),
                        source.types.get(n.activity, FlowNodeType.TASK),
                        source.label(n.activity),
                    )
                if n.id in _collapsed:
                    return Item(block_id(n), FlowNodeType.SUB_PROCESS, title_of(n))
                return None

            view = ViewBuilder(bid, item_of).diagram(node, process_name=title_of(node))
            view_items = _count_items(node, collapsed_ids)

        if source.mode == "model" and source.process is not None:
            members = sorted(block_element_ids(source.process, set(element_ids)))
        else:
            members = list(element_ids)

        hierarchy.blocks[bid] = Block(
            id=bid,
            node_id=node.id,
            operator="fallthrough" if fallthrough else str(node.operator),
            parent=parent,
            depth=depth,
            children=[block_id(c) for c in collapsed],
            activity_ids=element_ids,
            activity_names=[source.label(a) for a in activities],
            element_ids=members,
            is_fallthrough=fallthrough,
            fallback_title=fallback_title(node, source),
            signature=signature(node, source),
            structure=node.to_string({a: source.label(a) for a in activities}),
            diagram=view,
            view_items=view_items,
        )
        pending.extend((c, bid, depth + 1) for c in collapsed)
    return hierarchy


def full_diagram(tree: ProcessTree, source: LeafSource, name: str | None = None) -> BpmnDiagram:
    """the whole tree drawn flat, every block expanded (log input → editor model)"""
    root = prepare(tree, source.mode, max_items=None)

    def item_of(n: ProcessTree) -> Item | None:
        if n.operator == Operator.ACTIVITY:
            assert n.activity is not None
            return Item(
                source.element_of.get(n.activity, n.activity),
                source.types.get(n.activity, FlowNodeType.TASK),
                source.label(n.activity),
            )
        return None

    return ViewBuilder("Discovered", item_of).diagram(root, process_name=name)


# --- planning ------------------------------------------------------------------------


def prepare(tree: ProcessTree, mode: str, max_items: int | None) -> ProcessTree:
    """copy the tree, turning log fall-throughs into flowers and chunking wide nodes"""

    def visit(node: ProcessTree) -> ProcessTree:
        if node.is_leaf:
            return ProcessTree(node.operator, activity=node.activity, id=node.id)
        children = [visit(c) for c in node.children]
        if node.operator == Operator.FALLTHROUGH and mode == "log":
            # flower: ↺(τ, ×(a1, …, an))
            choice = ProcessTree(Operator.XOR, children, id=f"{node.id}.f")
            choice = _chunk(choice, max_items)
            flower = ProcessTree(Operator.LOOP, [ProcessTree.tau(), choice], id=node.id)
            flower.flower = True
            return flower
        copy = ProcessTree(node.operator, children, id=node.id)
        if node.operator in (Operator.SEQUENCE, Operator.XOR, Operator.PARALLEL):
            copy = _chunk(copy, max_items)
        return copy

    return visit(tree)


def _chunk(node: ProcessTree, max_items: int | None) -> ProcessTree:
    """split an operator with too many children into consecutive groups"""
    if max_items is None:
        return node
    taus = [c for c in node.children if c.operator == Operator.TAU]
    real = [c for c in node.children if c.operator != Operator.TAU]
    if len(real) <= max_items:
        return node
    groups = math.ceil(len(real) / max_items)
    # never leave more groups than fit either
    groups = min(groups, max_items)
    size = math.ceil(len(real) / groups)
    chunks: list[ProcessTree] = []
    for index in range(0, len(real), size):
        part = real[index : index + size]
        if len(part) == 1:
            chunks.append(part[0])
            continue
        chunk = ProcessTree(node.operator, part, id=f"{node.id}.{index // size + 1}")
        chunks.append(_chunk(chunk, max_items))
    return _chunk(ProcessTree(node.operator, [*taus, *chunks], id=node.id), max_items)


def _cost(node: ProcessTree) -> int:
    """extra view items when this node is drawn inline instead of as one subprocess"""
    return sum(1 for c in node.children if c.operator != Operator.TAU) - 1


def _collapsible(node: ProcessTree) -> bool:
    return not node.is_leaf


def _collapsed_children(node: ProcessTree, mode: str, max_items: int) -> list[ProcessTree]:
    """greedy: inline the cheapest sub-blocks while the view stays within budget"""
    if node.is_leaf or (mode == "model" and node.operator == Operator.FALLTHROUGH):
        return []
    units = sum(1 for c in node.children if c.operator != Operator.TAU)
    heap: list[tuple[int, int, int, ProcessTree]] = []
    counter = 0

    def push(children: list[ProcessTree]) -> None:
        nonlocal counter
        for child in children:
            if _collapsible(child):
                heapq.heappush(heap, (_cost(child), len(child.activities()), counter, child))
                counter += 1

    push(node.children)
    collapsed: list[ProcessTree] = []
    while heap:
        cost, _size, _n, child = heapq.heappop(heap)
        unstructured = mode == "model" and child.operator == Operator.FALLTHROUGH
        if not unstructured and units + cost <= max_items:
            units += cost
            push(child.children)
        else:
            collapsed.append(child)
    order = {n.id: i for i, n in enumerate(node.walk())}
    return sorted(collapsed, key=lambda n: order[n.id])


def _count_items(node: ProcessTree, collapsed_ids: set[str]) -> int:
    if node.operator == Operator.TAU:
        return 0
    if node.operator == Operator.ACTIVITY or node.id in collapsed_ids:
        return 1
    return sum(_count_items(c, collapsed_ids) for c in node.children)


# --- names ----------------------------------------------------------------------------


def _short(text: str, limit: int = 28) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def fallback_title(node: ProcessTree, source: LeafSource) -> str:
    """deterministic, structure-based name used when no LLM names the block"""
    activities = node.activities()
    if not activities:
        return "Empty"

    def first_label(n: ProcessTree) -> str:
        acts = n.activities()
        return _short(source.label(acts[0]), 22) if acts else "skip"

    op = node.operator
    if op == Operator.FALLTHROUGH or node.flower:
        return f"Unstructured region ({len(activities)} tasks)"
    if op == Operator.ACTIVITY:
        return _short(source.label(activities[0]))
    real = [c for c in node.children if c.operator != Operator.TAU]
    if op == Operator.SEQUENCE:
        if len(activities) == 1:
            return _short(source.label(activities[0]))
        return f"{_short(source.label(activities[0]), 22)} … {_short(source.label(activities[-1]), 22)}"
    if op == Operator.XOR:
        if len(real) == 1:
            return "Optional: " + fallback_title(real[0], source)
        return "Choice: " + " / ".join(first_label(c) for c in real[:3]) + (" / …" if len(real) > 3 else "")
    if op == Operator.PARALLEL:
        return "Parallel: " + " + ".join(first_label(c) for c in real[:3]) + (" + …" if len(real) > 3 else "")
    if op == Operator.LOOP:
        return "Repeat: " + fallback_title(node.children[0], source) if node.children[0].operator != Operator.TAU else "Repeat"
    return _short(source.label(activities[0]))


def signature(node: ProcessTree, source: LeafSource) -> str:
    """content hash of a block: same structure and labels → same cached LLM name"""
    text = node.to_string({a: source.label(a) for a in node.activities()})
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
