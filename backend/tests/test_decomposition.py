"""Hierarchical decomposition: IMd cuts, model/log DFGs, hierarchy views, naming."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from app.decomposition.dfg import Dfg, dfg_from_traces
from app.decomposition.hierarchy import LEVELS, build_hierarchy, full_diagram
from app.decomposition.imd import discover, loop_cut, parallel_cut, sequence_cut, xor_cut
from app.decomposition.model_dfg import model_dfg
from app.decomposition.service import decompose_model, decompose_traces, hierarchy_payload
from app.decomposition.tree import Operator, ProcessTree
from app.model.formats.pydantic_ir import PydanticConverter
from app.validation.rules import validate

ROOT = Path(__file__).resolve().parents[2]
SEEDS = sorted((ROOT / "data" / "eval" / "v1.0" / "seeds").glob("*.bpmn"))
LOGS = ROOT / "data" / "logs"

# Leemans et al. 2018, running example (log L, Fig. 6)
PAPER_LOG = [
    "abcfghi", "abcghfi", "abchfgi", "acbfghi", "acbghfi", "acbhfgi",
    "adfghi", "adedghfi", "adededhfgi",
]


def parse(path: Path):
    return PydanticConverter().parse(path.read_bytes())


def canonical(tree: ProcessTree) -> str:
    """order-insensitive form for × and ∧ (their children commute)"""
    if tree.operator == Operator.ACTIVITY:
        return str(tree.activity)
    if tree.operator == Operator.TAU:
        return "τ"
    parts = [canonical(c) for c in tree.children]
    if tree.operator in (Operator.XOR, Operator.PARALLEL, Operator.FALLTHROUGH):
        parts.sort()
    return f"{tree.operator}({','.join(parts)})"


def traces(*words: str) -> Dfg:
    return dfg_from_traces([list(w) for w in words])


# --- cuts (Def. 1–4 of the paper) ---------------------------------------------------


def test_xor_cut_splits_connected_components():
    cut = xor_cut(traces("ab", "cd"))
    assert cut is not None and [sorted(p) for p in cut.parts] == [["a", "b"], ["c", "d"]]


def test_sequence_cut_orders_parts_by_reachability():
    cut = sequence_cut(traces("abc", "acb"))
    assert cut is not None
    assert [sorted(p) for p in cut.parts] == [["a"], ["b", "c"]]


def test_parallel_cut_uses_negated_graph():
    cut = parallel_cut(traces("ab", "ba"))
    assert cut is not None and [sorted(p) for p in cut.parts] == [["a"], ["b"]]


def test_loop_cut_finds_redo_part():
    cut = loop_cut(traces("ab", "abcab", "abcabcab"))
    assert cut is not None
    assert [sorted(p) for p in cut.parts] == [["a", "b"], ["c"]]


# --- IMd -------------------------------------------------------------------------------


def test_paper_running_example():
    tree = discover(traces(*PAPER_LOG))
    # paper: →(a, ×(∧(b,c), ↺(d,e)), ↺(τ,f,g,h), i); our τ-loop fall-through
    # gives the equally fitting but more precise ↺(×(f,g,h), τ) for the flower
    assert canonical(tree) == canonical_from(
        "→(a, ×(∧(b,c), ↺(d,e)), ↺(×(f,g,h), τ), i)"
    )


def canonical_from(text: str) -> str:
    return canonical(_parse_tree(text))


def _parse_tree(text: str) -> ProcessTree:
    ops = {"→": Operator.SEQUENCE, "×": Operator.XOR, "∧": Operator.PARALLEL, "↺": Operator.LOOP}
    text = text.replace(" ", "")
    pos = 0

    def node() -> ProcessTree:
        nonlocal pos
        ch = text[pos]
        if ch in ops:
            pos += 2  # symbol and "("
            children = [node()]
            while text[pos] == ",":
                pos += 1
                children.append(node())
            pos += 1  # ")"
            return ProcessTree(ops[ch], children)
        pos += 1
        return ProcessTree.tau() if ch == "τ" else ProcessTree.leaf(ch)

    return node()


def test_no_cut_falls_through():
    # seed 04: after the campaign launch the model is not block-structured
    tree = decompose_model(parse(ROOT / "data/eval/v1.0/seeds/04.bpmn")).tree
    regions = [n for n in tree.walk() if n.operator == Operator.FALLTHROUGH]
    assert len(regions) == 1
    assert len(regions[0].activities()) == 5


def test_empty_trace_becomes_optional_block():
    tree = discover(dfg_from_traces([["a", "b"], []]))
    assert canonical(tree) == canonical_from("×(τ, →(a,b))")


def test_nested_optional_tail_is_kept_together():
    # a, then optionally (b, then optionally (c, d))
    tree = discover(traces("a", "ab", "abcd"))
    assert canonical(tree) == canonical_from("→(a, ×(τ, →(b, ×(τ, →(c,d)))))")


def test_optional_parallel_branch_needs_skip_oracle():
    log = [list("abcd"), list("acbd"), list("acd")]
    plain = discover(dfg_from_traces(log))
    from app.decomposition.service import trace_skip_oracle

    with_oracle = discover(dfg_from_traces(log), skip_oracle=trace_skip_oracle(log))
    assert canonical(plain) == canonical_from("→(a, ∧(b,c), d)")
    assert canonical(with_oracle) == canonical_from("→(a, ∧(×(τ,b),c), d)")


def test_imfd_filters_only_when_imd_finds_no_cut():
    """Sect. 4 of the paper: IMfD first searches cuts, filters only instead of a fall-through"""
    from app.decomposition.imd import find_cut

    log = ["abcd"] * 30 + ["acbd"] * 30 + ["badc"]  # one noisy case
    dfg = traces(*log)
    assert find_cut(dfg) is None
    plain = discover(dfg)
    filtered = discover(dfg, noise_threshold=0.2)
    assert plain.operator == Operator.LOOP  # IMd's τ-loop absorbs the noise
    assert filtered.operator == Operator.SEQUENCE
    assert filtered.children[0].activity == "a"


def test_agrees_with_pm4py_inductive_miner_on_paper_log():
    pm4py = pytest.importorskip("pm4py")
    import pandas as pd

    rows = [
        {"case:concept:name": str(i), "concept:name": a, "time:timestamp": pd.Timestamp(2026, 1, 1) + pd.Timedelta(minutes=j)}
        for i, word in enumerate(PAPER_LOG)
        for j, a in enumerate(word)
    ]
    df = pd.DataFrame(rows)
    ours = discover(traces(*PAPER_LOG))
    theirs = pm4py.discover_process_tree_inductive(df)
    from app.decomposition.pm4py_bridge import to_pm4py_tree

    # same language on the log: both fit perfectly
    for tree in (to_pm4py_tree(ours), theirs):
        net, im, fm = pm4py.convert_to_petri_net(tree)
        fitness = pm4py.fitness_alignments(df, net, im, fm, multi_processing=False)
        assert fitness["percentage_of_fitting_traces"] == pytest.approx(100.0)


# --- BPMN model input ----------------------------------------------------------------------


@pytest.mark.parametrize("path", SEEDS, ids=lambda p: p.name)
def test_every_task_is_in_exactly_one_leaf(path):
    diagram = parse(path)
    computed = model_dfg(diagram)
    tree = discover(computed.dfg, skip_oracle=computed.skip_oracle)
    leaves = tree.activities()
    assert len(leaves) == len(set(leaves))
    assert set(leaves) == set(computed.dfg.activities)
    assert computed.source == "reachability"


def test_nested_optional_model_is_reconstructed():
    diagram = parse(ROOT / "data/eval/v1.0/seeds/01.bpmn")
    tree = decompose_model(diagram).tree
    # Task_5 → ∧(Task_2, Task_7) → optionally (Task_3, Task_4, optionally (Task_6, Task_1, Task_8))
    assert canonical(tree) == (
        "seq(Task_5,and(Task_2,Task_7),"
        "xor(seq(Task_3,Task_4,xor(seq(Task_6,Task_1,Task_8),τ)),τ))"
    )


@pytest.mark.parametrize("path", SEEDS[:12], ids=lambda p: p.name)
def test_tree_preserves_model_behaviour(path):
    """Leemans 2018 Thm. 1 direction we rely on: no behaviour of the model is lost

    The redrawn tree may allow more (correlated choices are not block-structured)
    but its DFG always contains the original one.
    """
    diagram = parse(path)
    decomposition = decompose_model(diagram)
    if any(n.operator == Operator.FALLTHROUGH for n in decomposition.tree.walk()):
        pytest.skip("unstructured model")
    redrawn = model_dfg(full_diagram(decomposition.tree, decomposition.source)).dfg
    original = decomposition.dfg
    assert set(original.edges) <= set(redrawn.edges)
    assert set(original.start) <= set(redrawn.start)
    assert set(original.end) <= set(redrawn.end)


@pytest.mark.parametrize("level", sorted(LEVELS))
def test_views_are_valid_and_within_budget(level):
    for path in SEEDS[::4]:
        decomposition = decompose_model(parse(path))
        hierarchy = build_hierarchy(decomposition.tree, decomposition.source, level)
        covered: list[str] = []
        for block in hierarchy.blocks.values():
            errors = [i for i in validate(block.diagram).issues if i.severity.value == "error"]
            assert not errors, (path.name, block.id, errors)
            if not block.is_fallthrough:
                assert block.view_items <= LEVELS[level], (path.name, block.id)
            # tasks drawn in this view, not inside a collapsed child
            covered += [
                n.id
                for n in block.diagram.processes[0].flow_nodes
                if n.type.value.endswith("ask") or n.type.value == "task"
            ]
        root = hierarchy.blocks[hierarchy.root_id]
        if not root.is_fallthrough:
            assert sorted(covered) == sorted(root.activity_ids)


def test_unstructured_region_is_shown_as_original_fragment():
    diagram = parse(ROOT / "data/eval/v1.0/seeds/04.bpmn")
    payload = hierarchy_payload(decompose_model(diagram), level=3)
    regions = [b for b in payload["blocks"].values() if b["is_fallthrough"]]
    assert len(regions) == 1
    region = regions[0]
    assert region["title"].startswith("Unstructured region")
    view = PydanticConverter().parse(region["xml"].encode())
    original = {n.id: n for n in diagram.processes[0].flow_nodes}
    for node in view.processes[0].flow_nodes:
        if node.id in original:
            assert node.bounds == original[node.id].bounds


def test_long_sequence_is_chunked():
    diagram = parse(ROOT / "data/eval/v1.0/seeds/55.bpmn")
    payload = hierarchy_payload(decompose_model(diagram), level=5)
    assert payload["stats"]["max_view_items"] <= LEVELS[5]
    assert payload["stats"]["subprocesses"] >= 5


# --- event log input -------------------------------------------------------------------------


@pytest.mark.skipif(not LOGS.exists(), reason="demo logs not generated")
@pytest.mark.parametrize(
    "name", ["customer_inquiry", "room_service", "course_registration"]
)
def test_demo_log_rediscovers_a_fitting_sound_model(name):
    pm4py = pytest.importorskip("pm4py")
    from app.decomposition.pm4py_bridge import read_traces, to_pm4py_tree
    from app.validation.checkers import run_woflan

    log, df = read_traces(LOGS / f"{name}.xes.gz")
    decomposition = decompose_traces(log)
    diagram = full_diagram(decomposition.tree, decomposition.source)
    assert not [i for i in validate(diagram).issues if i.severity.value == "error"]
    assert run_woflan(diagram) == []
    net, im, fm = pm4py.convert_to_petri_net(to_pm4py_tree(decomposition.tree))
    fitness = pm4py.fitness_alignments(df, net, im, fm, multi_processing=False)
    assert fitness["percentage_of_fitting_traces"] == pytest.approx(100.0)


@pytest.mark.skipif(not LOGS.exists(), reason="demo logs not generated")
def test_csv_and_xes_give_the_same_tree():
    from app.decomposition.pm4py_bridge import read_traces

    xes, _ = read_traces(LOGS / "customer_inquiry.xes.gz")
    csv, _ = read_traces(LOGS / "customer_inquiry.csv")
    assert canonical(decompose_traces(xes).tree) == canonical(decompose_traces(csv).tree)


# --- naming ------------------------------------------------------------------------------------


def _blocks():
    from app.decomposition.naming import BlockToName

    return [
        BlockToName(id="Block_n1", signature="s1", structure="→(Check stock, Ship order)",
                    activity_names=["Check stock", "Ship order"], fallback_title="Check stock … Ship order"),
        BlockToName(id="Block_n2", signature="s2", structure="×(Pay by card, Pay by invoice)",
                    activity_names=["Pay by card", "Pay by invoice"], fallback_title="Choice: Pay by card / Pay by invoice"),
    ]


async def test_naming_falls_back_with_warning_when_llm_missing():
    from app.decomposition.naming import clear_cache, name_blocks
    from app.experiments import ExperimentConfig

    clear_cache()
    config = ExperimentConfig(provider_override="definitely-not-registered")
    result = await name_blocks(_blocks(), "Order process", config)
    assert result["naming"]["source"] == "fallback"
    assert "not connected" in result["naming"]["warning"]
    assert result["names"]["Block_n2"]["title"].startswith("Choice:")


async def test_naming_uses_llm_answer_and_caches(monkeypatch):
    from app.decomposition import naming
    from app.experiments import ExperimentConfig

    naming.clear_cache()
    calls = []

    async def fake(prompt, schema, **kwargs):
        calls.append(prompt)
        return {"names": [
            {"id": "Block_n1", "title": "Order fulfilment.", "description": "Stock is checked and shipped"},
            {"id": "Block_unknown", "title": "Ignored", "description": ""},
        ]}

    monkeypatch.setattr(naming.llm_client, "complete_structured", fake)
    monkeypatch.setattr(naming, "llm_status", lambda config: {"available": True, "provider": "fake", "model": "m", "reason": None})
    config = ExperimentConfig()
    first = await naming.name_blocks(_blocks(), "Order process", config)
    assert first["names"]["Block_n1"] == {"title": "Order fulfilment", "description": "Stock is checked and shipped", "source": "llm"}
    assert first["names"]["Block_n2"]["source"] == "fallback"
    assert first["naming"]["source"] == "partial"
    second = await naming.name_blocks(_blocks()[:1], "Order process", config)
    assert second["names"]["Block_n1"]["cached"] is True
    assert len(calls) == 1


async def test_naming_failure_degrades_to_fallback(monkeypatch):
    from app.decomposition import naming
    from app.experiments import ExperimentConfig

    naming.clear_cache()

    async def boom(prompt, schema, **kwargs):
        raise RuntimeError("cli exited with 1")

    monkeypatch.setattr(naming.llm_client, "complete_structured", boom)
    monkeypatch.setattr(naming, "llm_status", lambda config: {"available": True, "provider": "fake", "model": "m", "reason": None})
    result = await naming.name_blocks(_blocks(), "Order process", ExperimentConfig())
    assert result["naming"]["source"] == "fallback"
    assert "failed" in result["naming"]["warning"]


@pytest.mark.llm
@pytest.mark.skipif(shutil.which("claude") is None, reason="claude CLI not installed")
async def test_naming_with_claude_cli():
    """integration: real names from the locally installed Claude Code CLI"""
    from app.decomposition.naming import BlockToName, clear_cache, name_blocks
    from app.experiments import ExperimentConfig, ModelTier

    clear_cache()
    diagram = parse(ROOT / "data/eval/v1.0/seeds/18.bpmn")
    payload = hierarchy_payload(decompose_model(diagram), level=4)
    blocks = [
        BlockToName(id=b["id"], signature=b["signature"], structure=b["structure"],
                    activity_names=b["activity_names"], fallback_title=b["fallback_title"])
        for b in payload["blocks"].values()
    ]
    config = ExperimentConfig(provider_override="claude_cli", model_tier=ModelTier.CUSTOM, model_override="haiku")
    result = await name_blocks(blocks, "Course registration", config)
    assert result["naming"]["source"] == "llm", result["naming"]
    for block in blocks:
        title = result["names"][block.id]["title"]
        assert 0 < len(title) <= 60


# --- API -------------------------------------------------------------------------------------------


async def test_decompose_endpoint(api_client):
    diagram = parse(ROOT / "data/eval/v1.0/seeds/18.bpmn")
    response = await api_client.post(
        "/api/v1/decompose",
        json={"diagram": diagram.model_dump(mode="json"), "level": 4, "names": {}},
    )
    assert response.status_code == 200
    payload = response.json()
    root = payload["blocks"][payload["root"]]
    assert root["parent"] is None and root["xml"].startswith("<?xml")
    assert payload["stats"]["max_view_items"] <= LEVELS[4]
    child = payload["blocks"][root["children"][0]]
    renamed = await api_client.post(
        "/api/v1/decompose",
        json={"diagram": diagram.model_dump(mode="json"), "level": 4, "names": {child["id"]: "Grading"}},
    )
    assert 'name="Grading"' in renamed.json()["blocks"][payload["root"]]["xml"]


async def test_decompose_log_endpoint(api_client):
    csv = "case_id,activity,timestamp\n" + "\n".join(
        f"{case},{act},2026-01-01T0{i}:00:00"
        for case, word in enumerate(["abd", "acd", "abd"])
        for i, act in enumerate(word)
    )
    response = await api_client.post(
        "/api/v1/decompose/log",
        files={"file": ("tiny.csv", csv.encode(), "text/csv")},
        data={"noise_threshold": "0", "with_metrics": "true"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["report"]["cases"] == 3
    assert body["report"]["metrics"]["fitness"] == pytest.approx(1.0)
    names = {n["name"] for n in body["diagram"]["processes"][0]["flow_nodes"] if n["type"] == "task"}
    assert names == {"a", "b", "c", "d"}
    assert body["session_id"]


async def test_decompose_log_rejects_other_files(api_client):
    response = await api_client.post(
        "/api/v1/decompose/log", files={"file": ("model.bpmn", b"<x/>", "text/xml")}
    )
    assert response.status_code == 400


async def test_llm_status_endpoint_reports_missing_provider(api_client):
    response = await api_client.post(
        "/api/v1/decompose/llm-status",
        json={"config": {"provider_override": "definitely-not-registered"}},
    )
    assert response.status_code == 200
    assert response.json()["available"] is False


async def test_chat_focus_adds_subprocess_context(monkeypatch):
    from app.services import chat as chat_service

    captured = {}

    async def fake(messages, schema, **kwargs):
        captured["first"] = messages[0]["content"]
        return {"description": "It handles grading.", "result": {"diagram": None}}

    monkeypatch.setattr(chat_service.llm_client, "complete_structured_with_history", fake)
    diagram = parse(ROOT / "data/eval/v1.0/seeds/01.bpmn")
    focus = chat_service.ChatFocus(block_id="Block_n4", label="Quote and order", element_ids=["Task_3", "Task_4"])
    result = await chat_service.chat_diagram(
        [chat_service.ChatMessage(role="user", content="What happens here?")],
        diagram=diagram,
        focus=focus,
    )
    assert result.reply == "It handles grading."
    assert 'subprocess "Quote and order"' in captured["first"]
    assert "Task_3" in captured["first"]


async def test_repair_focus_without_issues_in_block_is_rejected(api_client):
    from app.services.diagrams import export_bpmn_xml

    diagram = parse(ROOT / "data/eval/v1.0/seeds/01.bpmn")
    issue = {
        "rule_id": "R003", "severity": "error", "message": "x", "tier": "tier1",
        "element_refs": ["Task_8"],
    }
    response = await api_client.post(
        "/api/v1/repair",
        json={"xml": export_bpmn_xml(diagram), "issues": [issue], "focus_element_ids": ["Task_3"]},
    )
    assert response.status_code == 400
    assert "subprocess" in response.json()["detail"]



async def test_repair_focus_keeps_rule_issues_named_by_element_id(api_client, monkeypatch):
    """R001–R008 put their element in element_id, not element_refs"""
    from app.api.routes import repair as repair_route
    from app.services.diagrams import export_bpmn_xml

    seen = {}

    async def fake_dispatch(diagram, issues, *args, **kwargs):
        seen["issues"] = issues
        raise RuntimeError("stop after the scope filter")

    monkeypatch.setattr(repair_route, "dispatch_repair", fake_dispatch)
    diagram = parse(ROOT / "data/eval/v1.0/seeds/01.bpmn")
    in_scope = {"rule_id": "R008", "severity": "error", "message": "x", "tier": "tier1", "element_id": "Task_3"}
    outside = {"rule_id": "R007", "severity": "error", "message": "y", "tier": "tier1", "element_id": "Task_8"}
    await api_client.post(
        "/api/v1/repair",
        json={"xml": export_bpmn_xml(diagram), "issues": [in_scope, outside], "focus_element_ids": ["Task_3"]},
    )
    assert [issue.rule_id for issue in seen["issues"]] == ["R008"]

def test_naming_failure_reason_reads_cli_envelope():
    from app.decomposition.naming import failure_reason

    exc = RuntimeError(
        "LLM CLI 'claude' exited with status 1: "
        '{"duration_api_ms":0,"is_error":true,"result":"Invalid API key · Fix external API key"}'
    )
    assert failure_reason(exc) == "LLM CLI 'claude' exited with status 1: Invalid API key · Fix external API key"
    assert failure_reason(TimeoutError()) == "the model did not answer in time"
