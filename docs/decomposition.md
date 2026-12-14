# Hierarchical decomposition (Hierarchy tab)

The Hierarchy tab shows a complex process model as a hierarchy of smaller
subprocesses:

1. The user picks a simplification level and browses a tree of named
   subprocesses.
2. Any subprocess opens on its own as an interactive BPMN diagram.
3. The input is either a BPMN model or an event log. A log is first mined into
   a full BPMN model, which then opens in the editor like any imported file.
4. A selected subprocess can be handed to the chat or to the repair pipeline as
   their scope.

The decomposition is computed by an algorithm. A language model only gives the
blocks readable names; it never decides the structure.

Contents: [running it](#running-it) · [literature](#literature-what-was-taken-and-what-was-added) ·
[architecture](#architecture) · [API](#api) · [evaluation](#evaluation) ·
[limitations](#limitations)

## Running it

```bash
uv sync --extra dev --frozen && npm --prefix frontend ci   # once
make backend      # http://localhost:8000
make frontend     # http://localhost:5173
```

The **Import** button opens a menu with two entries:

- **BPMN model** (`.bpmn`): loads the model as it is. Open the **Hierarchy**
  tab to see its decomposition. The tab follows every later edit of the model.
- **Event log** (`.xes`, `.xes.gz`, `.csv`): discovers a BPMN model from the log.
  - **Noise filter:** set it before choosing the file. **Off** runs IMd and
    keeps all observed behaviour, which suits clean logs. **0.1–0.3** runs
    IMfD, which drops rare directly-follows edges, but only where no structure
    is found. Use it for noisy logs.
  - **CSV:** needs a case column and an activity column. A timestamp column is
    optional.
  - **Result:** the discovered model opens in the editor, so validation, chat,
    repair and history work on it. The Hierarchy tab opens with its
    decomposition, and fitness and precision appear in the Logs tab.
  - **Demo logs:** ready-made logs live in [`../data/logs/`](../data/logs/INFO.md).
    Ready-made models are in [`../data/eval/v1.0/seeds/`](../data/eval/v1.0/seeds/).

**Subprocess names** come from the model chosen for the **Chat** under
**Models**. There is no separate setting. If that model is not available, the
tab shows a small notice in the left panel and uses structural names instead,
e.g. `Choice: Pay / Ship`. A model is unavailable when the API key is missing,
the CLI is not installed, or the call fails. The notice has a **Retry naming**
button.

> The Claude Code CLI provider uses the subscription the CLI is logged in with.
> `ANTHROPIC_API_KEY` from `.env` is not passed to it, because a stale key would
> otherwise override the login ("Invalid API key"). Set `CLAUDE_CLI_USE_API_KEY=1`
> to let the CLI use the key instead.

### Controls in the tab

| Control | Effect |
|---|---|
| Simplification level 1–5 | Sets the maximum number of tasks plus collapsed subprocesses in one view: 40 / 20 / 12 / 8 / 5 |
| Subprocess tree | Selects a subprocess. Each row shows the operator (→ sequence, × choice, ∧ parallel, ↺ loop, ? unstructured), the number of tasks, an `AI` badge if the LLM named it, and a red badge with the number of validation issues located there. Each issue is shown once, on the smallest subprocess that contains all the elements it refers to (`element_id` / `element_refs`, a sequence flow counting as its two ends). An issue spanning several subprocesses, such as a Woflan soundness finding, therefore sits on their common parent. Hovering a row shows its full name and description |
| Drag the bar between the panels | Resizes the left panel. Arrow keys also work; double-click resets it |
| Click a collapsed subprocess in the diagram | Opens it. Breadcrumbs, `↑` or Esc go back up |
| `+` `−` `⤢` (top right) | Zoom in, zoom out, fit |
| Show in diagram | Switches to the full model, highlights the subprocess and zooms to it |
| Ask chat about it | Scopes the chat to this subprocess. A context chip shows the scope; `×` removes it |
| Repair this subprocess (n) | Repairs only the validation issues located in this subprocess or in its own subprocesses. It stays disabled, with the reason shown under it, until validation has run and found at least one issue there. A model discovered from a clean log is usually sound, so there may be nothing to repair |

### Trying issue badges and scoped repair

Two broken copies of the course-registration model (seed 18) are provided:

| File | What to do | What you see |
|---|---|---|
| [`04_course_registration_dead_end.bpmn`](../data/test_cases/04_course_registration_dead_end.bpmn) | Import it, run **Verify Rules**, open **Hierarchy** at level 4 | `R008` ("Archive grade sheet" never reaches an end) has its badge on the subprocess **Choice: Withdraw / Cancel application / …**, not on **Process**. "Repair this subprocess (1)" is enabled there. **Formal Validate** adds a Woflan finding that names no element, which goes to **Process** |
| [`05_course_registration_split_mismatch.bpmn`](../data/test_cases/05_course_registration_split_mismatch.bpmn) | Import it, run **Formal Validate** | The parallel-split / exclusive-join mismatch makes Woflan list elements across most of the model, so the issue sits on **Process** |

Where an issue lands follows from the decomposition of the *broken* model:

- A dead-end task is, behaviourally, another way for the process to finish, so
  IMd places it in the final choice, whichever task it hangs off.
- Errors that change the model's overall structure involve elements of many
  subprocesses, so they belong to the whole process. Such errors are a broken
  connection (many `R007`/`R008` issues) or a soundness violation.
- Only errors confined to a few elements show up deeper in the tree.

## Literature: what was taken and what was added

The feature uses two papers. Each one has a clear role.

### 1. Main method: IMd (Leemans, Fahland, van der Aalst 2018)

S.J.J. Leemans, D. Fahland, W.M.P. van der Aalst, *Scalable process discovery
and conformance checking*, Software & Systems Modeling 17 (2018) 599–631.

IMd is the inductive miner that works on the directly-follows graph (DFG)
alone. It returns a **process tree**. Every internal node of a process tree is
a single-entry, single-exit block, so it can be collapsed into a subprocess
without breaking the model. That makes the tree the hierarchy we need. What is
taken from the paper, implemented in
[`imd.py`](../backend/app/decomposition/imd.py):

| From the paper | In the code |
|---|---|
| **× exclusive-choice cut**: connected components of the DFG (Sect. 3.2) | `xor_cut` |
| **→ sequence cut**: strongly connected components. Pairwise-unreachable components are merged, and the parts are ordered by reachability | `sequence_cut` |
| **∧ concurrency cut**: components of the negated DFG, each with a start and an end activity | `parallel_cut` |
| **↺ loop cut**: the body is the start and end activities. Redo parts are entered only from end activities and left only to start activities | `loop_cut` |
| **Splitting the DFG instead of the log** (Sect. 4.1): each part gets its own start and end activities from the edges that cross the cut | `project` |
| **Recursion**, the single-activity base case, the empty-trace case and the **flower-model fall-through** | `_imd`, `_fall_through` |
| **IMfD** (noise filter, threshold `h`). Only if no cut exists, edges weaker than `h` × the strongest outgoing edge of their source are removed, and cut detection is retried | `filter_infrequent`, `_imd` |
| **Limits of DFG-based discovery** (Sect. 4.3) | [Limitations](#limitations) |

### 2. Justification for scoped chat and repair (van der Aalst 2013)

W.M.P. van der Aalst, *Decomposing Petri nets for process mining: a generic
approach*, Distributed and Parallel Databases 31 (2013) 471–507.

Only the theory is used, not an algorithm. Under a *valid decomposition*
(Def. 17, Thm. 2), a trace fits the whole model if and only if it fits every
fragment. A deviation is therefore visible in the fragment that contains it.
This is the argument for letting the chat and repair work on one subprocess
at a time instead of the whole model.

PM4Py (Berti et al. 2019) is a tool, not a method. It translates BPMN to Petri
nets, reads XES, computes token-replay fitness and precision, and serves as a
test oracle. Discovery itself does not use PM4Py.

### 3. Own contributions

| Addition | Why it is needed | Where |
|---|---|---|
| **DFG from a BPMN model**: reachability graph of the Petri net with τ-closure. a→b holds iff b can fire after a with only silent steps between. Falls back to a structural DFG above 20 000 states | The paper starts from logs, but this app also starts from models. The reachability graph captures how parallel branches interleave | [`model_dfg.py`](../backend/app/decomposition/model_dfg.py) |
| **Skips inside sequences**: jumps over sequence parts become nested `×(τ, →(…))`. Crossing jumps are split | Optional steps would otherwise turn into a chain of independent skips | `imd.py`: `_sequence_with_skips`, `_uncross` |
| **Optional parallel branches**: a skip oracle checks whether a complete run touches the siblings but not this branch. The check runs on traces for a log, or on the reachability graph for a model | The DFG cannot show τ under ∧, a limitation the paper lists in Sect. 4.3 | `imd.py`, `service.py`, `model_dfg.py` |
| **τ-loop fall-through** before the flower model | Keeps more structure for repeated regions | `imd.py`: `_fall_through` |
| **Views with a size budget**: each view expands its cheapest sub-blocks while the level's budget allows; the rest are collapsed into subprocesses. Wide operators are split into chunks | The user controls how simple each view is | [`hierarchy.py`](../backend/app/decomposition/hierarchy.py) |
| **Block-structured BPMN layout** of every generated view | Every view must be a readable BPMN diagram | [`layout.py`](../backend/app/decomposition/layout.py) |
| **Unstructured regions** of a BPMN input are shown as the original fragment, with boundary start/end events, instead of a flower | A flower model hides the real model | [`fragment.py`](../backend/app/decomposition/fragment.py) |
| **Mapping blocks back to BPMN element ids**, including the block's own gateways | Needed for highlighting, chat scope and repair scope | `fragment.py`: `block_element_ids` |
| **LLM naming** with a content-signature cache and a structural fallback | A human-readable hierarchy, without letting the LLM decide the structure | [`naming.py`](../backend/app/decomposition/naming.py) |
| **Scoped chat and repair** | Applies the van der Aalst result in the UI | [`services/chat.py`](../backend/app/services/chat.py), [`routes/repair.py`](../backend/app/api/routes/repair.py) |

## Architecture

```mermaid
flowchart LR
  subgraph Frontend [frontend/src]
    IM[ImportMenu.jsx] --> APP[App.jsx]
    APP --> HV[HierarchyView.jsx<br/>tree · levels · BlockViewer]
    APP --> CP[ChatPanel.jsx<br/>focus chip]
    APP --> ED[BpmnEditor.jsx<br/>focusElements]
  end
  subgraph API [backend/app/api/routes]
    DR[decompose.py]
    CR[chat.py]
    RR[repair.py]
  end
  subgraph Core [backend/app/decomposition]
    SV[service.py] --> MD[model_dfg.py]
    SV --> PB[pm4py_bridge.py]
    SV --> IMD[imd.py]
    IMD --> DFG[dfg.py] & TR[tree.py]
    SV --> HI[hierarchy.py] --> LA[layout.py] & FR[fragment.py]
    NA[naming.py]
  end
  HV -- decompose / name / llm-status --> DR
  IM -- log upload --> DR
  CP -- focus --> CR
  HV -- focus_element_ids --> RR
  DR --> SV & NA
  NA --> LLM[app/llm client<br/>chat model]
  CR --> FR
```

### Backend modules (`backend/app/decomposition/`)

| Module | Responsibility |
|---|---|
| [`dfg.py`](../backend/app/decomposition/dfg.py) | `Dfg` (activities, edge frequencies, start/end activities, empty traces), `dfg_from_traces`, plus graph helpers: Tarjan SCC, connected components, reachability. No extra dependency |
| [`tree.py`](../backend/app/decomposition/tree.py) | `ProcessTree` with operators `seq`, `xor`, `and`, `loop`, `activity`, `tau`, `fallthrough`. `normalize` flattens nested operators and applies the τ rules; `assign_ids` gives stable pre-order ids |
| [`imd.py`](../backend/app/decomposition/imd.py) | `discover(dfg, noise_threshold, skip_oracle)` implements IMd/IMfD: cut detection, DFG projection, recursion, fall-throughs and skips |
| [`model_dfg.py`](../backend/app/decomposition/model_dfg.py) | BPMN IR → DFG. The model goes through the Petri net (PM4Py), its reachability graph is explored with τ-closure, and the skip oracle is built. The structural DFG is the fallback |
| [`pm4py_bridge.py`](../backend/app/decomposition/pm4py_bridge.py) | Reads XES/CSV logs into traces, converts our tree to a PM4Py tree, and computes fitness and precision |
| [`hierarchy.py`](../backend/app/decomposition/hierarchy.py) | Process tree → `Hierarchy` of `Block`s for a level: picks which nodes to collapse within the budget, builds a fallback title and a content signature per block, and builds the full model for a log |
| [`layout.py`](../backend/app/decomposition/layout.py) | `ViewBuilder` turns a block into a flat BPMN IR with coordinates: sequences left to right, choices and parallels as gateway pairs, loops with a mirrored redo path, children as collapsed `subProcess` elements |
| [`fragment.py`](../backend/app/decomposition/fragment.py) | Element ids of a block in the original model, and the original fragment (with its geometry) for unstructured regions and chat context |
| [`service.py`](../backend/app/decomposition/service.py) | Entry points: `decompose_model` (LRU-cached by a hash of the diagram), `decompose_traces`, `hierarchy_payload`, `discovered_model`, `read_log` |
| [`naming.py`](../backend/app/decomposition/naming.py) | `llm_status`, `name_blocks`: one structured LLM call per batch of unnamed blocks, validation of the answer, cache, fallback and warning |

### Request flows

**From a BPMN model**

1. `HierarchyView` sends the editor's diagram to `POST /decompose` with the
   chosen level. The call is debounced and repeats after every edit.
2. `model_dfg` computes the DFG, then `imd.discover` computes the tree.
3. `build_hierarchy` produces the blocks for the chosen level.
4. `layout` or `fragment` renders each block as BPMN XML.
5. The response carries all blocks, so switching between subprocesses needs no
   further request.

**From an event log**

1. `ImportMenu` uploads the file to `POST /decompose/log` with the noise
   threshold.
2. `read_traces` turns the file into traces. Then `dfg_from_traces`, the trace
   skip oracle and `imd.discover` produce the tree.
3. `full_diagram` renders the tree as the complete BPMN model, which is stored
   as a new history session.
4. The frontend loads the model into the editor like an uploaded file and opens
   the Hierarchy tab. From then on, the model path above applies.

**Naming**

1. After each decomposition, `HierarchyView` collects blocks whose signature
   has no name yet.
2. It sends them to `POST /decompose/name` with the **chat** model
   configuration.
3. `naming.name_blocks` asks the model once, through `app/llm/client.py` and
   the prompt
   [`name_subprocesses.txt`](../backend/app/llm/prompts/name_subprocesses.txt).
   It keeps only valid ids and titles of 60 characters or less, and caches the
   names by (provider, model, signature).
4. The frontend decomposes again with these names. The collapsed subprocesses
   in the diagrams then carry them too.

The signature is a hash of the block's content, so changing the level or
editing an unrelated part of the model reuses existing names.

**Scoped chat and repair**

- **Ask chat about it** sets `focus` on the chat request. `chat_diagram`
  appends the subprocess fragment (from `fragment.py`) to the context, after
  the full diagram. The full diagram stays in the context, so the chat can
  still propose edits anywhere.
- **Repair this subprocess** sends the issues located in the block (see the
  tree badge) and `focus_element_ids`. `routes/repair.py` keeps only issues whose
  `element_id` or `element_refs` lie in the block, and returns 400 if none do. The repair schema itself is unchanged, so experiments E1–E9 stay
  reproducible.

### Frontend components

| Component | Responsibility |
|---|---|
| [`ImportMenu.jsx`](../frontend/src/components/ImportMenu.jsx) | The single **Import** button and its menu. The noise filter lives in the event-log entry |
| [`HierarchyView.jsx`](../frontend/src/components/HierarchyView.jsx) | The tab itself. It fetches LLM status (only while the tab is visible), debounces decomposition, requests names, keeps the name cache, and counts issues per block. Its subcomponents are `TreeNode` and `BlockViewer` (bpmn-js `NavigatedViewer`, with a click on a collapsed subprocess opening it) |
| [`App.jsx`](../frontend/src/App.jsx) | Wires everything together: log import, the Hierarchy tab, "Show in diagram" via `BpmnEditor.focusElements`, chat focus, and scoped repair |
| [`ChatPanel.jsx`](../frontend/src/components/ChatPanel.jsx) | The context chip and sending `focus` with each message |
| [`api/client.js`](../frontend/src/api/client.js) | `decomposeDiagram`, `nameSubprocesses`, `getLlmStatus`, `importEventLog`, plus the focus parameters of `sendChatMessage` and `repairDiagram` |

## API

| Endpoint | Purpose |
|---|---|
| `POST /api/v1/decompose` | `{diagram, level, names}` → `{root, level, levels, max_items, blocks{id: {title, fallback_title, operator, parent, children, activity_ids, element_ids, structure, signature, view_items, xml, …}}, tree, dfg_source, warning, stats}` |
| `POST /api/v1/decompose/name` | `{blocks, process_context, config}` → `{names, naming{source: llm \| partial \| fallback, provider, model, warning}, llm_traces}` |
| `POST /api/v1/decompose/llm-status` | `{config}` → `{available, provider, model, reason}` |
| `POST /api/v1/decompose/log` | multipart `file`, `noise_threshold` (0–1), `with_metrics` → `{diagram, xml, session_id, filename, report{cases, events, activities, tree, metrics, …}}` |
| `POST /api/v1/chat` | optional `focus{block_id, label, element_ids, description, structure}` |
| `POST /api/v1/repair` | optional `focus_element_ids` |

## Evaluation

```bash
PYTHONPATH=backend uv run python experiments/generate_demo_logs.py   # data/logs/
PYTHONPATH=backend uv run python experiments/decomposition_eval.py   # experiments/results/decomposition/
uv run pytest backend/tests/test_decomposition.py -m "not llm"
uv run pytest backend/tests/test_decomposition.py -m llm             # real names via the claude CLI
npm --prefix frontend test
```

`decomposition_eval.py` writes two tables, `models.{csv,md}` and
`logs.{csv,md}`, to
[`../experiments/results/decomposition/`](../experiments/results/decomposition/).

- **Model table:** for each model, the BPMN size before; and for each level, the
  top-view size, the number of subprocesses, the depth and the largest view
  after. It also records whether the redrawn tree has exactly the model's DFG
  (`equal`), more behaviour (`superset`), or a region without block structure.
- **Log table:** fitness and precision for IMd and IMfD.

The tests check:

- the cuts against the paper's example;
- agreement with PM4Py's inductive miner;
- that every task lands in exactly one leaf;
- that every view passes rules R001–R008;
- that demo logs are rediscovered with 100 % fitting traces;
- naming with a fake provider and with the real Claude CLI;
- the endpoints.

## Limitations

- **Models without block structure** cannot be decomposed exactly.
  Correlated choices (e.g. "if A then later C") are over-approximated, which
  gives a superset DFG and lower precision. Regions with no cut at all are
  shown as unstructured fragments.
- **The exact model DFG needs the reachability graph.** Above 20 000 markings,
  or for elements PM4Py cannot translate (boundary events, expanded
  subprocesses), the structural DFG is used and the tab shows a warning.
- **Pools:** only the pool (process) with the most tasks is decomposed.
- **Logs:** IMd sees only directly-follows relations (paper Sect. 4.3). Duplicate
  labels and long-distance dependencies are lost. With heavy concurrency the
  DFG is incomplete, which lowers precision (see `synthetic_large_60`).
- **Names depend on the chat model.** Without a working model, names are
  structural.
- **Scoped repair** narrows the issues, not the element ids the repair may touch.
