import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import HierarchyView, { locateIssues } from "./HierarchyView.jsx";
import { decomposeDiagram, getLlmStatus, nameSubprocesses } from "../api/client.js";

vi.mock("../api/client.js", () => ({
  decomposeDiagram: vi.fn(),
  nameSubprocesses: vi.fn(),
  getLlmStatus: vi.fn(),
}));

// bpmn-js needs a real SVG layout; the tests only care about the panel logic
vi.mock("bpmn-js/lib/NavigatedViewer", () => ({
  default: class {
    constructor() {
      this.handlers = {};
    }
    get(name) {
      if (name === "eventBus") return { on: () => {} };
      if (name === "elementRegistry") return { getAll: () => [] };
      return { addMarker() {}, resized() {}, zoom() { return 1; } };
    }
    importXML() {
      return Promise.resolve();
    }
    destroy() {}
  },
}));

const diagram = {
  definitions_id: "D",
  processes: [{ id: "P", flow_nodes: [{ id: "T1", type: "task", name: "Pay" }], sequence_flows: [] }],
};

function payload(names = {}) {
  const block = (id, parent, children, title) => ({
    id,
    node_id: id,
    operator: "seq",
    parent,
    depth: parent ? 1 : 0,
    children,
    activity_ids: ["T1", "T2"],
    activity_names: ["Pay", "Ship"],
    element_ids: ["T1", "T2"],
    is_fallthrough: false,
    fallback_title: title,
    title: names[id] ?? title,
    signature: `sig-${id}`,
    structure: "→(Pay, Ship)",
    view_items: 2,
    xml: `<xml id="${id}"/>`,
  });
  return {
    root: "Block_n0",
    level: 3,
    levels: { 1: 40, 2: 20, 3: 12, 4: 8, 5: 5 },
    max_items: 12,
    blocks: {
      Block_n0: block("Block_n0", null, ["Block_n1"], "Pay … Ship"),
      Block_n1: block("Block_n1", "Block_n0", [], "Pay … Ship"),
    },
    tree: "→(Pay, Ship)",
    dfg_source: "reachability",
    warning: null,
    stats: { activities: 2, blocks: 2, subprocesses: 1, depth: 1, root_view_items: 1, max_view_items: 2, fallthrough_activities: 0 },
  };
}

function renderView(props = {}) {
  return render(
    <HierarchyView
      diagram={diagram}
      active
      namingConfig={{ provider_override: "claude_cli" }}
      level={3}
      onLevelChange={() => {}}
      {...props}
    />,
  );
}

