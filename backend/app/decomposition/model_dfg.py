"""BPMN model → DFG whose activities are BPMN element ids.

IMd takes a DFG; the paper obtains it from a log. Our input can be a model, so
the DFG is computed from its behaviour instead (own contribution):

1. the BPMN process is translated to a Petri net (pm4py, the same path tier-2
   Woflan validation uses), where every task is a visible transition named by
   its BPMN id and every gateway/event is a silent (τ) transition;
2. the reachability graph is explored; for every marking we compute its
   τ-closure, so a→b is a directly-follows edge iff after firing a, b can fire
   with only silent transitions in between (this captures the interleavings of
   parallel branches, which the plain BPMN sequence-flow graph does not show);
3. start activities are the visible transitions enabled from the τ-closure of
   the initial marking, end activities those after which the final marking is
   τ-reachable.

If the net is too large or unbounded (state limit) or the translation fails,
the DFG falls back to the structural one: a→b when a sequence-flow path
connects them through non-task nodes only, plus mutual edges between the
branches of a parallel split.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from tempfile import NamedTemporaryFile

from app.decomposition.dfg import Dfg
from app.model.formats.pydantic_ir import PydanticConverter
from app.model.schema import BpmnDiagram, BpmnProcess, FlowNode, FlowNodeType

ACTIVITY_TYPES = frozenset(
    {
        FlowNodeType.TASK,
        FlowNodeType.USER_TASK,
        FlowNodeType.SERVICE_TASK,
        FlowNodeType.SCRIPT_TASK,
        FlowNodeType.SEND_TASK,
        FlowNodeType.RECEIVE_TASK,
        FlowNodeType.MANUAL_TASK,
        FlowNodeType.CALL_ACTIVITY,
        FlowNodeType.SUB_PROCESS,
        FlowNodeType.INTERMEDIATE_CATCH_EVENT,
        FlowNodeType.INTERMEDIATE_THROW_EVENT,
    }
)

DEFAULT_MAX_STATES = 20_000


@dataclass
class ModelDfg:
    dfg: Dfg
    process_id: str
    # "reachability" (exact) or "structural" (fallback)
    source: str
    states: int | None = None
    warning: str | None = None
    # can a parallel branch be skipped? (None: no behavioural information)
    skip_oracle: Callable[[set[str], set[str]], bool] | None = None


def is_activity(node: FlowNode) -> bool:
    return node.type in ACTIVITY_TYPES


def main_process(diagram: BpmnDiagram) -> BpmnProcess:
    """the process with the most activities (collaborations: one pool at a time)"""
    if not diagram.processes:
        raise ValueError("diagram has no process")
    return max(
        diagram.processes,
        key=lambda proc: sum(1 for node in proc.flow_nodes if is_activity(node)),
    )


def model_dfg(diagram: BpmnDiagram, max_states: int = DEFAULT_MAX_STATES) -> ModelDfg:
    process = main_process(diagram)
    activity_ids = {node.id for node in process.flow_nodes if is_activity(node)}
    try:
        dfg, states, oracle = _reachability_dfg(diagram, process, activity_ids, max_states)
        return ModelDfg(
            dfg=dfg,
            process_id=process.id,
            source="reachability",
            states=states,
            skip_oracle=oracle,
        )
    except _StateLimitExceeded as exc:
        warning = (
            f"state space larger than {exc.limit} markings; using the structural "
            "DFG (interleavings of parallel branches are approximated)"
        )
    except Exception as exc:  # pm4py translation of unusual elements
        warning = f"Petri-net translation failed ({exc}); using the structural DFG"
    return ModelDfg(
        dfg=structural_dfg(process),
        process_id=process.id,
        source="structural",
        warning=warning,
    )


class _StateLimitExceeded(Exception):
    def __init__(self, limit: int) -> None:
        super().__init__(limit)
        self.limit = limit


def _reachability_dfg(
    diagram: BpmnDiagram,
    process: BpmnProcess,
    activity_ids: set[str],
    max_states: int,
) -> tuple[Dfg, int, Callable[[set[str], set[str]], bool]]:
    import pm4py
    from pm4py.objects.conversion.bpmn import converter as bpmn_converter
    from pm4py.objects.petri_net import semantics

    single = diagram.model_copy(update={"processes": [process]})
    xml = PydanticConverter().serialize(single)
    with NamedTemporaryFile(suffix=".bpmn") as handle:
        handle.write(xml)
        handle.flush()
        graph = pm4py.read_bpmn(handle.name)
    net, initial, final = bpmn_converter.apply(graph)

    def activity_of(transition) -> str | None:
        name = str(transition.name)
        return name if transition.label and name in activity_ids else None

    closure_cache: dict = {}

    def tau_closure(marking):
        cached = closure_cache.get(marking)
        if cached is not None:
            return cached
        seen = {marking}
        frontier = [marking]
        while frontier:
            current = frontier.pop()
            for transition in semantics.enabled_transitions(net, current):
                if activity_of(transition) is None:
                    nxt = semantics.execute(transition, net, current)
                    if nxt not in seen:
                        seen.add(nxt)
                        frontier.append(nxt)
                        if len(seen) > max_states:
                            raise _StateLimitExceeded(max_states)
        closure_cache[marking] = seen
        return seen

    def next_visible(marking) -> list[tuple[str, object]]:
        """(activity, marking after it) for each activity firable after τ-steps"""
        out = []
        for current in tau_closure(marking):
            for transition in semantics.enabled_transitions(net, current):
                activity = activity_of(transition)
                if activity is not None:
                    out.append((activity, semantics.execute(transition, net, current)))
        return out

    def can_end(marking) -> bool:
        return any(m == final for m in tau_closure(marking))

    dfg = Dfg(activities={a: 1 for a in sorted(activity_ids)})
    # explore "post-activity" markings: the state right after a visible step
    frontier: list = []
    visited: set = set()
    for activity, after in next_visible(initial):
        dfg.start[activity] = 1
        frontier.append((activity, after))
    if can_end(initial):
        dfg.empty_traces = 1
    while frontier:
        activity, marking = frontier.pop()
        if (activity, marking) in visited:
            continue
        visited.add((activity, marking))
        if len(visited) > max_states:
            raise _StateLimitExceeded(max_states)
        if can_end(marking):
            dfg.end[activity] = 1
        for nxt_activity, nxt_marking in next_visible(marking):
            dfg.edges[(activity, nxt_activity)] = 1
            if (nxt_activity, nxt_marking) not in visited:
                frontier.append((nxt_activity, nxt_marking))

    # activities that can never fire would otherwise sit isolated in the DFG
    reachable = set(dfg.start) | {b for _a, b in dfg.edges}
    dfg.activities = {a: 1 for a in sorted(activity_ids) if a in reachable}
    if not dfg.activities:
        raise ValueError("no activity is reachable in the Petri net")

    def skip_oracle(branch: set[str], siblings: set[str]) -> bool:
        """is there a complete run that fires a sibling activity but none of `branch`?"""
        frontier = [(initial, False)]
        seen = {(initial, False)}
        while frontier:
            marking, touched = frontier.pop()
            if touched and marking == final:
                return True
            for transition in semantics.enabled_transitions(net, marking):
                activity = activity_of(transition)
                if activity in branch:
                    continue
                state = (
                    semantics.execute(transition, net, marking),
                    touched or activity in siblings,
                )
                if state not in seen:
                    seen.add(state)
                    if len(seen) > max_states:
                        return False
                    frontier.append(state)
        return False

    return dfg, len(closure_cache), skip_oracle


def structural_dfg(process: BpmnProcess) -> Dfg:
    """approximate DFG from sequence-flow paths that skip non-activity nodes"""
    nodes = {node.id: node for node in process.flow_nodes}
    succ: dict[str, list[str]] = {node_id: [] for node_id in nodes}
    for flow in process.sequence_flows:
        if flow.source_ref in nodes and flow.target_ref in nodes:
            succ[flow.source_ref].append(flow.target_ref)

    def next_activities(node_id: str) -> tuple[set[str], bool]:
        """activities reached through non-activity nodes; flag: an end is reachable"""
        found: set[str] = set()
        reaches_end = False
        seen: set[str] = set()
        frontier = list(succ[node_id])
        while frontier:
            current = frontier.pop()
            if current in seen:
                continue
            seen.add(current)
            node = nodes[current]
            if is_activity(node):
                found.add(current)
                continue
            if not succ[current]:
                reaches_end = True
            frontier.extend(succ[current])
        return found, reaches_end

    activity_ids = [node.id for node in process.flow_nodes if is_activity(node)]
    dfg = Dfg(activities={a: 1 for a in activity_ids})
    for activity in activity_ids:
        targets, ends = next_activities(activity)
        for target in targets:
            dfg.edges[(activity, target)] = 1
        if ends or not succ[activity]:
            dfg.end[activity] = 1

    for node in process.flow_nodes:
        if node.type == FlowNodeType.START_EVENT:
            targets, ends = next_activities(node.id)
            for target in targets:
                dfg.start[target] = 1
            if ends:
                dfg.empty_traces = 1
    if not dfg.start:
        incoming = {b for _a, b in dfg.edges}
        dfg.start = {a: 1 for a in activity_ids if a not in incoming}

    # interleaving: activities on different branches of a parallel split
    for node in process.flow_nodes:
        if node.type != FlowNodeType.PARALLEL_GATEWAY or len(succ[node.id]) < 2:
            continue
        branches = [_branch_activities(target, nodes, succ) for target in succ[node.id]]
        for i, left in enumerate(branches):
            for right in branches[i + 1 :]:
                for a in left - right:
                    for b in right - left:
                        dfg.edges[(a, b)] = 1
                        dfg.edges[(b, a)] = 1
    return dfg


def _branch_activities(
    start: str, nodes: dict[str, FlowNode], succ: dict[str, list[str]]
) -> set[str]:
    """activities on one branch, stopping at the first parallel join"""
    found: set[str] = set()
    seen: set[str] = set()
    frontier = [start]
    while frontier:
        current = frontier.pop()
        if current in seen:
            continue
        seen.add(current)
        node = nodes[current]
        if node.type == FlowNodeType.PARALLEL_GATEWAY and len(node.incoming) > 1:
            continue
        if is_activity(node):
            found.add(current)
        frontier.extend(succ[current])
    return found
