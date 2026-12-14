import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import NavigatedViewer from "bpmn-js/lib/NavigatedViewer";
import "bpmn-js/dist/assets/bpmn-js.css";
import "bpmn-js/dist/assets/diagram-js.css";
import "bpmn-js/dist/assets/bpmn-font/css/bpmn.css";
import {
  decomposeDiagram,
  getLlmStatus,
  nameSubprocesses,
} from "../api/client.js";

export const LEVEL_LABELS = {
  1: "Detailed",
  2: "Fine",
  3: "Balanced",
  4: "Coarse",
  5: "Overview",
};

const OPERATOR_INFO = {
  seq: { symbol: "→", label: "Sequence" },
  xor: { symbol: "×", label: "Exclusive choice" },
  and: { symbol: "∧", label: "Parallel" },
  loop: { symbol: "↺", label: "Loop" },
  fallthrough: { symbol: "?", label: "Unstructured region" },
  activity: { symbol: "•", label: "Activity" },
};

const DECOMPOSE_DEBOUNCE_MS = 350;
const SIDEBAR_WIDTH_KEY = "neuro-bpmn-repair.hierarchySidebarWidth";
const SIDEBAR_MIN = 220;
const SIDEBAR_MAX = 640;
const SIDEBAR_DEFAULT = 290;

function clampWidth(value) {
  return Math.min(SIDEBAR_MAX, Math.max(SIDEBAR_MIN, Math.round(value)));
}

function storedSidebarWidth() {
  try {
    const value = Number(window.localStorage.getItem(SIDEBAR_WIDTH_KEY));
    return Number.isFinite(value) && value > 0 ? clampWidth(value) : SIDEBAR_DEFAULT;
  } catch {
    return SIDEBAR_DEFAULT;
  }
}

function processContext(diagram) {
  const process = diagram?.processes?.[0];
  const tasks = (process?.flow_nodes ?? [])
    .filter((node) => node.name && /task|subProcess|callActivity/i.test(node.type))
    .map((node) => node.name);
  const head = process?.name ? `${process.name}. ` : "";
  return `${head}Activities: ${tasks.slice(0, 80).join("; ")}`;
}

function breadcrumbPath(blocks, id) {
  const path = [];
  let current = blocks?.[id];
  while (current) {
    path.unshift(current);
    current = current.parent ? blocks[current.parent] : null;
  }
  return path;
}

/**
 * Hierarchy tab: the current model decomposed into a process tree of
 * subprocesses (IMd), one interactive BPMN view per subprocess.
 *
 * Names come from the LLM chosen under "Naming" in the model settings; while
 * they load, or when no LLM is connected, structural names are shown and a
 * warning explains why.
 */
