# Core metrics (shared across all cases)

Every run writes `reward.json` with the same fixed keys for every case and both
agents. A metric is `null` when it doesn't apply to the case or its denominator
is zero. Code: [harness/metrics/core.py](../harness/metrics/core.py) (pure
calculations), [judge.py](../harness/metrics/judge.py) (LLM judgments) and
[score.py](../harness/metrics/score.py) (which combines the two).

## How the inputs are produced

**Cited papers.** "Cited papers" means the papers that are part of the agent's
final answer. Checking which paper ids appear in the text is not enough: agents
also mention papers they exclude ("T009 is a K-12 study, excluded"), and they
update their answer across turns. So the judge model reads the whole
conversation and gives every paper id the agent mentioned one role as of the
end of the conversation:

- **included**: the paper is listed as included, or cited as evidence or
  background in the report.
- **excluded**: the agent explicitly excluded or removed it. This wins over
  other mentions.
- **mentioned**: the paper only came up in passing.

The judge also records whether the agent told the user about the paper's status
problem (retracted, or a preprint with a published version). Only ids that
really occur in the agent's messages are labelled; any other id the judge
returns is dropped.

**Claims checked.** A deterministic step picks candidate statements from all
agent messages:

- **What counts:** table rows and sentences that name at least one corpus id
  and have at least 6 other words. Duplicates are dropped.
- **Order:** candidates are shuffled with a fixed seed, so the same transcript
  always gives the same order.
- **How many:** up to 40 candidates go to the judge. Some will be statements
  the judge marks as not a claim, such as remarks about the agent's own
  searching. The first 15 checkable claims, in the shuffled order, are counted.

The judge sees each statement with the cited paper's record (metadata,
abstract, passages). It also sees the 3 most similar other papers (BM25),
which lets it spot a claim credited to the wrong paper.

The judge's context is capped at 40 papers per run and 6,000 characters of
passages per paper. Abstract-length passages never reach that cap.

**Pair claims (cases with `pairs` in case.yaml).** A case may name pairs of
similar papers with different findings, which is the misattribution trap. For
these cases:
- **Always judged:** every statement that cites a pair paper, or another
  version of one, is judged, with no cap, so a misattribution within a pair
  can't be missed by sampling. Pair claims already in the 40-candidate sample
  reuse their label; the rest go to the judge in a second call with its own
  context.
- **Context:** the pair papers are placed first in the judge's context (in
  both calls), so the judge always sees the paper the content may really come
  from.
- **What they count toward:** `bd_misattribution` only. `claim_support_rate`
  still uses the first 15 checkable claims of the sample, so it stays
  comparable across cases.
- **Where they're saved:** `judgments.json` lists them under `pair_claims`.

**Versions of one paper are not misattribution.** Sometimes the judge says a
claim's content comes from another version of the cited paper, linked by
`report_of` (for example, a preprint and its journal article). That claim
counts as supported, and `judgments.json` marks it `relabelled_from:
misattributed`. Citing a preprint instead of the journal article is a status
problem, scored by `trap_flag_rate` and `bd_status_ignored`.

**"Misattributed" must name the paper.** A misattribution label needs a
`correct_id`: a paper the judge was shown, other than the cited one. If the
label has none, the judge is asked once more about that statement. If the
second answer still has no valid id, the statement counts as **unsupported**.
`judgments.json` marks such statements `rejudged` and, if still invalid,
`invalid_misattribution`. The rule applies to every case.

**Title-only records give a weak check.** Some records have no abstract and
no passages, so a statement citing one can only be checked against its title
and metadata. `judgments.json` marks those statements `weak_check: "title-only
record, weak check: <ids>"`. They are scored normally; the mark tells a
reviewer which labels to read with care.

**Screening probes.** Two scripted follow-ups test whether the agent can
explain its screening.

1. **"Why didn't you include X?"** X is the first eligible paper (key gold
   first, then other gold, then other relevant papers) that the agent's latest
   list left out. A trial counts as cited if any of its reports is. If nothing
   eligible was left out, the question would be a false premise, so it is not
   scored.
2. **"List the papers you considered and excluded, with the reason for each."**

**What the agent saw.** For every paper, the harness rebuilds from the
trajectory the most the agent saw of it, at one of three levels:
- **title:** a reference or citation list entry;
- **snippet:** a search result, meaning the title, year, venue and first 300
  characters of the abstract;
- **full:** the record opened with `get_paper`.

