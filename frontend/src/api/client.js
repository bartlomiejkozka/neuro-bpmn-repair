const BASE = "/api/v1";

async function request(path, options = {}) {
  const res = await fetch(`${BASE}${path}`, options);
  if (!res.ok) {
    const detail = await res.json().catch(() => ({ detail: res.statusText }));
    const error = new Error(detail.detail ?? res.statusText);
    error.payload = detail;
    throw error;
  }
  return res.json();
}

export async function uploadDiagram(file) {
  const form = new FormData();
  form.append("file", file);
  return request("/diagrams/upload", { method: "POST", body: form });
}

export async function exportDiagram(ir) {
  return request("/diagrams/export", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(ir),
  });
}

export async function parseDiagramXml(xml) {
  return request("/diagrams/parse", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ xml }),
  });
}

export async function validateDiagram(diagram, includeSemantic = false, config = {}) {
  return request("/validate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ diagram, include_semantic: includeSemantic, config }),
  });
}

export async function sendChatMessage(
  messages,
  diagram = null,
  issues = [],
  sessionId = null,
  snapshotChanges = true,
  config = {},
  focus = null,
) {
  return request("/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      messages,
      diagram,
      issues,
      session_id: sessionId,
      snapshot_changes: snapshotChanges,
      config,
      ...(focus ? { focus } : {}),
    }),
  });
}

export async function repairDiagram(
  xml,
  issues = [],
  config = {},
  singlePlan = true,
  focusElementIds = null,
) {
  return request("/repair", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      xml,
      issues,
      config,
      single_plan: singlePlan,
      ...(focusElementIds ? { focus_element_ids: focusElementIds } : {}),
    }),
  });
}

export async function repairXml(xml, instruction = null, config = {}) {
  return request("/repair/xml", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ xml, instruction, config }),
  });
}

export async function applyEditOps(diagram, ops = []) {
  return request("/repair/apply", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ diagram, ops }),
  });
}

export async function commitRevision(
  diagram,
  sessionId = null,
  message = "accepted proposal",
  author = "llm",
) {
  return request("/history/commit", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ diagram, session_id: sessionId, message, author }),
  });
}

export async function getHistory(sessionId) {
  return request(`/history/${sessionId}`);
}

export async function getRevision(sessionId, revId) {
  return request(`/history/${sessionId}/${revId}`);
}

export async function revertToRevision(sessionId, revId) {
  return request(`/history/${sessionId}/revert/${revId}`, { method: "POST" });
}

export async function getDatasetIndex(version = "v1.0", signal) {
  return request(`/evaluation/datasets/${encodeURIComponent(version)}`, {
    signal,
  });
}

export async function getDatasetComparison(version, variantId, signal) {
  const encodedVariant = variantId
    .split("/")
    .map((part) => encodeURIComponent(part))
    .join("/");
  return request(
    `/evaluation/datasets/${encodeURIComponent(version)}/comparisons/${encodedVariant}`,
    { signal },
  );
}

export async function getEnhancementIndex(signal) {
  return request("/evaluation/datasets/enhancement", { signal });
}

export async function getEnhancementComparison(caseId, signal) {
  return request(
    `/evaluation/datasets/enhancement/comparisons/${encodeURIComponent(caseId)}`,
    { signal },
  );
}

// --- hierarchical decomposition (process tree → subprocess views) ---

export async function decomposeDiagram(diagram, level, names = {}, signal) {
  return request("/decompose", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ diagram, level, names }),
    signal,
  });
}

export async function nameSubprocesses(blocks, processContext, config = {}, signal) {
  return request("/decompose/name", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ blocks, process_context: processContext, config }),
    signal,
  });
}

export async function getLlmStatus(config = {}, signal) {
  return request("/decompose/llm-status", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ config }),
    signal,
  });
}

export async function importEventLog(file, noiseThreshold = 0) {
  const form = new FormData();
  form.append("file", file);
  form.append("noise_threshold", String(noiseThreshold));
  form.append("with_metrics", "true");
  return request("/decompose/log", { method: "POST", body: form });
}