export default function HierarchyView({
  diagram,
  active,
  namingConfig,
  level,
  onLevelChange,
  onHighlight,
  onAskChat,
  onRepairBlock,
  issues = [],
  validated = false,
  repairing = false,
  onActivity,
}) {
  const [payload, setPayload] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [selectedId, setSelectedId] = useState(null);
  // signature → {title, description, source}; survives slider moves and edits
  const [nameCache, setNameCache] = useState({});
  const [naming, setNaming] = useState(null);
  const [namingBusy, setNamingBusy] = useState(false);
  const [llmStatus, setLlmStatus] = useState(null);
  const [namingRetry, setNamingRetry] = useState(0);
  const [sidebarWidth, setSidebarWidth] = useState(storedSidebarWidth);
  const namingConfigKey = JSON.stringify(namingConfig ?? {});
  const statusRequestKey = `${namingConfigKey}#${namingRetry}`;
  const requestedSignatures = useRef(new Set());

  // --- LLM availability (checked when the tab is opened, the model changes, or on retry)
  const statusKey = useRef(null);
  useEffect(() => {
    if (!active || statusKey.current === statusRequestKey) return undefined;
    const controller = new AbortController();
    getLlmStatus(namingConfig, controller.signal)
      .then((status) => {
        statusKey.current = statusRequestKey;
        requestedSignatures.current = new Set();
        setLlmStatus(status);
      })
      .catch((err) => {
        if (err.name !== "AbortError") {
          setLlmStatus({ available: false, reason: err.message });
        }
      });
    return () => controller.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, statusRequestKey]);

  const namesForPayload = useCallback(
    (blocks) => {
      const names = {};
      for (const block of Object.values(blocks ?? {})) {
        const cached = nameCache[block.signature];
        if (cached?.title) names[block.id] = cached.title;
      }
      return names;
    },
    [nameCache],
  );

  // --- decomposition (debounced, re-run when the model or level changes) -----
  const diagramKey = useMemo(() => (diagram ? JSON.stringify(diagram) : null), [diagram]);
  const cacheKey = useMemo(() => JSON.stringify(nameCache), [nameCache]);

  useEffect(() => {
    if (!active || !diagram) return undefined;
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      setLoading(true);
      setError(null);
      const startedAt = performance.now();
      try {
        // first pass with whatever names are cached, so structure shows at once
        const first = await decomposeDiagram(diagram, level, {}, controller.signal);
        const names = namesForPayload(first.blocks);
        const res = Object.keys(names).length
          ? await decomposeDiagram(diagram, level, names, controller.signal)
          : first;
        setPayload(res);
        setSelectedId((prev) => (prev && res.blocks[prev] ? prev : res.root));
        onActivity?.({
          title: "Decompose",
          summary: `${res.stats.activities} tasks → ${res.stats.blocks} block${res.stats.blocks === 1 ? "" : "s"} (level ${level})`,
          startedAt,
          details: res.stats,
        });
      } catch (err) {
        if (err.name !== "AbortError") setError(err.message);
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }, DECOMPOSE_DEBOUNCE_MS);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, diagramKey, level, cacheKey]);

  // --- naming: ask the LLM for blocks it has not named yet ------------------
  useEffect(() => {
    if (!payload || !llmStatus) return undefined;
    const blocks = Object.values(payload.blocks);
    const missing = blocks.filter(
      (block) =>
        !nameCache[block.signature] && !requestedSignatures.current.has(block.signature),
    );
    if (!missing.length) return undefined;
    if (!llmStatus.available) {
      setNaming({
        source: "fallback",
        warning: `LLM is not connected (${llmStatus.reason ?? "unavailable"}). Subprocess names are generated from the structure and may be less readable.`,
      });
      return undefined;
    }
    for (const block of missing) requestedSignatures.current.add(block.signature);
    const controller = new AbortController();
    const startedAt = performance.now();
    setNamingBusy(true);
    const parentTitle = (block) =>
      block.parent ? payload.blocks[block.parent]?.title ?? null : null;
    nameSubprocesses(
      missing.map((block) => ({
        id: block.id,
        signature: block.signature,
        structure: block.structure,
        activity_names: block.activity_names,
        parent_title: parentTitle(block),
        fallback_title: block.fallback_title,
      })),
      processContext(diagram),
      namingConfig,
      controller.signal,
    )
      .then((res) => {
        setNaming(res.naming);
        setNameCache((prev) => {
          const next = { ...prev };
          for (const block of missing) {
            const entry = res.names[block.id];
            if (entry?.source === "llm") next[block.signature] = entry;
          }
          return next;
        });
        onActivity?.({
          title: "Name subprocesses",
          summary:
            res.naming.source === "fallback"
              ? "structural names (LLM unavailable)"
              : `${missing.length} block${missing.length === 1 ? "" : "s"} named by ${res.naming.provider}`,
          startedAt,
          response: res,
          details: res.naming,
        });
      })
      .catch((err) => {
        if (err.name === "AbortError") {
          for (const block of missing) requestedSignatures.current.delete(block.signature);
          return;
        }
        setNaming({ source: "fallback", warning: `Naming failed: ${err.message}` });
        onActivity?.({ title: "Name subprocesses", startedAt, error: err });
      })
      .finally(() => setNamingBusy(false));
    return () => controller.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [payload, llmStatus]);

  const blocks = payload?.blocks ?? {};
  const selected = blocks[selectedId] ?? blocks[payload?.root];
  const path = breadcrumbPath(blocks, selected?.id);
  const describe = (block) => nameCache[block?.signature]?.description ?? "";

  // each validation issue belongs to the smallest subprocess that contains all its elements
  const located = useMemo(() => locateIssues(blocks, issues, diagram), [blocks, issues, diagram]);
  const issueCounts = located.own;
  const selectedIssueList = selected ? located.inSubtree[selected.id] ?? [] : [];
  const selectedIssues = selectedIssueList.length;
  const repairBlocker = !validated
    ? "Run validation first (Verify Rules, Formal Validate or Semantic LLM): repair fixes the issues validation finds."
    : selectedIssues === 0
      ? "No validation issues in this subprocess, so there is nothing to repair here."
      : null;

  const warning =
    llmStatus && !llmStatus.available
      ? `LLM "${llmStatus.provider ?? "?"}" is not connected (${llmStatus.reason ?? "unavailable"}). Subprocess names are generated from the structure and may be less readable — names come from the Chat model chosen under Models.`
      : naming?.source === "fallback"
        ? naming.warning
        : naming?.warning && naming.source === "partial"
          ? naming.warning
          : null;

  const retryNaming = () => {
    setNaming(null);
    setNamingRetry((n) => n + 1);
  };

  const startResize = (event) => {
    event.preventDefault();
    const startX = event.clientX;
    const startWidth = sidebarWidth;
    let latest = startWidth;
    const onMove = (e) => {
      latest = clampWidth(startWidth + e.clientX - startX);
      setSidebarWidth(latest);
    };
    const onUp = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      document.body.classList.remove("hierarchy-resizing");
      try {
        window.localStorage.setItem(SIDEBAR_WIDTH_KEY, String(latest));
      } catch {
        /* storage unavailable: width just isn't remembered */
      }
    };
    document.body.classList.add("hierarchy-resizing");
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  };

  const resizeByKey = (event) => {
    const step = event.shiftKey ? 40 : 10;
    let next = null;
    if (event.key === "ArrowLeft") next = sidebarWidth - step;
    if (event.key === "ArrowRight") next = sidebarWidth + step;
    if (next == null) return;
    event.preventDefault();
    next = clampWidth(next);
    setSidebarWidth(next);
    try {
      window.localStorage.setItem(SIDEBAR_WIDTH_KEY, String(next));
    } catch {
      /* ignore */
    }
  };

  if (!diagram) {
    return (
      <div className="hierarchy-empty">
        Import a BPMN model or an event log to see its subprocess hierarchy.
      </div>
    );
  }

  return (
    <div className="hierarchy">
      <div className="hierarchy-body">
        <aside className="hierarchy-sidebar" style={{ width: sidebarWidth }}>
          <div className="hierarchy-section-title">Simplification level</div>
          <div className="hierarchy-levels" role="radiogroup" aria-label="Simplification level">
            {Object.entries(LEVEL_LABELS).map(([value, label]) => (
              <button
                key={value}
                type="button"
                role="radio"
                aria-checked={Number(value) === level}
                className={`hierarchy-level${Number(value) === level ? " hierarchy-level--active" : ""}`}
                onClick={() => onLevelChange(Number(value))}
                title={`at most ${payload?.levels?.[value] ?? "?"} items per view`}
              >
                <span className="hierarchy-level-num">{value}</span>
                <span className="hierarchy-level-label">{label}</span>
              </button>
            ))}
          </div>
          <div className="hierarchy-hint">
            at most {payload?.max_items ?? "…"} tasks or subprocesses per view
          </div>

          <div className="hierarchy-section-title">
            Subprocesses
            {namingBusy && <span className="hierarchy-spinner" aria-label="naming" />}
          </div>
          <div className="hierarchy-tree" role="tree">
            {payload && (
              <TreeNode
                block={blocks[payload.root]}
                blocks={blocks}
                selectedId={selected?.id}
                onSelect={setSelectedId}
                nameCache={nameCache}
                issueCounts={issueCounts}
              />
            )}
            {!payload && loading && <div className="hierarchy-muted">Decomposing…</div>}
          </div>

          {warning && (
            <details className="hierarchy-notice" role="status">
              <summary>
                <span aria-hidden="true">⚠</span> Generic names — LLM naming unavailable
              </summary>
              <p>{warning}</p>
              <button type="button" className="hierarchy-notice-retry" onClick={retryNaming}>
                Retry naming
              </button>
            </details>
          )}

          {payload && (
            <div className="hierarchy-stats">
              <div>
                <strong>{payload.stats.activities}</strong> tasks
                {payload.stats.original_nodes != null && (
                  <> ({payload.stats.original_nodes} BPMN nodes)</>
                )}
              </div>
              <div>
                top view: <strong>{payload.stats.root_view_items}</strong> items ·{" "}
                <strong>{payload.stats.subprocesses}</strong> subprocesses · depth{" "}
                <strong>{payload.stats.depth}</strong>
              </div>
              {payload.stats.fallthrough_activities > 0 && (
                <div className="hierarchy-stats-warn">
                  {payload.stats.fallthrough_activities} tasks in unstructured regions
                </div>
              )}
              {payload.dfg_source === "structural" && (
                <div className="hierarchy-stats-warn">{payload.warning}</div>
              )}
            </div>
          )}
        </aside>
        <div
          className="hierarchy-resizer"
          role="separator"
          aria-orientation="vertical"
          aria-label="Resize subprocess panel"
          aria-valuemin={SIDEBAR_MIN}
          aria-valuemax={SIDEBAR_MAX}
          aria-valuenow={sidebarWidth}
          tabIndex={0}
          title="Drag to resize · double-click to reset"
          onPointerDown={startResize}
          onKeyDown={resizeByKey}
          onDoubleClick={() => {
            setSidebarWidth(SIDEBAR_DEFAULT);
            try {
              window.localStorage.removeItem(SIDEBAR_WIDTH_KEY);
            } catch {
              /* ignore */
            }
          }}
        />

        <section className="hierarchy-main">
          <div className="hierarchy-header">
            <nav className="hierarchy-breadcrumbs" aria-label="Subprocess path">
              {path.map((block, index) => (
                <React.Fragment key={block.id}>
                  {index > 0 && <span className="hierarchy-crumb-sep">›</span>}
                  <button
                    type="button"
                    className={`hierarchy-crumb${block.id === selected?.id ? " hierarchy-crumb--current" : ""}`}
                    onClick={() => setSelectedId(block.id)}
                  >
                    {index === 0 ? "Process" : blockTitle(block, nameCache)}
                  </button>
                </React.Fragment>
              ))}
            </nav>
            {selected && (
              <div className="hierarchy-actions">
                <button
                  type="button"
                  className="hierarchy-action"
                  onClick={() => onHighlight?.(selected)}
                  title="Highlight this subprocess in the full Diagram tab"
                >
                  Show in diagram
                </button>
                <button
                  type="button"
                  className="hierarchy-action"
                  onClick={() => onAskChat?.({ ...selected, title: blockTitle(selected, nameCache), description: describe(selected) })}
                  title="Focus the AI chat on this subprocess"
                >
                  Ask chat about it
                </button>
                <button
                  type="button"
                  className="hierarchy-action hierarchy-action--repair"
                  onClick={() => onRepairBlock?.(selected, selectedIssueList)}
                  disabled={Boolean(repairBlocker) || repairing}
                  title={
                    repairBlocker ??
                    `Repair the ${selectedIssues} validation issue${selectedIssues === 1 ? "" : "s"} located in this subprocess`
                  }
                >
                  {repairing
                    ? "Repairing…"
                    : selectedIssues
                      ? `Repair this subprocess (${selectedIssues})`
                      : "Repair this subprocess"}
                </button>
              </div>
            )}
            {selected && repairBlocker && !repairing && (
              <div className="hierarchy-action-hint">{repairBlocker}</div>
            )}
          </div>
          {selected && (
            <div className="hierarchy-summary">
              <span className="hierarchy-op" title={OPERATOR_INFO[selected.operator]?.label}>
                {OPERATOR_INFO[selected.operator]?.symbol}
              </span>
              <strong>{selected.parent ? blockTitle(selected, nameCache) : "Whole process"}</strong>
              <span className="hierarchy-muted">
                {selected.activity_ids.length} tasks · {selected.view_items} items in this view
                {selected.children.length > 0 &&
                  ` · ${selected.children.length} collapsed subprocess${selected.children.length === 1 ? "" : "es"} (click one to open it)`}
              </span>
              {describe(selected) && <div className="hierarchy-description">{describe(selected)}</div>}
              {selected.is_fallthrough && (
                <div className="hierarchy-description hierarchy-stats-warn">
                  No block structure was found here, so the original fragment is shown.
                </div>
              )}
            </div>
          )}
          <BlockViewer
            xml={selected?.xml}
            blocks={blocks}
            onOpen={setSelectedId}
            onUp={() => selected?.parent && setSelectedId(selected.parent)}
            visible={active}
          />
          {loading && payload && <div className="hierarchy-loading">Updating…</div>}
          {error && <div className="hierarchy-error">Decomposition failed: {error}</div>}
        </section>
      </div>
    </div>
  );
}

