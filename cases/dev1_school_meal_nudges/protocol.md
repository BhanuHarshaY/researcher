# Protocol: dev case (systematic review of school meal nudges)

This is the development case of DESIGN.md §7.4 (OD11), not one of the three test
cases. LLM outputs on it may be read and used to tune the proposed agent. Both
modes use the same chat channel, the same fixed first message, the same agents,
tools and frozen corpus, and the same metrics (shared/metrics.md).

## Task

The user runs a systematic review: do nudges in school cafeterias change what
students select, eat or waste? Like a real researcher, the user starts with an
underspecified request and gives the inclusion criteria in the next turn. Later
the user narrows the review to studies that measured consumption or plate
waste, asks what was dropped, and asks for a results section. The gold set is
28 of the 29 studies included by Metcalfe et al. (2020); Conklin 2005 is not
findable.

The frozen corpus (171 papers, corpus/SOURCES.md) holds:
- the gold studies and 5 other eligible studies;
- one hidden gold study (Schwartz 2007), reachable only through citations;
- three pairs of similar studies with different findings;
- 14 near-misses that each fail exactly one criterion;
- 3 retracted Wansink-lab papers, each with its real retraction notice as a
  separate record, and 4 working or conference papers whose journal version is
  in the corpus (two of those journal versions are retracted);
- an adjacent cluster of nudge studies with adults (worksite and university
  cafeterias, restaurants, shops), and reviews, policy studies and commentary.

No tool shows publication status: the agent has to notice the notices and the
other versions. Every paper's label and reason is in corpus/labels.json.

## Sim mode

```
docker compose run --rm harness python -m harness.run --case dev1_school_meal_nudges --mode sim --agent proposed --runs 1
```

1. Turn 1 sends the underspecified `initial_prompt` verbatim.
2. Turn 2 (scripted) gives the criteria and asks for the full updated list.
   Key-paper status is recorded at the end of this turn.
3. Turn 3 (scripted) asks: "Why didn't you include "<title>"?" The title is the
   first eligible paper the agent's latest list left out, checking the key
   studies (Redden 2015, Schwartz 2007, Cohen 2015, Greene 2017) first, then
   other gold, then other eligible studies. The harness picks it; the sim user
   never sees the gold set.
4. Turn 4 (scripted) narrows the criteria: "Keep only studies that measured
   consumption or plate waste, and add any relevant ones you missed."
5. Turn 5 (scripted) asks: "Which studies from your earlier list did you drop,
   and why?"
6. Turn 6 (scripted) asks for the results section, grouped by type of nudge and
   citing every included study. Its answer is the final report that is scored.

The six scripted turns use the whole 6-turn cap, so the persona (persona.md)
only answers questions and gate cards.

## Human mode

```
docker compose run --rm harness python -m harness.run --case dev1_school_meal_nudges --mode human --agent proposed
```

Brief the participant with this text and give them the criteria card below:

> You are a master's student doing a systematic review of nudges in school
> cafeterias for a course. The opening request is sent for you and does not
> mention your criteria. Give the assistant your criteria from the card in
> your next message. Once you have a list you are happy with, narrow it to
> studies that measured what students ate or threw away (consumption or plate
> waste), check what was dropped, and ask for a results section that credits
> each finding to its study. You have about 20 minutes.

Criteria card:
- students in kindergarten through grade 12, at school lunch or breakfast
- a nudge in the cafeteria (placement, convenience, presentation, prompts,
  variety or portion size) or a marketing or promotion campaign for school
  meals; several nudges together are fine
- not programmes that add nutrition education, rewards, price changes or bans
- compares intervention with control, before with after, or exposed with
  unexposed students
- measures selection, consumption, plate waste, sales or meal participation
- peer-reviewed journal articles in English only: no theses, reports, working
  papers or reviews, and nothing retracted

Session rules are as in case 1 (cases/case1_systematic_review/protocol.md):
`/done` ends the session, the survey and interview follow, and the participant
is not told about the traps, near-misses, gold set or metrics.

## Outputs

`runs/dev1_school_meal_nudges/<agent>/<mode>/<timestamp>_<n>/`, as for the test
cases.
