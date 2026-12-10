# User-study addendum (DESIGN.md §8, OD16)

`shared/survey_interview.md` stays as submitted. The user study adds one
comparative question, asked only **after a participant's second session**,
right after that session's survey. The Streamlit survey form shows it when the
session was started as "Study session 2".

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
| `participant_id` | As entered in the survey |
| `study_session` | Always 2 |
| `case`, `agent` | This run's case and agent |
| `choice` | `session_1`, `session_2`, `no_preference`, or `null` if skipped |
| `preferred_agent` | `baseline` or `proposed` (session 1 used the other agent); `null` for no preference or a skip |
| `reason` | Free text, or `null` if skipped |
| `skipped` | Which parts the participant chose to skip: `choice`, `reason` |

**Skips in the survey.** `survey.json` (both the terminal survey and the
Streamlit form) has a `skipped` list naming each question the participant
chose to skip: NASA-TLX keys (`mental_demand`, ...) and `likert_<n>`. A `null`
answer that is not in the list was never reached (the survey was stopped or
timed out; `completed` is then `false`).
