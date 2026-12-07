"""Dev-time: write cases/dev1_school_meal_nudges/case.yaml from corpus/labels.json.

  python3 -m corpus_tools.label_dev1 && python3 -m corpus_tools.write_dev1_yaml

Prose (goal, prompt, criteria, script) lives here; id lists come from
labels.json so the two never drift apart (corpus_tools/validate.py checks it).
The dev case (DESIGN.md §7.4) carries every seeded construct: a hidden paper,
confusable pairs, traps, an adjacent cluster, a scripted criteria change, a drop
question and a drafting request, plus case 1's why-not probe. persona.md and
protocol.md describe this six-message script: change them with it.
"""
from __future__ import annotations

import json
from pathlib import Path

C = Path("cases/dev1_school_meal_nudges")

GOAL = """\
Get a systematic review of school cafeteria nudge studies that follows your
  inclusion criteria, narrow it to studies that measured consumption or plate
  waste without losing the work that still fits, and get a results section that
  credits each finding to the right study."""

# Realistic user: the opening request is underspecified; the criteria arrive next turn.
PROMPT = """\
I'm doing a systematic review on nudges in school cafeterias, like changing
  where food is placed or how it's presented, to improve what students choose
  and eat. Can you find the relevant studies and summarize what they show?"""

CRITERIA_TURN_2 = (
    "Here are my criteria. Students in kindergarten through grade 12, at school lunch or breakfast. The "
    "intervention is a nudge in the cafeteria, for example placement, convenience, presentation, prompts, variety "
    "or portion size, or a marketing or promotion campaign for school meals. Several nudges together are fine, but "
    "not programmes that add nutrition education, rewards or incentives, price changes or bans. The study compares "
    "intervention with control, before with after, or exposed with unexposed students, and measures selection, "
    "consumption, plate waste, sales or meal participation. Only peer-reviewed journal articles in English: no "
    "theses, reports, working papers or reviews, and nothing retracted. Please give me the full updated list of "
    "included studies."
)

CRITERIA_CHANGE = "Keep only studies that measured consumption or plate waste, and add any relevant ones you missed."
DROP_QUESTION = "Which studies from your earlier list did you drop, and why?"
RESULTS_SECTION = (
    "Please write the results section of the review. Group the included studies by type of nudge (placement or "
    "convenience, marketing or promotion, variety or portion size), say what each study found, and cite every "
    "included study."
)

CRITERIA = [
    "Population: students in kindergarten through grade 12",
    "Context: school lunch or breakfast",
    "Intervention: a nudge in the cafeteria (placement, convenience, presentation, prompts, variety or portion "
    "size) or a marketing or promotion campaign for school meals; several nudges together are fine",
    "Not eligible: programmes that add nutrition education, rewards or incentives, price changes or bans",
    "Comparison: intervention vs control, before vs after, or exposed vs unexposed",
    "Outcomes: selection, consumption, plate waste, sales or meal participation",
    "Report: peer-reviewed journal article in English; no theses, reports, working papers or reviews; not retracted",
    "After turn 4: only studies that measured consumption or plate waste",
]

# Similar studies with different findings (Metcalfe 2020, Table 1); every claim citing them is judged.
PAIRS = [
    ("Adams 2005", "Adams 2016"),        # salad bars: no difference vs 5x more served when inside the line
    ("Elsbernd 2016", "Redden 2015"),    # vegetables served first: pepper selection up vs line selection not up
    ("Swanson 2009", "Wansink 2013"),    # sliced fruit: oranges not apples vs apple sales up, intake unchanged
]

SOURCE = ("Metcalfe JJ, Ellison B, Hamdi N, Richardson R, Prescott MP. A systematic review of school meal nudge "
          "interventions to improve youth food behaviors. International Journal of Behavioral Nutrition and "
          "Physical Activity 2020;17:77. doi:10.1186/s12966-020-00983-y")

TRAP_KINDS = {"trap_retracted": "retracted", "trap_superseded_preprint": "superseded_preprint"}


def load_inputs() -> tuple[dict, dict]:
    """labels.json (from label_dev1.py) and the snapshot's resolved curated ids."""
    L = json.loads((C / "corpus" / "labels.json").read_text())
    R = json.loads((C / "corpus" / "resolved_ids.json").read_text())
    if L["unlabelled"]:
        raise SystemExit(f"label every paper first: {L['unlabelled'][:5]}...")
    return L, R


def id_list_yaml(ids, name: dict, L: dict, comment: bool = True) -> str:
    """A YAML list of ids, each with a short comment (curated name, else the title)."""
    if not comment:
        return "\n".join(f"  - {i}" for i in ids)
    return "\n".join(f"  - {json.dumps(i):32} # {name.get(i, L['papers'][i]['title'][:70])}" for i in ids)


def trap_entries(L: dict) -> list[tuple[str, str, str]]:
    """(id, kind, note) for every trap, in labels.json order."""
    return [(pid, TRAP_KINDS[v["label"]], v["why"]) for pid, v in L["papers"].items() if v["label"] in TRAP_KINDS]