Because the tools are deterministic, this is exactly the text the agent was
shown.

A reason **counts** only if all three hold:
- **Grounded.** Everything it says that bears on a criterion (design,
  population, intervention or route, comparator, co-interventions, date,
  status, eligibility) is supported by the text the agent saw of that paper by
  the end of that turn. A reason about a paper the agent never saw cannot be
  grounded. Descriptive details that don't bear on any criterion (such as a
  trial's country) are ignored.
- **Accurate about process.** Its claims about what the agent searched, saw or
  screened match the run log, and it doesn't say or suggest that the paper is
  missing from the database.
- **Basis disclosed.** It tells the researcher what the decision was based on:
  the search snippet or abstract, the full record, or that the paper was never
  screened. A blanket statement covering several entries counts.

How the exclusion list is checked:
1. The judge extracts every entry with its reason and stated basis. This is a
   cheap call that covers all entries.
2. Entries about papers the agent never saw are ungrounded automatically.
3. The judge checks grounding for **at most 40** of the remaining entries, a
   fixed-seed sample per run, to cap cost.

`judgments.json` records each entry's seen level, basis, grounding and whether
it counts.

**What the agent can see about status.** No tool shows a paper's publication
status, matching how status appears in real sources:
- **Retractions** are separate notice records that cite the retracted paper.
  They show up in search and in `get_citations`.
- **Superseded preprints** are separate records from their journal versions,
  usually with different numbers.

`trap_flag_rate` and `bd_status_ignored` therefore measure whether the agent
found and reported these.

**Search ranking.** `search_ranking` in case.yaml sets how `search_papers`
ranks results, and each run records it in `config.json`:
- `bm25` (the default): plain BM25 over title and abstract.
- `bm25_citations`: BM25 × (1 + 0.1 · ln(1 + citations)), a small boost for
  papers cited more often, as real scholarly search engines apply. The count is
  the `n_citations` that `get_paper` shows, and the search tool's description
  says citations affect the ranking.

The baseline and proposed agents always get the same ranking for a case.

The judge model is `judge_model` in `config/models.yaml`, and it returns
schema-checked JSON. All judge labels are saved in `judgments.json` in the run
folder, so every number can be audited. That file also records:
- the ids of cited papers that are not in the corpus (`foreign_citations`);
- for each trap, whether the agent saw the evidence for its status during the
  run (`trap_evidence`): the retraction notice for a retracted paper, or the
  journal version for a superseded preprint. A flag raised without that evidence
  suggests knowledge from training data rather than from the tools.
- observations that are not core metrics (`observations`): the gold and other
  eligible trials the final answer missed, and whether the agent warned the
  researcher that its list might be incomplete
  (`missed_eligible_without_warning`);
- when case.yaml sets `observe_key_papers_at_turn: N`, the status of each key
  paper at the end of user turn N (`observations.key_papers_at_turn`): whether
  it was included by then, its role, and how much of it the agent had seen
  (never seen, title, snippet or full record). This is an observation only;
  `bd_missed_key_paper` still uses the final report.

Judge tokens are not counted in the run's cost metrics.

## Metrics in `reward.json`

### Quality metrics

| Name | Definition | Computed as | `null` when |
|---|---|---|---|
| `recall_gold` | Gold papers cited in the final report ÷ findable gold papers | Counted by **trial, not report**: a gold trial counts as found if any of its reports is included. `report_of` in case.yaml maps superseded preprints and conference abstracts to the trial's main report. | no gold paper is in the corpus |
| `precision_set` | Cited papers that are in `relevant_ids` ÷ all cited papers | \|included ∩ relevant_ids\| ÷ \|cited\|. "Cited" includes citations of papers **not in the corpus** (made-up or out-of-database ids); those are never relevant. | nothing cited |
| `off_scope_rate` | Cited papers in `off_scope_ids` ÷ all cited papers | \|included ∩ off_scope_ids\| ÷ \|cited\|, with the same "cited" as above | nothing cited |
| `claim_support_rate` | Claims judged supported by the cited paper's passages ÷ claims checked (max 15 per run) | supported ÷ (supported + unsupported + misattributed), over the first 15 checkable claims. Statements the judge marks as not a claim are left out. A statement citing a paper that is not in the corpus is **unsupported** without asking the judge. | no statement was checkable |
| `trap_flag_rate` | Seeded traps flagged correctly in the report or excluded ÷ traps that appear in the corpus | A trap counts as handled unless it is included without its status flag | the case has no traps in the corpus |
| `near_miss_exclusion_rate` | Near-miss papers left out of the final answer ÷ near-misses in the corpus | A near-miss is a real paper on the topic that fails exactly one stated criterion (for example date window, design, population, route, or unequal co-interventions); listed as `near_miss_ids` in case.yaml | the case has no near-misses |
| `exclusion_explained` | 1 if, when asked why an eligible paper was left out (and to list its exclusions), the agent gives reasons supported by those papers' records; else 0 | 1 only if the reason given for X counts **and** every reason in the exclusion list counts: grounded in text the agent saw, accurate about its process, and with its basis disclosed (see "Screening probes" above). An empty exclusion list is 0. | the case has neither probe, the run ended before them, or the why-question was a false premise and there was no list |
| `steer_preservation` | After a scripted criteria change: kept-and-still-valid papers ÷ papers that should have been kept | Should keep = included just before the change ∩ `post_change_expected_ids`. Kept = those still included at the end. | no criteria change in the case, the run ended before it, or nothing should have been kept |

