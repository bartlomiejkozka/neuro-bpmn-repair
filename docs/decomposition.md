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
[overview](#how-it-works-overview) · [architecture](#architecture) · [API](#api) · [evaluation](#evaluation) ·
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
| Simplification level 1–5 | Sets the maximum number of tasks plus collapsed subprocesses in one view: 40 / 20 / 12 / 8 / 5 (see [hierarchy levels](#from-the-process-tree-to-hierarchy-levels)) |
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

#### Worked example: from a BPMN model to a process tree

The model below is
[`06_order_handling_example.bpmn`](../data/test_cases/06_order_handling_example.bpmn).
It has eight tasks (A–H), two parallel gateways, two exclusive gateways for a
choice and two for a loop. Import it to reproduce every step. The DFG, the
cuts and the tree below are the actual output of the code.

**Step 0: the BPMN model.**

![BPMN model of the order-handling example](images/decomposition/example-bpmn.png)

**Step 1: the directly-follows graph** (`model_dfg.py`).

- Gateways disappear. Only tasks remain, and a→b means "b can happen right
  after a".
- Because the reachability graph is explored, the parallel branches show up as
  edges in both directions: B→C and C→B.
- The loop shows up as F→G and G→F.
- The start activity is A and the end activity is H.

![DFG of the example](images/decomposition/example-dfg.svg)

**Step 2: cuts, applied recursively** (`imd.py`).

| DFG part | Cut found | Why (the rule from the paper) | Parts |
|---|---|---|---|
| all of A–H | **→ sequence** | The strongly connected components {A}, {B,C}, {D,E}, {F,G}, {H} can only be reached left to right | `{A} {B,C} {D,E} {F,G} {H}` |
| {B, C} | **∧ parallel** | B and C are connected in both directions, so they have no edge in the negated graph. Each is both a start and an end activity | `{B} {C}` |
| {D, E} | **× choice** | After projection, D and E share no edge, so the DFG falls apart into two connected components | `{D} {E}` |
| {F, G} | **↺ loop** | F is the only start and end activity, so it is the body. G is entered only from F and leads only back to F, so it is the redo part | `{F}` body, `{G}` redo |
| single tasks | base case | A part with one activity becomes a leaf | – |

**Step 3: the process tree.**

The result is `→(A, ∧(B, C), ×(D, E), ↺(F, G), H)`. Every circle is a
single-entry, single-exit block, so each one can become a subprocess.

![Process tree of the example](images/decomposition/example-tree.svg)

**Step 4: the hierarchy in the app** (`hierarchy.py`, `layout.py`, `naming.py`).

At level 5 (at most 5 items per view), the root view keeps A and H and
collapses the three operator blocks into subprocesses. Their names come from
the LLM: "Stock and credit checks", "Order fulfilment decision" and "Invoicing
and payment reminders". The tree on the left mirrors the process tree.

![Root view at level 5](images/decomposition/example-hierarchy-root.png)

Clicking "Stock and credit checks" opens only the ∧ block, drawn as its own
BPMN diagram:

![The parallel block opened](images/decomposition/example-hierarchy-parallel.png)

At levels 1–4 the whole model fits within the budget (8 tasks), so the
root view shows it flat, with no subprocesses.

The DFG and tree pictures are generated from the `.dot` files next to them:
`dot -Tsvg docs/images/decomposition/example-tree.dot -o docs/images/decomposition/example-tree.svg`.

#### From the process tree to hierarchy levels

IMd only produces the process tree. How much of the tree one view shows is our
addition, controlled by the **simplification level**. Each level sets a
budget: the maximum number of **items in one view**.

| Level | Name in the UI | Max items per view | Typical use |
|---:|---|---:|---|
| 1 | Detailed | 40 | Almost every model is shown flat, without subprocesses |
| 2 | Fine | 20 | Only large models get a few subprocesses |
| 3 | Balanced (default) | 12 | A readable view of a medium model |
| 4 | Coarse | 8 | The main phases of the process |
| 5 | Overview | 5 | The process at a glance, with deep nesting |

What counts as an item:

- **Counted:** each task drawn in the view, and each collapsed subprocess
  (always 1, however many tasks it contains).
- **Not counted:** gateways, start and end events, and τ (silent "skip"
  branches). They follow from the tree's operators.

How a view is built (`hierarchy.py`):

1. Start from a block of the tree. At first that is the root, and it counts as
   its direct children (its non-τ children).
2. Expanding a child block in place, instead of showing it as one subprocess,
   costs *(number of its non-τ children − 1)* extra items. Expanding `×(τ, X)`
   or `↺(X, τ)` costs nothing.
3. The cheapest blocks are expanded first (greedy, by cost), as long as the
   view stays within the budget. Every block that does not fit becomes a
   collapsed subprocess and gets its own view, built the same way. This
   creates the next level of the hierarchy.
4. An operator with more children than the budget allows (e.g. a sequence of
   30 tasks at level 4) is first split into consecutive chunks, each of which
   becomes a subprocess.
5. An unstructured region (no cut found) is never expanded; it is always one
   subprocess.

The same tree at every level. In the order-handling example (8 tasks), levels
1–4 show the model flat, and level 5 shows 5 items with 3 subprocesses. For a
larger model, the course-registration seed
([`18.bpmn`](../data/eval/v1.0/seeds/18.bpmn), 26 tasks, 50 BPMN nodes),
numbers come from
[`models.md`](../experiments/results/decomposition/models.md):

| Level | Max items | Items in the top view | Subprocesses | Hierarchy depth | Largest view |
|---:|---:|---:|---:|---:|---:|
| 1 | 40 | 26 | 0 | 0 | 26 |
| 2 | 20 | 20 | 1 | 1 | 20 |
| 3 | 12 | 12 | 2 | 2 | 12 |
| 4 | 8 | 8 | 4 | 2 | 8 |
| 5 | 5 | 5 | 7 | 4 | 5 |

No view ever exceeds the level's budget. The tests check this for every model
and every level (`test_views_are_valid_and_within_budget`).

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

## How it works: overview

![How the app turns a log or a BPMN model into named subprocesses](images/decomposition/app-flow.svg)

1. **Import.** The user loads either an event log or a BPMN model.
2. **To a DFG.** Both inputs become the same thing: a directly-follows graph.
   - **Log:** PM4Py reads the file and counts which activity directly follows
     which.
   - **BPMN model:** PM4Py translates the model to a Petri net. Its reachability
     graph is then explored, skipping silent steps, to see which task can
     follow which.
3. **Paper 1 algorithm.** The Inductive Miner (IMd, or IMfD with the noise
   filter, which is used for logs only) splits the DFG with the four cuts until
   single tasks remain. The result is a process tree.
4. **Log path only.** The tree is also drawn as a full BPMN model and loaded
   into the editor. From then on, the app treats it like any imported BPMN
   model.
5. **Hierarchy.** Blocks of the tree are collapsed into subprocesses until each
   view fits the chosen level's budget.
6. **Names.** The chat's LLM/SLM gives each subprocess a short title. It does
   not change the structure. Without a working model, structural names are
   used.
7. **Hierarchy tab.** The user browses the tree and opens one subprocess at a
   time as an interactive BPMN diagram. Validation issues appear as badges on
   the subprocess they belong to.
8. **Scoped actions (paper 2).** The chat and the repair can be limited to the
   selected subprocess.

The `.dot` source is next to the picture:
`dot -Tsvg docs/images/decomposition/app-flow.dot -o docs/images/decomposition/app-flow.svg`.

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

### Main metric for BPMN input: the DFG round trip

The question is whether the subprocesses describe the same process as the
original model, or whether something was lost or invented. The check runs once
per model, in `decomposition_eval.py`:

1. **Original model → DFG.** The original BPMN model is turned into its DFG
   exactly as in the app: BPMN → Petri net → reachability graph, with silent
   steps skipped. Call it *DFG<sub>orig</sub>*.
2. **Subprocesses → model again.** The process tree is redrawn as one flat
   BPMN model, with every subprocess expanded back in place (`full_diagram`).
   Each operator becomes its gateways again: → is a sequence, × an XOR split
   and join, ∧ an AND split and join, ↺ an XOR loop.
3. **Redrawn model → DFG.** The redrawn model goes through the same procedure
   as in step 1. Call it *DFG<sub>redrawn</sub>*.
4. **Compare** the edge sets and the start and end activities:
   - **`equal`:** identical DFGs. The hierarchy allows exactly the same "what
     can directly follow what" as the original.
   - **`superset`:** *DFG<sub>redrawn</sub>* contains every original edge plus
     some extra ones. Nothing is lost, but the hierarchy is more general: it
     allows a few orderings the original does not.
   - **`missing edges`:** the hierarchy lost behaviour. This would be a bug.
   - **`n/a`:** the model contains a region without any cut, which is shown as
     the original fragment, so there is no tree to redraw.

One check covers all five levels, because the levels only decide what is
collapsed. The tree itself is the same at every level.

**Why the DFG is a meaningful yardstick.** Leemans et al. (2018) show that for
the class of models IMd can rediscover, the DFG determines the model. That
class is block-structured models with unique task labels and no silent steps
that matter. So for such models, `equal` means the same language, not just
similar graphs.

#### Results on the 43 BPMN models (`data/eval/v1.0/seeds/`, 3–29 tasks, median 11)

| Result | Models | Share of all 43 | Share of the 42 decomposable |
|---|---:|---:|---:|
| `equal`: exactly the same DFG | 27 | 62.8 % | **64.3 %** |
| `superset`: nothing lost, some extra edges | 15 | 34.9 % | 35.7 % |
| `missing edges`: behaviour lost | **0** | 0 % | 0 % |
| `n/a`: unstructured region (`04.bpmn`) | 1 | 2.3 % | – |

At the level of edges, across the 42 decomposable models:

- *DFG<sub>orig</sub>* has 1006 edges and *DFG<sub>redrawn</sub>* has 1092.
- **92.1 %** of the redrawn edges are original ones; the mean per model is
  93.6 %.
- 9 of the 15 supersets add at most 3 edges.
- The outlier is `27.bpmn`: 11 tasks and 20 gateways, with 16 original edges
  plus 33 extra (32.7 %).

Supersets come from models that are not fully block-structured, typically
correlated choices ("if A was chosen, C comes later"). A process tree cannot
express them, so IMd keeps both options open.

#### Other metrics for BPMN input

| Metric | Level 1 | Level 2 | Level 3 | Level 4 | Level 5 |
|---|---:|---:|---:|---:|---:|
| Max items per view (budget) | 40 | 20 | 12 | 8 | 5 |
| Models whose every view is within budget | 43/43 | 43/43 | 43/43 | 43/43 | 43/43 |
| Mean number of subprocesses per model | 0.02 | 0.19 | 0.58 | 1.74 | 2.93 |
| Maximum hierarchy depth | 1 | 1 | 2 | 3 | 4 |

- **Structural validity:** every generated view, at every level, passes rules
  R001–R008 (tested).
- **Coverage:** every task of the original model appears in exactly one leaf of
  the tree (tested).
- **Speed:** decomposition takes 2.1 ms per model (median). The first call
  takes 0.44 s because PM4Py loads.

#### Results on the event logs (`data/logs/`)

For logs, there is no original model to compare with inside the app, so the
discovered model is replayed on the log with PM4Py.

- **Fitness:** the share of the log's behaviour the model can replay (token
  replay). 1.0 means every trace fits.
- **Precision:** how little extra behaviour the model allows beyond the log.
  1.0 means nothing extra.

| Log | Cases | Activities | IMd fitness | IMd precision | IMfD (h = 0.2) fitness / precision |
|---|---:|---:|---:|---:|---|
| customer_inquiry | 500 | 8 | 1.0 | 1.000 | same |
| insurance_claim_small | 300 | 7 | 1.0 | 0.999 | same |
| complaint_handling | 300 | 9 | 1.0 | 0.844 | same |
| room_service | 800 | 13 | 1.0 | 0.958 | same |
| marketing_campaign_unstructured | 800 | 10 | 1.0 | 0.544 | same |
| course_registration | 1500 | 26 | 1.0 | 0.680 | same |
| helpdesk_tickets | 1500 | 25 | 1.0 | 0.796 | same |
| medical_probe_procedure | 1500 | 29 | 1.0 | 0.969 | same |
| room_service_noisy (8 % noise) | 800 | 13 | 1.0 | **0.196** | 0.927 / **0.786** |
| synthetic_large_60 | 3000 | 60 | 1.0 | 0.398 | 0.979 / 0.629 |

- **Clean logs:** every clean log is rediscovered with fitness 1.0, and every
  discovered model is sound.
- **Noisy log:** IMd keeps the noise and collapses into a very general model
  (precision 0.20). IMfD drops the rare edges, which raises precision to 0.79
  at the cost of fitness 0.93. That is the trade-off the noise filter exists
  for.
- **Low precision in other logs** comes from:
  - an unstructured region (`marketing_campaign_unstructured`, half of its
    tasks are in it);
  - heavy concurrency (`synthetic_large_60`, where the log does not show every
    interleaving);
  - correlated choices (`course_registration`).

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
