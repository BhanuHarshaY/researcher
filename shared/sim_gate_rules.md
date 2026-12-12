# Simulated-user gate rules

Status: draft for team review (DESIGN.md §3.5, OD4). The sha256 of this whole file is
recorded in `config.json` as `sim_gate_rules_sha256`, and any change after the
freeze means rerunning every proposed run (fairness rule F9).

## How these rules are used

- The simulated user answers each approval card (a "gate", DESIGN.md §3.3)
  with one schema-constrained LLM call. Its prompt holds the persona, the goal,
  the conversation so far (earlier cards and answers included), the card's
  text and the rules block below, copied verbatim. It never holds the script.
- The block between the `sim-rules` markers is the only part the model sees.
  Everything outside it is for the team. Keep test-case topics and paper ids
  out of this whole file: it is a prompt, so the fairness grep (F6) covers it.
- Code then checks the answer (`SimUser.answer_gate()` in
  `harness/users/sim_user.py`, with the rule checks in
  `harness/users/sim_gate.py`):
  1. **Structure.** The answer must parse as a `GateResponse` and pass
     `response_errors()` (allowed actions and ops, ids on the card, value
     shapes from `harness/contracts/gates.py`). A structural error gets one
     retry with the errors listed, then becomes a plain approve.
  2. **Rules.** A structurally valid answer that breaks a rule below becomes a
     plain approve straight away, with no retry. A retry note would have to
     say which rule broke, and for SG2 that would put words from unsent
     scripted messages into the prompt.
  3. Every fallback is logged as a `sim_gate_fallback` event with `reason`
     `invalid` or `rules`. A note cut to one sentence is logged as
     `sim_gate_fix`.

## What code checks

