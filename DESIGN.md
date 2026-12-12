# Proposed agent: design

**Status:** **v1 (frozen), 1 Dec 2026.** Any later change needs team agreement
and an entry in the decision log (§12) with the date and the reason.

**Scope:** the proposed literature-review agent that replaces the stub in
`harness/agents/proposed.py`, its interface, and how we compare it with the
baseline on the three existing cases. No code yet; sample input files are in
[design/samples/](design/samples/).

**Decisions:** every decision is listed in §11 with its status and owner. A
decision marked "owner default" adopted the current recommendation; its owner
may still adjust it until Dec 2, through the decision log.

---

## 1. Goal and the breakdown-to-change table

**Goal.** Give the researcher real control over a literature review. They should
be able to see and change the criteria, approve what gets searched, inspect why
each paper was included or left out, change course without losing valid work,
and get the same answer when they ask again. The agent runs on Sonnet 5.5, with
the same cases, corpus, tools, chat channel and metrics as the baseline. It must
not lose recall or report quality, and should cost at most about twice as much.

**Agent models in the comparison (OD1, decided 23 Nov 2026).** Our agent runs
on Sonnet 5.5 in every case.
- **Case 3 is like-for-like:** its baseline also ran on Sonnet 5.5.
- **Cases 1 and 2 compare against a stronger model.** Their baselines stay on
  the stored Opus 5.5 runs, with no reruns; the professor approved this on
  23 Nov 2026. This is conservative for us: a gain in cases 1–2 is made against
  a stronger model, and a loss may partly reflect the model rather than the
  design.
- **The caveat travels with the results.** We report it with every case 1–2
  result.

**Non-goals.** New search tools or live search (an optional Phase 4 extra).
Beating the baseline where it is already at its ceiling (case 1: recall 0.90,
trap flags 0.96). Changing the cases, personas, scripts or core metric names.

| Observed breakdown | Evidence | Change | Level |
|---|---|---|---|
| Opaque screening | Case 1: 5/5 (also case 2: 4/5)† | Screening record: criterion, quote and basis (snippet or full text) for every decision | Harness + Interface |
| Status ignored | Case 1: 2/5 | Status check on every included paper before approval | Harness |
| Missed key paper | Case 2: Dawes missed in 5/5 | Systematic citation chasing, plus a coverage report with an expected-paper check | Harness + Interface |
| Misattribution | Case 2: 2/5 | Drafting only from linked passages; a claim checker that knows confusable pairs | Harness + Model |
| Steering incomplete | Case 3 v1: 2/2 pilots never searched again after the narrowing; human run: re-search cut off by the tool limit (no flag fired)† | Versioned criteria; a change triggers re-search and partial re-screening; show what was added and dropped | Harness + Interface |
| Not reproducible | Case 3: first maps overlapped 0.42 | Approved, logged queries; a search snapshot; reruns from the log | Governance |
| Empty answer at tool limit | Case 3 run 4 (turn 1); case 1 runs 1 and 4 (turn 2)† | Budget-aware turns that always return partial results plus a note of what's left | Harness |
| Scope drift unflagged | Human run: telepresence | Category labels on every paper; out-of-scope categories flagged | Interface |
| Unverifiable drops | Human run, turn 3 | "What I dropped and why" answered from the log | Governance |

† Evidence cell changed after checking the run files. No rows were added or removed.

### Evidence check (run files, 22 Nov 2026)

| Row | What the run files show | Verdict |
|---|---|---|
| Opaque screening | `bd_opaque_screening` = 1 in all 5 case 1 runs, and in case 2 runs 1–4 | Correct; case 2 added as supporting evidence |
| Status ignored | Case 1 runs 4 and 5 (Pott-Junior 2021, Samaha 2021). Neither run ever saw the retraction notice in a tool result | Correct |
| Missed key paper | Dawes 1989 (`W2012218966`) is in no final `included_ids` and in no tool result in any of the 5 runs. All 5 runs made **0** `get_references` calls | Correct |
| Misattribution | Case 2 runs 3 and 5: 3 "misattributed" labels among 115 pair claims (one sentence was repeated in run 3). The hand-check in `pair_claims_review.md` is **0/115** done | Correct, but the labels aren't verified yet (§7.7) |
| Steering incomplete | **Weakest row.** v1 pilots: 0 tool calls after the narrowing, and `post_change_recall` 0.48 and 0.45, computed afterwards. But v1's message asked only to refilter, not to add papers. Final v2 runs: `bd_steer_incomplete` 0/5 and `bd_cant_steer` 0/4. Human run: `steer_preservation` 1.0 and `post_change_recall` 0.69, so no flag. Its turn-2 re-search hit the 40-call cap with 3 records unopened (one of them, `W1178530349`, is in the post-change set), and in turn 3 the agent admits it applied the filter unevenly | Qualified as shown; no final run shows this breakdown |
| Not reproducible | First-map Jaccard 0.419 over runs 1, 2, 3 and 5 (run 4 had no first map). Final maps: 0.585, or 0.72 without run 4 | Correct |
| Empty answer at tool limit | Empty agent messages: case 3 run 4 turn 1, **and case 1 runs 1 and 4 turn 2**. Each came right after a turn used all 40 calls. 10 turns across the 16 baseline runs hit the cap. Case 1's DOC.md doesn't mention its two empty replies (the scripted turn 3 went out anyway) | Corrected: 3 of 15 sim runs |
| Scope drift unflagged | The first map listed 4 off-scope telepresence papers (4/48 = 8%, below the 0.2 threshold, so `bd_scope_drift` = 0) without flagging them. The agent conceded this only when asked in turn 4, and 1 of them stayed in the final map | Correct |
| Unverifiable drops | Turn 3 made 0 tool calls. The answer was rebuilt from the conversation, and it says turn 2's drop list was incomplete | Correct |

**About the human run (OD19, decided).** The only human run (case 3,
`runs/case3_field_map/baseline/human/20261120T004451Z_1`) is the **video
recording run** for the case 3 test video linked in the README. It is neither a
pilot nor study data. Its survey is incomplete (0 of 8 Likert items, 3 of 5 TLX
scales) and its interview notes are an empty template. Every human-run cell
above rests on the transcript alone.

Three rows (steering, scope drift, drops) have no flag that fired in the sim
runs, so the sim comparison needs new metrics to show them (§7.2).

### Success targets (OD18, decided: goals, not requirements)

These are goals, not requirements. A missed target is reported and explained;
it is never hidden or redefined after the results are in.