/**
 * Assign every issue to the deepest block whose elements cover all elements the
 * issue refers to (element_id and element_refs); a sequence flow counts as its
 * source and target. Issues with
 * no element inside the decomposed process belong to the whole process.
 * Returns {own: {blockId: count}, inSubtree: {blockId: issue[]}}.
 */
export function locateIssues(blocks, issues, diagram) {
  const own = {};
  const inSubtree = {};
  const list = Object.values(blocks ?? {});
  const root = list.find((block) => !block.parent);
  if (!root || !issues?.length) return { own, inSubtree };

  const flowEnds = {};
  for (const process of diagram?.processes ?? []) {
    for (const flow of process.sequence_flows ?? []) {
      flowEnds[flow.id] = [flow.source_ref, flow.target_ref];
    }
  }
  const scopes = list.map((block) => ({ block, ids: new Set(block.element_ids ?? []) }));
  const known = new Set(scopes.flatMap(({ ids }) => [...ids]));
  const depth = (block) => {
    let d = 0;
    for (let b = block; b?.parent; b = blocks[b.parent]) d += 1;
    return d;
  };

  for (const issue of issues) {
    // rule issues name one element in element_id, others list element_refs
    const refs = [...(issue.element_refs ?? []), ...(issue.element_id ? [issue.element_id] : [])]
      .flatMap((ref) => flowEnds[ref] ?? [ref])
      .filter((ref) => known.has(ref));
    let owner = root;
    if (refs.length) {
      let best = -1;
      for (const { block, ids } of scopes) {
        const d = depth(block);
        if (d > best && refs.every((ref) => ids.has(ref))) {
          owner = block;
          best = d;
        }
      }
    }
    own[owner.id] = (own[owner.id] ?? 0) + 1;
    for (let b = owner; b; b = b.parent ? blocks[b.parent] : null) {
      (inSubtree[b.id] ??= []).push(issue);
    }
  }
  return { own, inSubtree };
}

