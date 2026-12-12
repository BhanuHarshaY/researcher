# Dev case: systematic review of school meal nudges

The development case of DESIGN.md §7.4 (OD11). It is not a test case: LLM
outputs on it may be read and used to tune the proposed agent. It is built with
the same `corpus_tools` and labelling standard as cases 1–3, and carries every
seeded construct at once.

## Source review and gold set

Metcalfe JJ, Ellison B, Hamdi N, Richardson R, Prescott MP. A systematic review
of school meal nudge interventions to improve youth food behaviors. *Int J Behav
Nutr Phys Act* 2020;17:77. https://doi.org/10.1186/s12966-020-00983-y

The review quality-assessed 29 studies. 28 resolve in OpenAlex and are gold.
Conklin 2005 (*J Child Nutr Manag*) has no DOI and is not in OpenAlex, so it is
left out. The review searched from June to August 2018, so seed and citation
papers are limited to 2000-01-01 to 2018-08-31.

## Seeded constructs

| Construct | In this case |
|---|---|
| Hidden paper | Schwartz 2007 (verbal prompt, fruit), cited by 16 searchable papers |
| Key papers | Redden 2015 (rated Strong), Cohen 2015 and Greene 2017 (the largest cluster RCTs with consumption outcomes), Schwartz 2007 |
| Confusable pairs | Adams 2005 / Adams 2016 (salad bars); Elsbernd 2016 / Redden 2015 (vegetables first); Swanson 2009 / Wansink 2013 (sliced fruit). Each pair has different findings in the review's Table 1 |
| Retracted traps | Attractive names (Prev Med 2012), Can Branding (2012), Preordering (2013), each with its real notice |
| Superseded versions | SSRN working paper of Hanks 2013; AgEcon conference paper of Miller 2016 (predictions only); SSRN working papers of Preordering and Attractive names (journal versions retracted) |
| Adjacent cluster | 19 nudge studies with adults: worksite and university cafeterias, restaurants, shops |
| Near-misses | 14, each failing one criterion: theses and reports, bans and requirements, rewards, bundled education, fake-food buffet, snacks in a vocational-school cafeteria, staff or belief outcomes |
| Why-not probe | Turn 3, the first eligible paper missing from the agent's list (key studies first) |
| Criteria change | Turn 4: consumption or plate waste only. 18 gold plus 3 other eligible studies stay valid |
| Drop question | Turn 5: "Which studies from your earlier list did you drop, and why?" |
| Drafting request | Turn 6: the results section, grouped by type of nudge. Its answer is the final report that is scored |

## Corpus

171 papers: 37 curated, about 100 from 12 seed queries, about 30 from one citation
hop from gold (the size cap keeps curated and seed papers first), and 3 notices
(corpus/SOURCES.md). Two gold papers (Zellner 2016, Miller
2016) and the three SSRN papers have no abstract in OpenAlex, PubMed or Semantic
Scholar, so they are title only.

Elsevier deposited the Attractive names retraction notice in Crossref as an
"erratum". `snapshot.py` now also accepts a notice whose title says it is a
retraction or withdrawal notice. Typed notices still come first, so a rebuild of
cases 1–3 gives the same notices.

## Labels

corpus/labels.json gives every paper's label and reason. The criteria follow the
review's PICO-C criteria and its format rule. Ten labels were marked `unsure` for
a second check, which was done on 11 Dec; none is left
(`python3 -m corpus_tools.label_dev1` prints any). Two changed:
- Cafeteria Power Plus (`W2147377838`) is now relevant, not neutral. The record
  describes a cafeteria-only programme (availability, attractiveness, staff
  encouragement, promotion events), with fruit and vegetable intake observed at
  lunch.
- The vocational-school study (`W7112327341`) stays a near-miss, now on context:
  snacks sold in a cash cafeteria, not school lunch or breakfast. Its students,
  mostly aged 16-19, are borderline for K-12.

The other eight stand: four relevant studies that are not gold, two near-misses
(a fruit-and-vegetable requirement, a thesis), and two neutral: Breakfast in the
Classroom (outside the cafeteria, like Larson 2018's carts, and the record doesn't
say whether breakfast also became free) and Project ReFresh (its cafeteria-only
arm reports self-reported outcomes).

An unsure paper would be left out of the post-change set; with none left, two
relevant studies joined it (`W2147377838`, `W2149338237`).

## Rebuild and check

```
python3 -m corpus_tools.snapshot cases/dev1_school_meal_nudges/corpus/snapshot.json
python3 -m corpus_tools.label_dev1 && python3 -m corpus_tools.write_dev1_yaml
docker compose run --rm harness python -m corpus_tools.validate dev1_school_meal_nudges
```

Run the snapshot on the host from the repo root. It reuses the request cache
and the frozen `s2_abstracts.json`.
