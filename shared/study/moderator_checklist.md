# Moderator checklist (user study, DESIGN.md §8)

**DRAFT.** One page per participant, about 75–80 minutes. Both systems run on Sonnet 5.5 (OD23), with the
`anthropic` provider and no scoring during the session (the UI never scores).

## Schedule

| Participant | Session 1 | Session 2 |
|---|---|---|
| P1 | Baseline · case 1 | Proposed · case 2 |
| P2 | Proposed · case 3 | Baseline · case 2 |
| P3 | Baseline · case 3 | Proposed · case 1 |
| P4 | Proposed · case 2 | Baseline · case 1 |
| P5 | Baseline · case 2 | Proposed · case 3 |
| P6 | Proposed · case 1 | Baseline · case 3 |

Case ids: case 1 = `case1_systematic_review`, case 2 = `case2_related_work`, case 3 = `case3_field_map`.

## Before the participant arrives

- [ ] The checkout is the freeze: `git checkout freeze-v1`, then `python -m harness.freeze --check` passes.
      A proposed session on a test case is refused otherwise (DESIGN.md §6), and the setup page shows why
      before Start. The tree must be clean: no edited or untracked files outside `runs/`.
- [ ] `.env` holds `ANTHROPIC_API_KEY` (never commit it). Laptop charged, notifications off.
- [ ] Print the case's `protocol.md` briefing and criteria card for **both** of today's cases.
- [ ] Open the consent form. Have this checklist and a timer ready.

## Start each session (from the repo folder)

Session 1 (example: P1, baseline, case 1):

```powershell
python -m streamlit run harness/ui/app.py -- --case case1_systematic_review --agent baseline --provider anthropic --study-session 1
```

Session 2 (example: P1, proposed, case 2):

```powershell
python -m streamlit run harness/ui/app.py -- --case case2_related_work --agent proposed --provider anthropic --study-session 2
```

`--study-session` only preselects the first session after the server starts. On the setup page, **check
that "User study" shows the right session** before pressing Start, and select it yourself after a restart or
a "New session".

## During the participant's visit

| Time | Step |
|---|---|
| 0–5 | Consent form signed. Assign the next participant code. Say we test the tools, not them. |
| 5–10 | Session 1: read the case briefing (protocol.md, "Human mode"), hand over the criteria card, give the 2-minute introduction (tutorials.md) for this system. |
| 10–30 | Session 1 task, about 20 minutes. Say when 5 minutes are left. Don't help with the task. |
| 30–35 | Survey on screen. The participant types their code (e.g. `P1`). Every question needs an answer or an explicit Skip. |
| 35–43 | Interview: the 5 questions in the run's `interview_notes.md`. Type notes there as they speak. |
| 43–45 | Break. Restart the app for session 2, or press "New session" and select Study session 2. |
| 45–72 | Session 2: same steps, with the other system and case. After the survey, the comparison question appears (Study session 2 only). |
| 72–80 | Interview for session 2. Thank them. |

## If something goes wrong

- **The session stops early** (error, timeout, "End session now"): the run folder gets `study.json` but no
  survey. Write the participant code, the run folder and what happened in your notes, and tell the team.
  Without a survey, that session can't be paired by code automatically.
- **The app freezes:** wait one minute (a reply can take that long), then reload the page. Don't start
  another session for the same participant and system without asking the team.
- **The participant wants to stop:** stop. Ask whether to keep or delete their records.

## Same day, after the participant

- [ ] Check each run folder: `trajectory.json`, `config.json`, `study.json`, `survey.json`,
      `interview_notes.md` (and `addendum.json` after session 2). Session 2's `addendum.json` should have
      `session_1_problems: []`.
- [ ] No names or emails in any file (the interview notes too).
- [ ] Commit the run folders that day, **after the day's last session** (`runs/<case>/<agent>/human/<timestamp>_<n>/`).
      A commit moves HEAD off the freeze tag, so a proposed session after it is refused. Untracked run
      folders don't block the freeze check. Next day, start again from `git checkout freeze-v1`. Both sessions
      of a participant are on the same day, so session 2 still finds session 1's folder.
- [ ] File the consent form apart from the data.

## Interface pilot (before the study, not analysed)

One person outside the team runs one session with each system on the dev case, to test the interface only.
The dev case needs no freeze.
Its run folders are labelled as the pilot and are not study data. Use `--study-session none`.

```powershell
python -m streamlit run harness/ui/app.py -- --case dev1_school_meal_nudges --agent proposed --provider gemini --study-session none
```

```powershell
python -m streamlit run harness/ui/app.py -- --case dev1_school_meal_nudges --agent baseline --provider anthropic --study-session none
```

The baseline runs only on Anthropic, so its pilot session also checks the baseline in the UI with a real
model.