describe("HierarchyView", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    decomposeDiagram.mockImplementation((_d, _l, names) => Promise.resolve(payload(names)));
  });

  it("warns and keeps structural names when no LLM is connected", async () => {
    getLlmStatus.mockResolvedValue({ available: false, provider: "claude_cli", reason: "executable 'claude' was not found" });
    renderView();
    expect(await screen.findByRole("status")).toHaveTextContent("is not connected");
    expect(await screen.findAllByText("Pay … Ship")).not.toHaveLength(0);
    expect(nameSubprocesses).not.toHaveBeenCalled();
  });

  it("retries naming after the LLM becomes available", async () => {
    getLlmStatus.mockResolvedValueOnce({ available: false, provider: "claude_cli", reason: "not logged in" });
    getLlmStatus.mockResolvedValue({ available: true, provider: "claude_cli", model: "haiku" });
    nameSubprocesses.mockResolvedValue({
      names: { Block_n1: { title: "Payment and shipping", description: "", source: "llm" } },
      naming: { source: "llm", provider: "claude_cli", model: "haiku", warning: null },
      llm_traces: [],
    });
    renderView();
    expect(await screen.findByRole("status")).toHaveTextContent("not logged in");
    await userEvent.click(screen.getByRole("button", { name: "Retry naming" }));
    expect(await screen.findByText("Payment and shipping")).toBeInTheDocument();
    expect(getLlmStatus).toHaveBeenCalledTimes(2);
    await waitFor(() => expect(screen.queryByRole("status")).not.toBeInTheDocument());
  });

  it("explains why repair is unavailable and counts issues per subprocess", async () => {
    getLlmStatus.mockResolvedValue({ available: false, provider: "claude_cli", reason: "off" });
    const onRepairBlock = vi.fn();
    const { rerender } = renderView({ onRepairBlock });
    const repair = await screen.findByRole("button", { name: /Repair this subprocess/ });
    expect(repair).toBeDisabled();
    expect(screen.getByText(/Run validation first/)).toBeInTheDocument();

    const issues = [
      { rule_id: "R001", element_refs: ["T2"], message: "x" },
      { rule_id: "R002", element_refs: ["Elsewhere"], message: "y" },
    ];
    rerender(
      <HierarchyView diagram={diagram} active namingConfig={{}} level={3}
        onLevelChange={() => {}} onRepairBlock={onRepairBlock} issues={issues} validated />,
    );
    // T2 lies in both blocks, so its issue belongs to the deeper one; "Elsewhere" to the whole process
    const enabled = await screen.findByRole("button", { name: "Repair this subprocess (2)" });
    expect(enabled).toBeEnabled();
    await userEvent.click(enabled);
    expect(onRepairBlock).toHaveBeenCalledWith(expect.objectContaining({ id: "Block_n0" }), issues);
    const badges = document.querySelectorAll(".hierarchy-node-issues");
    expect([...badges].map((b) => b.textContent)).toEqual(["1", "1"]);

    rerender(
      <HierarchyView diagram={diagram} active namingConfig={{}} level={3}
        onLevelChange={() => {}} onRepairBlock={onRepairBlock} issues={[issues[1]]} validated />,
    );
    await userEvent.click(screen.getAllByRole("button", { name: /Pay … Ship/ }).at(-1));
    expect(await screen.findByText(/No validation issues in this subprocess/)).toBeInTheDocument();
  });

  it("resizes the subprocess panel from the keyboard", async () => {
    getLlmStatus.mockResolvedValue({ available: false, provider: "claude_cli", reason: "off" });
    const { container } = renderView();
    const handle = await screen.findByRole("separator", { name: "Resize subprocess panel" });
    const sidebar = container.querySelector(".hierarchy-sidebar");
    const before = parseInt(sidebar.style.width, 10);
    handle.focus();
    await userEvent.keyboard("{ArrowRight}{ArrowRight}");
    expect(parseInt(sidebar.style.width, 10)).toBe(before + 20);
  });

  it("names subprocesses with the LLM and shows the new titles", async () => {
    getLlmStatus.mockResolvedValue({ available: true, provider: "claude_cli", model: "haiku" });
    nameSubprocesses.mockResolvedValue({
      names: {
        Block_n0: { title: "Order handling", description: "", source: "llm" },
        Block_n1: { title: "Payment and shipping", description: "The order is paid and shipped.", source: "llm" },
      },
      naming: { source: "llm", provider: "claude_cli", model: "haiku", warning: null },
      llm_traces: [],
    });
    renderView();
    expect(await screen.findByText("Payment and shipping")).toBeInTheDocument();
    await waitFor(() =>
      expect(decomposeDiagram).toHaveBeenLastCalledWith(
        diagram,
        3,
        expect.objectContaining({ Block_n1: "Payment and shipping" }),
        expect.anything(),
      ),
    );
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("passes the selected subprocess to the chat", async () => {
    getLlmStatus.mockResolvedValue({ available: false, reason: "off" });
    const onAskChat = vi.fn();
    renderView({ onAskChat });
    const user = userEvent.setup();
    const entries = await screen.findAllByText("Pay … Ship");
    await user.click(entries[0]);
    await user.click(screen.getByRole("button", { name: "Ask chat about it" }));
    expect(onAskChat).toHaveBeenCalledWith(
      expect.objectContaining({ id: "Block_n1", element_ids: ["T1", "T2"] }),
    );
  });

  it("changes the simplification level", async () => {
    getLlmStatus.mockResolvedValue({ available: false, reason: "off" });
    const onLevelChange = vi.fn();
    renderView({ onLevelChange });
    const user = userEvent.setup();
    await user.click(screen.getByRole("radio", { name: /Overview/ }));
    expect(onLevelChange).toHaveBeenCalledWith(5);
  });
});

describe("locateIssues", () => {
  // root ⊃ A (T1, T2, gateway G) and B (T3); a flow F links T2 → T3
  const blocks = {
    R: { id: "R", parent: null, element_ids: ["T1", "T2", "G", "T3"] },
    A: { id: "A", parent: "R", element_ids: ["T1", "T2", "G"] },
    B: { id: "B", parent: "R", element_ids: ["T3"] },
  };
  const diagram = {
    processes: [{ sequence_flows: [{ id: "F", source_ref: "T2", target_ref: "T3" }, { id: "FA", source_ref: "T1", target_ref: "G" }] }],
  };

  it("puts an issue only on the deepest subprocess that covers all its elements", () => {
    const { own, inSubtree } = locateIssues(blocks, [{ element_refs: ["T1", "G"] }], diagram);
    expect(own).toEqual({ A: 1 });
    expect(inSubtree.R).toHaveLength(1);
    expect(inSubtree.A).toHaveLength(1);
    expect(inSubtree.B).toBeUndefined();
  });

  it("assigns an issue spanning several subprocesses to their common parent only", () => {
    const soundness = { element_refs: ["T1", "T3", "F", "Unknown_1"] };
    const { own, inSubtree } = locateIssues(blocks, [soundness], diagram);
    expect(own).toEqual({ R: 1 });
    expect(inSubtree.A).toBeUndefined();
    expect(inSubtree.B).toBeUndefined();
  });

  it("maps sequence flows to their ends and unknown elements to the whole process", () => {
    const { own } = locateIssues(
      blocks,
      [{ element_refs: ["FA"] }, { element_refs: ["F"] }, { element_refs: ["StartEvent_1"] }, {}],
      diagram,
    );
    expect(own).toEqual({ A: 1, R: 3 });
  });

  it("reads the single element of a rule issue from element_id", () => {
    const { own } = locateIssues(blocks, [{ rule_id: "R008", element_id: "T3", element_refs: [] }], diagram);
    expect(own).toEqual({ B: 1 });
  });
});