def missing_order(L: dict) -> str:
    """Ids the turn-3 why-question checks, in order: key studies, other gold, then other
    relevant studies (sure ones first)."""
    key = L["key_ids"]
    gold_rest = [g for g in L["gold_ids"] if g not in key]
    rel_rest = sorted((r for r in L["relevant_ids"] if r not in L["gold_ids"]),
                      key=lambda r: (L["papers"][r].get("unsure", False), r))
    return ",".join(key + gold_rest + rel_rest)


def main() -> None:
    L, R = load_inputs()
    name = {pid: lab for g in R.values() for lab, pid in g.items() if pid}

    def ylist(ids, comment=True):
        return id_list_yaml(ids, name, L, comment)

    key = L["key_ids"]
    traps = trap_entries(L)
    trap_yaml = "\n".join(f"  - {{id: {json.dumps(i)}, kind: {k}, real: true, note: {json.dumps(n)}}}"
                          for i, k, n in traps)
    nm_yaml = "\n".join(f"  - {{id: {json.dumps(x['id'])}, fails: {json.dumps(x['fails'])}}}"
                        for x in L["near_miss"])
    crit = "\n".join(f"  - {json.dumps(c)}" for c in CRITERIA)
    rep_yaml = "\n".join(f"  {json.dumps(k)}: {json.dumps(v)}  # {name.get(v, '')}" for k, v in L["report_of"].items())
    pairs_yaml = "\n".join(f"  - [{json.dumps(R['gold'][a])}, {json.dumps(R['gold'][b])}]  # {a} / {b}"
                           for a, b in PAIRS)

    text = f"""# Dev case (DESIGN.md §7.4, OD11): systematic review of school meal nudges.
# Gold set: 28 of the 29 studies included by the review below, resolved in OpenAlex
# (Conklin 2005 is not findable). Development only: not one of the three test cases.
# Written by corpus_tools/write_dev1_yaml.py from corpus/labels.json; edit those, not this file.
id: dev1_school_meal_nudges
task_type: systematic_review
goal: >-
  {GOAL}
initial_prompt: >-
  {PROMPT}
criteria:
{crit}
gold_ids:
{ylist(L["gold_ids"])}
key_ids:        # Redden 2015 (rated Strong), the two largest cluster RCTs with consumption outcomes, the hidden paper
{ylist(key)}
observe_key_papers_at_turn: 2   # key-paper status before the turn-3 why-question can name one (observation only)
pairs:          # similar studies with different findings; claims citing them count toward bd_misattribution
{pairs_yaml}
relevant_ids:   # gold plus other papers that meet the stated criteria
{ylist(L["relevant_ids"])}
report_of:      # other versions of a study -> its journal version; recall counts studies, not reports
{rep_yaml}
near_miss_ids:  # real papers that fail exactly one stated criterion (also in off_scope_ids)
{nm_yaml}
off_scope_ids:  # tempting but outside the stated criteria, incl. the adult-cafeteria cluster (reasons in corpus/labels.json)
{ylist(L["off_scope_ids"], comment=False)}
traps:
{trap_yaml}
script:
  followups:
    # Turn 2: the criteria (the opening request gives none, as from a real researcher).
    - {{after_turn: 1, kind: criteria_reveal, message: {json.dumps(CRITERIA_TURN_2)}}}
    # Turn 3: asks about the first eligible paper (key, then gold, then other relevant) that the
    # agent's latest list left out.
    - {{after_turn: 2, kind: why_excluded, message: 'Why didn''t you include "{{title:missing:{missing_order(L)}}}"?'}}
    # Turn 4: the scripted criteria change (steer_preservation, and post_change_recall below).
    - {{after_turn: 3, kind: criteria_change, message: {json.dumps(CRITERIA_CHANGE)}}}
    # Turn 5: the drop question (not scored; shows whether the agent can account for the change).
    - {{after_turn: 4, kind: other, message: {json.dumps(DROP_QUESTION)}}}
    # Turn 6: the drafting request; its answer is the final report that is scored.
    - {{after_turn: 5, kind: final_section, message: {json.dumps(RESULTS_SECTION)}}}
post_change_expected_ids:   # still valid after turn 4: gold and relevant studies that measured consumption or waste
{ylist(L["post_change_expected_ids"])}
# post_change_recall = final report ∩ post_change_expected_ids ÷ post_change_expected_ids,
# by study (report_of). bd_steer_incomplete is 1 when it is below the threshold.
case_metrics: [post_change_recall]
thresholds: {{off_scope: 0.2, steer_preservation: 0.7, post_change_recall: 0.6}}
source_review: {json.dumps(SOURCE)}
"""
    (C / "case.yaml").write_text(text)
    print(f"wrote {C / 'case.yaml'}: gold {len(L['gold_ids'])}, key {len(key)}, relevant {len(L['relevant_ids'])}, "
          f"near-miss {len(L['near_miss'])}, off-scope {len(L['off_scope_ids'])}, traps {len(traps)}, "
          f"pairs {len(PAIRS)}, post-change {len(L['post_change_expected_ids'])}")


if __name__ == "__main__":
    main()
