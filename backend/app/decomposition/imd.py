"""Inductive Miner – directly-follows (IMd / IMfD).

Implementation of the IMd framework from

    S.J.J. Leemans, D. Fahland, W.M.P. van der Aalst (2018).
    Scalable process discovery and conformance checking.
    Software & Systems Modeling 17, 599–631.

What is taken from the paper:

- the four cuts, detected on the DFG alone (Sect. 3.2 / Appendix 1):
    × exclusive choice  – connected components of the (undirected) DFG
    → sequence          – strongly connected components, pairwise-unreachable
                          ones merged, ordered by reachability
    ∧ concurrency       – connected components of the *negated* DFG, every
                          component needing a start and an end activity
    ↺ loop              – body = start ∪ end activities, the remaining
                          components become redo parts when they are only
                          entered from end and only left to start activities
- DFG splitting instead of log splitting (Sect. 4.1): a part's start/end
  activities are the activities with an edge from/to another part
- recursion with the single-activity base case and a fall-through when no
  cut exists (flower model)
- IMfD: infrequent edges (freq < h · max outgoing freq of their source) are
  filtered when no cut is found on the unfiltered graph

What we added (documented in the report):

- optional stretches of a sequence become ×(τ, →(…)), nested as the DFG's
  "jumps" over sequence parts dictate: a DFG computed from a BPMN model has
  skip branches whose emptiness the plain DFG cannot show
- a "τ-loop" fall-through before the flower model: edges from end back to
  start activities are a loop around the whole block, ↺(X, τ)
- the fall-through node keeps its activities so the BPMN view can show the
  original, unstructured fragment instead of a flower
- an optional "skip oracle" for concurrency: a DFG cannot show that a whole
  parallel branch may be skipped (Sect. 4.3 lists τ under ∧ as an IMd
  limitation). When the caller can answer "is there a complete run touching
  the sibling branches but not this one?" (from the log's traces, or from the
  model's reachability graph), that branch becomes ×(τ, …)
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from app.decomposition.dfg import (
    Dfg,
    connected_components,
    reachability,
    strongly_connected_components,
    undirected,
)
from app.decomposition.tree import Operator, ProcessTree, assign_ids, normalize


# (branch activities, sibling activities) → can the branch be skipped?
SkipOracle = Callable[[set[str], set[str]], bool]


@dataclass
class Cut:
    operator: Operator
    parts: list[set[str]]


def discover(
    dfg: Dfg, noise_threshold: float = 0.0, skip_oracle: SkipOracle | None = None
) -> ProcessTree:
    """IMd (noise_threshold == 0) or IMfD (noise_threshold in (0, 1])"""
    tree = _Miner(noise_threshold, skip_oracle).run(dfg)
    return assign_ids(normalize(tree))


class _Miner:
    def __init__(self, h: float, skip_oracle: SkipOracle | None) -> None:
        self.h = h
        self.skip_oracle = skip_oracle

    def run(self, dfg: Dfg) -> ProcessTree:
        return _imd(dfg, self.h, self)


def _imd(dfg: Dfg, h: float, miner: _Miner | None = None) -> ProcessTree:
    activities = set(dfg.activities)
    if not activities:
        return ProcessTree.tau()

    if dfg.empty_traces and _keep_empty_traces(dfg, h):
        rest = dfg.copy()
        rest.empty_traces = 0
        return ProcessTree(Operator.XOR, [ProcessTree.tau(), _imd(rest, h, miner)])

    # base case
    if len(activities) == 1:
        (activity,) = activities
        leaf = ProcessTree.leaf(activity)
        if (activity, activity) in dfg.edges:
            return ProcessTree(Operator.LOOP, [leaf, ProcessTree.tau()])
        return leaf

    cut = find_cut(dfg)
    if cut is None and h > 0:
        filtered = filter_infrequent(dfg, h)
        cut = find_cut(filtered)
        if cut is not None:
            dfg = filtered
    if cut is not None:
        return _apply_cut(dfg, cut, h, miner)

    return _fall_through(dfg, h, miner)


def _keep_empty_traces(dfg: Dfg, h: float) -> bool:
    if h <= 0:
        return True
    total = sum(dfg.start.values()) + dfg.empty_traces
    return dfg.empty_traces >= h * total


# --- cut detection -------------------------------------------------------------


def find_cut(dfg: Dfg) -> Cut | None:
    for detect in (xor_cut, sequence_cut, parallel_cut, loop_cut):
        cut = detect(dfg)
        if cut is not None and len(cut.parts) > 1:
            return cut
    return None


def xor_cut(dfg: Dfg) -> Cut | None:
    nodes = sorted(dfg.activities)
    parts = connected_components(nodes, undirected(nodes, dfg.edges))
    return Cut(Operator.XOR, _sorted_parts(parts)) if len(parts) > 1 else None


def sequence_cut(dfg: Dfg) -> Cut | None:
    nodes = sorted(dfg.activities)
    succ = dfg.successors()
    groups = strongly_connected_components(nodes, succ)

    while True:
        owner = {a: i for i, group in enumerate(groups) for a in group}
        gsucc: dict[str, set[str]] = {str(i): set() for i in range(len(groups))}
        for a, b in dfg.edges:
            if owner[a] != owner[b]:
                gsucc[str(owner[a])].add(str(owner[b]))
        gnodes = [str(i) for i in range(len(groups))]

        # merging can close a cycle between groups: collapse it again
        cycles = [c for c in strongly_connected_components(gnodes, gsucc) if len(c) > 1]
        if cycles:
            groups = _merge(groups, [{int(i) for i in c} for c in cycles])
            continue

        reach = reachability(gnodes, gsucc)
        pair = next(
            (
                {i, j}
                for i in range(len(groups))
                for j in range(i + 1, len(groups))
                if str(j) not in reach[str(i)] and str(i) not in reach[str(j)]
            ),
            None,
        )
        if pair is None:
            break
        groups = _merge(groups, [pair])

    if len(groups) < 2:
        return None
    gnodes = [str(i) for i in range(len(groups))]
    owner = {a: i for i, group in enumerate(groups) for a in group}
    gsucc = {str(i): set() for i in range(len(groups))}
    for a, b in dfg.edges:
        if owner[a] != owner[b]:
            gsucc[str(owner[a])].add(str(owner[b]))
    reach = reachability(gnodes, gsucc)
    # a chain: the group that reaches the most comes first
    order = sorted(range(len(groups)), key=lambda i: -len(reach[str(i)]))
    return Cut(Operator.SEQUENCE, [groups[i] for i in order])


def parallel_cut(dfg: Dfg) -> Cut | None:
    nodes = sorted(dfg.activities)
    neg: dict[str, set[str]] = {a: set() for a in nodes}
    for i, a in enumerate(nodes):
        for b in nodes[i + 1 :]:
            if (a, b) not in dfg.edges or (b, a) not in dfg.edges:
                neg[a].add(b)
                neg[b].add(a)
    parts = connected_components(nodes, neg)
    if len(parts) < 2:
        return None
    starts, ends = set(dfg.start), set(dfg.end)
    good = [p for p in parts if p & starts and p & ends]
    bad = [p for p in parts if not (p & starts and p & ends)]
    if len(good) < 2:
        return None
    for part in bad:
        good[0] |= part
    return Cut(Operator.PARALLEL, _sorted_parts(good))


def loop_cut(dfg: Dfg) -> Cut | None:
    starts, ends = set(dfg.start), set(dfg.end)
    body = starts | ends
    rest = sorted(set(dfg.activities) - body)
    if not rest:
        return None
    inner_edges = [(a, b) for a, b in dfg.edges if a in rest and b in rest]
    redo: list[set[str]] = []
    for component in connected_components(rest, undirected(rest, inner_edges)):
        entered_from_end = False
        exits_to_start = False
        misplaced = False
        for a, b in dfg.edges:
            if b in component and a not in component:
                if a in ends:
                    entered_from_end = True
                else:
                    misplaced = True
            if a in component and b not in component:
                if b in starts:
                    exits_to_start = True
                else:
                    misplaced = True
        if misplaced or not entered_from_end or not exits_to_start:
            body |= component
        else:
            redo.append(component)
    if not redo:
        return None
    return Cut(Operator.LOOP, [body, *_sorted_parts(redo)])


# --- DFG splitting (Sect. 4.1) ---------------------------------------------------


def project(dfg: Dfg, part: set[str], *, boundary: bool) -> Dfg:
    """the sub-DFG of one cut part

    boundary=True: an edge entering the part makes its target a start activity
    and an edge leaving it makes its source an end activity (→ and ↺ redo).
    boundary=False: start/end activities are the original ones restricted to
    the part (× and ∧, and the loop body).
    """
    sub = Dfg(activities={a: dfg.activities[a] for a in part})
    for (a, b), freq in dfg.edges.items():
        if a in part and b in part:
            sub.edges[(a, b)] = freq
        elif boundary and a not in part and b in part:
            sub.start[b] = sub.start.get(b, 0) + freq
        elif boundary and a in part and b not in part:
            sub.end[a] = sub.end.get(a, 0) + freq
    for a, freq in dfg.start.items():
        if a in part:
            sub.start[a] = sub.start.get(a, 0) + freq
    for a, freq in dfg.end.items():
        if a in part:
            sub.end[a] = sub.end.get(a, 0) + freq
    return sub


def _apply_cut(dfg: Dfg, cut: Cut, h: float, miner: _Miner | None = None) -> ProcessTree:
    op = cut.operator
    if op == Operator.SEQUENCE:
        children = [_imd(project(dfg, part, boundary=True), h, miner) for part in cut.parts]
        return _sequence_with_skips(dfg, cut.parts, children)
    if op == Operator.LOOP:
        body, *redo = cut.parts
        children = [_imd(project(dfg, body, boundary=False), h, miner)]
        children += [_imd(project(dfg, part, boundary=True), h, miner) for part in redo]
        return ProcessTree(op, children)
    children = [_imd(project(dfg, part, boundary=False), h, miner) for part in cut.parts]
    if op == Operator.PARALLEL and miner is not None and miner.skip_oracle is not None:
        everything = set(dfg.activities)
        children = [
            ProcessTree(Operator.XOR, [ProcessTree.tau(), child])
            if miner.skip_oracle(part, everything - part)
            else child
            for part, child in zip(cut.parts, children, strict=True)
        ]
    return ProcessTree(op, children)


def _sequence_with_skips(
    dfg: Dfg, parts: list[set[str]], children: list[ProcessTree]
) -> ProcessTree:
    """→(children) with the optional stretches the DFG reveals made explicit

    A "jump" (i, j) says a trace can pass sequence boundaries i..j without
    executing parts i..j-1: a start activity in part j gives (0, j), an end
    activity in part i gives (i+1, n), an edge from part i to part j > i+1
    gives (i+1, j). In a block-structured model the jumps nest, and each one
    becomes ×(τ, →(parts i..j-1)). Crossing jumps (a, b), (c, d) with
    a < c < b < d come from non-block-structured choices; (a, b) is split into
    (a, c) and (c, b), which keeps every skip the model allows at the price of
    a few it does not (lost precision, never lost fitness).
    """
    n = len(parts)
    owner = {a: i for i, part in enumerate(parts) for a in part}
    jumps: set[tuple[int, int]] = set()
    for a in dfg.start:
        if owner[a] > 0:
            jumps.add((0, owner[a]))
    for a in dfg.end:
        if owner[a] < n - 1:
            jumps.add((owner[a] + 1, n))
    for a, b in dfg.edges:
        i, j = owner[a], owner[b]
        if j > i + 1:
            jumps.add((i + 1, j))
    jumps = {(s, t) for s, t in jumps if s < t and (s, t) != (0, n)}
    jumps = _uncross(jumps)

    def optional(node: ProcessTree) -> ProcessTree:
        return ProcessTree(Operator.XOR, [ProcessTree.tau(), node])

    def build(start: int, stop: int) -> ProcessTree:
        items: list[ProcessTree] = []
        i = start
        while i < stop:
            ends = [t for s, t in jumps if s == i and t <= stop and (s, t) != (start, stop)]
            if ends:
                j = max(ends)
                items.append(optional(build(i, j)))
                i = j
            else:
                items.append(children[i])
                i += 1
        return items[0] if len(items) == 1 else ProcessTree(Operator.SEQUENCE, items)

    return build(0, n)


def _uncross(intervals: set[tuple[int, int]]) -> set[tuple[int, int]]:
    """split crossing intervals until the family is laminar (nested or disjoint)"""
    intervals = set(intervals)
    while True:
        crossing = next(
            (
                ((a, b), c)
                for a, b in sorted(intervals)
                for c, d in sorted(intervals)
                if a < c < b < d
            ),
            None,
        )
        if crossing is None:
            return intervals
        (a, b), c = crossing
        intervals.discard((a, b))
        intervals |= {(a, c), (c, b)}


# --- fall-throughs ---------------------------------------------------------------


def _fall_through(dfg: Dfg, h: float, miner: _Miner | None = None) -> ProcessTree:
    ends, starts = set(dfg.end), set(dfg.start)
    back_edges = [(a, b) for a, b in dfg.edges if a in ends and b in starts]
    if back_edges:
        # τ-loop: drop the back edges; what remains is one iteration
        inner = dfg.copy()
        for edge in back_edges:
            inner.edges.pop(edge)
        if find_cut(inner) is not None:
            return ProcessTree(Operator.LOOP, [_imd(inner, h, miner), ProcessTree.tau()])
    # flower model: every activity, any order, any number of times
    leaves = [ProcessTree.leaf(a) for a in sorted(dfg.activities)]
    return ProcessTree(Operator.FALLTHROUGH, leaves)


# --- helpers -----------------------------------------------------------------------


def filter_infrequent(dfg: Dfg, h: float) -> Dfg:
    """IMfD: keep an edge only if it is at least h × the strongest edge out of its source"""
    out = dfg.copy()
    strongest: dict[str, int] = {}
    for (a, _b), freq in dfg.edges.items():
        strongest[a] = max(strongest.get(a, 0), freq)
    out.edges = {
        (a, b): freq for (a, b), freq in dfg.edges.items() if freq >= h * strongest[a]
    }
    if dfg.start:
        top = max(dfg.start.values())
        out.start = {a: f for a, f in dfg.start.items() if f >= h * top}
    if dfg.end:
        top = max(dfg.end.values())
        out.end = {a: f for a, f in dfg.end.items() if f >= h * top}
    return out


def _merge(groups: list[set[str]], merges: list[set[int]]) -> list[set[str]]:
    absorbed: set[int] = set()
    out: list[set[str]] = []
    for merge in merges:
        merge = merge - absorbed
        if not merge:
            continue
        out.append(set().union(*(groups[i] for i in merge)))
        absorbed |= merge
    out += [group for i, group in enumerate(groups) if i not in absorbed]
    return out


def _sorted_parts(parts: list[set[str]]) -> list[set[str]]:
    return sorted(parts, key=lambda p: min(p))
