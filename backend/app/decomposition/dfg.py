"""Directly-follows graph (DFG) and the small graph algorithms IMd needs.

The DFG is the only input to the decomposition (Leemans et al. 2018, Def. 1):
nodes are activities, an edge a→b means "b can directly follow a", plus the
sets of start and end activities. Frequencies are kept for logs (IMfD noise
filtering); a DFG computed from a model uses frequency 1 everywhere.

`empty_traces` records whether the empty trace belongs to the language: a DFG
cannot express it, but a BPMN model with a skip branch or a log with an empty
case can, and IMd needs it to place a τ.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field


@dataclass
class Dfg:
    activities: dict[str, int] = field(default_factory=dict)
    edges: dict[tuple[str, str], int] = field(default_factory=dict)
    start: dict[str, int] = field(default_factory=dict)
    end: dict[str, int] = field(default_factory=dict)
    empty_traces: int = 0

    def add_edge(self, a: str, b: str, freq: int = 1) -> None:
        self.edges[(a, b)] = self.edges.get((a, b), 0) + freq

    def successors(self) -> dict[str, set[str]]:
        succ: dict[str, set[str]] = {a: set() for a in self.activities}
        for a, b in self.edges:
            succ[a].add(b)
        return succ

    def predecessors(self) -> dict[str, set[str]]:
        pred: dict[str, set[str]] = {a: set() for a in self.activities}
        for a, b in self.edges:
            pred[b].add(a)
        return pred

    def copy(self) -> Dfg:
        return Dfg(
            activities=dict(self.activities),
            edges=dict(self.edges),
            start=dict(self.start),
            end=dict(self.end),
            empty_traces=self.empty_traces,
        )

    def to_json(self) -> dict:
        return {
            "activities": sorted(self.activities),
            "edges": [[a, b, f] for (a, b), f in sorted(self.edges.items())],
            "start": sorted(self.start),
            "end": sorted(self.end),
            "empty_traces": self.empty_traces,
        }


def dfg_from_traces(traces: Iterable[Iterable[str]]) -> Dfg:
    """build a DFG from plain activity sequences (one entry per case)"""
    dfg = Dfg()
    for trace in traces:
        events = list(trace)
        if not events:
            dfg.empty_traces += 1
            continue
        for event in events:
            dfg.activities[event] = dfg.activities.get(event, 0) + 1
        dfg.start[events[0]] = dfg.start.get(events[0], 0) + 1
        dfg.end[events[-1]] = dfg.end.get(events[-1], 0) + 1
        for a, b in zip(events, events[1:], strict=False):
            dfg.add_edge(a, b)
    return dfg


# --- graph helpers (kept local so the module has no networkx dependency) ---


def strongly_connected_components(
    nodes: Iterable[str], succ: dict[str, set[str]]
) -> list[set[str]]:
    """Tarjan's algorithm, iterative so deep DFGs do not hit the recursion limit"""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    components: list[set[str]] = []
    counter = 0
    for root in nodes:
        if root in index:
            continue
        work = [(root, iter(sorted(succ.get(root, ()))))]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, children = work[-1]
            advanced = False
            for child in children:
                if child not in index:
                    index[child] = low[child] = counter
                    counter += 1
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(sorted(succ.get(child, ())))))
                    advanced = True
                    break
                if child in on_stack:
                    low[node] = min(low[node], index[child])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index[node]:
                component: set[str] = set()
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.add(member)
                    if member == node:
                        break
                components.append(component)
    return components


def connected_components(
    nodes: Iterable[str], neighbours: dict[str, set[str]]
) -> list[set[str]]:
    """components of an undirected graph given as a symmetric adjacency map"""
    seen: set[str] = set()
    components: list[set[str]] = []
    for root in nodes:
        if root in seen:
            continue
        component = {root}
        frontier = [root]
        seen.add(root)
        while frontier:
            node = frontier.pop()
            for other in neighbours.get(node, ()):
                if other not in seen:
                    seen.add(other)
                    component.add(other)
                    frontier.append(other)
        components.append(component)
    return components


def undirected(nodes: Iterable[str], edges: Iterable[tuple[str, str]]) -> dict[str, set[str]]:
    adj: dict[str, set[str]] = defaultdict(set)
    for node in nodes:
        adj[node]
    for a, b in edges:
        if a != b:
            adj[a].add(b)
            adj[b].add(a)
    return adj


def reachability(nodes: Iterable[str], succ: dict[str, set[str]]) -> dict[str, set[str]]:
    """for each node, the nodes reachable by one or more edges"""
    result: dict[str, set[str]] = {}
    for root in nodes:
        seen: set[str] = set()
        frontier = list(succ.get(root, ()))
        while frontier:
            node = frontier.pop()
            if node in seen:
                continue
            seen.add(node)
            frontier.extend(succ.get(node, ()))
        result[root] = seen
    return result
