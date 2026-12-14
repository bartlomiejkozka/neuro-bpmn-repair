"""Block-structured BPMN layout for diagrams generated from a process tree.

The serializer's own fallback places unpositioned nodes on a single line, which
is unreadable for anything with branches. Because a view is generated from a
process tree, its layout can follow the tree instead:

    →  children left to right, aligned on one horizontal port line
    ×/∧ split gateway, branches stacked vertically, join gateway
    ↺  join gateway → body → split gateway, redo parts underneath, drawn
       right-to-left back to the join

Every fragment reports its size and the y offset of its entry/exit "port", so
parents can align children and route orthogonal sequence flows.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.decomposition.tree import Operator, ProcessTree
from app.model.schema import (
    Bounds,
    BpmnDiagram,
    BpmnProcess,
    FlowNode,
    FlowNodeType,
    SequenceFlow,
    Waypoint,
)

TASK_W, TASK_H = 110, 70
BLOCK_W, BLOCK_H = 130, 80
GW = 50
EVENT = 36
H_GAP = 45
V_GAP = 30
TAU_H = 30
MARGIN = 60


@dataclass
class Item:
    """how one tree leaf (or a collapsed subtree) is drawn"""

    id: str
    type: FlowNodeType
    name: str | None


@dataclass
class _Point:
    x: float
    y: float


@dataclass
class _Ports:
    in_id: str
    in_pt: _Point
    out_id: str
    out_pt: _Point


@dataclass
class _Canvas:
    prefix: str
    nodes: list[FlowNode] = field(default_factory=list)
    flows: list[SequenceFlow] = field(default_factory=list)
    counter: int = 0

    def node(self, node_id: str, type_: FlowNodeType, name: str | None, b: Bounds) -> None:
        self.nodes.append(FlowNode(id=node_id, type=type_, name=name, bounds=b))

    def flow(self, source: str, target: str, points: list[_Point]) -> None:
        self.counter += 1
        self.flows.append(
            SequenceFlow(
                id=f"Flow_{self.prefix}_{self.counter}",
                source_ref=source,
                target_ref=target,
                waypoints=_dedupe([Waypoint(x=p.x, y=p.y) for p in points]),
            )
        )


class ViewBuilder:
    """turns a (possibly partially collapsed) process tree into a laid-out BpmnDiagram

    `item_of(node)` returns how a node is drawn when it is a leaf or collapsed
    (an Item), or None when it must be expanded inline.
    """

    def __init__(self, prefix: str, item_of) -> None:
        self.prefix = prefix
        self.item_of = item_of
        self._size: dict[int, tuple[float, float, float]] = {}

    # --- measuring -------------------------------------------------------------

    def measure(self, node: ProcessTree) -> tuple[float, float, float]:
        """(width, height, port_y)"""
        key = id(node)
        if key in self._size:
            return self._size[key]
        size = self._measure(node)
        self._size[key] = size
        return size

    def _measure(self, node: ProcessTree) -> tuple[float, float, float]:
        if node.operator == Operator.TAU:
            return (0, TAU_H, TAU_H / 2)
        item = self.item_of(node)
        if item is not None:
            w, h = (BLOCK_W, BLOCK_H) if item.type == FlowNodeType.SUB_PROCESS else (TASK_W, TASK_H)
            return (w, h, h / 2)
        op = node.operator
        if op == Operator.SEQUENCE:
            parts = [self.measure(c) for c in node.children if c.operator != Operator.TAU]
            top = max(p[2] for p in parts)
            bottom = max(p[1] - p[2] for p in parts)
            width = sum(p[0] for p in parts) + H_GAP * (len(parts) - 1)
            return (width, top + bottom, top)
        if op in (Operator.XOR, Operator.PARALLEL):
            parts = [self.measure(c) for c in node.children]
            inner_w = max(p[0] for p in parts)
            height = sum(p[1] for p in parts) + V_GAP * (len(parts) - 1)
            height = max(height, GW)
            return (2 * GW + 2 * H_GAP + inner_w, height, height / 2)
        if op == Operator.LOOP:
            body, *redo = node.children
            bw, bh, bp = self.measure(body)
            redo_parts = [self.measure(c) for c in redo]
            inner_w = max([bw, *(p[0] for p in redo_parts)])
            top = max(bp, GW / 2)
            height = top + max(bh - bp, GW / 2)
            height += sum(V_GAP + p[1] for p in redo_parts)
            return (2 * GW + 2 * H_GAP + inner_w, height, top)
        raise ValueError(f"cannot lay out operator {op}")

    # --- placing -----------------------------------------------------------------

    def place(self, node: ProcessTree, x: float, y: float, canvas: _Canvas) -> _Ports | None:
        """draw node with its box's top-left corner at (x, y); None for τ"""
        if node.operator == Operator.TAU:
            return None
        w, h, port = self.measure(node)
        item = self.item_of(node)
        if item is not None:
            canvas.node(item.id, item.type, item.name, Bounds(x=x, y=y, width=w, height=h))
            return _Ports(item.id, _Point(x, y + port), item.id, _Point(x + w, y + port))
        op = node.operator
        if op == Operator.SEQUENCE:
            return self._place_sequence(node, x, y, port, canvas)
        if op in (Operator.XOR, Operator.PARALLEL):
            return self._place_choice(node, x, y, w, h, canvas)
        if op == Operator.LOOP:
            return self._place_loop(node, x, y, w, port, canvas)
        raise ValueError(f"cannot place operator {op}")

    def _place_sequence(self, node, x, y, port, canvas) -> _Ports:
        cursor = x
        first: _Ports | None = None
        prev: _Ports | None = None
        for child in node.children:
            if child.operator == Operator.TAU:
                continue
            cw, _ch, cp = self.measure(child)
            ports = self.place(child, cursor, y + port - cp, canvas)
            assert ports is not None
            if prev is not None:
                canvas.flow(prev.out_id, ports.in_id, [prev.out_pt, ports.in_pt])
            first = first or ports
            prev = ports
            cursor += cw + H_GAP
        assert first is not None and prev is not None
        return _Ports(first.in_id, first.in_pt, prev.out_id, prev.out_pt)

    def _place_choice(self, node, x, y, w, h, canvas) -> _Ports:
        kind = (
            FlowNodeType.PARALLEL_GATEWAY
            if node.operator == Operator.PARALLEL
            else FlowNodeType.EXCLUSIVE_GATEWAY
        )
        split_id = f"Gw_{self.prefix}_{node.id}_split".replace(".", "_")
        join_id = f"Gw_{self.prefix}_{node.id}_join".replace(".", "_")
        cy = y + h / 2
        canvas.node(split_id, kind, None, Bounds(x=x, y=cy - GW / 2, width=GW, height=GW))
        jx = x + w - GW
        canvas.node(join_id, kind, None, Bounds(x=jx, y=cy - GW / 2, width=GW, height=GW))
        sx_c, jx_c = x + GW / 2, jx + GW / 2
        branch_x = x + GW + H_GAP
        by = y + (h - (sum(self.measure(c)[1] for c in node.children) + V_GAP * (len(node.children) - 1))) / 2
        for child in node.children:
            cw, ch, cp = self.measure(child)
            line_y = by + cp
            ports = self.place(child, branch_x, by, canvas)
            if ports is None:  # τ branch: a plain arc from split to join
                canvas.flow(split_id, join_id, _gateway_link(sx_c, cy, jx_c, line_y))
            else:
                canvas.flow(split_id, ports.in_id, _leave_gateway(sx_c, cy, ports.in_pt))
                canvas.flow(ports.out_id, join_id, _enter_gateway(ports.out_pt, jx_c, cy))
            by += ch + V_GAP
        return _Ports(split_id, _Point(x, cy), join_id, _Point(x + w, cy))

    def _place_loop(self, node, x, y, w, port, canvas) -> _Ports:
        body, *redo = node.children
        join_id = f"Gw_{self.prefix}_{node.id}_loopjoin".replace(".", "_")
        split_id = f"Gw_{self.prefix}_{node.id}_loopsplit".replace(".", "_")
        cy = y + port
        canvas.node(
            join_id, FlowNodeType.EXCLUSIVE_GATEWAY, None,
            Bounds(x=x, y=cy - GW / 2, width=GW, height=GW),
        )
        sx = x + w - GW
        canvas.node(
            split_id, FlowNodeType.EXCLUSIVE_GATEWAY, None,
            Bounds(x=sx, y=cy - GW / 2, width=GW, height=GW),
        )
        jx_c, sx_c = x + GW / 2, sx + GW / 2
        inner_x = x + GW + H_GAP
        _bw, bh, bp = self.measure(body)
        ports = self.place(body, inner_x, cy - bp, canvas)
        if ports is None:
            canvas.flow(join_id, split_id, [_Point(x + GW, cy), _Point(sx, cy)])
        else:
            canvas.flow(join_id, ports.in_id, [_Point(x + GW, cy), ports.in_pt])
            canvas.flow(ports.out_id, split_id, [ports.out_pt, _Point(sx, cy)])

        ry = cy - bp + max(bh, GW / 2 + bp)  # below the body
        inner_w = w - 2 * GW - 2 * H_GAP
        for child in redo:
            ry += V_GAP
            cw, ch, cp = self.measure(child)
            line_y = ry + cp
            if child.operator == Operator.TAU:
                canvas.flow(
                    split_id, join_id,
                    [_Point(sx_c, cy + GW / 2), _Point(sx_c, line_y),
                     _Point(jx_c, line_y), _Point(jx_c, cy + GW / 2)],
                )
            else:
                # drawn left-to-right, then mirrored so the redo runs back to the join
                start_nodes, start_flows = len(canvas.nodes), len(canvas.flows)
                child_x = inner_x + (inner_w - cw) / 2
                rports = self.place(child, child_x, ry, canvas)
                assert rports is not None
                _mirror(canvas, start_nodes, start_flows, child_x, cw)
                in_pt = _Point(2 * child_x + cw - rports.in_pt.x, rports.in_pt.y)
                out_pt = _Point(2 * child_x + cw - rports.out_pt.x, rports.out_pt.y)
                canvas.flow(
                    split_id, rports.in_id,
                    [_Point(sx_c, cy + GW / 2), _Point(sx_c, in_pt.y), in_pt],
                )
                canvas.flow(
                    rports.out_id, join_id,
                    [out_pt, _Point(jx_c, out_pt.y), _Point(jx_c, cy + GW / 2)],
                )
            ry += ch
        return _Ports(join_id, _Point(x, cy), split_id, _Point(x + w, cy))

    # --- whole diagram -----------------------------------------------------------

    def diagram(self, root: ProcessTree, process_name: str | None = None) -> BpmnDiagram:
        canvas = _Canvas(prefix=self.prefix)
        start_id, end_id = f"Start_{self.prefix}", f"End_{self.prefix}"
        if root.operator == Operator.TAU:
            w, h, port = 0.0, float(EVENT), EVENT / 2
        else:
            w, h, port = self.measure(root)
        cy = MARGIN + max(port, EVENT / 2)
        canvas.node(
            start_id, FlowNodeType.START_EVENT, None,
            Bounds(x=MARGIN, y=cy - EVENT / 2, width=EVENT, height=EVENT),
        )
        content_x = MARGIN + EVENT + H_GAP
        ports = self.place(root, content_x, cy - port, canvas)
        end_x = content_x + w + H_GAP
        canvas.node(
            end_id, FlowNodeType.END_EVENT, None,
            Bounds(x=end_x, y=cy - EVENT / 2, width=EVENT, height=EVENT),
        )
        start_pt = _Point(MARGIN + EVENT, cy)
        end_pt = _Point(end_x, cy)
        if ports is None:
            canvas.flow(start_id, end_id, [start_pt, end_pt])
        else:
            canvas.flow(start_id, ports.in_id, [start_pt, ports.in_pt])
            canvas.flow(ports.out_id, end_id, [ports.out_pt, end_pt])
        process = BpmnProcess(
            id=f"Process_{self.prefix}",
            name=process_name,
            flow_nodes=canvas.nodes,
            sequence_flows=canvas.flows,
        )
        return BpmnDiagram(definitions_id=f"Definitions_{self.prefix}", processes=[process])