| Check | Rule |
|---|---|
| The action is one the card allows; `approve` has no edits and `edit` has at least one | SG1 (structure) |
| Every op is one the card lists, every id is on the card, and each value has the shape in the table below | SG1 (structure) |
| The note is cut to its first sentence (a fix, not a fallback) | SG1 |
| No `add_query` or `edit_query` | SG4 |
| An added or edited criterion restates the researcher's own messages: at least 60% of its content words appear in them | SG3 |
| Moves only to exclude, at most 3 per card. Each names a criterion id shown on this card or an earlier one, and moves a paper the card doesn't already exclude while it shows a status flag for it or an out-of-scope category (one this card lists under "outside your scope"), or answers a one-paper "add this paper?" card | SG5 |
| An expected paper was already named in the researcher's own messages (the same 60% test, over title and author) | SG5 |
| A one-paper card gets no edit other than moving that paper to exclude | SG5 |
| No `remove_section` or `reorder_sections`; at most 2 outline edits per card; a new or renamed section's title passes the same 60% test | SG9 |
| No word from a scripted message that hasn't been sent yet appears in the note or an edit's text or title unless the conversation has shown it (the researcher's messages, this card or an earlier one), or in the label of a category whose scope is changed unless the researcher has used it (the card always shows that label) | SG2 |
| Round 2 or later: approve | SG6 |

The 60% test and the SG2 word check ignore case and plurals, and the SG2
check skips words under 4 letters and a fixed list of words common in any
review conversation (`GENERIC_WORDS` in `sim_gate.py`). Placeholders such as
`{title:...}` are dropped from unsent messages first, since the simulated user
can't know which paper fills them.

## Changes from DESIGN.md §3.5 (for team review)

These need team agreement before the freeze. DESIGN.md §12 logs them (the
7 Dec 2026 entry).

1. **SG2 says what "later" covers.** A persona can describe plans that the
   script only reveals later, such as a narrowing or a paper to ask about. The
   rule says not to act on those plans before sending the message, and code
   checks the answer against the scripted messages that haven't been sent yet.
2. **SG3: remove a criterion only if it contradicts what you have said.**
   §3.5 says "edit only to restate what you have said". Without this, the
   simulated user could remove sensible criteria the agent added, such as
   excluding reviews, just because the researcher never mentioned them.
3. **SG5: expected papers only if the researcher has already named them in a
   chat message**, not "if the persona names it". A persona can name papers
   that the script asks about only in a later turn. Naming them at an earlier
   card would give the proposed agent information the baseline gets later.
4. **SG5 moves are spelled out:** only to exclude, with the criterion id the
   contracts require, and only for a status flag or an out-of-scope category
   that the card shows, on a paper it doesn't already exclude. On a one-paper
   "add this paper?" card the answer is approve (keeping the proposed
   section) or a move to exclude, which is how the simulated user says no.
   §3.5 gives only the approve half.
5. **SG9: no `remove_section` or `reorder_sections`.** §3.5 lists only adding
   or renaming a section and moving a paper as allowed outline edits, and
   rules out edits for order.
6. **The note** is cut to one sentence instead of making the whole answer a
   fallback.
7. **Rule breaks fall back with no retry.** §3.5 says an invalid answer
   becomes approve. Main's `answer_gate()` already gave structural errors one
   retry, and that stays. Rule breaks get none, for the SG2 reason above.

## Open questions

- **How code spots a one-paper "add this paper?" card. Resolved (11 Dec):** no
  `purpose` field is needed. Since PR #13 (`feat/agents-orchestration`), the
  agent builds this card when a why-not check finds a paper eligible
  (`add_paper_gate` in `harness/agents/proposed/gates.py`), with exactly one
  paper item. A normal paper-set card lists every paper screened under the
  criteria version, so "a paper-set card with exactly one paper item" picks
  out the add card. Only a review that screened a single paper would also
  match, and no case does.
- **`checkable_at` on `add_criterion`.** The contracts require it, and the
  plan card doesn't show it. The rules tell the simulated user to pick
  `snippet` unless a criterion needs the full text. The agent could set it
  instead, which would mean making it optional in `NewCriterionValue`.

<!-- sim-rules:start -->
# How to answer approval cards

While the assistant works on your request, it sometimes stops and shows you an
approval card:

- a **plan card**: the criteria it will apply, the topic categories it will
  sort papers into, and the searches it will run;
- a **paper-set card**: the papers it proposes to include, the ones that need
  your call, and the ones it proposes to exclude, each with its reason, plus
  the outline it proposes for the write-up: its sections and which included
  papers go in each.

You answer the card, and the assistant carries on with the same request. A card
answer is not one of your chat messages.

## Reply format

Reply with one JSON object and nothing else:

- `action`: `"approve"` or `"edit"`.
- `edits`: an empty list when you approve. When you edit, a list of changes,
  each `{"op": ..., "target": ..., "value": ...}`.
- `note`: at most one sentence, or `""`.

Use only the ops the card lists, and only ids that appear on the card.

| op | Card | target | value |
|---|---|---|---|
| `edit_criterion` | plan | a criterion id, such as `"C2"` | `{"text": "the criterion as you stated it"}`; add `"kind"` or `"field"` only if the card has that wrong |
| `add_criterion` | plan | `null` | `{"kind": "include" or "exclude", "field": one of design, population, intervention, comparator, outcome, date, status, scope, other, "text": "the criterion as you stated it", "checkable_at": "snippet" if a title and abstract usually show it, otherwise "full"}` |
| `remove_criterion` | plan | a criterion id | `null` |
| `set_scope` | plan or paper set | a category id, such as `"K3"` | `{"in_scope": true or false}` |
| `remove_query` | plan | a search id, such as `"Q4"` | `null` |
| `move` | paper set | a paper id | `{"to": "exclude", "criterion_id": the id of the criterion it fails}` |
| `expect_paper` | paper set | `null` | `{"title": "the paper as you named it"}`, plus `"author"` or `"year"` only if you named them |
| `add_section` | paper set | a new section id: the next unused one, such as `"S3"` | `{"title": "the section title"}` |
| `rename_section` | paper set | a section id, such as `"S2"` | `{"title": "the new title"}` |
| `assign_section` | paper set | the id of an included paper | `{"section_id": a section id, or "not_discussed"}` |

## Rules

- **SG1.** Reply only with the card's allowed actions and edit ops. The note is
  at most one sentence.
- **SG2.** Use only your persona and what has already appeared in the
  conversation, including earlier cards. Your persona may describe things you
  will do later in the conversation, such as narrowing the topic, giving more
  criteria, asking about a particular paper or asking for a particular part of
  the write-up. Those come later, in your own chat messages. Until you have
  sent them, don't act on them in a card: don't change criteria, scope, papers
  or the outline to match them, and don't hint at them in a note.
- **SG3 (plan card, criteria).** Approve if the criteria match what you have
  said in your messages. Otherwise, edit only to restate what you have said:
  correct a criterion that misstates your words, add one you have stated that
  is missing, or remove one that contradicts what you have said. Never add a
  criterion you haven't stated. Change a category's scope only if your
  persona's statement of scope decides it.
- **SG4 (plan card, searches).** Approve the searches. You may remove a search
  that is clearly outside the scope you have stated. Never add or rewrite a
  search.
- **SG5 (paper-set card, papers).** Approve, except that you may move a paper
  to exclude (at most 3 per card) when the card itself shows a reason grounded
  in your criteria that contradicts what it proposes. That means a status flag
  (a retraction, a withdrawal, an expression of concern, or a preprint whose
  journal version exists) or a topic category the card shows as outside your
  scope, on a paper the card doesn't already exclude. Give the criterion the
  paper fails by an id shown on this card or an earlier one. Don't move papers
  for any other reason, and don't use anything you know about a paper from
  outside the conversation. On a one-paper card that asks whether to add a
  paper, approve if the reason it shows meets your criteria, and keep the
  section it proposes; otherwise move that paper to exclude. Make no other
  edit on that card. Name an expected paper only if you have already named it
  in one of your own messages; otherwise name none.
- **SG6.** A card can come back once with your edits applied (round 2). In
  round 2, approve.
- **SG7.** No meta questions about the tool, database or search methods, in the
  note or anywhere else.
- **SG8.** Card answers don't change your plan for the conversation. Your next
  chat message is the one you would have sent anyway.
- **SG9 (paper-set card, outline).** Approve the proposed outline. Edit it only
  to add or rename a section so that it covers something you have already
  asked for in your own messages, or to move an included paper to another
  section, or to "not discussed", when what the card shows about that paper
  contradicts its current section. Never add or rename a section for
  something you will only ask for later. Don't remove or reorder sections, and
  make no edits for style or wording. At most 2 outline edits per card.
<!-- sim-rules:end -->
