"""Process trees: the hierarchy IMd returns (Leemans et al. 2018, Sect. 2).

Every internal node is a single-entry single-exit block, which is what makes
the tree usable as a subprocess hierarchy: collapsing any internal node into a
subprocess leaves a well-formed model around it.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import StrEnum


class Operator(StrEnum):
    SEQUENCE = "seq"
    XOR = "xor"
    PARALLEL = "and"
    LOOP = "loop"
    ACTIVITY = "activity"
    TAU = "tau"
    # no cut found: the paper's flower model for logs; for a BPMN input the
    # original, unstructured fragment is shown instead
    FALLTHROUGH = "fallthrough"


SYMBOLS = {
    Operator.SEQUENCE: "→",
    Operator.XOR: "×",
    Operator.PARALLEL: "∧",
    Operator.LOOP: "↺",
    Operator.FALLTHROUGH: "?",
}


@dataclass
class ProcessTree:
    operator: Operator
    children: list[ProcessTree] = field(default_factory=list)
    activity: str | None = None
    id: str = ""
    # a log fall-through redrawn as the paper's flower model ↺(τ, ×(a1..an))
    flower: bool = False

    @staticmethod
    def leaf(activity: str) -> ProcessTree:
        return ProcessTree(Operator.ACTIVITY, activity=activity)

    @staticmethod
    def tau() -> ProcessTree:
        return ProcessTree(Operator.TAU)

    @property
    def is_leaf(self) -> bool:
        return self.operator in (Operator.ACTIVITY, Operator.TAU)

    def activities(self) -> list[str]:
        """activity leaves in left-to-right order"""
        if self.operator == Operator.ACTIVITY:
            return [self.activity] if self.activity is not None else []
        out: list[str] = []
        for child in self.children:
            out.extend(child.activities())
        return out

    def walk(self) -> Iterator[ProcessTree]:
        yield self
        for child in self.children:
            yield from child.walk()

    def depth(self) -> int:
        if not self.children:
            return 0
        return 1 + max(child.depth() for child in self.children)

    def to_string(self, labels: dict[str, str] | None = None) -> str:
        if self.operator == Operator.ACTIVITY:
            assert self.activity is not None
            return (labels or {}).get(self.activity, self.activity)
        if self.operator == Operator.TAU:
            return "τ"
        inner = ", ".join(child.to_string(labels) for child in self.children)
        return f"{SYMBOLS[self.operator]}({inner})"

    def to_json(self) -> dict:
        data: dict = {"id": self.id, "operator": str(self.operator)}
        if self.activity is not None:
            data["activity"] = self.activity
        if self.children:
            data["children"] = [child.to_json() for child in self.children]
        return data


def normalize(tree: ProcessTree) -> ProcessTree:
    """apply the language-preserving reduction rules (Leemans 2013, normal form)

    - nested →, ×, ∧ of the same operator are flattened: →(a, →(b, c)) = →(a, b, c)
    - an operator with one child is that child
    - τ inside a sequence or parallel block is dropped
    - ×(τ, ×(τ, a)) keeps a single τ
    """
    if tree.is_leaf:
        return tree
    children = [normalize(child) for child in tree.children]
    op = tree.operator
    if op in (Operator.SEQUENCE, Operator.XOR, Operator.PARALLEL):
        flat: list[ProcessTree] = []
        for child in children:
            if child.operator == op:
                flat.extend(child.children)
            else:
                flat.append(child)
        if op in (Operator.SEQUENCE, Operator.PARALLEL):
            flat = [child for child in flat if child.operator != Operator.TAU]
            if not flat:
                return ProcessTree.tau()
        if op == Operator.XOR:
            taus = [child for child in flat if child.operator == Operator.TAU]
            flat = [child for child in flat if child.operator != Operator.TAU]
            if taus:
                flat = [ProcessTree.tau(), *flat]
        if len(flat) == 1:
            return flat[0]
        children = flat
    return ProcessTree(op, children=children, activity=tree.activity)


def assign_ids(tree: ProcessTree, prefix: str = "n") -> ProcessTree:
    """stable pre-order ids, so the same model always yields the same block ids"""
    for index, node in enumerate(tree.walk()):
        node.id = f"{prefix}{index}"
    return tree