# --- routing helpers ---------------------------------------------------------------


def _leave_gateway(gx: float, gy: float, target: _Point) -> list[_Point]:
    if abs(target.y - gy) < 1:
        return [_Point(gx + GW / 2, gy), target]
    edge_y = gy - GW / 2 if target.y < gy else gy + GW / 2
    return [_Point(gx, edge_y), _Point(gx, target.y), target]


def _enter_gateway(source: _Point, gx: float, gy: float) -> list[_Point]:
    if abs(source.y - gy) < 1:
        return [source, _Point(gx - GW / 2, gy)]
    edge_y = gy - GW / 2 if source.y < gy else gy + GW / 2
    return [source, _Point(gx, source.y), _Point(gx, edge_y)]


def _gateway_link(sx: float, sy: float, jx: float, line_y: float) -> list[_Point]:
    if abs(line_y - sy) < 1:
        return [_Point(sx + GW / 2, sy), _Point(jx - GW / 2, sy)]
    edge = GW / 2 if line_y > sy else -GW / 2
    return [_Point(sx, sy + edge), _Point(sx, line_y), _Point(jx, line_y), _Point(jx, sy + edge)]


def _mirror(canvas: _Canvas, from_node: int, from_flow: int, x: float, w: float) -> None:
    axis = 2 * x + w
    for node in canvas.nodes[from_node:]:
        b = node.bounds
        assert b is not None
        node.bounds = Bounds(x=axis - b.x - b.width, y=b.y, width=b.width, height=b.height)
    for flow in canvas.flows[from_flow:]:
        flow.waypoints = [Waypoint(x=axis - p.x, y=p.y) for p in flow.waypoints]


def _dedupe(points: list[Waypoint]) -> list[Waypoint]:
    out: list[Waypoint] = []
    for p in points:
        if not out or (abs(out[-1].x - p.x) > 0.01 or abs(out[-1].y - p.y) > 0.01):
            out.append(p)
    return out
