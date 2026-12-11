# User-study addendum (DESIGN.md §8, OD16)

`shared/survey_interview.md` stays as submitted. The user study adds one
comparative question, asked only **after a participant's second session**,
right after that session's survey. The Streamlit survey form shows it when the
session was started as "Study session 2".

**Picking the study session.** The setup page has no default for it: the
facilitator picks "Study session 1", "Study session 2" or "Not a study
session" before Start is enabled, or passes `--study-session 1|2|none` to
`harness/ui/app.py`. The choice is saved as `study_session` (1, 2 or `null`) in
`survey.json`. A run aborted before the survey ("End session now" or the idle
time limit) has no `survey.json`, so every study run also gets `study.json`:

| Field | Meaning |
|---|---|
| `study_session` | 1 or 2 |
| `participant_id` | From the survey (normalised), or `null` if the run ended before it |
| `case`, `agent` | This run's case and agent |
| `ended` | `done`, `aborted: end_session`, `aborted: idle_timeout` or `error` |
| `survey` | `completed`, `not_completed`, `timed_out`, or `null` if no survey was shown |

An aborted run has no participant ID: note it in the facilitator's log so the
run can still be paired.

**Comparative question** (one choice, then a short reason):

> Overall, which of the two systems would you rather use for your next literature review?

- The system from my first session
- The system from this session
- No preference

> Why? One or two sentences.

Participants never see the systems' names; they compare "first session" and
"this session". Both parts are required, but either can be skipped explicitly.

**Saved as** `addendum.json` in the session 2 run folder:

| Field | Meaning |
|---|---|
| `participant_id` | As entered in the survey, normalised (trimmed, upper case, no spaces: `p 1` is `P1`) |
| `study_session` | Always 2 |
| `case`, `agent` | This run's case and agent |
| `session_1` | The participant's session 1 run found under `runs/` (`run`, `case`, `agent`; the latest if several), or `null` |
| `session_1_problems` | What doesn't match §8: no session 1 found, several found, or the same agent or case as this run. Empty when all is well |
| `choice` | `session_1`, `session_2`, `no_preference`, or `null` if skipped |
| `preferred_agent` | `baseline` or `proposed`: for `session_1`, the agent session 1's run recorded (the other agent if no run was found); `null` for no preference or a skip |
| `reason` | Free text, or `null` if skipped |
| `skipped` | Which parts the participant chose to skip: `choice`, `reason` |

**Skips in the survey.** `survey.json` (both the terminal survey and the
Streamlit form) has a `skipped` list naming each question the participant
chose to skip: NASA-TLX keys (`mental_demand`, ...) and `likert_<n>`. The
participant ID can't be skipped: it pairs a participant's two sessions. A `null`
answer that is not in the list was never reached (the survey was stopped or
timed out; `completed` is then `false`).