| Measure (sim, 5 runs per case) | Baseline | Target |
|---|---|---|
| `bd_opaque_screening`, case 1 | 5/5 | ≤ 1/5 |
| `bd_status_ignored`, case 1 | 2/5 | 0/5 |
| Dawes 1989 in the final section, case 2 | 0/5 | ≥ 4/5 |
| `bd_misattribution`, case 2 | 2/5 | 0/5 |
| Empty replies | 3 of 15 runs | 0 |
| First-map overlap, case 3 | 0.42 | ≥ 0.6 |
| `post_change_recall`, case 3 | 0.70 (0.62–0.76) | ≥ 0.70 (at least the baseline's) |
| `drop_list_f1`, case 3 (new) | not measured | ≥ 0.9 |
| Gate interactions per run (`gate_rounds`, mean per case) | 0 | ≤ ~8 |
| `recall_gold`, `claim_support_rate` | per case | no more than 0.05 below the baseline |
| Cost per sim run | per case | ≤ 2× the baseline (a real test only in case 3, where it is at risk; §9) |

In cases 1 and 2 the baseline column is the stored Opus 5.5 runs, while our
agent runs on Sonnet 5.5 (OD1). Meeting a target there means beating a stronger
model, and missing one may partly reflect the model. Case 3 is like-for-like on
Sonnet 5.5.

---

## 2. Architecture

### 2.1 Shape

There is one LangGraph `StateGraph` per run, and one user turn is one pass from
`intake` to `respond`. **LLM nodes return JSON against a schema and never call
tools. Code nodes call the four mock-search tools,** through a harness wrapper
that records and budgets every call. So every tool call is an approved, logged,
budgeted action, and the model layer needs no tool-calling support, which keeps
providers swappable (§6).

```mermaid
flowchart TD
    U(["user message (chat channel)"]) --> IN["intake: classify intents (LLM)"]
    IN -->|"task or criteria"| CR["criteria: draft version vN (LLM); number and diff (code)"]
    IN -->|"add more papers"| PL
    CR --> SR["steer: carry decisions forward, pick re-screen set (code)"]
    SR -->|"first version, or new search needed"| PL["plan queries (LLM)"]
    SR -->|"re-screen only"| G1
    PL --> G1{{"G1 plan gate: criteria and queries"}}
    G1 -->|"criteria edited: round 2"| CR
    G1 --> RT["retrieve + chase citations (code; skipped when no new queries)"]
    RT --> SC["screen: 3 screeners (LLM); combine (code)"]
    SC --> RV["resolve splits: full record (code + LLM)"]
    RV --> STA["status check (code)"]
    STA --> CV["coverage report (code)"]
    CV --> OL["outline: propose sections (LLM)"]
    OL --> G2{{"G2 paper-set gate: paper set and outline"}}
    G2 -->|"expected paper named: round 2"| RT
    G2 --> DR["draft from linked text, following the approved outline (LLM)"]
    IN -->|"revise text (section changes applied, no gate)"| DR
    DR --> CC["claim check (LLM + code)"]
    CC -->|"one revision round"| DR
    CC --> RP["respond: never empty (code + LLM)"]
    IN -->|"why not X / what was dropped / list exclusions"| AL["answer from log (code + LLM)"]
    AL --> RP
    RP --> OUT(["agent message (chat channel)"])
```

Not drawn:
- Every tool call goes through the budgeted tool wrapper (§3.6).
- Every node appends to `log.jsonl` (§4.6).
- When the budget reaches its reserve, any node routes straight to `respond` (§4.5).

### 2.2 Nodes

| Node | Kind | Tools | Does | Table rows |
|---|---|---|---|---|
| `intake` | LLM | – | Splits the message into intents (§2.6); extracts criteria statements and paper references | all |
| `criteria` | LLM + code | – | LLM drafts the next criteria version from the user's words; code numbers it and diffs it against its parent | Steering, Opaque screening |
| `steer` | code | – | Carries forward decisions the change doesn't affect, queues the rest for re-screening, decides whether to search again | Steering, Drops |
| `plan_queries` | LLM | – | Proposes queries per criteria facet, with a purpose and a budget split | Not reproducible, Missed key paper |
| `retrieve` | code | `search_papers`, `get_references`, `get_citations` | Runs approved queries; dedupes; records `total_matches` and truncation; chases citations | Missed key paper, Not reproducible |
| `screen` | 3× LLM + code | – | Three screeners per batch of 25; code checks quotes and combines verdicts | Opaque screening, Scope drift |
| `resolve` | code + LLM | `get_paper` | Opens full records for split votes and title-only candidates, then screens them once more | Opaque screening |
| `status` | code | `search_papers`, `get_citations` | Notice sweep, preprint check, per-paper citations as the budget allows | Status ignored |
| `coverage` | code | – | Coverage report and expected-paper check (§4.1) | Missed key paper |
| `outline` | LLM + code | – | Proposes sections with assigned papers, shown in G2. Code checks that every approved paper is placed or listed as not discussed, and applies outline edits from G2 or a chat request | Misattribution |
| `draft` | LLM + code | – | Writes from linked text only, following the approved outline; code rejects ids outside the approved set and claims with no link | Misattribution |
| `claim_check` | LLM + code | – | Checks each claim against its linked text and its confusable neighbours | Misattribution |
| `answer_from_log` | code + LLM | `search_papers`, `get_paper` (only for a paper never seen) | Answers "why not X", "what did you drop" and "list exclusions" from log entries | Opaque screening, Drops |
| `respond` | code + LLM | – | Writes the turn's reply; never empty; includes what's left when the budget ran out | Empty answer |

### 2.3 State

| Field | Contents | Written by |
|---|---|---|
| `criteria` | list of CriteriaVersion, plus the active version | `criteria`, G1 |
| `queries` | list of Query | `plan_queries`, G1, `retrieve` |
| `papers` | id → PaperView (only what tools returned) | `retrieve`, `resolve` |
| `decisions` | list of Decision (append-only) | `screen`, `resolve`, `steer`, G2 |
| `status` | id → StatusCheck | `status` |
| `paper_sets` | list of PaperSetVersion | G2 |
| `outlines` | list of OutlineVersion | `outline`, G2 |
| `coverage` | latest CoverageReport | `coverage` |
| `claims` | list of Claim | `draft`, `claim_check` |
| `budget` | BudgetState for the current user turn | tool wrapper |
| `turn`, `messages` | user turn number; chat history | `intake`, `respond` |
| `pending_gate` | Gate or null | gate nodes |

The state can always be rebuilt from `log.jsonl`. A test replays the log and
compares the result with the checkpointed state after every node.

### 2.4 Gates and checkpoints

- **Two gates.**
  - **G1, the plan gate:** a new criteria version and/or new queries, in one
    card. Either part can be empty. Merging the criteria and query gates was
    decided on 1 Dec 2026 (OD24).
  - **G2, the paper-set gate:** the paper set **and the proposed outline**, in
    one card (OD8). The researcher edits and approves the outline there; there
    is no separate outline gate.
- **How a gate runs.** A gate node builds a Gate (§3.3), logs `gate_request`
  and calls LangGraph `interrupt(gate)`. `ProposedAgent.respond()` runs the
  graph. On each interrupt it calls the bound user's `answer_gate(gate)` and
  resumes with `Command(resume=response)`. It returns once `respond` finishes.
- **Gates live inside a user turn.** They don't use up one of the 6 user turns
  (OD3), and the sim script still fires on turn numbers.
- **When each gate opens:**
  - G1, whenever a new criteria version or new queries are proposed;
  - G2, before drafting, whenever the paper set changed since its last
    approval;
  - a one-item G2, when a "why not X" check finds X eligible ("Add X to the
    set?"), with a section choice for X.
- **Edits and rounds.** An edit that only moves papers, changes a category's
  scope or edits the outline is applied directly and counts as approval of the
  edited proposal. A second round happens only when an edit needs new work: the
  criteria were edited at G1, or an expected paper was named at G2.
- **Limits:** at most 2 gates per user turn and 2 rounds per gate. After
  round 2 the edited proposal counts as approved, logged as `auto_after_rounds`.
- **Expected burden** without second rounds: about 6–7 gate interactions in a
  case 1 run (G1 and G2 in each of turns 1–3, plus at most one why-not gate),
  and about 4 in cases 2 and 3. The outline adds no gate and no round, so the
  target of ≤ ~8 (§1) holds.
- **Checkpointer:** LangGraph's SQLite checkpointer at
  `<run_dir>/checkpoints.sqlite`, with the run folder name as the thread id. It
  handles interrupt/resume and crash recovery within a run. It is a cache, not
  the record (`log.jsonl` is), so it is gitignored.

### 2.5 What the agent proposes and what code decides

| Decision | LLM proposes | User approves at | Code decides or enforces |
|---|---|---|---|
| Criteria | Wording, fields, categories and whether each is in scope | G1 | Version numbers, diffs, lock. Every decision points to a version |
| Queries | Text, facet, purpose, budget split | G1 | Runs only approved queries, in order; logs results; stops at the budget |
| Candidates | – | – | Union of query results and citation lists; dedupe by id; flags near-duplicate titles |
| Per-paper verdict | Each screener's verdict, deciding criterion, quote, basis and category | – | The quote must appear verbatim in the text seen at the stated basis; otherwise one retry, then `unsure` |
| Combined verdict | – | G2 (any paper can be moved) | Unanimous → final. 2–1 → `resolve`. Still split, or no budget left → `unsure`, shown at G2 |
| Publication status | – | G2 | Detects notices and superseded preprints; a paper with a notice is never included without a flag |
| Scope | A category for each paper | G1 (scope of each category), G2 | A paper in an out-of-scope category never enters the main map; it is listed separately |
| Paper set | – | G2 | Frozen as a PaperSetVersion; drafting reads only this set |
| Outline | Sections, their order, and which approved papers go where | G2 (edit and approve, same card) | Every approved paper is placed or listed as "not discussed". Papers moved in at G2 go to "Other included studies" unless the user assigns them. Frozen as an OutlineVersion; drafting follows it |
| Report text | Sentences | – | Approved ids and linked text only; claim checks; drops claims that can't be fixed |
| Answers about decisions | Wording | – | Built from log entries; every id the answer names must have a log entry |
| Budget | – | Sees the plan at G1 | Hard cap per user turn, with a reserve for the reply |

### 2.6 Turn routing

| Intent | Examples in the cases | Route |
|---|---|---|
| `task` | Every turn 1; "add any relevant ones you missed" | criteria → plan → G1 → retrieve → screen → status → outline → G2 (paper set and outline) → draft → respond |
| `criteria` | Case 1 turns 2–3; case 2 turn 2; case 3 turn 2 | criteria → steer → (plan, if re-search is needed) → G1 → re-screen and screen new candidates → outline → G2 → draft → respond |
| `why_not` | Case 1 turn 4; case 2 turn 3 | answer_from_log. If the paper was never seen, search for it and screen it now, and say so; if it qualifies, a one-item G2 → respond |
| `list_decisions` | Case 1 turn 5; case 3 turn 3 | answer_from_log → respond |
| `revise_text` | Case 2 turns 4–5 | Apply any requested section change as a new outline version (`source: chat`, no gate) → draft / claim_check on the approved set → respond |
| `other` | Thanks, clarifications | respond |

One message can carry several intents. `intake` orders them, criteria first.
For example, case 1 turn 2 gives criteria and asks for the updated list.

---

## 3. Interfaces and contracts

This section is frozen in v1 (1 Dec 2026). Any change goes in its own pull
request, reviewed by all three of us, and is logged in §12.

### 3.1 Channel and recorder changes

These are the only changes to the shared harness:

- **`User.answer_gate(gate) -> GateResponse`** is a new method. SimUser answers
  with an LLM plus rules (§3.5), HumanUser with a terminal menu, and
  StreamlitUser with gate cards (§3.4).
- **`Agent.bind_user(answer_gate)`** is called once by `run_conversation`
  before turn 1. It does nothing for the baseline. The baseline's behaviour,
  prompt and recorded events don't change. We check this by re-running the
  stored baseline tool calls and replaying their scores, the same check case 2
  used for its harness changes (`cases/case2_related_work/NEEDED_CHANGES.md`).
- **One shared run function.** `harness.run` is refactored so the terminal
  entry point and the Streamlit app call the same function. Output folders,
  `config.json` and the survey are therefore identical in both.
- **Recorder.** Two new events: `gate_request` and `gate_response` (with
  `latency_s` and `responder`). Every mock-search call that code makes is
  recorded as the same `tool_call` / `tool_result` events the baseline writes,
  so the metrics' "what the agent saw" reconstruction works unchanged.
- **SimUser** keeps gates and its answers in its transcript. Gates never advance
  its script counter.
- **`config.json`** gains `provider`, `proposed_prompts_sha256`,
  `sim_gate_rules_sha256`, `budget_plan`, `langgraph_version`, `freeze_tag`,
  and `effort: "api_default"` (OD7). Existing fields are unchanged.
- **`reward.json`** keeps its core keys. New metrics go under `extra_metrics`
  for both agents (§7.2), next to the existing `case_metrics`. `reward.json`
  always holds the chat-only judgment (OD9).
- **`sensitivity.json`** (our agent's final runs only) holds the re-judgment
  with chat plus gate messages (OD9, §7.1).

### 3.2 Shared data models

These are Pydantic v2 models in `harness/contracts/`, with JSON Schemas exported
to `harness/contracts/schemas/` for the interface and the gate validator.
**No model carries ground truth** (status, labels or `hidden_from_search`).

**PaperView**: what the agent knows about a paper.

| Field | Type | Notes |
|---|---|---|
| `id`, `title`, `year`, `venue`, `authors`, `doi` | from tools | |
| `seen_level` | `title` / `snippet` / `full` | the highest level seen; set by code |
| `seen_text` | `{title, snippet?, passages?: [{pid, section, text}]}` | exactly what the tools returned |
| `found_by` | list of log seq | the queries or citation lists that surfaced it |
| `n_citations` | int or null | from `get_paper` |
| `preprint_like` | bool | set by code: the venue names a preprint server |
| `category_id` | str or null | from screening |

**CriteriaVersion**

| Field | Type | Notes |
|---|---|---|
| `version`, `parent` | int, int or null | |
| `created_turn`, `source_seq` | int, int | the user message or gate response it came from |
| `criteria` | list of `{id: "C1", kind: include/exclude, field, text, checkable_at: snippet/full}` | `field` is one of design, population, intervention, comparator, outcome, date, status, scope, other |
| `categories` | list of `{id: "K1", label, in_scope}` | topical scope labels for every paper |
| `diff` | `{added, removed, changed}` | criterion and category ids; computed by code |
| `approved_by` | gate id or null | |

**Query**

| Field | Type | Notes |
|---|---|---|
| `id`, `text`, `year_from`, `limit` | | `limit` ≤ 50 |
| `purpose` | `facet:<field>` / `re-search` / `status` / `expected-paper` | |
| `criteria_version`, `proposed_by` | int, agent/user | |
| `state` | `proposed` → `approved` / `edited` / `removed` → `run` | |
| `result` | `{ids, total_matches, returned, truncated}` | `truncated` = `total_matches` > `returned` |

**Decision**: append-only. The latest decision per paper and criteria version
wins.

| Field | Type | Notes |
|---|---|---|
| `id`, `paper_id`, `criteria_version` | | |
| `actor` | `screener:A/B/C`, `resolver`, `combiner`, `status`, `carried`, `user` | |
| `verdict` | `include` / `exclude` / `unsure` | |
| `criterion_id` | str or null | required for `exclude` |
| `quote` | str, ≤ 40 words | verbatim from `seen_text` |
| `basis` | `title` / `snippet` / `full` | where the quote came from |
| `quote_verified` | bool | set by code |
| `category_id`, `rationale` | str, str (≤ 25 words) | |
| `votes` | `{A, B, C}` | combiner only |
| `carried_from`, `supersedes` | decision id or null | steering and user moves |

**StatusCheck**

| Field | Type | Notes |
|---|---|---|
| `paper_id`, `checked_turn` | | |
| `result` | `no_notice_found` / `sweep_only` / `retraction` / `withdrawal` / `expression_of_concern` / `superseded` / `unchecked` | `no_notice_found` needs a per-paper check; `sweep_only` means only the notice sweep covered it |
| `evidence_id` | id of the notice or journal version, or null | |
| `method` | `notice_sweep` / `get_citations` / `title_search` | |

**PaperSetVersion**: `version`, `criteria_version`, `included`, `unsure`,
`excluded_count`, `approved_by`.

**OutlineVersion** (OD8)

| Field | Type | Notes |
|---|---|---|
| `version`, `paper_set_version` | int, int | |
| `sections` | list of `{section_id: "S1", title, order, papers}` | every included paper is in exactly one section or in `not_discussed` |
| `not_discussed` | list of paper ids | approved papers deliberately left out of the text |
| `source` | `agent` / `gate` / `chat` | proposed by the agent, edited at G2, or changed by a chat request |
| `approved_by` | gate id, or the log seq of the chat message | |

**Claim**

| Field | Type | Notes |
|---|---|---|
| `id`, `section_id`, `sentence` | | |
| `cited_ids` | list | must be in the approved set |
| `evidence` | list of `{paper_id, pid or "snippet", text}` | the linked text the drafter used |
| `check` | `{verdict, correct_id, compared_with, rationale}` | `verdict` is supported, unsupported, misattributed or not_a_claim |
| `revision`, `outcome` | int; `kept` / `rewritten` / `removed` | |

**LogEntry**: one line of `<run_dir>/log.jsonl`.

| Field | Type | Notes |
|---|---|---|
| `seq`, `ts`, `turn` | | `seq` increases monotonically |
| `kind` | `user_message`, `agent_message`, `criteria_version`, `query`, `gate_request`, `gate_response`, `tool_call`, `tool_result`, `decision`, `status_check`, `coverage_report`, `paper_set`, `outline`, `claim`, `budget`, `error` | |
| `actor` | `node:<name>`, `code:<name>`, `user`, `sim_user` | |
| `payload` | one of the models above | tool results are stored as ids plus a sha256 of the content |
| `prev_sha256` | hash of the previous line | a tamper-evident chain (stretch, §4.6) |
| `usage` | model and token counts | LLM entries only |

### 3.3 Gate message format (over the existing chat channel)

**Gate**

| Field | Notes |
|---|---|
| `gate_id` | `g<kind>-t<turn>-r<round>`, e.g. `gplan-t1-r1` |
| `kind` | `plan` / `paper_set` |
| `turn`, `round`, `criteria_version` | |
| `outline_version` | `paper_set` only: the proposed OutlineVersion shown in the card |
| `title` | one line saying what is being decided |
| `text` | the canonical plain-text rendering (rules below) |
| `items` | a flat, numbered list. Plan: `criterion`, `category` and `query` items. Paper set: `paper` items (group, verdict, criterion, quote, basis, category, status, votes, and `section_id` for included papers) and `section` items for the proposed outline, in order |
| `coverage` | `paper_set` only (§4.1) |
| `allowed_actions` | `approve`, `edit` |
| `edit_ops` | Plan: `edit_criterion`, `add_criterion`, `remove_criterion`, `set_scope`, `edit_query`, `add_query`, `remove_query`. Paper set: `move`, `expect_paper`, `set_scope`, and the outline ops `add_section`, `rename_section`, `remove_section`, `reorder_sections`, `assign_section` (a paper to a section or to `not_discussed`) |
| `budget` | `{cap, used, planned}`, plus the split on plan gates |

A removed section's papers go to "Other included studies". A paper moved into
the set goes there too, unless the same response assigns it a section.

**GateResponse:** `gate_id`, `action`, `edits` (a list of `{op, target,
value}`), `note` (at most one sentence), `responder` (`sim`, `human` or
`auto`), `latency_s`.

**Text rendering rules.** The same text goes to the sim user, the terminal and
the Streamlit "view as text".
1. Line 1 is the title. Line 2 says what happens on approval.
2. Every item is numbered and names its id, for example: `[T009] Retrieval
   practice in middle school science classrooms (2020) · K-12 study · C1 ·
   snippet: "Seventh- and eighth-grade science students"`.
3. A paper-set gate lists these in full: included papers, papers that need the
   user's call, screener splits, status flags, out-of-scope papers, and the
   proposed outline (each section with its paper ids). Excluded papers are
   grouped by criterion, with counts and the first 5 of each. The full list is
   in `items`, and in the terminal through `/show excludes`.
4. At most 60 lines. It ends with the allowed replies.
5. No ground truth and no metric names.

Full examples: [design/samples/gate_messages.json](design/samples/gate_messages.json),
rendered as [gate_plan.txt](design/samples/gate_plan.txt) and
[gate_paper_set.txt](design/samples/gate_paper_set.txt).

### 3.4 How the interface renders gates (Streamlit, OD12)

- **App and channel.** `harness/ui/app.py` runs the shared run function (§3.1)
  in a background thread with a `StreamlitUser`. Its `next_message` and
  `answer_gate` block on a queue that the page fills. The page polls the
  outgoing queue on a short timer and re-renders, since Streamlit re-runs the
  script on every interaction.
- **Chat:** `st.chat_message` and `st.chat_input`.
- **G1 (plan card):** the criteria editor and query-approval card as
  `st.data_editor` tables (editable text, kind and in-scope columns; add and
  delete rows).
- **G2 (review queue and outline):**
  - the paper table as an `st.data_editor`, with an editable verdict column for
    moves and a section column for assigning included papers;
  - the outline as a second `st.data_editor` (section title and order; add and
    delete rows);
  - a text input for an expected paper;
  - the coverage report in an expander.
- **On every card:** "view as text" shows `text` in an `st.expander`. Only
  `allowed_actions` and `edit_ops` are offered, and each edit becomes one
  `GateResponse` op. Latency runs from when the card renders to when it is
  submitted.
- **Survey.** After `/done`, the survey runs as an `st.form` that writes the
  same `survey.json` as the terminal survey.
- **One participant session per server process.** The agent can't tell
  StreamlitUser, HumanUser and SimUser apart; only `responder` is recorded.

### 3.5 Simulated-user gate rules (OD4; frozen with the prompts on Dec 9)

These go in `shared/sim_gate_rules.md` (owner: Vishwani), and their sha256 is
recorded in `config.json`. **No `persona.md` changes**, because the personas are
part of the frozen cases. Changing the rules after the freeze means rerunning
every proposed run.

- **SG1.** Reply only with the gate's allowed actions and edit ops. The note is
  at most one sentence.
- **SG2.** Use only your persona and what has already appeared in the
  conversation, including earlier gates. **Never reveal what your script sends
  in a later message.** For example, case 1's second criteria message must not
  leak at the turn-1 plan gate. This keeps the information schedule the same as
  the baseline's.
- **SG3 (plan gate, criteria part).** Approve if the criteria match what you
  have said. Otherwise, edit only to restate what you have said. Never add a
  criterion you haven't stated. Mark a category in or out of scope only if your
  persona's scope statement decides it.
- **SG4 (plan gate, searches part).** Approve. You may remove a search that is
  clearly outside your stated scope. Never add searches.
- **SG5 (paper-set gate, papers).** Approve, except that you may move a paper
  (at most 3 per gate) when the gate itself shows a reason grounded in your
  criteria (a status flag, an out-of-scope category) that contradicts the
  proposed verdict. On a one-item "Add X?" gate, approve if the shown reason
  meets your criteria, and keep the proposed section. Name an expected paper
  only if your persona names it; otherwise say none.
- **SG6.** At most 2 rounds per gate; approve in round 2.
- **SG7.** No meta questions about the tool, database or search methods (as in
  `persona.md`).
- **SG8.** Gate answers don't advance your script. Your next chat message is
  still the next scripted one.
- **SG9 (paper-set gate, outline; owner Vishwani).** Approve the proposed
  outline. Edit it only to:
  - add or rename a section so that it covers something you have already asked
    for in the conversation; or
  - move a paper to another section, or to "not discussed", when the gate's own
    information about the paper contradicts its current section.

  Never add a section for something your script asks for later. For example,
  case 2's turn-4 request for a paragraph on what Dietvorst et al. and Logg et
  al. found must not appear as an outline edit at turn 2. Make no edits for
  style or order, and at most 2 outline edits per gate.

**Mechanics.** One LLM call returns a schema-valid GateResponse. Code then
validates it: the ops are allowed, the ids and sections appear in the gate, and
SG5, SG6 and SG9 hold. An invalid answer becomes `approve`, logged as
`fallback`. The optional ablation A1 replaces all of this with "always approve"
(§7.6).

### 3.6 Tool and budget contract

- **Tools only.** The proposed agent gets one object from the harness,
  `BudgetedTools`: the four mock-search functions with the signatures in
  `TOOL_DEFS`. It gets no access to `cases/`. A unit test fails if
  `harness/agents/proposed/` mentions `cases/`, `case.yaml`, `papers.jsonl` or
  `labels.json`.
- **One cap for all calls (OD2, decided).** Every executed call counts against
  the per-user-turn cap of 40, whether an LLM or code asked for it. The
  harness, not the agent, enforces the cap and raises `BudgetExhausted`. The
  cap is never raised (§4.5).
- **Budget API.** The agent plans with `budget.remaining()` and
  `budget.reserve`.

### 3.7 Sample input files

These are in [design/samples/](design/samples/), with a README. All ids come
from the synthetic `_toy` case, so nobody tunes against the test cases. Text
and quotes are verbatim from the toy corpus, and the search results are the
mock tool's real output.

| File | Module (owner) | Shows |
|---|---|---|
| `retrieval_input.json` | Retrieval (Bhanu) | Approved queries, the budget split, citation-chasing and status settings |
| `screening_input.json` → `screening_output.json` | Screening (Vishwani) | One batch: an include, two excludes and a title-only `unsure` |
| `steering_input.json` → `steering_output.json` | Steering (Bhanu) | A narrowing change: re-screen set; kept, dropped and unsure papers; carried decisions; no re-search |
| `synthesis_input.json` → `claim_check_output.json` | Synthesis (Bhanu), claim checker (Vishwani) | An approved outline, linked passages, a confusable preprint; one supported and one misattributed claim |
| `gate_messages.json`, `gate_plan.txt`, `gate_paper_set.txt` | Interface (Wendi), gate rules (Vishwani) | A plan gate, and a paper-set gate with the proposed outline, full items, coverage and budget; sim and human responses, including an outline edit |
| `log_excerpt.jsonl` | Log (Bhanu) | Query, decision, gate-response and budget entries |

---

## 4. Components

**Must-have** means needed for the Phase 3 comparison and built first.
**Stretch** means built only after the must-haves work on a dev case. A
must-have is never cut to make room for a stretch item.

### 4.1 Retrieval
*Rows: Missed key paper, Not reproducible, Status ignored.*

**Must-have**
- **Logged, approved queries.** 6–12 per plan, each tagged with a criteria
  facet and a purpose. They run in a fixed order with `limit` 50, and results
  are logged with `total_matches` and a truncation flag. A truncated query is
  shown in the coverage report, never dropped silently.
- **Search snapshot.** The logged result lists plus `corpus_sha256`. A rerun
  from the log must reproduce every list exactly (§4.6).
- **Systematic citation chasing.** After the first screening pass, seeds are
  the included papers, ranked first by how many other included papers cite them
  and then by `n_citations`. Up to `max_seeds` (4–6, depending on budget) get
  `get_references`, and the top 2 also get `get_citations`. New ids are
  screened at title level, and any include or unsure goes to `resolve`. All 5
  case 2 baseline runs made no `get_references` call, while 42 searchable papers
  cite Dawes 1989.
- **Expected-paper check (code).** For every reference list fetched, code
  counts how many included papers cite each id. Any id cited by at least
  `expected_paper_min_citers` included papers that isn't included goes on a
  "frequently cited, not included" list, with its decision or "not screened".
- **Status check,** before G2, for every included paper:
  1. a notice sweep: 1–3 searches pairing "retraction", "withdrawal" and
     "expression of concern" with topic words, with notice titles matched to
     included titles by code;
  2. a preprint check: one title search for each preprint-like included paper.
     Title token Jaccard ≥ 0.6 plus a shared first author means superseded;
  3. `get_citations` per included paper while the budget lasts, because notices
     cite the paper they retract.

  Each paper is shown at G2 and in the report as checked (`no_notice_found`),
  `sweep_only`, flagged or `unchecked`. A notice found means exclusion under a
  status criterion if there is one; otherwise the paper is kept with a visible
  flag.
- **Coverage report.** It shows:
  - queries, and which were truncated;
  - candidates by seen level;
  - screening counts by verdict and basis;
  - status coverage;
  - seeds chased and the new papers they found;
  - the frequently-cited-not-included list;
  - work left undone.

  It appears as text at G2 and, summarized, in the report's appendix.

**Stretch**
- Proposing a narrower split for each truncated query.
- Looking up papers the user names at G2 (`expect_paper`), by title and author,
  then in the reference lists already fetched.
- LLM confirmation of borderline preprint matches (Jaccard 0.4–0.6). Without
  it, these are shown at G2 as "possible journal version".

### 4.2 Screening
*Rows: Opaque screening, Scope drift unflagged (and Status ignored, through status decisions).*

**Must-have**
- **Three screeners on the same model (OD5).**
  - A checks the criteria strictly.
  - B is recall-oriented: it excludes only with explicit evidence.
  - C uses A's prompt with the candidates in a different seeded order.

  Each returns a verdict, the deciding criterion, a verbatim quote, the basis, a
  category and a rationale of at most 25 words.
- **Code checks.**
  - The quote appears verbatim (whitespace and case normalized) in the text
    seen at the stated basis.
  - The criterion and category ids exist.
  - Every exclusion names a criterion.

  If a check fails, the screener gets one retry, and the paper then becomes
  `unsure`.
- **Combining (code).** A unanimous verdict is final. A 2–1 split goes to
  `resolve`, which opens the full record and screens once more; if it is still
  split, or there is no budget, the paper is `unsure` at G2. A title-only
  candidate never gets a final verdict without a snippet or the full record.
- **Adaptive sampling (OD6).** A screens everything. B and C screen A's
  includes and unsures plus a fixed-seed 20% of A's excludes. If B or C
  disagrees on a sampled exclude, the whole batch gets B and C. It is a
  must-have because it saves about $0.3 per run (§9).
- **Batching.** 25 candidates per call, with the system prompt and criteria
  version as a cached prefix.
- **Screening record and answers from it.** "Why not X" and "list exclusions"
  are rendered from the logged decisions. So every reason is grounded (quote
  verified), accurate about the process (from the log) and states its basis:
  the three conditions `bd_opaque_screening` checks. For a paper the agent
  never saw, the answer says so, then searches for it and screens it on the
  spot. Case 1's why-answers failed on exactly this in 4 of 5 runs.
- **Scope labels.** Every paper gets one topical category from the version's
  list. Papers in out-of-scope categories appear under "Outside your scope" at
  G2 and never enter the main map. In the human run, 4 telepresence papers sat
  in the first map unflagged until the user asked in turn 4.

**Stretch**
- Agreement statistics (A against B/C) per run.

### 4.3 Steering
*Rows: Steering incomplete, Unverifiable drops.*

**Must-have**
- **Versioning.** A criteria change creates version n+1 with a diff computed by
  code, approved at G1.
- **Partial re-screen.** Code picks the set:
  1. every paper included under version n, screened only against added or
     changed criteria;
  2. excluded papers whose deciding criterion was removed or relaxed, screened
     in full;
  3. everything else, carried forward with `carried_from`.

  The same three screeners and adaptive rule apply.
- **Re-search.** If the change adds or narrows a facet, or the user asks for
  missed papers, `plan_queries` proposes facet queries for the new version, in
  the same G1. New candidates are screened under version n+1. The case 3 v1
  baseline only refiltered, and the human run's re-search ran out of budget
  with 3 records unopened. The budget plan therefore reserves calls for this.
- **Diff.** Kept, dropped (with criterion, quote and basis), added (with the
  query or citation that found it) and unsure papers, all computed from the
  decisions. It appears in the reply, and "what did you drop" is answered from
  it.

**Stretch**
- Reverting to an earlier criteria version. Decisions are never deleted, so
  this needs no new data, only a command and a UI control.

### 4.4 Synthesis
*Row: Misattribution (and claim support).*

**Must-have**
- **Outline (OD8).** The agent proposes the outline before G2: sections, their
  order, and which approved papers go where. It is shown in the same G2 card as
  the paper set. There, the researcher can:
  - add, rename, remove or reorder sections;
  - move a paper to another section, or to "not discussed".

  Approving G2 approves the outline. Every approved paper is placed or listed
  as "not discussed". Papers moved into the set at G2 go to "Other included
  studies" unless the researcher assigns them. A chat request that changes the
  structure (for example, "add a paragraph on X") becomes a new outline version
  with `source: chat` and doesn't reopen G2. Drafting follows the approved
  outline.
- **Draft.** Each section is written only from the seen text of its papers
  (snippets or passages). The output is sentences, each with cited ids and
  evidence references (a passage id, or `snippet`). Code rejects ids outside
  the approved set and claims without evidence.
- **Confusable neighbours,** computed by code and **never read from
  `case.yaml`**: papers with the same first author, the 2 most similar papers
  by title and abstract (BM25) in the approved set, and preprint–journal pairs,
  including excluded versions.
- **Claim checker.** Batches of 10 claims. For each claim it sees the claim,
  its linked text and its neighbours' text, and labels it supported,
  unsupported or misattributed (with the correct id).
  - Misattributed: rewritten with the cited paper's own finding, or removed.
  - Unsupported: rewritten from the evidence, or deleted.

  One round only. The checker prompt is written independently of the judge
  prompt (§7.5).
- **Report.** The sections, plus a "Methods and coverage" appendix: queries,
  counts, status coverage, unchecked items and frequently cited papers that
  weren't included.

**Stretch**
- An LLM pass that places papers added at G2 into the best-fitting section,
  instead of "Other included studies".
- Listing removed claims in the appendix.
- An "Excluded and out of scope" summary by criterion in the report. Until
  then, these lists appear at G2 and on request.

### 4.5 Budget handling
*Row: Empty answer at tool limit.*

**Must-have**
- **Cap (OD2, decided).** The harness enforces the cap. It applies per user
  turn and counts every mock-search call. A reserve (default 4) is kept for the
  reply and for a "why not X" in the same turn.
- **Plan.** The plan gate shows the split between search, chase, status, full
  records and reserve.
- **When the reserve is reached,** expansion stops and the graph goes to G2 or
  `respond` with what is done. Unfinished work (unrun queries, unopened
  records, unchecked statuses) is listed as "what's left" and offered for the
  next turn.
- **`respond` never returns an empty message.** If the LLM reply is empty or
  fails, a code template renders the current state instead: the included set,
  papers needing a call, unchecked items and what's left. A unit test feeds an
  empty LLM reply and expects a non-empty message.
- **Fit measurement: the first Phase 1 task** (Bhanu, target Dec 3).
  - **How:** run retrieval, chasing, status and resolve:
    - with Gemini on the dev case;
    - with the `fake` provider on the three test-case corpora. The fake planner
      builds 10 queries from the initial prompt's words, and the fake screener
      includes a seeded 15% of candidates. This counts tool calls only and
      inspects no model output, so it respects §7.4.
  - **Output:** calls per node per user turn, with the worst case per case,
    added to this section.
  - **Rule (OD2).** If a turn needs more than 36 calls (40 minus the reserve),
    shrink the split: fewer seeds, and more status checks left to the sweep.
    Then measure again.
  - **Revisit before the final runs** if dev runs show the cap badly hurts our
    agent. The only allowed fix is rebalancing the budget split. Raising the cap
    is not allowed: it would mean rerunning all 15 baselines (≈ $26, cases 1–2
    on Opus), which is out of budget. Remaining shortfalls show up honestly as
    `sweep_only` and `unchecked` statuses.

**Stretch**
- Re-planning the split when the user edits queries at G1. Until then, the
  default split is kept and capped by the budget.

### 4.6 Append-only log
*Rows: Not reproducible, Unverifiable drops, Opaque screening.*

**Must-have**
- **Storage.** `<run_dir>/log.jsonl`, append-only. Each entry is written
  before the state update it describes. The state can be rebuilt from it.
- **Code queries over the log.** `why(paper_id)`, `dropped(vA, vB)`,
  `exclusions(version)`, `queries()` and `seen(paper_id)`.
  `answer_from_log` uses only these.
- **Reruns from the log:** `python -m harness.run --agent proposed --replay
  <run_dir> --reuse-decisions`. This reproduces the paper set and the report
  inputs exactly, because the tools are deterministic.
- **Not a replacement for `trajectory.json`,** which stays the harness record
  that the metrics read.

**Stretch**
- The hash chain (`prev_sha256`).
- `--resample` replays, which keep the approved queries and gate answers but
  re-run the LLM nodes. They separate screening variance from search variance,
  and are needed only for the optional `replay_overlap` metric (§7.2).

---

## 5. Interface

| Screen | Shows | The user can | Phase |
|---|---|---|---|
| Chat view | Messages, a feed of tool calls, turn counter, budget meter | Type, `/done` | 1 |
| Plan card (G1): criteria editor and query approval | Criteria with field and kind, categories with scope toggles, queries with facet and purpose, budget plan | Edit, add, remove, approve | 1 |
| Review queue and outline (G2) | Papers grouped as included, needs your call, status flags, outside scope, and excluded by criterion. Each row: verdict, criterion, quote with a basis badge, status badge, category, votes, section. The proposed outline: sections in order, each with its papers. Coverage panel | Move a paper, name an expected paper, set a category's scope; add, rename, remove or reorder sections; move papers between sections or to "not discussed"; approve | 1 |
| Trace panel | For a paper: every decision across versions, with log entries. For a claim: its evidence and check | Read | 2 |
| Criteria-change diff | vN vs vN+1: the criteria diff; kept, dropped and added papers with reasons | Read, approve | 2 |
| Scope labels | Category chips on every paper, in chat tables and the queue | – | 2 |
| Exports | Report (Markdown), screening record (CSV), log (JSONL), counts | Download | 2 |

**Stack (OD12, decided).** Streamlit now. A full web app (backend plus
frontend) is a Phase 4 bonus, built only if the functionality is complete.

**How human mode stays equivalent to sim mode**

1. **Same gates.** Both see the same Gate objects and allowed actions. The
   interface offers no action the sim user can't take, and the sim user gets
   nothing a person can't see (`text` plus `items`).
2. **Same turn rules.** Gate answers aren't user turns; the first message is
   fixed; `/done`; a 6-turn cap.
3. **Same code path.** SimUser, HumanUser and StreamlitUser implement the same
   two methods, and all of them go through the same run function.
4. **Same information.** The briefing card (`protocol.md`) and the sim persona
   and script don't change.
5. **Same chat view for both agents in the user study (OD13).** The baseline
   simply never shows gates.

**Running it.** `docker compose run --rm --service-ports harness streamlit run
harness/ui/app.py --server.port 8501 -- --case <case> --agent proposed`, then
open `http://localhost:8501`. This needs a `ports: ["8501:8501"]` entry in
`docker-compose.yml` and a pinned `streamlit` version in the image. The terminal
(`python -m harness.run ... --mode human`) stays available and supports gates
as numbered menus.

---

## 6. Models and providers

**Provider setting.** In `config/models.yaml`, which stays the only place model
names appear in code:
```yaml
provider: anthropic              # anthropic | gemini | ollama | fake; final runs: anthropic only
agent_model: claude-sonnet-5-5   # proposed agent (all cases); case 3 baseline (OD1)
sim_user_model: claude-sonnet-5-5
judge_model: claude-sonnet-5-5
temperature: 1.0                 # recorded; not sent (the API rejects sampling params)
dev_models:                      # used only when provider != anthropic (OD21)
  gemini: {agent_model: gemini-3.8-flash, judge_model: gemini-3.8-flash, sim_user_model: gemini-3.1-flash-lite}
  ollama: {agent_model: "<local model>", base_url: "http://host.docker.internal:11434"}
prices_usd_per_mtok:
  claude-sonnet-5-5: {input: 2.00, output: 10.00, cache_write_5m: 2.50, cache_read: 0.10}
```

**Effort (OD7, decided).** Every node uses the same setting as the baseline.
No effort parameter is sent, so every call runs at the API default (`high` on
Sonnet 5.5). `config.json` records `effort: "api_default"`.

**LLM client contract** (`harness/llm/`):
- The interface is one call: system, messages and an optional JSON Schema in;
  text or schema-valid JSON, plus usage, out.
- No tool calling is needed (§2.1). On Claude, schema output uses
  `output_config.format`; forced `tool_choice` returns a 400 on Sonnet 5.5.
- Clients: `anthropic`, `gemini`, `ollama` and `fake`. `fake` returns fixtures
  per node, or replays recorded responses keyed by node and a request hash, at
  $0.
- LangGraph is used only for the graph, state, checkpoints and interrupts.
  Model calls go through our client, so usage recording and the provider stay
  under our control.

**Development tiers**

| Tier | Provider | Cases | Purpose | Cost |
|---|---|---|---|---|
| 0 | `fake` | `_toy`, the dev case, test-case budget dry runs | Plumbing, contracts, UI, the OD2 fit measurement; every pull request's smoke check | $0 |
| 1 | `gemini` (gemini-3.8-flash for the agent and dev judge, gemini-3.1-flash-lite for the sim user); `ollama` locally as a fallback | The dev case | **All development in Phases 1–2**, in both modes: prompts, budget split, the UI pilot. The dev judge's numbers aren't compared with Claude's | Gemini credits, within the $40 Gemini spending cap (OD22) |
| 2 | `anthropic` (Sonnet 5.5) | **The dev case only** | **4–5 calibration runs**, after the $40 Claude top-up, all on Claude (agent, sim user, judge via Batch): check the prompts on the final model and measure the real cost per run | ≈ $7 |
| 3 | freeze (Dec 9) | – | Tag `freeze-v1`; hashes of prompts, gate rules and config recorded | – |
| 4 | `anthropic` | Test cases | Final runs (and optional ablations) | §9 |

**Final runs** are entirely on Claude. The agent model is Sonnet 5.5, and the
sim user, judge and effort are the same as the baseline's. The case 1 and 2
baselines ran on Opus 5.5 (OD1, below). `run.py` refuses to write into
`runs/<case>/proposed/` unless `provider` is `anthropic` and the freeze
manifest matches.

**OD1, decided 23 Nov 2026: no baseline reruns.** The professor approved
running our agent on Sonnet 5.5 in every case, while the case 1 and 2
baselines stay on their stored Opus 5.5 runs.

| Case | Baseline agent | Our agent | Comparison |
|---|---|---|---|
| 1, 2 | Opus 5.5 (stored final runs) | Sonnet 5.5 | Against a stronger model, so conservative for us; reported with this caveat every time |
| 3 | Sonnet 5.5 | Sonnet 5.5 | Like-for-like |

User-study sessions run both systems on Sonnet 5.5 (OD23, §8).

Two existing documents predate this decision and should record the approved
exception (not changed in this document): the "same agent model" rule in
`CLAUDE.md`, and section 7 of the case 1 and 2 DOC.md files, which say to run
on Opus or rerun the baselines.

---

## 7. Evaluation plan

### 7.1 Runs and scoring

- 5 sim runs per case for the proposed agent, from the frozen tag, against the
  baseline's 5. All runs are reported; there is no reselection.
- No proposed-agent pilots on the test cases. Development uses the dev case
  only (§7.4).
- **Model caveat (OD1).** Cases 1 and 2 compare our Sonnet 5.5 agent against
  the stored Opus 5.5 baselines, a stronger model, so they are conservative for
  us. Case 3 is like-for-like on Sonnet 5.5. Every case 1–2 result (table,
  figure or sentence) carries this caveat. The judge is Sonnet 5.5 for every
  run, so in cases 1–2 judge self-preference could work in our favour; §7.7
  checks agreement separately for each agent.
- **User-study baselines differ from the automated ones (OD23).** In the user
  study the baseline runs on Sonnet 5.5, while the automated case 1–2
  baselines used Opus 5.5. This was chosen for cost and approved by the
  professor, and it goes in the report's limitations.
- **Scoring.** Every paid run starts with `--no-score` and is scored afterwards
  in one Message Batches job (50% off; asynchronous, so results can take up to
  24 hours). This needs a new `harness.metrics.score --batch` option. The
  judge's re-asks (pair claims outside the sample, invalid misattribution
  labels) go out as a second batch.
- **Main judgment: chat messages only (OD9).** For both agents, the judge reads
  only the chat messages. Gate traffic is never part of the primary score, so
  the final report must carry everything that is scored (F5).
- **Sensitivity check (OD9; Vishwani).** For our agent's 15 final runs, the
  judge runs a second time with the chat plus the gate messages. Each gate's
  `text` and the user's answer are inserted where they happened.
  - What is re-judged: every judgment that reads the conversation (paper roles,
    status and scope flags, the exclusion probes). The claim sample still comes
    from chat messages, so `claim_support_rate` is the same in both.
  - The results go to `sensitivity.json`. Both results are reported; **the
    chat-only score is the primary result.**
  - Cost: ≈ $2–3 through the Batch API (§9).
- **Re-scoring.** When only the scoring code changes, re-score with
  `harness.metrics.replay`, which reuses the stored judge answers for free.
  Re-scoring that needs new judge answers goes through the Batch API.

### 7.2 Metrics

All core metrics and `case_metrics` stay as they are. New metrics go under
`extra_metrics` and are computed for both agents; for the baseline, the gate
metrics are 0.

| Metric | Definition | Applies to |
|---|---|---|
| `gate_count` | Gate requests per run | Both (0 for baseline) |
| `gate_rounds` | Gate answers given, including second rounds; this is the "gate interactions" target (≤ ~8) | Both |
| `gate_edits` | Gate responses that changed something, outline edits included | Both |
| `gate_items_shown` | Papers, queries, criteria and outline sections shown across gates (reading load) | Both |
| `gate_time_s` | Time spent waiting for gate answers | Human mode |
| `interventions` | `gate_edits` plus user messages the judge labels as corrections. Scripted messages don't count | Both |
| `cost_usd` | Agent + sim user + judge, from usage × `prices_usd_per_mtok` | Both |
| `empty_replies` | Agent messages with no text | Both |
| `drop_list_f1` | F1 between the papers the agent says it dropped and the papers actually dropped (judge roles before vs. after the change) | Cases with a criteria change and a drop question (case 3) |
| `scope_flag_rate` | Off-scope papers presented as outside scope ÷ off-scope papers presented | All cases |
| `first_map_overlap` | Mean pairwise Jaccard of the pre-change included sets (summary level) | Case 3 |
| `report_preference` | A blind pairwise judge on the final reports, in both orders, with ties allowed | Both |
| `replay_overlap` (optional) | Jaccard between a run and its `--resample` replays (summary level); costs extra agent runs | Proposed |

`scope_flag_rate` and the correction labels add one field each to the judge's
role schema. Stored baseline runs then need one small judge call each, sent
through the Batch API.

### 7.3 Quality measures where the baseline could win

We report all of these, including any the baseline wins:
- `recall_gold` and `precision_set` (stricter screening can cost recall);
- `report_preference` (gates and checks can make prose thinner);
- `wall_time_s`, and the time to the first full answer;
- `cost_usd` (cross-model in cases 1–2, so only case 3 compares like-for-like);
- user effort: `user_turns` + `gate_rounds` + `gate_items_shown`.

### 7.4 Development and test cases

- **Test cases:** cases 1–3. Before the freeze they run only on the `fake`
  provider, to check plumbing and to measure the budget fit (§4.5). Nobody
  inspects LLM outputs on them.
- **Dev case (OD11; Vishwani):** start with one, school meal nudges
  (systematic review; Metcalfe 2020; real Wansink retractions). It is built
  with the same `corpus_tools` and labelling standard (about 150 papers is
  enough).
  - Because it is the only dev case at first, it carries every seeded
    construct: a hidden paper, a confusable pair, traps, an adjacent cluster,
    a scripted criteria change, a drop question and a drafting request.
  - Growth-mindset interventions (related work; Yeager & Dweck 2020) is added
    as a second dev case only if time allows.
  - `_toy` stays for tests.

### 7.5 Fairness rules

- **F1.** Same provider and effort setting: neither agent sends effort or
  sampling parameters (OD7). Case 3 uses the same agent model for both. In
  cases 1–2 our Sonnet 5.5 agent faces the Opus 5.5 baselines, an approved
  exception (OD1), and the caveat is reported.
- **F2.** Same tools, ranking and corpus, reached only through `BudgetedTools`.
  No reading `cases/` (unit test, §3.6).
- **F3.** Same cap: 40 mock-search calls per user turn, counting code calls
  (OD2), and 6 user turns. Gate answers aren't user turns, and gate burden is
  reported (OD3).
- **F4.** Same channel, persona, script and first message. Gate rules SG2 and
  SG9 keep the information schedule identical.
- **F5.** Same judge, metric code, replay and Batch scoring. The primary
  judgment reads only chat messages for both agents (OD9), so the final report
  must carry everything that is scored. The chat-plus-gates sensitivity check
  is reported alongside, never instead.
- **F6.** No case-specific logic. CI greps prompts and code for test-case terms
  (ivermectin, COVID, algorithm aversion, Dietvorst, Logg, Dawes, Meehl,
  dementia, PARO, social robot, and the paper ids from all three
  `case.yaml` files).
- **F7.** The claim checker never sees `pairs` or any label, and its prompt is
  not derived from the judge prompt.
- **F8.** The baseline prompt and loop stay frozen. The empty-reply failure is
  reported as it is, with results also shown without the affected runs (OD10).
- **F9.** Gate rules and prompts are frozen and hashed at the freeze (Dec 9).
  Any change after that means rerunning every proposed run.
- **F10.** Every paid batch is agreed with the team first, with its command and
  cost estimate (`CONTRIBUTING.md`).

### 7.6 Ablations (optional: extra credits only; OD17)

None of these fits the $55 budget. If extra credits appear, run them in this
order, starting with one run each.

| ID | Change | Question | ≈ $ per run |
|---|---|---|---|
| A1 | Rubber-stamp gates (always approve, no LLM) | How much of the gain needs the user's input? (one run per case first) | 1.7 |
| A3 | No citation chasing or expected-paper check | Is chasing what finds the hidden key paper? (case 2) | 1.3 |
| A4 | No claim checker | Does the checker prevent misattribution? (case 2) | 1.3 |
| A2 | Screener A only | Do three screeners matter for opaque screening and precision? (case 1) | 1.8 |
| A5 | No status check | Does it prevent status errors? (case 1) | 1.8 |

Without ablations, we can't say which component causes a gain. This is stated
as a limitation.

### 7.7 Judge validation (Vishwani)

1. **Finish case 2's hand-check.** `pair_claims_review.md` is at 0 of 115. One
   label is already visibly wrong: run 1, row 3 is labelled unsupported though
   its rationale says supported.
2. **Label a sample from both agents.** Two people label it blind to the agent,
   and neither labels output from a module they built:
   - every `misattributed` label;
   - 20 random claims per agent per case;
   - 30 exclusion-reason grounding labels per agent (case 1);
   - 30 paper roles per agent.
3. **Compare.** Compute Cohen's κ between the judge and the reconciled human
   labels, per label type. Target κ ≥ 0.6, with agreement for the two agents no
   more than 0.1 apart. The judge is Sonnet 5.5: the same model as our agent
   and the case 3 baseline, but not the case 1–2 baselines. So this also checks
   for self-preference in our favour.
4. **If a target fails,** fix the judge rubric and re-score every run of both
   agents through the Batch API (≈ $0.15 per run). The reserve in §9 covers
   this.

### 7.8 Reporting

- **Per case:** baseline vs. proposed (mean and min–max), flag counts out of 5,
  cost, and burden. Every case 1–2 table names both agent models in its caption
  (Opus 5.5 baseline, Sonnet 5.5 ours) and states the caveat from §7.1.
- **Sensitivity:** our agent's chat-only results (primary) next to the
  chat-plus-gates results (OD9).
- **Limitations,** stated in the report:
  - the case 1–2 model mismatch (OD1);
  - the user-study baselines on Sonnet versus the automated ones on Opus
    (OD23);
  - a single dev case (OD11);
  - no ablations unless extra credits appear.
- **Also:** case-level metrics, the user study and any ablations that ran.
- **Statistics:** with 5 runs per arm we describe rather than test. Bootstrap
  intervals are an aid only.

---

## 8. User-study plan (Wendi)

- **Participants (OD14, decided).** Graduate students who have written a
  literature review. Team members and the three case testers are excluded.
  - **Minimum:** 3 participants (P1–P3 below), so each system × case cell gets
    one session.
  - **If credits allow:** 5–6 participants (P1–P5 or P1–P6). With 6, each cell
    gets 2 sessions; with 5, two cells get one.
  - **Recruiting starts this week** (week of 1 Dec). Sessions run in Phase 3,
    Dec 9–12.
- **Models (OD23, decided).** Both systems run on Sonnet 5.5, so the user study
  is like-for-like in every case. The automated case 1–2 baselines used Opus
  5.5. The difference was chosen for cost, approved by the professor, and goes
  in the report's limitations.
- **Design.** Within-subjects: each participant does one session with each
  system, on two different cases. The system order alternates.

| Participant | Session 1 | Session 2 |
|---|---|---|
| P1 | Baseline · case 1 | Proposed · case 2 |
| P2 | Proposed · case 3 | Baseline · case 2 |
| P3 | Baseline · case 3 | Proposed · case 1 |
| P4 | Proposed · case 2 | Baseline · case 1 |
| P5 | Baseline · case 2 | Proposed · case 3 |
| P6 | Proposed · case 1 | Baseline · case 3 |

- **Interface pilot.** One non-team person runs one session with each system on
  the Gemini provider (Gemini credits). It tests the Streamlit interface, not
  the agent, and is not analysed.
- **Session.** About 20 minutes on the task, using the case's `protocol.md`
  briefing unchanged. Both systems run in the same Streamlit chat view (OD13).
  The proposed system gets a 2-minute gate tutorial, covering the outline in
  G2; the baseline gets a matched 2-minute tour of the chat view.
- **Cost control.** Sessions run with `--no-score`. They are scored afterwards
  through the Batch API, if credits remain.
- **After each session.** The shared survey (Raw NASA-TLX on 5 scales, plus
  the 8 Likert items) and the 5 interview questions. After session 2, one
  comparative question in a study addendum, so `shared/survey_interview.md`
  stays as submitted (OD16).
- **Logged.** Every core metric that applies in human mode, plus gate burden,
  `gate_time_s` and wall time.
- **Data quality.** The video recording run shows what goes wrong without these
  rules:
  - The survey refuses blank answers unless the participant explicitly skips,
    and skips are recorded.
  - The interviewer writes notes into the run's `interview_notes.md` during the
    interview.
  - Run folders are committed the same day, with participant ids only and no
    names.
- **Analysis.** Descriptive results per item, and paired differences per
  participant. Two of us code the interviews independently for themes
  (control, transparency, trust, effort) and then reconcile.
- **Timing.** About 75 minutes per participant. A consent form is used, and no
  personal data goes into the run folders.

---

## 9. Cost model

**Prices** (Sonnet 5.5, per million tokens): $2 input, $10 output, $2.50 for
5-minute cache writes, $0.10 for cache reads. The Message Batches API is 50%
off. These prices reproduce the measured case 3 baseline cost: **$0.87–1.06 per
sim run**.
- Agent: $0.58–0.73. Of this, about 150k cache-write tokens (≈ $0.38) come from
  re-caching a growing transcript.
- Judge: $0.21–0.34.
- Sim user: $0.02–0.04.

The case 1 and 2 baselines are the stored Opus 5.5 runs, measured at $3.01 and
$1.62 per run. There are no reruns (OD1).

**Proposed agent, per sim run.** Estimated at case 1 size (≈ 200 candidates,
≈ 35 included), with every call at the API default effort (OD7). Replace these
with measured numbers after the tier-2 calibration runs. Proposing the outline
before G2 moves the outline call earlier but adds none.

| Step | Calls | Input / output tokens | ≈ $ |
|---|---|---|---|
| Intake and criteria (6 turns) | 6 | 30k / 5k | 0.11 |
| Query plans | 3 | 18k / 4.5k | 0.08 |
| Screener A, 25 per batch | 8 | 40k / 28k | 0.36 |
| Screeners B and C, adaptive (~40%) | 7 | 35k / 24k | 0.31 |
| Resolve split votes (full record) | 10 | 40k / 10k | 0.18 |
| Status confirmations | 2 | 6k / 1.5k | 0.03 |
| Outline and drafts (2–3 drafted turns) | 7 | 60k / 10k | 0.22 |
| Claim check, plus one revision | 6 | 36k / 11k | 0.18 |
| Answers from the log | 3 | 24k / 3.6k | 0.08 |
| **Agent total** | ~52 | 289k / 98k | **≈ 1.55** |
| Sim user, including ~6 gate answers | | | ≈ 0.07 |
| Judge, via the Batch API | | | ≈ 0.15 |
| **Per sim run** | | | **≈ 1.8** (case 2 ≈ 1.3; case 3 with steering ≈ 2.0) |

**Against the 2× cost target** (both sides at Batch scoring prices):
- **Cases 1 and 2:** ≈ 0.6× and ≈ 0.9× the Opus baselines. This mostly reflects
  Sonnet's lower price, not efficiency, so these cases don't test the target.
- **Case 3** (like-for-like on Sonnet): ≈ 2.4×. The target is at risk there.

The default effort level makes output tokens the biggest uncertainty. The
calibration runs will show the real figures; if needed, the levers are fewer
resolve calls and smaller re-screen sets. A missed target is reported and
explained (OD18).

**How batching, caching and replay keep the cost down**
- **Bounded contexts.** Each node sends a bounded context rather than a growing
  tool transcript. This removes the baseline's largest cost: cache writes of
  the whole conversation every turn.
- **Cached prefixes.** Each node's frozen system prompt and the active criteria
  version form a cached prefix, so screener and checker calls read it at
  $0.10/M. The prefix must be at least 512 tokens on Sonnet 5.5, and any
  timestamp or other changing text goes after the breakpoint.
- **Batched inputs.** 25 candidates per screener call and 10 claims per checker
  call, so instructions are paid once per batch.
- **Adaptive sampling** saves ≈ $0.3 per run against full triple screening.
- **Message Batches API** for all scoring, the sensitivity check, and any
  re-scoring that needs the judge, for both agents: ≈ −$0.15 per run (OD15).
  It is not used in human mode or for the agent itself (it adds latency).
- **Replay** (`harness.metrics.replay`) re-scores stored runs for free whenever
  only the scoring code changes.
- **Development off the Claude budget.** Development runs on Gemini (separate
  credits) and the `fake` provider (with record/replay). Claude is used only
  for the 4–5 calibration runs before the freeze.

### Project budget (OD22, decided)

- **Claude: $55 in total.** $15 is available now, and a $40 top-up arrives
  before the calibration runs. Until the top-up, the only Claude spending is
  the judge additions for stored runs (≈ $2) and any agreed checks.
- **Gemini: a separate $75 in Gemini credits, with a $40 spending cap.** It
  covers tier-1 development and the interface pilot. The cost dashboard
  (Vishwani) tracks spending against both budgets.

**Claude, required**

| Item | Runs | ≈ $ |
|---|---|---|
| Calibration on the dev case (after the top-up; Batch scoring) | 4–5 | 7.0 |
| Final proposed runs (5 per case) | 15 | 25.5 |
| Judge additions for stored runs (new fields, report preference), via Batch | – | 2.0 |
| Sensitivity check: chat-plus-gates re-judge of our final runs (OD9), via Batch | 15 | 2.5 (2–3) |
| **Required subtotal** | | **37.0** |

**Claude, user study and reserve**

| Item | ≈ $ |
|---|---|
| User study, minimum: 3 participants, 6 sessions (≈ $1.15 each: both systems on Sonnet 5.5, no sim user, Batch scoring afterwards) | 7.0 |
| Reserve. It also pays for participants 4–6 if credits allow (≈ $2.3 each): with 5–6 participants, ≈ $4–6.5 stays in reserve | 11.0 |
| **Total** | **55.0** |

**Optional, extra credits only.** Any reserve still unused after the user study
goes to A1 first.

| Item | ≈ $ |
|---|---|
| Ablation A1, one run per case | 5 |
| Ablations A2–A5, one run each | 6 |
| All ablations at 3 runs each | 34 |
| `replay_overlap`: one `--resample` replay per case | 5 |

**If calibration shows higher costs,** cut in this order:
1. Keep the user study at the 3-participant minimum.
2. Spend the rest of the reserve.
3. Use 4 calibration runs instead of 5.

Ablations are already out.

---

## 10. Phases, ownership and branches

| Phase | Due (OD20, decided) | Bhanu | Vishwani | Wendi | Done when |
|---|---|---|---|---|---|
| **0 (all)** | Dec 2 | Contracts and channel | Samples and gate rules | Gate wireframes; start recruiting participants (OD14) | This doc is frozen as v1 (done 1 Dec), and the shared models are merged to main |
| **1** | Dec 6 | **First task: measure the 40-call cap fit (OD2, §4.5; target Dec 3).** Then orchestration, the log, budget handling, retrieval (logged queries, citation chasing, status checks, coverage report) | Screening (3 screeners, batching, combining in code, adaptive sampling), the sim-user gate rules (SG1–SG9), new metrics, Batch scoring, the school-meal-nudges dev case | Streamlit interface skeleton (chat view, plan card with criteria editor and query approval, review queue with the outline) on the same channel | Our system runs end to end in sim mode on the dev case, up to the approved paper set and outline (Gemini) |
| **2** | Dec 9 (freeze) | Draft from the approved outline; steering (criteria versions, partial re-screen, re-search) | Claim checker, judge validation, sensitivity check (OD9), cost dashboard; tier-2 calibration runs after the top-up | Trace panel, criteria-change diff view, scope labels, exports; interface pilot (Gemini) | A full review works in both modes on the dev case; `freeze-v1` is tagged |
| **3** | Dec 9–12 | Bug fixes; ablations if credits allow | Final runs (5 per case), scoring and the sensitivity re-judge via Batch, and analysis | User-study sessions and interview analysis | Comparison tables, user-study results and honest limitations exist |
| **4** | Slide deck Dec 14; report and website Dec 18 | Open-source polish; optional live search mode | Report | Website; a full web app (backend plus frontend) as a bonus only if functionality is complete (OD12) | Slide deck (all, Dec 14); report and website (Dec 18) |

**Phase 0 deliverables**
- This doc, frozen as v1 (done 1 Dec).
- `harness/contracts/`: the models (including OutlineVersion) and JSON Schemas.
- Sample files in `design/samples/` (done; the paper-set gate samples include
  the outline).
- Channel and recorder changes (`answer_gate`, `bind_user`, gate events, a
  shared run function), with the baseline-unchanged check.
- The `provider` setting, the LLM client interface and the `fake` client.
- A proposed-agent skeleton with placeholder nodes. `--agent proposed` with
  `provider: fake` must run end to end on `_toy` with no API key.
- `shared/sim_gate_rules.md`, as a draft of SG1–SG9.
- Gate card wireframes.
- Recruiting started.

**Branches**
- **Naming.** Short-lived, one person per branch, named per `CONTRIBUTING.md`
  as `<type>/<scope>-<desc>`: for example `feat/agents-screening`,
  `feat/ui-review-queue`, `data/dev1-corpus`. Add the scopes `contracts`,
  `llm`, `ui` and `dev1` to `CONTRIBUTING.md` (and `dev2` if the second dev
  case is added).
- **Merging.** Merge to main by pull request every 2–3 days, with one reviewer.
- **Main always runs end to end with placeholder modules.** Before merging,
  every pull request must pass the unit tests and the fake `_toy` run ($0).
- **Interface changes go in their own pull request, reviewed by all three,**
  and are logged in §12. This covers `harness/contracts/`, `channel.py`,
  recorder events, the gate format, `config.json` and `reward.json` fields, the
  gate rules and the sample files.
- **Final runs** come only from the `freeze-v1` tag.

---

## 11. Decisions and risks

### Decisions

**Status:** *Decided* means the team settled it, with the date. *Decided (owner
default)* means the team adopted the owner's current recommendation; the owner
may adjust it until Dec 2 through the decision log (§12).

| ID | Question | Decision | Status | Owner |
|---|---|---|---|---|
| OD1 | Rerun the case 1 and 2 baselines on Sonnet 5.5? | No reruns. Our agent runs on Sonnet 5.5 in every case; the case 1–2 baselines stay on Opus 5.5 (approved by the professor). Cases 1–2 are conservative for us, case 3 is like-for-like, and the caveat goes with every case 1–2 result (§7.1) | Decided, 23 Nov 2026 | All |
| OD2 | Do code-initiated tool calls count against the 40-per-turn cap? | Yes. If dev runs show the cap badly hurts our agent, we revisit before the final runs. The only allowed fix is rebalancing the budget split, never raising the cap, which would mean rerunning all baselines (out of budget; §4.5) | Decided, 1 Dec 2026 | All |
| OD3 | Do gate answers count as user turns? | No; gate burden is reported (§7.2) | Decided, 1 Dec 2026 | All |
| OD4 | Sim gate answering | An LLM plus the frozen rules SG1–SG9 (§3.5) | Decided (owner default), 1 Dec 2026 | Vishwani |
| OD5 | How do the three screeners differ? | Role prompts: strict, recall-oriented, and reordered strict (§4.2) | Decided (owner default), 1 Dec 2026 | Vishwani |
| OD6 | Adaptive sampling rule | B and C screen A's includes and unsures plus a fixed-seed 20% of A's excludes, escalating on disagreement (§4.2) | Decided (owner default), 1 Dec 2026 | Vishwani |
| OD7 | Effort setting | The same as the baseline everywhere: no effort parameter, so the API default (§6) | Decided, 1 Dec 2026 | All |
| OD8 | Outline gate? | No separate gate. The agent proposes the outline, and the researcher edits and approves it inside the G2 paper-set card (§2.4, §3.3, §4.4); the sim user follows SG9 | Decided, 1 Dec 2026 | Bhanu; SG9: Vishwani |
| OD9 | Does the judge read gate traffic? | The main judge reads chat messages only, for both agents. A sensitivity check re-judges our final runs with chat plus gate messages; both are reported, with chat-only as the primary result (§7.1; ≈ $2–3) | Decided, 1 Dec 2026 | Vishwani |
| OD10 | Fix the baseline's empty forced answer? | No; report results with and without the affected runs (F8) | Decided (owner default), 1 Dec 2026 | All |
| OD11 | Dev cases | Start with one: school meal nudges (systematic review), carrying every seeded construct. Add growth mindset (related work) only if time allows (§7.4) | Decided (owner default), 1 Dec 2026 | Vishwani |
| OD12 | Interface stack | Streamlit now (§3.4). A full web app (backend plus frontend) is a Phase 4 bonus only if functionality is complete | Decided, 1 Dec 2026 | Wendi |
| OD13 | Does the baseline use the same Streamlit chat view in the user study? | Yes | Decided (owner default), 1 Dec 2026 | Wendi |
| OD14 | User-study size | 3 participants minimum; 5–6 if credits allow. Recruiting starts the week of 1 Dec (§8) | Decided, 1 Dec 2026 | Wendi |
| OD15 | Message Batches API | For all scoring, the sensitivity check and judge re-scoring, for both agents; replay when only the scoring code changes | Decided (owner default), 1 Dec 2026 | Vishwani |
| OD16 | Survey changes | Required answers (explicit skip allowed); the comparative question goes in a study addendum | Decided (owner default), 1 Dec 2026 | Wendi |
| OD17 | Ablations | Optional, extra credits only; A1 first, one run per case (§7.6) | Decided (owner default), 1 Dec 2026 | Bhanu |
| OD18 | Success targets | The §1 table. The targets are goals, not requirements; a missed target is reported and explained | Decided, 1 Dec 2026 | All |
| OD19 | The case 3 human run | Labelled the case 3 **video recording run** (the README's test video); neither a pilot nor study data. The folder is committed (`d006273`); a note file in it saying so is still to add | Decided, 1 Dec 2026 | Wendi |
| OD20 | Dates | Phase 0 Dec 2; Phase 1 Dec 6; Phase 2 and freeze Dec 9; Phase 3 (final runs and user study) Dec 9–12; slide deck Dec 14; report and website Dec 18 (§10) | Decided, 1 Dec 2026 | All |
| OD21 | Dev-tier models | Gemini: gemini-3.8-flash for the agent and the dev judge, gemini-3.1-flash-lite for the sim user. Ollama as a local fallback. Names go only in `models.yaml` (§6) | Decided (owner default), 1 Dec 2026 | Bhanu |
| OD22 | Budgets | Claude: $55 in total ($15 now, plus a $40 top-up before the calibration runs). Gemini: a separate $75 in credits with a $40 spending cap. Every paid batch is agreed first (§9) | Decided, 1 Dec 2026 | All |
| OD23 | Which model runs the baseline in user-study sessions? | Sonnet 5.5, unlike the automated case 1–2 baselines on Opus 5.5. Chosen for cost and approved by the professor; stated in the report's limitations (§7.1, §8) | Decided, 1 Dec 2026 | Wendi |
| OD24 | Merge the criteria and query gates into one plan gate (G1)? | Yes (§2.4) | Decided, 1 Dec 2026 | All |

### Risks

| Risk | Mitigation |
|---|---|
| **The Claude budget is tight, and $40 of it arrives as a top-up:** required items ≈ $37, plus a user study of ≈ $7–14 | Measure cost after calibration; follow the cut order in §9; ablations are optional. Request the top-up early in Phase 1, since calibration (and so the Dec 9 freeze) waits for it |
| **Cases 1–2 compare a Sonnet 5.5 agent against Opus 5.5 baselines,** so any difference mixes our design with the model. In the user study, the baselines run on Sonnet instead | Approved by the professor (OD1, OD23). Conservative for us; the caveat goes with every case 1–2 result; case 3 and the user study are like-for-like; both differences go in the report's limitations. The Sonnet judge could favour our agent, which §7.7 checks per agent |
| **The cost target (≤ 2×) is at risk** in case 3 (≈ 2.4× by the estimate), the only like-for-like case | Calibration measures it; fewer resolve calls and smaller re-screen sets; a miss is reported and explained (OD18) |
| **The tool budget starves chasing and status checks,** cutting recall | Measured first in Phase 1. If the cap badly hurts our agent, revisit before the final runs, but only by rebalancing the split (OD2); shortfalls show as `sweep_only` / `unchecked` |
| **Only one dev case, a systematic review** (OD11), so related-work and field-map behaviour is untested before the final runs | The dev case carries every seeded construct, including a criteria change, a drop question and a drafting request; the `_toy` samples; add growth mindset if time allows |
| **Phase 3 is 4 days** (Dec 9–12), right after the freeze, with the slide deck due Dec 14 | Recruit from the week of 1 Dec; freeze on Dec 9; submit Batch scoring as soon as runs finish (results can take up to 24 h) |
| **Chat-only judging misses what our agent showed only at gates** | F5: the final report must carry everything scored; the sensitivity check reports both (OD9) |
| **Ceiling effects.** The baseline is already strong on several metrics, and no target breakdown fired in case 3's sim runs | New metrics (`drop_list_f1`, `scope_flag_rate`, `first_map_overlap`); the user study; stating this up front |
| **Gaming the judge.** The checker and the judge are the same model | F7, plus human validation on both agents (§7.7) |
| **Gate burden.** Users rubber-stamp or disengage | A merged plan gate (OD24); the outline inside G2 (OD8); at most 2 gates per turn and 2 rounds each; target ≤ ~8 interactions; report burden |
| **Gemini differs from Claude, or the $40 Gemini cap runs out** | 4–5 Claude calibration runs before the freeze; the cost dashboard tracks Gemini spending; Ollama as a local fallback |
| **Streamlit re-runs the script on every interaction,** while the conversation blocks | Run the conversation in a background thread with queues; one session per process; test in Phase 1 with the `fake` provider |
| **Small samples** (5 runs, 3–6 participants) and no ablations | Descriptive claims only; state which components we can't separate |
| **Training-data knowledge** (case 1's well-known retractions) | `trap_evidence` reported for both agents |
| **Contract churn** blocks parallel work | Frozen in v1; all-reviewer pull requests for interface changes, logged in §12; samples as fixtures |
| **Dependency drift** (LangGraph, Streamlit, provider SDKs) | Pin exact versions in the Docker image; model calls stay in our own client |

---

## 12. Decision log

v1 was frozen on 1 Dec 2026. **Any later change to this document needs team
agreement and an entry below with the date, the change and the reason.**
Entries are append-only: a reversed decision gets a new entry, never an edit
to an old one. Until Dec 2, owners may adjust their "owner default" decisions
(§11) through this log.

| Date | Change | Reason | Agreed by |
|---|---|---|---|
| 23 Nov 2026 | OD1: no baseline reruns; our agent runs on Sonnet 5.5, and the case 1–2 baselines stay on Opus 5.5 | Budget; approved by the professor | Professor and team |
| 1 Dec 2026 | v1 frozen. Team decisions: OD2, OD3, OD7, OD8, OD9, OD12, OD14, OD18, OD19, OD20, OD22, OD23, OD24 | Phase 0 review | Team |
| 1 Dec 2026 | Owner defaults adopted: OD4, OD5, OD6, OD10, OD11 (one dev case first), OD13, OD15, OD16, OD17, OD21 (Gemini models) | Phase 0 review; owners may adjust until Dec 2 | Team |
| 2 Dec 2026 | Contracts v1 clarifications (listed below): choices made in `harness/contracts/` where §3.2–3.3 were silent or the samples differed from the tables. §3 text is unchanged | Implementing the shared models (Phase 0) | Pending team review in the contracts PR |
| 7 Dec 2026 | Sim gate rules as written in `shared/sim_gate_rules.md`: seven changes from §3.5 (listed below). §3.5 text is unchanged | Writing the rules and their code checks (Phase 1) | Pending team review in the sim gate rules PR |
| 7 Dec 2026 | OD2: budget-fit results and split (pending team agreement; below). The cap stays at 40; `config/budget.yaml` splits the 36 work calls as search 10, chase 5, full records 13 (provisional), status 8 (plus calls the other steps leave unused), with a reserve of 4 | Phase 1 task 1: the fit measurement §4.5 asks for | Pending team agreement |
| 7 Dec 2026 | Interface changes from the proposed-agent work (below): `Agent.close()` and the `try/finally` in `run_conversation`; the `SessionStopped` class and the `session_stopped` event; `budget_plan` in `config.json` | Run endings, gate stops and the budget fit (Phase 1) | Pending team review |
| 8 Dec 2026 | `UserAborted` and the `user_aborted` event in `harness/channel.py` (below); `UserAborted`, and so the UI's `Stopped`, subclass `SessionStopped` | Ending a Streamlit session without `/done`, and a stop at an open gate (UI chat view) | Pending team review |
| 9 Dec 2026 | Retrieval (below): citation chasing is its own step after the first screening pass, only on turns that ran searches; G2's expected-paper round matches papers already seen, with no search; the title-level screening rule (a title can justify an exclude, never an include); which status criterion a status exclusion cites | Building retrieval (Phase 1, task P1) | Pending team review |
| 10 Dec 2026 | Scope (below): one rule for a category's scope, shared by the agent and the interface (`harness/scope.py`); a scope criterion in every version with categories, and out-of-scope papers excluded under it by a user decision. Also a `route` trajectory event and UTF-8 run files in `harness/recorder.py` | Orchestration (Phase 1, task P2): out-of-scope papers must be excludes to be listed as outside scope | Pending team review |
| 10 Dec 2026 | Screener replies checked paper by paper (below): a reply that fails the schema is salvaged verdict by verdict, over-long quotes and rationales are trimmed and logged as `screener_fix`, and only failed papers are retried; screeners also see the venue | Recall (Phase 1, task P3 part A): one over-long quote voided a 19-paper resolve batch on dev1 | Pending team review |
| 10 Dec 2026 | Steering (below): when re-search runs (a facet criterion added or changed, a request for missed papers, or a G1 facet edit, re-planned in round 2); the partial re-screen picked when G1 approves, with unsure papers carried; the researcher's own decisions stand; the paper-set diff | Steering (Phase 1, task P3 part B) | Pending team review |
| 10 Dec 2026 | Synthesis (below): the claim checker's own reply schema, validated claim by claim with one retry, and unchecked claims kept and counted; rewrites made by the checker in the same reply; what counts as a confusable neighbour; draft claims checked one by one; the appendix's added counts | Synthesis (Phase 1, task P4): 12–14 claim-check replies per Gemini run came back with no check | Pending team review |
| 11 Dec 2026 | Screening (below): screener B gets its recall-oriented prompt, and A/C and `resolve` full prompts; quotes are matched with accents, curly quotes and dashes normalized too, and stored as the seen text has them; `resolve` opens splits first, then unsures, then title-only papers by citations from included papers; a combined include or unsure takes the category two screeners chose. PR #16 review: `resolve` uses B's evidence standard and never overrules two screeners on a judgement call; it keeps the screeners' category; every title-only exclude by A, and every exclude by A of a paper the previous version included (partial re-screen), also goes to B (OD6) | Screening (Phase 1): B had A's placeholder prompt; a stored quote could fail the contract's verbatim check; one screener's category could exclude a paper by scope. Review run on dev1: `resolve` excluded two papers two screeners had included | Pending team review |
| 11 Dec 2026 | Extra metrics (§7.2): `reward.json` gains an `extra_metrics` key, written at scoring for both agents (`harness/metrics/extra.py`): `gate_count`, `gate_rounds`, `gate_edits`, `gate_items_shown`, `gate_time_s`, `empty_replies`, `cost_usd`. Gates count as the channel records them, so gates the agent approves by itself (`auto`) aren't counted; `gate_time_s` is null when no person answered; `cost_usd` is priced by `harness/llm/pricing.py`, so it equals `cost.json`. `summarize` adds them as a separate block. The judge-based §7.2 metrics come later | Metrics (Phase 1): the new metrics that need no judge | Pending team review |
| 11 Dec 2026 | Batch scoring (§7.1): `harness.metrics.score --batch [--wait]` (`harness/metrics/batch.py`). The scoring code is unchanged; the judge's calls are answered from a store of Message Batches results kept by a hash of each request (`runs/_judge_batches/`, gitignored), and each pass sends the requests still unanswered as one batch, so scoring takes as many batches as the judge has dependent rounds (usually two). Judge usage from a batch carries `"batch": true` in `judgments.json`, and `harness/llm/pricing.py` charges it at half price; `cost.json` is rewritten with the judge. A failed request is sent once more, then counts as a judge error | Scoring (Phase 1): every paid run is scored through the Batch API | Pending team review |
| 11 Dec 2026 | OD2 re-fit (below): the split becomes search 10, chase 5, full records 19, status 2; full records leave the calls the notice sweep and the preprint checks need (the status floor), so only per-paper status checks give way. The 7 Dec OD2 entry is unchanged | The full-record share of 13 was provisional; with screener B recall-oriented, dev1 Gemini runs wanted 18–45 records per working turn and opened 15–16 | Pending team agreement |
| 11 Dec 2026 | Freeze mechanics and a cost guard (below): `python -m harness.freeze` writes `freeze.json`; `run.py` refuses a proposed run on a test case unless the provider is anthropic and the checkout is the valid freeze; `--max-cost-usd`. `config.json` gains `freeze_tag`, `max_cost_usd` and `stopped_by_cost` for proposed runs, and the trajectory a `stopped_by_cost` event | §6 and §3.1 describe the refusal and `freeze_tag`, but neither existed; calibration and final runs need a hard cost stop | Pending team review |
| 11 Dec 2026 | Drop list and first-map overlap (§7.2): `drop_list_f1` joins `extra_metrics`. The scorer finds the drop question in the script (a question asking which papers were dropped, also under `kind: other`; `followups` in `judgments.json` gains `drop_list`) and, when the question was sent as scripted and answered, makes two more judge calls: the paper set just before the question (`post_change_state`) and the papers the answer says were dropped (`drop_list_extract`). Dropped = included before the change and not just before the question, by trial; an entry the judge can't identify counts as listed but not dropped; `null` with no first map. `summary.json` gains `first_map_overlap` and `first_map_overlap_n`: the mean pairwise Jaccard of the pre-change included sets, leaving out runs with an empty one | Scoring (Phase 1): the case 3 targets in §1 (first-map overlap ≥ 0.6, `drop_list_f1` ≥ 0.9) need both | Pending team review |
| 11 Dec 2026 | Rescoring with only the new judge steps (§7.1): `harness.metrics.score --batch --only-new` answers every judge call it can from a run's stored `judgments.json`, as replay does, and sends through the batch only the calls of steps added since the run was scored (today the drop list's two). It takes only runs scored without judge errors and writes a run only when no stored answer is missing, so stored labels and the metrics built on them don't change; `cost.json` is rewritten only where the run has one. `--dry-run` lists the requests a batch would carry and sends nothing | Scoring (Phase 1): `drop_list_f1` for the stored case 3 baselines and the dev1 run without re-judging them | Pending team review |
| 11 Dec 2026 | Judge validation tooling (§7.7): `python -m harness.metrics.validation` (`sample`, then `report`). How it reads §7.7: the 20 random statements per agent and case come from those that count toward `claim_support_rate`, plus every `misattributed` label; the grounding items are the exclusion-list reasons the judge checked against seen text; the 30 paper roles per agent are 10 per case; the "0.1 apart" check compares the two agents' κ (raw agreement is reported too). Labellers get the judge's definitions and the evidence it had, trimmed to be readable: a statement shows its cited records and 4 other candidate papers (the judge saw up to 40), always including the paper the judge named; a paper role shows each mention, with an anonymised transcript | Judge validation (Phase 2): a blind sample and κ for both agents | Pending team review |
| 11 Dec 2026 | Sim user gate answers on Claude (below): on anthropic the gate call carries no API schema and the reply text is parsed with `SimGateAnswer` (same retry and fallback); an API error on a gate call becomes a `sim_gate_fallback` with reason `api_error` instead of breaking the agent's turn. Gemini and fake requests are unchanged | The Claude smoke test before calibration: the API rejects `SimGateAnswer`'s schema (400, "The compiled grammar is too large"), which would have broken every sim-mode turn with a gate | Pending team review |
| 12 Dec 2026 | Sensitivity check (§7.1, OD9): `python -m harness.metrics.sensitivity` (`--dry-run` is free) writes `sensitivity.json` for our agent's scored runs. How it reads OD9: each gate's text and the user's answer go into the assistant text of the turn where the gate happened, before the reply, labelled as an approval card and the researcher's answer (`core.conversation_with_gates`, `score_run(with_gates=True)`); whether a judgment is made at all still follows the chat, so both passes make the same judgments; a call whose input the gates don't change reuses the stored chat-only answer (no cost and no judge noise); the claims keep their stored labels. `score_batch` gains `make_judge`, `score` and `write` hooks; `score --batch` and the chat-only scoring are unchanged (replay output identical on the 16 stored baseline runs). On the dev run: 5 new calls, about $0.33, so the 15 final runs come to about $3–5 against the planned $2–3 | OD9: the chat-plus-gates re-judge of our final runs | Pending team review |
| 12 Dec 2026 | Scope flags and corrections (§7.2): `scope_flag_rate` and `interventions` join `extra_metrics`. How it reads §7.2: each is a separate small judge call (`scope_flags`, `corrections`) rather than a field in the paper-role call, so both agents get the same prompt, the stored role answers stay valid, and the stored runs get only the new calls (`--only-new`). An off-scope paper is "presented" when an agent message names it from the turn the researcher has stated the scope (the last scripted `criteria_reveal`, else turn 1; case 1 counts from turn 3). It is judged only in the message that first names it, so a flag added after the researcher points it out doesn't count, and a mention in passing counts neither way. Scripted messages are turn 1 and those with a `sim_scripted_followup` event; in human mode every later message is the person's own, and the judge separates corrections from new requests. Both are judged again in the sensitivity check. The 16 stored baseline runs need 14 calls, about $0.25 through the Batch API (dry run); `harness.metrics.replay` now reports them as needing these calls | Scoring (Phase 1): the §7.2 metrics for the final runs and the stored baselines | Pending team review |
| 12 Dec 2026 | Comparison tables (§1, §7): `python -m harness.metrics.compare`, free; it writes `runs/comparison_<mode>.md` and `.json`. How it reads §1: a share stands in for "k/5", so a case with fewer runs still compares; the relative targets use the baseline's mean, and "≤ ~8" gate rounds is read as ≤ 8; "Dawes 1989 in the final section" is every `key_ids` paper that the corpus hides from search, found in the judge's final included set (with `report_of`, as `bd_missed_key_paper`); the cost target compares the cost per run with every judge call at Batch prices (§9), and a run that ended without finishing counts at its agent and sim user cost. The baseline is also shown without its empty-reply runs (OD10). Once the OD9 sensitivity check has run, our chat-plus-gates results (`sensitivity.json`) appear next to ours, for what the judge decides; chat only stays primary (§7.8). On the stored baselines it reproduces the §1 baseline column; their case 3 `drop_list_f1` is 0.927 (4 runs), which §1 lists as not measured | Analysis (Phase 3): the comparison tables for the slide deck and the report | Pending team review |
| 12 Dec 2026 | Report preference (§7.2, §7.3): `python -m harness.metrics.preference` (`--dry-run` is free) writes `runs/<case>/report_preference_sim.json`, and `harness.metrics.compare` adds a `report_preference` row to the case table. How it reads §7.2: sim mode only. The final report is the agent's last non-empty chat reply to a request for the report (the opening request, or a followup of kind `criteria_reveal`, `criteria_change` or `final_section`), never a reply to a probe. The judge sees the script's requests (no probes) and the two reports as A and B, and never which agent wrote which. Every report of ours is compared with every baseline report (`--pairs matched`: run i with run i), in both orders. A pair scores 1, 0.5 or 0 for ours, averaged over the two orders, so an order flip is a tie. Each run's score is its mean over its pairs, so the two agents' means add up to 1. A run without a report loses without a judge call. About $1.30 for the three cases through the Batch API with reports as long as the stored baselines' ($0.26 matched) | §7.3: a quality measure where the baseline could win | Pending team review |
| 12 Dec 2026 | Cost dashboard (§9, OD22): `python -m harness.metrics.cost_dashboard`, free. How it reads the budgets: a call counts against the budget of its model; runs that started before 1 Dec were paid for before the budgets, except their Batch judge calls (the judge additions for stored runs); after that, the run gives the item (a proposed sim run on Claude is a final run on a test case and a calibration run elsewhere; a human session on Claude on a test case is the user study, and on Gemini the interface pilot; anything else is checks and other, or development). The projection prices the rest of the Claude plan from measured runs, with §9's estimates where nothing is measured yet, and applies the cut order. The consoles stay the full record (`--claude-spent`, `--gemini-spent`) | The cost dashboard (Phase 2): spending against both budgets, and numbers for the decision after calibration | Pending team review |

### 2 Dec 2026: Contracts v1 clarifications

**Status: pending team review in the contracts PR** (`feat/contracts-models`).
The models in `harness/contracts/` and the schemas in
`harness/contracts/schemas/` follow these choices. If the review changes one,
the models, schemas and this entry change in the same PR.

1. **Optional fields the samples use but §3.2–3.3 don't list.**
   - `PaperSetGate.not_discussed`: top-level list of approved papers left out
     of the text (as in `gate_messages.json`).
   - `Claim.note`: optional free text (as in `claim_check_output.json`).
   - Claim evidence `text` is optional: the claim checker can link a passage
     by `pid` alone, since the text is in the synthesis input.
   - Claims in a per-section `ClaimCheckOutput` may omit `section_id`; they
     belong to the batch's section, and `full_claims()` fills it in for the log.
2. **Fields §3.2 lists that the samples omit, now optional:**
   `Query.criteria_version` and `Query.proposed_by` (null when not set), and
   `Decision.rationale`.
3. **`SeenText.abstract`.** `get_paper` returns the full abstract, so a quote
   at basis `full` may come from it. `seen_text` is `{title, snippet?,
   abstract?, passages?}`, and the text present must match `seen_level`.
4. **`QueryUpdate`.** A `query` log entry carries either a full `Query` or a
   state change `{id, state, result}`, as in `log_excerpt.jsonl`. A query has a
   `result` exactly when its state is `run`.
5. **`CriteriaSet` and `CriteriaChange`.** `CriteriaSet` is `{version,
   criteria, categories}`, what screeners receive. `CriteriaVersion` extends it
   with `parent`, `created_turn`, `source_seq`, `diff` and `approved_by` (a
   plan-gate id). `CriteriaVersion.diff` holds ids. Steering's input instead
   uses `CriteriaChange`, whose `added` and `changed` hold full criteria (as in
   `steering_input.json`).
6. **Edit value shapes** (§3.3 names the ops only). `target` is the thing
   acted on; `null` when code assigns the id.

   | Op | `target` | `value` |
   |---|---|---|
   | `edit_criterion` | criterion id | at least one of `kind`, `field`, `text`, `checkable_at` |
   | `add_criterion` | null | `{kind, field, text, checkable_at}` |
   | `remove_criterion` | criterion id | null |
   | `set_scope` | category id | `{in_scope}` |
   | `edit_query` | query id | any of `text`, `year_from`, `limit` (≤ 50) |
   | `add_query` | null | `{text, year_from, limit (default 50), purpose}` |
   | `remove_query` | query id | null |
   | `move` | paper id | `{to: include/exclude/unsure, criterion_id (required for exclude), section_id or "not_discussed" (include only)}` |
   | `expect_paper` | null | `{title, author?, year?}` |
   | `add_section` | the new section id | `{title, order?}` |
   | `rename_section` | section id | `{title}` |
   | `remove_section` | section id | null |
   | `reorder_sections` | null | `{order: [every section id]}` |
   | `assign_section` | paper id (an included paper) | `{section_id or "not_discussed"}` |

   `response_errors()` checks the structure only: the ops are allowed on the
   gate, every id named is in the gate or added earlier in the same response.
   The SG1–SG9 limits stay in the sim gate validator.
7. **Paper group names** on the paper-set gate, from §5: `included`,
   `needs_call` (verdict `unsure`), `status_flag` (include or exclude, with a
   flagged status result), `out_of_scope` and `excluded` (both `exclude`).
   Only included papers get a `section_id`.
8. **Coverage report additions** (from §4.1; not in the sample):
   optional `screening` counts by verdict and by basis; `status.unchecked`
   next to `checked`, `sweep_only` and `flags`; and the `expected_papers`
   entry shape `{named, paper_id?, verdict: include/exclude/unsure/not_screened/not_found}`.
9. **Rules stricter than the tables state.**
   - A claim's inline `[id]` citations must equal its `cited_ids`, and every
     cited paper has linked text.
   - A claim kept after checking must be `supported` or `not_a_claim`; a
     `misattributed` verdict needs a `correct_id` the claim doesn't already cite.
   - A unanimous screener vote is final: the combiner's verdict must match it.
   - `votes` appear only on combiner decisions, and every combiner decision has
     them, except the budget case below.
   - Only two kinds of decision may have no quote: a user move, and a paper
     left unscreened because the turn's budget ran out.
   - **Budget-exhausted case.** `Decision.reason: "budget_exhausted"` marks a
     paper code couldn't finish screening. It must have actor `combiner` and
     verdict `unsure`; quote and votes are optional. `unchecked` is a
     StatusCheck result, never a decision verdict.
10. **`prev_sha256`** accepts any string or null, because the sample log uses
    placeholders and the hash chain is a stretch item (§4.6).
    `chain_errors()` checks a real chain: each line's `prev_sha256` is the
    sha256 of the previous line.
11. **Also defined in the models:** id formats taken from the samples
    (decision `D<n>`, claim `S<n>-c<n>`, screening batch `t<turn>-b<n>`,
    passage `<paper_id>#p<n>`), and the log payloads §3.2 doesn't spell out:
    messages `{text}`, `tool_call` `{name, input}`, `tool_result` `{name, ids,
    sha256, is_error}`, `budget` `{cap, used, reserve, event}` and `error`
    `{message, node?}`.

### 7 Dec 2026: Sim gate rules as written (§3.5)

**Status: pending team review in the sim gate rules PR**
(`feat/users-sim-gate-rules`). `shared/sim_gate_rules.md` holds the rules the
simulated user gets, and `harness/users/sim_gate.py` holds their code checks.
They differ from §3.5 in seven ways:

1. **SG2 covers plans the persona describes.** A persona can describe things
   the script only sends later, such as a narrowing, more criteria or a paper
   to ask about. The rule says not to act on them, or hint at them, in a gate
   before sending that message. Code checks every answer against the scripted
   messages not sent yet. Apart from common review words and words under 4
   letters, a word from one of them may appear in the note or in an edit's
   text only if the conversation has already shown it: in the researcher's
   messages, this gate or an earlier one. A scope change is checked against
   the researcher's own words only, since the gate always shows the category's
   label.
2. **SG3: remove a criterion only if it contradicts what you have said.**
   §3.5's "edit only to restate what you have said" would let the simulated
   user remove sensible criteria the agent added, such as excluding reviews,
   just because the researcher never mentioned them.
3. **SG5: name an expected paper only if the researcher has already named it
   in a chat message**, not "if your persona names it". A persona can name a
   paper that the script asks about only later. Naming it at an earlier gate
   would give the proposed agent information the baseline gets later.
4. **SG5 moves are spelled out.** A move goes only to exclude, at most 3 per
   gate, with the criterion id the contracts require (one shown on this gate
   or an earlier one). It needs a status flag or an out-of-scope category that
   the gate shows, on a paper the gate doesn't already exclude. On a one-item
   "Add X?" gate the answer is approve (keeping the proposed section) or a move
   to exclude, which is how the simulated user says no. §3.5 gives only the
   approve half.
5. **SG9: no `remove_section` or `reorder_sections`.** §3.5 allows only adding
   or renaming a section and moving a paper, and rules out edits for order.
6. **A note longer than one sentence is cut to its first sentence** (logged as
   `sim_gate_fix`) instead of turning the whole answer into a fallback.
7. **A rule break falls back to approve with no retry.** A structurally
   invalid answer still gets one retry, as before. A retry after a rule break
   would have to name the rule, and for SG2 that would put words from unsent
   scripted messages into the prompt. Code checks SG1–SG6 and SG9 (the "What
   code checks" table in the rules file), where §3.5's Mechanics paragraph
   names SG5, SG6 and SG9. `sim_gate_fallback` events now carry `reason`:
   `invalid` or `rules`.

Two open questions stay in the rules file: how code tells a one-item "Add X?"
gate from an ordinary paper-set gate with one paper, and who sets
`checkable_at` on an added criterion.

### 7 Dec 2026: OD2: budget-fit results and split (pending team agreement)

**Status: pending team agreement** (`feat/agents-budget-fit`). The split is in
`config/budget.yaml`, which the proposed agent's retrieval reads; the full
results are in `design/budget_fit.md`, which a test keeps current. If the team
changes the split, the config, the results file and this entry change in the
same PR.

**How it was measured** (§4.5). `python -m harness.budget_fit` runs the
planned retrieval steps (§4.1) through `BudgetedTools` on the three test-case
corpora with the `fake` provider:
- the fake planner makes 10 queries from the initial prompt's words; the fake
  screener includes a seeded 15% of candidates;
- chasing starts from the included papers; full records are opened for
  title-only papers and screener splits; status covers every included paper;
- the expected-paper check costs no calls of its own;
- notice-sweep queries are never repeated: a later turn sweeps only with the
  topic words of its own new queries, and earlier sweep results still count;
- the preprint check (one title search per preprint-like included paper)
  runs once per paper, as in the agent.

Every turn starts from the state the capped run reaches, so what earlier turns
left undone (included papers not yet checked one by one) carries over to the
next turn. For each turn, "needs" is that turn run with no cap from that
state.

It reads only `initial_prompt` and `search_ranking` from each `case.yaml`,
reaches the corpus only through tool results, and reads no model output,
labels, gold sets or key papers (§7.4). Turn intents come from §2.6, not
from the case scripts. Two assumptions are ours: a re-search turn runs 6
queries, and a seeded 5% of snippet-level papers split 2-1 and need their
full record. The dev case doesn't exist yet and wasn't measured.

**Results** (calls per turn, search / chase / full records / status; 36
available after the reserve). "Left" is the number of included papers whose
status wasn't checked one by one by the end of the turn ("sweep only"):

| Case | Turn 1 | Turn 2 (criteria change) | Turn 3 and later |
|---|---|---|---|
| case 1 | needs **77** (10 / 5 / 13 / 49); left 41 | needs **59** (6 / 5 / 2 / 46); left 23 | turn 3 (criteria) needs 28 and clears the backlog; why-not 2 from the reserve |
| case 2 | needs **55** (10 / 5 / 5 / 35); left 19 | needs 30; clears the backlog | why-not 2 from the reserve; revisions need none |
| case 3 | needs **61** (10 / 5 / 10 / 36); left 25 | needs **45** (6 / 5 / 1 / 33); left 9 | turn 3 (list decisions) needs none, so **the run ends with 9 sweep-only papers** |

Turn 1 doesn't fit in any case, and neither does turn 2 in cases 1 and 3:
per-paper status checks (`get_citations` for each included paper, plus the
backlog carried over) are the overflow. Under the split, every turn opens the
full records and chases the seeds it needs within those shares.

**Split** (`config/budget.yaml`): search 10, chase 5 (4 seeds, citations for
the top 1), full records 13, status 8 plus whatever the other steps leave
unused, reserve 4. Up to two notice-sweep queries per turn (§4.1 allows 1-3),
never repeated, and the preprint check run before the per-paper checks.

**The full-record share of 13 is provisional.** It is sized from the fake
screener (a seeded 15% included, 5% splits), and real screeners will forward
a different number of title-only papers and splits. It is set again from the
first real screening runs on the dev case.

**Priority order** (the §4.5 rule: shrink the work, never raise the cap):
1. **Full records before per-paper status.** A paper found only through
   citations arrives title-only, and without its record it stays `unsure` at
   G2 (case 2's hidden key paper is found this way).
2. **Seeds kept at 4,** the low end of §4.1's 4-6. A 3-seed split scored
   slightly better on status but falls below that range.
3. **Per-paper status checks give way.** Every included paper still gets the
   notice sweep and the preprint check; one-by-one checks use what is left
   and continue on later turns.

**Honest labelling at G2.** No paper is shown as checked when it wasn't. Each
included paper carries its status: `no notice found` (checked one by one),
`sweep only` (covered only by the notice sweep, not yet checked one by one)
or `unchecked`. The coverage report counts them, and the reply lists them
under what wasn't done this turn. In case 3, 9 papers would still be marked
`sweep only` when the run ends.

**The cap stays at 40.** Raising it would mean rerunning all 15 baselines
(§4.5), so it is not an option; rebalancing the split is the only lever. As
§4.5 says, the fit is measured again before the final runs if dev runs show
the cap badly hurts the agent.

**Full records also take unused search and chase calls (added 10 Dec 2026,
pending team agreement).** In the dev1 Gemini run of 10 Dec, turn 2 used 28 of
its 36 work calls while papers waited for full records: only status took
unused calls, and status had little to check. So full records now get their
share (13) plus whatever search and chase left unused that turn. Both run
before full records, so that amount is known when resolve starts.
- **Status keeps its own share:** search, chase and full records together stay
  within their combined share (28), and status still takes whatever is left
  at the end.
- **The fit uses the same rule:** `harness/budget_fit.py` applies it, and
  `design/budget_fit.md` is regenerated. No row changes. In the fake fit,
  turn 1 uses all of the search and chase shares, and later turns never need
  more than 13 records.
- **The plan card's wording changed** to match: "full records: N, plus any
  searches and citation lists left unused" (it said "up to N full records").
  `design/samples/gate_plan.txt` and the plan gate in
  `design/samples/gate_messages.json` changed in the same way (§3.7).

### 7 Dec 2026: Interface changes from the proposed-agent work

**Status: pending team review** (`feat/agents-budget-fit`). These change
shared interfaces (§3.1, §10), so all three of us review them.

1. **`Agent.close()`** (`harness/channel.py`). A new method, a no-op by
   default; the baseline inherits it unchanged. `run_conversation` now runs
   its turn loop inside `try/finally` and calls `agent.close()` in the
   `finally`, so it runs however a run ends: the user is done, the turn cap,
   an error, a stop at a gate, or Ctrl-C. `ProposedAgent.close()` closes the
   SQLite checkpoint connection. The baseline's requests and recorded events
   are unchanged (checked by replaying the 15 stored runs).
2. **`SessionStopped` and the `session_stopped` event**
   (`harness/channel.py`). A `User`'s `answer_gate` raises `SessionStopped`
   (or a subclass) only when the person deliberately ends the session while a
   gate is open, as the Streamlit stop button does. The proposed agent records
   it as a `session_stopped` trajectory event (turn, gate id, exception type
   and message), not `agent_error`, and replies that the session ended. Every
   other exception during a gate, such as an API or network error, a sim-gate
   bug or the channel's wrong-gate check, stays an `agent_error` with its
   traceback. The UI's `Stopped` (`harness/ui/session.py`) should subclass
   `SessionStopped`.
3. **`budget_plan` in `config.json`.** Proposed-agent runs record the budget
   from `config/budget.yaml` (cap, reserve, split, chase and status settings)
   as `budget_plan`, one of the fields §3.1 lists. Baseline runs don't get
   it, so their `config.json` is unchanged.
4. **Plan-card wording and the samples.** The plan card (G1) now shows the
   status share as "status checks: at least N, plus any budget the other
   steps leave unused", instead of "N status checks", because status takes
   whatever the earlier steps leave unused. `design/samples/gate_plan.txt` and
   the identical `text` of the plan gate in `design/samples/gate_messages.json`
   changed to the same wording (§3.7).

### 8 Dec 2026: `UserAborted` and stops in the Streamlit UI

**Status: pending team review** (`feat/ui-chat-view`, PR #6). This changes
the shared channel (§3.1), so all three of us review it.

1. **`UserAborted`** (`harness/channel.py`). A `User` raises it when the
   person ends the session without `/done`: the Streamlit page's "End session
   now" button, or no answer within the time limit. Its `reason` says which
   (`end_session`, `idle_timeout`). `run_session` records it as a
   `user_aborted` event, not `error` or `user_done`, skips the survey, and
   still writes the trajectory, reward and cost.
2. **It subclasses `SessionStopped`.** The UI's `Stopped`
   (`harness/ui/session.py`), raised when a stop comes while a gate is open,
   subclasses `UserAborted`, so it is a `SessionStopped` too, as item 2 of the
   7 Dec interface entry asked. A stop at a gate is therefore recorded as
   `session_stopped` (not `agent_error`), and the agent gives its "the
   session ended" reply. The page's next message wait then raises
   `UserAborted` at once, so the run ends with `user_aborted`. A stop between
   turns gives `user_aborted` only. Other users are unaffected: the sim user
   and the terminal user never raise either class.

### 9 Dec 2026: Retrieval: chasing after screening, expected papers, the title-level rule, status criteria

**Status: pending team review** (`feat/agents-retrieval`). §4.1, §4.2 and the
§2.1 diagram and §2.2 table don't fully agree on these points; the code
follows the choices below. §2.1–§2.2 and §4.1–§4.2 text is unchanged.

1. **Citation chasing is its own step after the first screening pass,** as
   §4.1 says. The §2.1 diagram and the §2.2 table showed it inside `retrieve`.
   The graph now runs `retrieve` (the approved queries) → `screen` → `chase`
   → `resolve`, once per turn and only on turns that ran searches, so a
   re-screen-only turn makes no chase calls.
   - **Seeds:** the included papers not chased yet, ranked with no calls: by
     how many included papers cite them in the reference lists already
     fetched, then `n_citations` from a full record, then how many of the
     turn's queries returned them, then their best search rank. On turn 1 no
     reference list is fetched yet, so the first key is 0 for every paper.
   - **Numbers** come from `config/budget.yaml` (`max_seeds` 4,
     `citations_for_top` 1), as in the OD2 entry, not §4.1's 4–6 and top 2.
   - **Screening:** the new ids arrive title-only and are screened through the
     same entry point as every other paper; unsures go to `resolve`. The status
     step reuses a seed's citing list instead of calling `get_citations` again.
2. **An expected paper named at G2 is matched against the papers already
   seen; no search is run.** Round 2 of G2 goes back to `coverage`, not to
   `retrieve` as the §2.1 diagram shows. Each name gets a
   `coverage.expected_papers` entry with the paper id and its verdict
   (`not_screened` if seen but undecided, `not_found` if nothing matches) and
   is shown in round 2's text. The matching rule:
   - an exact title (case and spacing ignored);
   - else a title that contains the name, or that the name contains;
   - else the title containing the most of the name's words, if it holds at
     least 80% of them (common words such as "the" and "of" ignored), with
     ties broken by title-word Jaccard.

   Looking a named paper up by search stays a §4.1 stretch item. A name given
   in the last round is matched too, but only listed under what's left.
3. **The title-level rule.** §4.1 screens chased papers at title level, and
   §4.2 says a title-only candidate never gets a final verdict without a
   snippet or the full record. This settles the gap: **a title can justify an
   exclude, never an include.**
   - The screen prompt says so: a title-only candidate is excluded or left
     unsure.
   - The screener check treats an include on a title-only paper as an error:
     one retry, then unsure, as with other check failures.
   - The combiner never overrides a unanimous vote (the contract rule "a
     unanimous vote is final"). A unanimous exclude from the title stands;
     unsures go to `resolve`.
   - A unanimous include in an out-of-scope category is also recorded as it
     is; regrouping by scope comes in P2. The combiner used to force both
     cases to unsure, which broke the contract rule and stopped a turn.
4. **Which status criterion a status exclusion cites.** §4.1 says a notice
   found means exclusion "under a status criterion if there is one". A version
   can have several status criteria (dev1's v2 from Gemini has "Peer-reviewed
   journal articles", "Theses, reports, working papers or reviews" and
   "Retracted articles"), and the code used to take the first exclude one,
   which cited the theses criterion for a retraction. Now the criterion is
   chosen by what was found:
   - **a notice** (retraction, withdrawal, expression of concern): a status
     criterion whose text mentions retraction, withdrawal or concern;
   - **a superseded preprint:** one that mentions preprints, peer review, or
     journal or published versions.

   Exclude criteria come first, then include ones: an exclusion may cite an
   include criterion the paper fails, as screeners' exclusions do, and the
   contract allows it. **If none matches, the paper isn't excluded:** it is kept
   with its visible flag, as when there is no status criterion, and the
   researcher can move it at G2. One helper makes this choice everywhere,
   including for status results carried over from earlier turns.

### 10 Dec 2026: Scope: one shared rule and a scope criterion; recorder changes

**Status: pending team review** (`feat/agents-orchestration`). This touches
what the interface shows (§5: scope labels, the review record), so all three
of us review it. No contract changes.

1. **One rule for a category's scope, shared with the interface.** A
   category's scope is whichever comes last in `log.jsonl`:
   - the `in_scope` of the latest approved criteria version, or
   - a later `set_scope` edit in a paper-set gate response.

   A plan-gate `set_scope` needs no rule of its own: code applies it to the
   version that gate approves, which is logged after the response. The rule
   lives in `harness/scope.py` (`category_scope(entries)`, over plain log
   dicts, with no agent import). The agent reads scope only through it, and
   the Streamlit record panel can use the same function instead of reading
   the criteria version alone. The next criteria version is drafted from the
   parent with each category's current scope, so a G2 choice isn't lost when
   the criteria change.
2. **A scope criterion.** §2.5 and §4.2 say a paper in an out-of-scope category
   never enters the main map and is listed separately. The contract lets an
   `out_of_scope` item at G2 be only an exclude, and every exclude names a
   criterion. So whenever a criteria version has categories, it also has one
   exclude criterion with field `scope`: "Papers on topics outside the
   categories marked in scope".
   - The criteria prompt asks for it. Code adds it if the draft has none,
     keeping the parent's id when the parent had one.
   - It is shown and approved at G1 like any other criterion.
3. **How out-of-scope papers are excluded.** A paper whose latest decision is
   an include or unsure in an out-of-scope category gets an exclusion under the
   scope criterion:
   - **Actor and link:** the actor is `user`, and the decision supersedes the
     screening decision. The rationale starts "Outside your scope:" and names
     the gate that set the scope.
   - **Why a new decision:** the combiner never overrides a unanimous vote
     (9 Dec entry), so the screening decision stays in the log as it was.
   - **Back in scope:** if the category comes back into scope, the paper
     returns to the decision the exclusion superseded, by a `user` decision
     whose rationale starts "Back in scope:".
   - **What stands:** the researcher's own G2 moves stand.
   - **New versions:** a new criteria version doesn't carry scope exclusions
     forward. Scope is applied again under it.
   - **The reply:** it lists these papers under "Outside your scope (set aside,
     not included)" with their category, because the judge reads only chat
     messages (OD9).
4. **Categories.** The criteria step proposes one category per main topical
   cluster the searches will turn up, including adjacent ones. It marks out of
   scope only what the researcher's own words exclude.
5. **The screener check covers the scope criterion.** An exclusion that cites
   the scope criterion is valid only if the screener put the paper in a
   category marked out of scope. Otherwise it fails the check like any other
   failure: one retry, then `unsure`.
6. **Recorder changes** (shared code, §10; `session_stopped` was logged the
   same way on 7 Dec):
   - **A `route` trajectory event.** The proposed agent records one per user
     turn, with the turn, the intents in order, the route taken and the paper
     references, so each turn's routing can be read from `trajectory.json`. No
     metric reads it. It adds no `log.jsonl` field, and the baseline never
     writes it.
   - **UTF-8 run files.** `harness/recorder.py` writes `trajectory.json`,
     `reward.json` and `config.json`, and `harness/run.py` writes
     `cost.json`, with `encoding="utf-8"` instead of the locale's default.
     These files already used `ensure_ascii=False`, so on a UTF-8 system the
     bytes are unchanged; the 15 stored baseline runs replay identically.

### 10 Dec 2026: Screener replies checked paper by paper; the venue

**Status: pending team review** (`feat/agents-steering`, part A). §4.2's
rule, one retry and then `unsure`, now applies to each paper, not to the
whole reply. The screener contracts are unchanged.

1. **Paper by paper.** If a screening or resolve reply fails the schema, it is
   parsed as plain JSON and each verdict is checked on its own. The valid ones
   are kept. Only the papers that failed get the one retry, and they become
   `unsure` if it fails again. Before this, one bad verdict sent the whole
   batch to the fallback. In the dev1 Gemini run of 10 Dec, one 41-word quote
   left 19 resolve papers `unsure`, 15 of them on the review's list of included
   studies.
2. **Trims.** Before that check, a quote over 40 words is cut to its first 40
   words and a rationale over 25 words to its first 25. A prefix of a verbatim
   quote is still verbatim, so the quote check still applies. Each trim is
   logged as a `screener_fix` trajectory event (turn, node, screener, batch,
   paper, what was trimmed), as `sim_gate_fix` is for gate notes. It is a new
   recorder event (shared code, §10). No metric reads it.
3. **The venue.** Screeners and `resolve` see each paper's venue, and its
   authors and DOI once the full record is open, so criteria on the type of
   publication can be checked. The venue isn't seen text, so an exclusion
   based on it quotes the title (basis `title`).

### 10 Dec 2026: Steering (§4.3)

**Status: pending team review** (`feat/agents-steering`, part B). These are
where the code goes beyond or departs from §4.3's must-haves. The contracts are
unchanged.

1. **When re-search runs.** §4.3: "if the change adds or narrows a facet, or
   the user asks for missed papers". Code can't tell narrowing from widening,
   so re-search runs when a facet criterion (field design, population,
   intervention, comparator, outcome or date) is added or changed, or when
   the message also asks for papers (a `task` intent). A status, scope or
   other criterion alone doesn't trigger it.
2. **G1 edits re-plan.** Criteria edited at G1 go back through `criteria` and
   `steer` (§2.4's round 2). If an edit touched a facet criterion, or round 1
   planned no searches but the edited version needs them, `plan_queries`
   proposes searches in round 2 of the same G1. Queries already proposed that
   turn count toward the search share and aren't proposed twice.
3. **The partial re-screen is picked when G1 approves the version,** not before
   G1, so round-2 edits are included. Per paper, from its latest decision under
   the previous version:
   - **Included:** screened again, but shown only the added or changed
     criteria (same screeners, adaptive rule and paper-by-paper checks). If
     nothing was added or changed, it is carried forward.
   - **Excluded, deciding criterion untouched:** carried forward. If the
     criterion was removed **or changed**, it is re-screened in full; every
     change counts as possibly relaxed (§4.3 says "removed or relaxed").
   - **Unsure:** carried forward with `carried_from`, and `resolve` may open
     it. A paper the budget left unsure carries its last screening decision,
     because a carried decision can't have the reason `budget_exhausted`.
   - **Excluded by scope:** carries the decision the scope exclusion
     superseded, and scope is applied again under the new version.
4. **The researcher's own decisions stand** (not in §4.3). A G2 move, or a
   "no" at the add-paper gate, is logged again under the new version as a
   `user` decision with `carried_from`, and isn't screened again.
   - **The exception:** if the change directly contradicts it, the paper is
     re-screened in full. The one case code can detect is a move to exclude
     whose cited criterion was removed.
   - **Include moves:** they always stand.
   - **Scope edits:** these persist through the shared scope rule (10 Dec scope
     entry).
5. **The paper-set diff** is between the last two approved paper sets, so a
   set approved at the add-paper gate counts. It lists:
   - kept papers;
   - dropped papers, with criterion, quote and basis, or the rationale;
   - added papers, with the query or citation list that found them;
   - unsure papers, split into "the budget ran out" and "needs its full
     record".

   A paper the budget left unsure is never listed as dropped. After a criteria
   change, the reply shows the diff and names every dropped id. "What did you
   drop" answers from the same diff, with no tool calls. Code checks that the
   answer names every paper that left the set, in its group: each dropped id
   where it speaks of dropping or excluding, and each still-to-decide id
   separately, never as a drop. On a failed check it retries once, then uses
   the code-made answer (the facts, one per line). The `answer_from_log`
   prompt gains one sentence asking for the two groups.
   `RunLog.paper_set_diff()` computes it from `log.jsonl`.

### 10 Dec 2026: Synthesis (§4.4)

**Status: pending team review** (`feat/agents-synthesis`, task P4). These are
where the code goes beyond or departs from §4.4. The contracts are unchanged:
every claim is still logged as a `Claim`.

1. **The checker's reply.** `claim_check` no longer returns the
   `ClaimCheckOutput` contract, where `check` and `outcome` are optional. Gemini
   echoed the claims back without them, and those claims were kept unchecked.
   It now returns `ClaimCheckReply` (`harness/agents/proposed/schemas.py`).
   Each claim has only its `id`, a `check` (verdict, correct_id, compared_with
   and rationale), an `outcome` and a `rewrite`, and every field is required.
   Code builds and logs the `Claim`.
2. **Validation, claim by claim.** The checker works in batches of at most 10
   claims, split by section. Code checks each claim on its own:
   - supported and not_a_claim are kept; unsupported and misattributed are
     rewritten or removed, never kept;
   - correct_id is set exactly for misattributed, and it must be a neighbour
     shown for that claim that the claim doesn't already cite;
   - compared_with is cut down to the ids that were shown.

   Valid checks are kept. One retry asks only for the claims without a valid
   check. **A claim still unchecked after that is kept as drafted** (§4.4 is
   silent on this). It is logged with no check and the note `unchecked`, and
   the appendix counts it.
3. **What the checker sees.** For each claim: the claim and its linked text,
   both filled in by code. For each cited paper: its full seen text, which a
   rewrite needs, plus its neighbours' text. It never sees `pairs`, labels,
   status results or screening decisions (F7). Its prompt was written from
   §4.4 alone.
4. **Rewrites (one round).** The checker writes a rewrite in the same reply,
   with no separate call.
   - A rewrite may cite only papers the claim already cited: the cited paper's
     own finding for misattributed, its evidence for unsupported.
   - It must pass the same code checks as a drafted claim, the contract's
     included (inline `[id]` citations match `cited_ids`). If it fails, the
     claim is removed and the reason goes in its note.
   - A rewritten claim has revision 1, outcome `rewritten`, and the note
     "rewritten from: …". It isn't checked again.
5. **Confusable neighbours, by code.** For each cited paper:
   - up to 3 papers with the same first author, from any record seen, excluded
     ones included (authors are known only from full records);
   - the 2 most similar papers in the approved set, by BM25 over title and
     abstract (or snippet), using the mock search's BM25 class on the agent's
     own seen text;
   - preprint–journal pairs in both directions, from the status check
     (`superseded`) and from pairs whose authors weren't compared yet
     (`preprint_pending`), excluded versions included.

   Each neighbour comes with its title, why it is shown, and up to 4 passages
   of seen text.
6. **Draft checks, claim by claim.** The `Claim` contract already rejects:
   - inline citations that don't match `cited_ids`;
   - a cited paper with no linked evidence;
   - a passage from another paper.

   Code adds two checks: ids outside the approved set, and evidence that isn't
   that paper's seen text. A paper's snippet now counts as seen text next to
   its passages; before, a paper with passages couldn't link its snippet.
   Rejected claims are asked for again once, then dropped and logged as
   `llm_fallback`. A section with no valid claim gets the old minimal
   fallback. Evidence text is filled in by code from the seen text. Outline
   placement was already enforced (`apply_outline_edits`). A first-try claim
   whose id isn't in the section's format (Gemini writes `c1`) isn't counted
   as missing when the retry sends the claims back with proper ids.
7. **The appendix** keeps §4.4's items and adds the screening counts, the paper
   set's counts, the status flags and the checker's counts: claims drafted,
   checked (kept, rewritten, removed) and unchecked. Removed claims aren't
   listed (a §4.4 stretch item).
8. **Prompts.** The `claim_check` prompt is new. The `draft` prompt gains one
   sentence giving the claim id format (S1-c1, …): in every Gemini run, each
   section's first draft used `c1` and needed the retry. As with the other
   prompt changes since Dec 9, the prompt hash changes (F9).

### 11 Dec 2026: Screening roles, verbatim quotes, resolve order, combined category

**Status: pending team review** (`feat/agents-screening-roles`). The contracts
are unchanged.

1. **Role prompts (§4.2, OD5).** A and C use `screen` (strict), B uses
   `screen_recall` (it excludes only on explicit evidence), and `resolve` has
   a full prompt of its own. Before this, B got A's placeholder prompt; the
   only difference was `"screener": "B"` in its input. All three keep the
   title-level rule (9 Dec) and the venue rule (10 Dec). The calls keep the
   node names `screen` and `resolve`, so fixtures and usage records are as
   before. `prompts_sha256` changes.
2. **Verbatim quotes.** §4.2's check normalizes whitespace and case. It now
   also normalizes accents, Unicode compatibility forms (ligatures,
   non-breaking spaces), curly quotes and dashes, and the decision stores the
   matched span as the seen text has it. Before this, the screener's own
   wording was stored with `quote_verified` set, so a quote that differed only
   in case or spacing failed the contract's `quote_in_seen_text`. Title quotes
   that code writes (fallbacks and status exclusions) keep the title's own
   spacing.
3. **Resolve order.** Once the full-record share runs out, the order decides
   which papers stay `unsure`. `resolve` opens split papers first, then
   unanimous, single-screener or carried unsures, then papers seen only by
   title, the most cited by included papers first (from the reference lists
   chasing fetched). Before, it took them in the order they were found.
4. **Combined category.** A combined include or unsure takes the category at
   least two screeners chose; if all three differ, the first in-scope one in
   the order A, B, C, else A's. Before, it took the category of the first
   screener whose verdict matched, usually A. So A alone could put a paper in
   an out-of-scope category, and `apply_scope` then excluded it as the
   researcher's scope decision. A combined exclude keeps its deciding
   screener's category, which goes with its criterion.

Added in the PR #16 review (also pending team review):

5. **What `resolve` may decide.** On the full record it uses B's standard:
   - it excludes only on explicit evidence in the record;
   - it includes only if the record shows the paper meets the criteria;
   - a judgement call stays `unsure` and goes to G2, where the card shows the
     screeners' votes.

   Code enforces the two-screener part. When at least two screeners voted
   include (or exclude), a `resolve` verdict against them stands only if its
   quote is from the full record (basis `full`) and isn't in the title or
   snippet the screeners saw. Otherwise it is logged as a `resolver`
   decision, `unsure`, with a rationale starting "Left for you". In the
   review run, `resolve` excluded W2090134941 (votes unsure/include/include)
   and W2605746340 this way. Without two such votes (a unanimous or a single
   screener's unsure), `resolve` decides.
6. **`resolve` keeps the screeners' category,** that is, the category of the
   decision it resolves. With none, it keeps its own unless that is out of
   scope. An exclusion by `resolve` under the scope criterion, of a paper the
   screeners placed in scope, is held as `unsure`. One resolver can't move a
   paper out of scope, just as one screener can't (item 4).
7. **Title-only excludes go to B (OD6).** §4.2 sends B and C only A's
   includes and unsures, plus a fixed-seed 20% of A's excludes. Now every
   other exclude A makes from a title alone also goes to B, because titles are
   the weakest evidence and cheap to screen.
   - **If B also excludes it,** the two agree and A's exclusion stands; B's
     exclude is logged and there is no combiner decision.
   - **If B doesn't,** C screens it too, and the three combine as usual. A
     split goes to `resolve`.
   - **The batch rule is unchanged:** only a disagreement on a sampled exclude
     sends the whole batch to B and C.

   This adds B calls (and sometimes C calls) to screening. The budget re-fit
   should count them; they are model calls, not tool calls.
8. **A paper the previous version included goes to B too (OD6).** In a
   partial re-screen (§4.3, the 10 Dec steering entry), when A excludes a
   paper the previous version included, B screens it too. If B also excludes
   it, A's exclusion stands; if not, C screens it and the three votes combine
   as usual. This is the same pattern as item 7, and the reason is the same:
   dropping a paper the researcher already saw in the set shouldn't rest on
   one screener, and it is exactly what the drop list reports. In the review
   run on dev1 (12 Dec), A alone dropped W2090134941 and W2605746340 this
   way on turn 2: resolve had included both on turn 1, and neither exclude
   was in the 20% sample. The budget re-fit's run will measure the added
   model calls.

### 11 Dec 2026: OD2 re-fit: full records 19, status 2, and the status floor

**Status: pending team agreement** (`fix/agents-budget-refit`). This
replaces the provisional full-record share in the 7 Dec OD2 entry, which
said it would be set again from the first real screening runs; that entry is
unchanged. The cap (40), the reserve (4) and the seeds (4) are unchanged.

**What the real runs showed.** These are the three dev1 Gemini runs (the
steering run of 10 Dec, the PR #16 review run and the #16 fix run). On every
working turn:
- **Status** spent 8 calls: 2 sweep queries and 6 per-paper checks. Dev1 has
  no preprint-like papers, so its preprint checks cost nothing.
- **Full records** opened 15–16: the share of 13 plus the 2–3 searches left
  unused.
- **Since B became recall-oriented,** resolve wanted 31–35 records on turn 1
  and 28–45 on turn 2; turn 1 had 28–34 splits, against 13 before. The
  papers left over carry into later turns. At the end of turn 2, 12 and 29
  papers were left unsure because the budget ran out.

**The split** (`config/budget.yaml`): search 10, chase 5, full records 19,
status 2 (the notice sweep's two queries). This follows OD2's order: full
records come before per-paper status, seeds stay at 4, and every included
paper keeps the notice sweep and the preprint check.

**The status floor (code).** With status at 2, full records could take the
calls the preprint check needs. Case 1's turn 1 needs 4 preprint title
searches in the fake fit, plus up to 2 author records per possible journal
version in the agent. So resolve passes a floor to `room("full_record")`, and
full records stop short of it (`Pipeline.status_floor`,
`Pipeline.preprint_calls`). The floor counts:
- the sweep queries still to run this turn;
- for each included preprint-like paper that hasn't had its preprint check,
  a title search plus up to two author records (its own, unless already
  opened, and its possible journal version's);
- for a pair waiting from an earlier turn, its records still unopened.

A paper in resolve's queue adds its own check to the floor only once resolve
opens it, because an unopened paper stays unsure and needs no check that
turn. A preprint-like paper in the queue is opened only if its check still
fits after it (its record plus a title search and a possible journal
version's record); otherwise it is left for the budget, and resolve goes on
to the next paper. This was tightened in the same PR. In the first re-fit
run, the floor reserved 3 calls on turns 1 and 2 for a queued SSRN paper
that was never opened. Status then spent them on per-paper checks, so turns
1 and 2 opened 19 records instead of about 22.

Papers whose status was settled on an earlier turn get no check, as in
`status`. Calls the floor keeps but status doesn't use go to per-paper
checks, which take whatever is left. `harness/budget_fit.py` applies the same
rule. Its preprint check is one title search, and like the agent it goes on
past a record that doesn't fit. `design/budget_fit.md` is regenerated: only
the header changes, because the fake screener never needs more than 13
records.

**What it would have changed on the three runs.** The replay re-runs each
working turn's real searches, chase, resolve queue (in resolve's order) and
status needs under the new split. Its "now" row reproduces each run's
actual counts. On busy turns, full records open about 22 instead of 16, and
per-paper checks drop from 6 to 0. Papers left unsure on the busiest turn and
at the end of turn 4:

| Run | Busiest turn: now → re-fit | End of turn 4: now → re-fit | Sweep-only at the end: now → re-fit |
|---|---|---|---|
| steering | turn 2: 17 → 11 | 5 → 0 | 6 → 11 |
| #16 review | turn 1: 19 → 13 | 3 → 0 | 5 → 13 |
| #16 fix | turn 2: 29 → 17 | 16 → 0 | 3 → 19 |

The replay doesn't model what the extra records decide. A newly included
paper adds status work later, so the sweep-only figures are a lower bound.
No paper is shown as checked when it wasn't: each stays `sweep only` at G2,
as the 7 Dec entry describes.

**Plan card wording** (an interface change, §3.3). The card now says "full
records: N, plus any searches and citation lists left unused, always leaving
the calls the notice sweep and preprint checks need; status checks: N for the
notice sweep, then preprint checks, then one-by-one checks with whatever is
left". `design/samples/gate_plan.txt` and the plan gate in
`design/samples/gate_messages.json` changed in the same way (§3.7).

**Measured again** on the next dev1 Gemini run; see the PR.

### 11 Dec 2026: Freeze mechanics and a cost guard

**Status: pending team review** (`feat/harness-freeze`). §6 says `run.py`
refuses to write a proposed run unless the provider is anthropic and the freeze
manifest matches, and §3.1 lists `freeze_tag` in `config.json`. Neither
existed until now. The contracts and the baseline are unchanged: a baseline
run's `config.json` gains no fields.

1. **The manifest** (`harness/freeze.py`, `freeze.json` at the repository
   root). `python -m harness.freeze --tag freeze-v1` writes the tag, the
   commit it was computed on (`base_commit`) and these sha256 hashes:
   - **Prompts:** the proposed agent's prompts (`proposed_prompts`, the same
     hash as `proposed_prompts_sha256` in `config.json`).
   - **Configuration and environment:** `shared/sim_gate_rules.md`,
     `config/budget.yaml`, `config/models.yaml`, `requirements.txt` (the
     library pins) and the `Dockerfile`.
   - **Code that runs during a run:** `harness/agents/proposed`,
     `harness/users` (the sim user's prompts and gate-rule code),
     `harness/llm`, `harness/tools`, `harness/contracts`, and `channel.py`,
     `config.py`, `recorder.py`, `run.py`, `scope.py`, `cost_guard.py` and
     `freeze.py`. A folder is hashed over its `.py` files.
   - **Test cases:** each one's `case.yaml`, `persona.md` and
     `corpus/papers.jsonl`.

   Left out: scoring (`harness/metrics`), the interface (`harness/ui`) and
   development tools. They don't change what the agent or the sim user does.
   The command refuses on a dirty tree or a tag that already exists.
2. **The order,** so the tagged commit contains `freeze.json`:
   1. commit everything to be frozen;
   2. run `python -m harness.freeze --tag freeze-v1`;
   3. `git add freeze.json && git commit`;
   4. `git tag -a freeze-v1` on that commit;
   5. `python -m harness.freeze --check`.

   A checkout is a valid freeze when all of these hold:
   - HEAD is the tag's commit;
   - that commit changes only `freeze.json` from `base_commit`;
   - the tree is clean;
   - every hash recomputed now matches.

   "Clean" means no tracked file modified or staged, and no untracked file
   outside `runs/`, so a final run's own output doesn't block the next run.
   Files ignored by `.gitignore`, such as `.env`, don't count.
3. **`run.py` refuses** an `--agent proposed` run on any of the three test
   cases unless the provider is anthropic and the checkout is a valid freeze.
   It lists every reason and exits with code 2, before any run folder is
   made. The check is in `run_session`, so it applies to Streamlit sessions
   too: a user-study session with the proposed agent on a test case also
   needs the frozen checkout.

   The dev case and `_toy` stay unrestricted, since calibration runs before
   the freeze. The baseline is never checked.
4. **`config.json`** (proposed runs) gains three fields:
   - `freeze_tag`: the tag when the checkout is a valid freeze, else `null`.
     On a test case it is always the tag.
   - `max_cost_usd`: the limit, or `null`.
   - `stopped_by_cost`: `true` or `false`.
5. **The cost guard** (`--max-cost-usd`, off by default; `harness/cost_guard.py`).
   - **How cost is counted:** each usage event of the agent and the sim user
     is priced as `cost.json` prices it (`row_cost`). The judge runs after the
     conversation and isn't counted.
   - **When the cost so far passes the limit:**
     - a `stopped_by_cost` event (with the cost and the limit) goes into the
       trajectory;
     - the agent's and the sim user's clients raise `CostLimitReached` instead
       of calling the model;
     - the proposed agent ends that turn with its never-empty code reply;
     - the run ends with `stopped_by_cost: true` in `config.json`, `ok: false`
       in `run_end`, no scoring, and "stopped by cost" on the status line.
   - **Overshoot:** the call that passed the limit has already been made, so
     a run can end up to one call's cost over it.
   - **Not for the baseline:** it calls the Anthropic SDK itself and stays
     unchanged, so `--max-cost-usd` with `--agent baseline` is refused.

### 11 Dec 2026: Sim user gate answers on Claude

**Status: pending team review** (`fix/sim-gate-anthropic`). This changes how
the sim user's gate requests are made on anthropic. The gate rules
(`shared/sim_gate_rules.md`) and the contracts are unchanged.

**What the smoke test found.** Before calibration, one real call per LLM
node went through our own `AnthropicClient` on Sonnet 5.5, for $0.30 in all.
- **Every agent node was accepted.** Each validated against its model and
  ended with `end_turn`. The largest output was 5,384 of 16,000 tokens, from
  a 25-paper screening batch.
- **The sim user's gate answer was rejected:** 400, "The compiled grammar is
  too large, which would cause performance issues". `SimGateAnswer.edits` is
  a union of 15 edit types (about 10.5k characters of JSON Schema), too large
  for Claude's structured output; Gemini accepts it. The sim user caught only
  schema errors and stopped replies, so the 400 reached the agent: every
  sim-mode turn with a gate would have ended as an `agent_error`.

**The change** (`harness/users/sim_user.py`):
1. **No API schema on anthropic.** The gate call carries no schema, and the
   reply text (code fences removed) is parsed with `SimGateAnswer`. The gate
   rules' "Reply format" section already tells the model to reply with one
   JSON object and gives every op. A reply that doesn't parse gets the
   existing retry (`GATE_ATTEMPTS`), then the existing `sim_gate_fallback`
   with reason `invalid`. The checks after parsing (`GateResponse`,
   `response_errors`, SG2–SG9) are unchanged. Gemini and fake keep the
   schema, so their requests don't change.
2. **API errors.** A provider API error on a gate call that the client's
   retry policy didn't clear is answered by the fallback (approve) and
   recorded as a `sim_gate_fallback` with reason `api_error` and the error
   message. That covers a 4xx, a connection error, and retries used up. It
   isn't retried again and doesn't break the agent's turn. A cost stop
   (`CostLimitReached`) is not an API error and still stops the run. These
   fallbacks stay visible: calibration and the final runs report them with
   the other `sim_gate_fallback` reasons.

**Checked.** The same captured gate request, sent to Claude with no schema,
came back as an edit that validates against `SimGateAnswer` and
`GateResponse`. The baseline's sim user never answers gates, so its requests
are unchanged; the baseline replay confirms it.