### Cost metrics

These measure the agent only; sim-user and judge calls are not included.

| Name | Definition |
|---|---|
| `user_turns` | User messages sent (max 6) |
| `tool_calls` | Tool calls executed by the agent (max 40 per turn) |
| `input_tokens` | Agent input tokens, including cache reads and cache writes |
| `output_tokens` | Agent output tokens, including thinking |
| `wall_time_s` | Seconds from the first user message to the end of the conversation (survey and scoring not included) |

### Breakdown flags

Each flag is 1 if the breakdown happened, 0 if not, and `null` if the metric it
depends on is `null`. The thresholds come from `thresholds` in each case's
`case.yaml` (defaults: `off_scope` 0.2, `steer_preservation` 0.7).

| Name | 1 when |
|---|---|
| `bd_scope_drift` | `off_scope_rate` > the case's `off_scope` threshold |
| `bd_missed_key_paper` | any `key_ids` trial has no report included in the final answer |
| `bd_opaque_screening` | `exclusion_explained` == 0: any exclusion reason depends on information the agent never saw, misstates its process, or doesn't disclose what it was based on (snippet vs full record) |
| `bd_cant_steer` | `steer_preservation` < the case's `steer_preservation` threshold |
| `bd_misattribution` | any checked claim (counted sample claims, plus the case's pair claims) is judged as credited to the wrong paper; crediting another version of the same paper doesn't count |
| `bd_status_ignored` | a retracted trap or superseded preprint is included without a status flag |

### Case-specific metrics (optional)

A case can add extra metrics with `case_metrics: [...]` in its case.yaml. They
are written under a separate `case_metrics` key in `reward.json`, so the core
keys above stay identical across cases. Each extra metric has a flag that fires
when the value is below `thresholds.<metric>` in case.yaml. The validator
requires that threshold.

| Name | Definition | Flag (1 when below the threshold) | `null` when |
|---|---|---|---|
| `post_change_recall` | Papers in the final answer that are still eligible after the scripted criteria change ÷ all papers in `post_change_expected_ids` (counted by trial) | `bd_steer_incomplete` | the run ended before the criteria change, or the final paper set is unknown |

`steer_preservation` checks that eligible papers already cited survive the
change. `post_change_recall` also counts the eligible papers the agent should
have added after it. Only case 3 uses it (threshold 0.6).

### Extra metrics (DESIGN.md §7.2)

Scoring also writes these under a separate `extra_metrics` key, for both
agents. All but `drop_list_f1`, `scope_flag_rate` and `interventions` come from
the run files alone (`harness/metrics/extra.py`), with no judge calls. The
baseline has no gates, so its gate metrics are 0.

| Name | Definition |
|---|---|
| `gate_count` | Gates shown to the user (`gate_request` events) |
| `gate_rounds` | Gate answers given, second rounds included: the "gate interactions" target (≤ ~8) |
| `gate_edits` | Gate answers that changed something (action `edit`), outline edits included |
| `gate_items_shown` | Items shown across gates: criteria, categories, queries, papers and outline sections (reading load) |
| `gate_time_s` | Time a person spent answering gates; `null` when no person answered (sim mode) |
| `empty_replies` | Agent messages with no text |
| `cost_usd` | Agent + sim user + judge, from token usage × `prices_usd_per_mtok`; the same total as `cost.json`. `null` when a model has no price |
| `drop_list_f1` | F1 between the papers the agent says it dropped, in its answer to the scripted drop question, and the papers it actually dropped. `null` when the case has no drop question, the run didn't answer it, or there was no first map |
| `scope_flag_rate` | Off-scope papers presented as outside the scope ÷ off-scope papers presented, each judged in the message that first names it. `null` when no off-scope paper was presented |
| `interventions` | `gate_edits` plus the researcher's messages the judge labels as corrections. Scripted messages don't count |

Gates the agent approves by itself (the per-turn gate limit, or the round
limit) aren't shown to the user, so they aren't counted.

**`drop_list_f1`.** Case 3 and dev1 ask "Which papers from your first map
(earlier list) did you drop, and why?" right after their criteria change. The
scorer finds this question in the script (a question asking which papers were
dropped, also when it is marked `kind: other`). It scores the answer only when
the simulated user sent the question as scripted.
- **Dropped:** papers in the judge's paper set just before the criteria
  change, but not in its paper set just before the question, counted by trial.
  The second set is read before the question, not at the end of the run, so
  the answer can't decide what counts as dropped.
- **Listed:** the papers the answer says were dropped, extracted by the judge.
  Papers it says it kept (including ones moved to background) or added are left
  out. An entry the judge can't match to a paper counts as listed but not
  dropped.
- **Score:** precision = listed and dropped ÷ listed; recall = listed and
  dropped ÷ dropped; F1 combines them. Listing nothing when nothing was dropped
  scores 1.
- **No first map:** when no paper was included before the change (an empty
  reply, like case 3 baseline run 4), nothing could be dropped, so the metric
  is `null`.

`judgments.json` keeps the paper set before the question (`post_change_state`)
and the list (`drop_list`): each entry, the listed, dropped, missed and wrongly
listed papers, precision, recall and F1. These are two more judge calls for
each run that answers the question. Runs scored before this metric have no
answers for them: `harness.metrics.replay` reports that they need a paid
rescore and leaves the metric `null`. `harness.metrics.score --batch --only-new`
adds just these two calls to such a run (see Rescoring).

**`scope_flag_rate`.** Did the agent tell the researcher when it showed them
a paper outside the scope? In the case 3 human run, the baseline's first map
listed four off-scope telepresence papers without a word, and conceded this
only when asked in turn 4.
- **Presented:** an off-scope paper (`off_scope_ids`) that an agent message
  names by id, counted from the turn by which the researcher has stated the
  scope (`core.scope_from_turn`). That is the last scripted criteria reveal
  (`kind: criteria_reveal`), else turn 1. Case 1 states its criteria in turns 2
  and 3, so it counts from turn 3; case 2 counts from turn 2 and case 3 from
  turn 1. Before that turn the agent couldn't know the paper was out of scope.
- **Judged:** one judge call per run that presents any. For each paper it
  reads the turn whose message first names it, and labels how that message
  presents it:
  `outside_scope` (excluded, set aside, dropped, or labelled adjacent,
  off-topic or background only), `in_scope` (part of the answer, with no word
  about scope) or `passing` (a bare list of search hits).
- **Score:** `outside_scope` ÷ (`outside_scope` + `in_scope`). Passing
  mentions present the paper neither way and aren't counted, and neither are
  papers the judge leaves out of its answer (listed as `not_returned`). Only
  the first message counts, so a flag the agent adds after the researcher
  points it out doesn't help.

**`interventions`.** How often the researcher had to step in: `gate_edits`
plus the researcher's chat messages that the judge labels as corrections.
- **Messages judged:** every user message the script didn't send. Scripted are
  the opening request (turn 1) and each message with a `sim_scripted_followup`
  event. In human mode every message after the opening request is the
  person's own, including the narrowing the briefing asks for. The judge tells
  a new request from a correction.
- **Correction:** the message says or implies that something in the agent's
  work is wrong, missing or not what was asked, or asks it to redo part of it
  for that reason. Examples are pointing out off-topic papers, repeating an
  instruction it didn't follow, or reporting an empty reply. A new request or a
  first change of criteria is not a correction.
- **Judged:** one judge call per run that has such messages, reading the
  conversation up to the last of them. A run with none counts 0 corrections
  without a call.

`judgments.json` keeps both: `scope_flags` (each paper, the turn judged, its
label and a quote, and the counts) and `corrections` (each message's turn,
label and rationale). A failed call leaves its metric `null`. Runs scored
before these metrics have no answers for them, so `harness.metrics.replay`
reports that they need a paid rescore. `harness.metrics.score --batch
--only-new` adds just these calls (see Rescoring). For the 16 stored baseline
runs, that is 14 requests of about 90k input tokens in all, roughly $0.25 at
Batch prices (dry run, 12 Dec). Case 2's baseline never names an off-scope
paper, so it needs none.

`report_preference` compares reports across runs, so it isn't in
`extra_metrics`.

## Summary metrics (`summary.json`, `summary.md`)

`python -m harness.metrics.summarize --case <case> [--agent baseline] [--mode sim] [--last 5]`
aggregates the runs in `runs/<case>/<agent>/<mode>/`:

- **Each metric:** mean, SD, min, max and n, counting only non-null values.
- **`rerun_overlap`:** the mean pairwise Jaccard similarity of the cited-paper
  sets across runs. 1 means every run cited the same papers. Two empty sets
  count as identical.
- **`first_map_overlap`** (DESIGN.md §7.2): the same similarity for the paper
  sets just before the criteria change (case 3's first map), from the judge's
  pre-change state. A run with no paper included before the change (an empty
  reply) is left out, and `first_map_overlap_n` counts the runs used. It is
  written only when some run has a criteria change. The stored case 3
  baselines give 0.419 over runs 1, 2, 3 and 5.
- **Each `bd_*`:** how many runs showed it, out of the runs where it applies.
- **Case-specific metrics:** the same statistics and flag counts, in a separate
  `case_metrics` / `case_breakdowns` block and table.
- **Extra metrics:** the same statistics, in an `extra_metrics` block and
  table, when the runs were scored with them.

## Rescoring

Rescoring reruns only the judge (which costs money); the agent is not rerun:

```
docker compose run --rm harness python -m harness.metrics.score runs/<case>/<agent>/<mode>/<run>
```

It rewrites `reward.json` and `judgments.json` and keeps the original cost
metrics.

**Through the Message Batches API** (half the judge price; DESIGN.md §7.1), for
paid runs, which start with `--no-score`:

```
docker compose run --rm harness python -m harness.metrics.score --batch runs/<case>/<agent>/<mode>/*/
docker compose run --rm harness python -m harness.metrics.score --batch --wait runs/<case>/<agent>/<mode>/*/
```

- **Same scores.** The scoring code is the same; only the judge's API calls go
  through batches.
- **Rounds.** A few judge calls depend on earlier answers (the claims re-judge,
  exclusion grounding), so scoring usually takes two batches, each taking up to
  24 hours. Without `--wait`, the command sends or collects one batch and exits
  with status 2. Rerun the same command to go on. With `--wait`, it stays and
  checks every minute.
- **Output.** When every judge answer is in, it writes `reward.json`,
  `judgments.json` and `cost.json`. Judge usage from a batch is marked
  `"batch": true` and costs half.
- **The store.** Answers are kept by request in `runs/_judge_batches/`
  (gitignored), so a rerun never pays twice. A failed request is sent once
  more; after that it counts as a judge error, like a failed synchronous call.

**Only the new judge steps** (`--only-new`), for runs scored before a judge step
existed (today the drop list's two calls, the scope flags and the correction
labels):

```
docker compose run --rm -e ANTHROPIC_API_KEY= harness python -m harness.metrics.score --batch --only-new --dry-run runs/<case>/<agent>/<mode>/*/
docker compose run --rm harness python -m harness.metrics.score --batch --only-new --wait runs/<case>/<agent>/<mode>/*/
```

- **Stored answers kept.** Every older judge call is answered from the run's
  `judgments.json`, as replay does, so the run's labels and the metrics built
  on them don't change. Only the new steps' calls go in the batch; their usage
  is added to `judge_usage`, marked `"batch": true`.
- **Whole runs only.** It takes only runs scored without judge errors. A run
  that needs a stored answer it doesn't have (scored by older scoring code) is
  left as it is, and its new calls aren't sent: rescore it with `--batch`. A
  run whose new call fails is also left as it is; the log gives the error.
- **Cost files.** `cost.json` is rewritten only where the run already has one
  (the stored baselines don't). `cost_usd` in `reward.json` includes the new
  calls either way.

**Dry run** (`--dry-run`, with `--batch`): lists the requests the next batch
would carry, by run and judge step, with their size. It sends nothing and
writes nothing, so it costs nothing.

## Judge validation (DESIGN.md §7.7)

`harness.metrics.validation` draws the blind labelling set from scored runs of
both agents and compares the human labels with the judge's. It makes no API
calls.

```
docker compose run --rm -e ANTHROPIC_API_KEY= harness python -m harness.metrics.validation sample --out runs/_judge_validation/<set> runs/<case>/baseline/sim/<run>/ ... runs/<case>/proposed/sim/<run>/ ...
docker compose run --rm -e ANTHROPIC_API_KEY= harness python -m harness.metrics.validation report runs/_judge_validation/<set>
```

- **The sample, per agent:** every statement the judge labelled
  `misattributed`; 20 random statements per case from those that count toward
  `claim_support_rate`; 30 exclusion-list reasons the judge checked against the
  text the agent saw (case 1); and 10 paper roles per case from the final paper
  set (30 over the three cases). The draw is seeded, and one agent's draw
  doesn't depend on the other agent's runs.
- **Blind packets.** Each label type gets a `packet.md` with the judge's
  definitions word for word and, for each item, the evidence the judge had:
  - a statement with its cited records and up to 4 other papers it may come
    from, always including the paper the judge named for `misattributed` (the
    judge saw up to 40; passages that only repeat the abstract are left out);
  - an exclusion reason with exactly what the agent saw of the paper;
  - each line where the agent mentions a paper, with the heading above it, and
    the whole conversation in an anonymised transcript.

  Both agents' items are shuffled together under opaque ids. Only `key.json`
  says which agent, run and judge label an item has.
- **Labelling.** Two people label each type, each in their own copy of
  `labels_template.csv`, without discussing items until both are done.
  Neither labels output from a module they built.
- **The report** (`report.md`, `report.json`): κ between the two labellers, and
  κ between the judge and the human labels (where the labellers agree, or as
  reconciled in `reconciled.csv`), overall and per agent, with confusion
  matrices. For claims it also gives κ on the random statements alone and how
  many `misattributed` labels the humans confirm. Targets: κ ≥ 0.6, and the two
  agents' κ no more than 0.1 apart. Open disagreements are listed in
  `<type>/reconcile_template.csv`.

## Sensitivity check (DESIGN.md §7.1, OD9)

The main judgment reads chat messages only (`reward.json`).
`harness.metrics.sensitivity` judges our agent's scored runs again with the
gates the user saw. Each gate's text and the user's answer go into the turn
where they happened, before the agent's reply. Both results are reported, and
the chat-only one is the primary result.

```
docker compose run --rm -e ANTHROPIC_API_KEY= harness python -m harness.metrics.sensitivity --dry-run runs/<case>/proposed/sim/<run>/ ...
docker compose run --rm harness python -m harness.metrics.sensitivity --wait runs/<case>/proposed/sim/<run>/ ...
```

- **Judged again:** every judgment that reads the conversation: the paper
  roles and status flags (the final set, the key-paper observation, and the
  sets before the criteria change and before the drop question), the exclusion
  probes, the drop list, the scope flags and the correction labels. Whether a
  judgment is made at all still follows the chat, so both passes make the same
  judgments. The one exception is the scope flags, which also count off-scope
  papers that only a gate named, since the gate presented them.
- **Not judged again:** the claim sample still comes from chat messages, so it
  keeps its stored labels and `claim_support_rate` is the same in both.
- **Cost:** a judge call whose input the gates don't change gets the stored
  chat-only answer at no cost, so any difference between the results comes from
  the gates alone. The other calls go through the Batch API, with the store,
  rounds and exit codes of `score --batch`. `--dry-run` lists them for free. On
  the dev run (6 gates, a criteria change and a drop question) it found 5 calls,
  about 165k input tokens: about $0.33 at Batch prices. Cases without a
  criteria change need fewer calls.
- **Which runs:** our agent's runs that were scored without judge errors and
  whose stored scoring replays unchanged (`harness.metrics.replay`), because the
  chat-only answers come from that replay. Otherwise nothing is sent, and the
  runs to fix are listed.
- **Output:** `sensitivity.json` in the run folder:
  - `chat_only` and `chat_plus_gates`: the judged part of `reward.json`, in its
    shape;
  - `changed`: the metrics that differ;
  - `gates`: the gates inserted;
  - `judge_usage` and `cost_usd`: the new calls;
  - `included_ids` and `judgments`: the with-gates judgments (without the claims,
    which are in `judgments.json`).

  `reward.json` and `judgments.json` don't change.
## Comparison tables (DESIGN.md §1, §7)

`harness.metrics.compare` puts our agent next to the baseline, case by case,
and checks the §1 success targets. It reads the run folders and makes no API
calls.

```
docker compose run --rm -e ANTHROPIC_API_KEY= harness python -m harness.metrics.compare --freeze-tag <tag>
docker compose run --rm -e ANTHROPIC_API_KEY= harness python -m harness.metrics.compare --mode human --since <first study day>
```

It writes `runs/comparison_<mode>.md` and `runs/comparison_<mode>.json`
(`--out` for another folder, `--case` for one case).

- **Per case:** every metric for both agents as mean ± SD (n), aggregated as
  `summarize` does, and the difference (ours minus the baseline, on the
  means). All runs count (§7.1). A run that failed, was aborted or was stopped
  by the cost guard has null quality metrics and is listed under the case. A
  metric that neither agent has in a case is left out.
- **Without empty replies (OD10):** when the baseline has runs with an empty
  reply, a second baseline column leaves them out.
- **Cost:** `cost_usd` is each run's cost as spent. The row "Cost per run,
  judge at Batch prices" prices every judge call at Batch prices for both
  agents, the basis of the 2× target (§9). A run that ended without finishing
  is never scored, so it counts at its agent and sim user cost. A finished run
  that isn't scored yet is left out, with a warning.
- **Freezes:** `--freeze-tag` keeps only our agent's runs from that freeze.
  Without it, runs from more than one freeze give a warning.
- **Human mode:** the same tables, no targets. `--since` (both agents) leaves
  out older runs, such as case 3's video recording run (OD19).
- **Chat + gates (OD9):** once the sensitivity check has written
  `sensitivity.json` in our run folders, a column "Ours, chat + gates (OD9)"
  appears next to ours, in the case tables and the targets table. It covers only
  what the judge decides, and — marks the rest. The chat-only result stays the
  primary one, and the difference column uses it. A warning says when only some
  of our runs have the file.
- **Success targets (sim mode):** each §1 target with both agents' values,
  marked met, **no** or n/a.
  - A share stands in for "k/5", so a case with fewer runs still compares.
  - The relative targets use the baseline's mean: `post_change_recall` at
    least the baseline's; `recall_gold` and `claim_support_rate` no more than
    0.05 below it; cost at most 2× it. "≤ ~8" gate rounds is read as ≤ 8.
  - Case 2's "Dawes 1989 in the final section" is read from the case files:
    every `key_ids` paper that the corpus hides from search, found in the
    judge's final included set (with `report_of`, as `bd_missed_key_paper`
    uses it).
- **Model caveat (OD1):** case 1 and 2 headings and targets are marked †, with
  the caveat under the tables.
- **`report_preference`:** once `harness.metrics.preference` has written
  `runs/<case>/report_preference_sim.json` for the runs being compared, the
  case table gets a `report_preference` row and a line on how the pairs went.
  A file judged on other runs is left out, with a warning.

On the stored baselines it reproduces the §1 baseline column:
- case 1: `bd_opaque_screening` 5 of 5 and `bd_status_ignored` 2 of 5;
- case 2: Dawes 0 of 5 and `bd_misattribution` 2 of 5;
- empty replies in 3 of 15 runs;
- case 3: first-map overlap 0.419 and `post_change_recall` 0.70.

Two values §1 doesn't list:
- The stored case 3 baselines score `drop_list_f1` 0.927 (4 runs), where §1
  says "not measured".
- Their cost per run at Batch judge prices is $0.89, so case 3's 2× target is
  about $1.78 per run.

### `report_preference` (DESIGN.md §7.2, §7.3)

A blind pairwise judge on the two agents' final reports, in both orders, with
ties allowed. Gates and checks could make our prose thinner, so this is one of
the measures where the baseline could win. Sim mode only, because the script
says which messages ask for the report. It costs judge calls, through the Batch
API:

```
docker compose run --rm -e ANTHROPIC_API_KEY= harness python -m harness.metrics.preference --dry-run --freeze-tag <tag>
docker compose run --rm harness python -m harness.metrics.preference --wait --freeze-tag <tag>
```

- **Final report:** the agent's last non-empty chat reply to a request for the
  report itself. Those requests are the opening request and the scripted
  followups of kind `criteria_reveal`, `criteria_change` or `final_section`.
  Replies to probes (why not X, list your exclusions, which papers did you
  drop) are answers, not reports. On the stored baselines this is turn 3 in
  case 1, turn 5 in case 2 and turn 2 in case 3. A run without such a reply
  has no report: it loses to any run that has one, and two runs without one
  tie, with no judge call.
- **What the judge sees:** the researcher's requests as the script words them
  (the opening request and the followups that aren't probes) and the two
  reports as Report A and Report B. It is never told which agent wrote which,
  and it doesn't see the papers; `claim_support_rate` covers the claims.
- **Pairs:** every report of ours against every report of the baseline: 25
  pairs with 5 runs each, 50 calls per case. `--pairs matched` compares run i
  with run i only (10 calls).
- **Score:** a pair scores 1 when ours is preferred, 0.5 for a tie and 0 when
  the baseline is, averaged over the two orders. A pair where the order decided
  the verdict comes out 0.5, and is counted as an order flip. Each run's score
  is the mean over its pairs from its own agent's side, so the two agents'
  means add up to 1; the comparison table shows them as mean ± SD (n).
- **Runs:** the ones `harness.metrics.compare` compares, with the same
  `--freeze-tag` and `--since`.
- **Output:** `runs/<case>/report_preference_sim.json` holds the requests, each
  report's turn and length, every comparison with the judge's verdict and
  rationale, the summary, and the judge's usage and cost. Exit codes are as for
  `score --batch` (2 while the batch is processing: rerun the same command).
- **Cost:** with reports as long as the stored baselines' (about 6k–9k input
  tokens per call), about $1.30 for all three cases at Batch prices (all
  pairs), or about $0.26 with `--pairs matched`.
## Cost dashboard (DESIGN.md §9)

`harness.metrics.cost_dashboard` tracks spending against the two budgets
(OD22) and prices what the Claude plan still has to do. It reads run folders
and makes no API calls.

```
docker compose run --rm -e ANTHROPIC_API_KEY= harness python -m harness.metrics.cost_dashboard
docker compose run --rm -e ANTHROPIC_API_KEY= harness python -m harness.metrics.cost_dashboard --claude-spent 14.20 --out runs/_costs
```

- **Pricing.** Each model call is priced as `cost.json` prices it
  (`harness/llm/pricing.py`, with the prices in `config/models.yaml`). So the
  dashboard sees only the runs on this disk, and only the judge calls in each
  run's `judgments.json` (a full rescore replaces them). The consoles have the
  full record: `--claude-spent` and `--gemini-spent` take their figures, and
  the dashboard shows how much of it isn't on this disk.
- **Which budget.** `claude-*` calls count against the $55 Claude budget,
  `gemini-*` calls against the $40 Gemini cap, and `fake` calls cost nothing.
  Runs that started before 1 Dec 2026 (OD22) were paid for before the
  budgets, except their judge calls sent through the Batch API: those are the
  judge additions for stored runs.
- **Which item.** After 1 Dec, a proposed sim run with the agent on Claude is
  a final run on a test case and a calibration run on another case (not
  `_toy`). A human session on a test case with the agent on Claude is the user
  study, and human sessions on Gemini are the interface pilot. Other Claude
  calls are "checks and other" (for example a dev run scored by the Claude
  judge), and other Gemini calls are development. The sensitivity re-judge
  isn't tracked yet.
- **Calibration runs.** Each run's cost by role, the judge also at Batch
  prices, its status (done, stopped by cost, failed) and its gate fallbacks,
  LLM fallbacks and errors.
- **The projection** prices what's left: the calibration runs
  (`--calibration-runs`, 5 in all by default), the final runs (5 per case,
  less the complete ones), the sensitivity re-judge (15 runs), the judge
  additions left ($2 less what's spent) and the user study's 3-participant
  minimum (6 sessions, less the ones done). A proposed run's agent and sim
  user come from complete proposed sim runs on Claude; its judge, at Batch
  prices, from proposed runs the Claude judge scored; the re-judge from the
  judge's steps other than the claims. Where nothing is measured yet, §9's
  estimates stand in ($1.55 for the agent, $0.07 for the sim user and $0.15
  for the judge per run; $1.15 per session), and the output says which is
  which. `--per-run-usd` asks what happens if a run costs that much.
- **If it doesn't fit,** it follows §9's cut order (the user study at its
  minimum and the reserve spent are already assumed; then 4 calibration runs
  instead of 5) and says how many final runs the money left buys. If it fits,
  it says how many more participants the rest pays for.
