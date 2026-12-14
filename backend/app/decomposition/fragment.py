"""Map a block's activities back to the BPMN elements of the original model.

A process-tree block only knows its activities. To highlight a block in the
full diagram, to scope chat/repair to it, or to show an unstructured region as
it was drawn, we also need the gateways and flows that belong to it.

A gateway belongs to the block when all activities it connects to (through
other non-activity nodes) on both sides are inside the block, or when it is the
block's own split (all successors inside, it branches) or own join (all
predecessors inside, it merges).
"""

from __future__ import annotations

from app.decomposition.model_dfg import is_activity
from app.model.schema import (
    Bounds,
    BpmnDiagram,
    BpmnProcess,
    FlowNode,
    FlowNodeType,
    SequenceFlow,
)


def block_element_ids(process: BpmnProcess, activity_ids: set[str]) -> set[str]:
    nodes = {node.id: node for node in process.flow_nodes}
    succ: dict[str, list[str]] = {node_id: [] for node_id in nodes}
    pred: dict[str, list[str]] = {node_id: [] for node_id in nodes}
    for flow in process.sequence_flows:
        if flow.source_ref in nodes and flow.target_ref in nodes:
            succ[flow.source_ref].append(flow.target_ref)
            pred[flow.target_ref].append(flow.source_ref)

    def adjacent_activities(start: str, graph: dict[str, list[str]]) -> set[str]:
        found: set[str] = set()
        seen: set[str] = set()
        frontier = list(graph[start])
        while frontier:
            current = frontier.pop()
            if current in seen:
                continue
            seen.add(current)
            if is_activity(nodes[current]):
                found.add(current)
            else:
                frontier.extend(graph[current])
        return found

    selected = set(activity_ids) & set(nodes)
    for node in process.flow_nodes:
        if is_activity(node) or node.type in (FlowNodeType.START_EVENT, FlowNodeType.END_EVENT):
            continue
        after = adjacent_activities(node.id, succ)
        before = adjacent_activities(node.id, pred)
        inner = bool(after or before) and (after | before) <= selected
        own_split = len(succ[node.id]) > 1 and bool(after) and after <= selected
        own_join = len(pred[node.id]) > 1 and bool(before) and before <= selected
        if inner or own_split or own_join:
            selected.add(node.id)
    return selected


def block_flow_ids(process: BpmnProcess, element_ids: set[str]) -> set[str]:
    return {
        flow.id
        for flow in process.sequence_flows
        if flow.source_ref in element_ids and flow.target_ref in element_ids
    }


def fragment_diagram(
    diagram: BpmnDiagram, process: BpmnProcess, element_ids: set[str], prefix: str
) -> BpmnDiagram:
    """the induced sub-model, with its original geometry"""
    flows = block_flow_ids(process, element_ids)
    nodes = [node.model_copy(deep=True) for node in process.flow_nodes if node.id in element_ids]
    seq = [flow.model_copy(deep=True) for flow in process.sequence_flows if flow.id in flows]
    _add_boundary_events(process, element_ids, nodes, seq, prefix)
    sub = BpmnProcess(
        id=f"Process_{prefix}",
        name=process.name,
        flow_nodes=nodes,
        sequence_flows=seq,
    )
    return BpmnDiagram(
        definitions_id=f"Definitions_{prefix}",
        namespaces=dict(diagram.namespaces),
        processes=[sub],
    )


def _add_boundary_events(
    process: BpmnProcess,
    element_ids: set[str],
    nodes: list[FlowNode],
    flows: list[SequenceFlow],
    prefix: str,
) -> None:
    """a cut-out fragment gets its own start/end event wired to where the
    original model entered and left it, so it is a valid process on its own"""
    entries = {
        f.target_ref
        for f in process.sequence_flows
        if f.target_ref in element_ids and f.source_ref not in element_ids
    }
    exits = {
        f.source_ref
        for f in process.sequence_flows
        if f.source_ref in element_ids and f.target_ref not in element_ids
    }
    placed = [n.bounds for n in nodes if n.bounds is not None]
    if placed:
        left = min(b.x for b in placed) - 90
        right = max(b.x + b.width for b in placed) + 54
        mid = (min(b.y for b in placed) + max(b.y + b.height for b in placed)) / 2
    else:
        left, right, mid = 0.0, 400.0, 100.0
    start_id, end_id = f"Start_{prefix}", f"End_{prefix}"
    nodes.append(
        FlowNode(id=start_id, type=FlowNodeType.START_EVENT,
                 bounds=Bounds(x=left, y=mid - 18, width=36, height=36))
    )
    nodes.append(
        FlowNode(id=end_id, type=FlowNodeType.END_EVENT,
                 bounds=Bounds(x=right, y=mid - 18, width=36, height=36))
    )
    for index, target in enumerate(sorted(entries)):
        flows.append(SequenceFlow(id=f"Flow_{prefix}_in{index}", source_ref=start_id, target_ref=target))
    for index, source in enumerate(sorted(exits)):
        flows.append(SequenceFlow(id=f"Flow_{prefix}_out{index}", source_ref=source, target_ref=end_id))