function blockTitle(block, nameCache) {
  if (!block) return "";
  return nameCache[block.signature]?.title ?? block.title ?? block.fallback_title;
}

function TreeNode({ block, blocks, selectedId, onSelect, nameCache, issueCounts = {}, depth = 0 }) {
  const [open, setOpen] = useState(true);
  if (!block) return null;
  const info = OPERATOR_INFO[block.operator] ?? OPERATOR_INFO.seq;
  const children = block.children.map((id) => blocks[id]).filter(Boolean);
  const named = nameCache[block.signature];
  return (
    <div className="hierarchy-node" role="treeitem" aria-expanded={children.length ? open : undefined}>
      <div
        className={`hierarchy-node-row${block.id === selectedId ? " hierarchy-node-row--selected" : ""}`}
        style={{ paddingLeft: 6 + depth * 14 }}
      >
        {children.length > 0 ? (
          <button
            type="button"
            className="hierarchy-node-toggle"
            onClick={() => setOpen((v) => !v)}
            aria-label={open ? "Collapse" : "Expand"}
          >
            {open ? "▾" : "▸"}
          </button>
        ) : (
          <span className="hierarchy-node-toggle" />
        )}
        <button
          type="button"
          className="hierarchy-node-label"
          onClick={() => onSelect(block.id)}
          title={[depth === 0 ? "Process" : blockTitle(block, nameCache), named?.description]
            .filter(Boolean)
            .join(" — ")}
        >
          <span className={`hierarchy-op hierarchy-op--${block.operator}`} title={info.label}>
            {info.symbol}
          </span>
          <span className="hierarchy-node-title">
            {depth === 0 ? "Process" : blockTitle(block, nameCache)}
          </span>
          <span className="hierarchy-node-count">{block.activity_ids.length}</span>
          {issueCounts[block.id] > 0 && (
            <span
              className="hierarchy-node-issues"
              title={`${issueCounts[block.id]} validation issue${issueCounts[block.id] === 1 ? "" : "s"} located in this subprocess`}
            >
              {issueCounts[block.id]}
            </span>
          )}
          {named?.source === "llm" && <span className="hierarchy-node-ai" title="named by the LLM">AI</span>}
        </button>
      </div>
      {open &&
        children.map((child) => (
          <TreeNode
            key={child.id}
            block={child}
            blocks={blocks}
            selectedId={selectedId}
            onSelect={onSelect}
            nameCache={nameCache}
            issueCounts={issueCounts}
            depth={depth + 1}
          />
        ))}
    </div>
  );
}

function BlockViewer({ xml, blocks, onOpen, onUp, visible }) {
  const containerRef = useRef(null);
  const viewerRef = useRef(null);
  const blocksRef = useRef(blocks);
  const [error, setError] = useState(null);
  blocksRef.current = blocks;

  useEffect(() => {
    const viewer = new NavigatedViewer({ container: containerRef.current });
    viewerRef.current = viewer;
    const bus = viewer.get("eventBus");
    const open = (event) => {
      const id = event.element?.id;
      if (id && blocksRef.current?.[id]) onOpen(id);
    };
    // the view is read-only, so a click on a collapsed subprocess opens it
    bus.on("element.click", open);
    return () => {
      viewerRef.current = null;
      viewer.destroy();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const viewer = viewerRef.current;
    if (!viewer || !xml) return undefined;
    let cancelled = false;
    setError(null);
    viewer
      .importXML(xml)
      .then(() => {
        if (cancelled) return;
        const canvas = viewer.get("canvas");
        const registry = viewer.get("elementRegistry");
        for (const element of registry.getAll()) {
          if (blocksRef.current?.[element.id]) canvas.addMarker(element.id, "hierarchy-subprocess");
        }
        canvas.resized();
        canvas.zoom("fit-viewport", "auto");
      })
      .catch((reason) => {
        if (!cancelled) setError(reason.message ?? "Could not render the subprocess");
      });
    return () => {
      cancelled = true;
    };
  }, [xml]);

  // bpmn-js measures zero while its tab is hidden
  useEffect(() => {
    if (!visible) return;
    requestAnimationFrame(() => {
      const canvas = viewerRef.current?.get("canvas");
      if (!canvas) return;
      canvas.resized();
      canvas.zoom("fit-viewport", "auto");
    });
  }, [visible]);

  // refit when the panel is resized (sidebar drag, window resize)
  useEffect(() => {
    const element = containerRef.current;
    if (!element || typeof ResizeObserver === "undefined") return undefined;
    let frame = 0;
    let last = "";
    const observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      const key = `${Math.round(width)}x${Math.round(height)}`;
      if (!width || !height || key === last) return;
      last = key;
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const canvas = viewerRef.current?.get("canvas");
        if (!canvas) return;
        canvas.resized();
        canvas.zoom("fit-viewport", "auto");
      });
    });
    observer.observe(element);
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
    };
  }, []);

  const zoom = (factor) => {
    const canvas = viewerRef.current?.get("canvas");
    if (!canvas) return;
    if (factor === "fit") canvas.zoom("fit-viewport", "auto");
    else canvas.zoom(canvas.zoom() * factor);
  };

  return (
    <div
      className="hierarchy-canvas-wrap"
      tabIndex={-1}
      onKeyDown={(e) => {
        if (e.key === "Escape" || e.key === "Backspace") onUp();
      }}
    >
      <div ref={containerRef} className="hierarchy-canvas" />
      <div className="hierarchy-zoom">
        <button type="button" onClick={() => zoom(1.2)} title="Zoom in" aria-label="Zoom in">+</button>
        <button type="button" onClick={() => zoom(1 / 1.2)} title="Zoom out" aria-label="Zoom out">−</button>
        <button type="button" onClick={() => zoom("fit")} title="Fit to screen" aria-label="Fit to screen">⤢</button>
        <button type="button" onClick={onUp} title="Up one level (Esc)" aria-label="Up one level">↑</button>
      </div>
      {error && <div className="hierarchy-error">{error}</div>}
    </div>
  );
}
