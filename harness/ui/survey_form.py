"""The survey form's checks (DESIGN.md §8, OD16), kept free of Streamlit so
they are unit tested: every question needs an answer, "Skip" is an answer,
and skips are recorded.
"""
from __future__ import annotations

from harness.survey.addendum import CHOICES
from harness.survey.survey import LIKERT, NASA_TLX, likert_key, normalize_participant_id

SKIP = "Skip"
TLX_CHOICES = list(range(0, 101, 5))
STUDY_SESSIONS = {"Not a study session": None, "Study session 1": 1, "Study session 2": 2}
# --study-session values (app.py) -> the setup page's choice
STUDY_SESSION_ARGS = {"none": "Not a study session", "1": "Study session 1", "2": "Study session 2"}
CHOICE_LABELS = [label for _v, label in CHOICES]


def survey_answers(participant_id: str, tlx: dict, likert: dict,
                   addendum: dict | None = None) -> tuple[dict | None, list[str]]:
    """The form's values -> the answers UISession saves, or the questions still
    to answer. tlx {key: 0-100 | SKIP | None}, likert {n: 1-7 | SKIP | None}.
    addendum (session 2 only): {"choice": label | SKIP | None, "reason": str,
    "skip_reason": bool}."""
    problems, skipped = [], []
    pid = normalize_participant_id(participant_id)
    if not pid:
        problems.append("Participant ID")
    for key, label, *_ in NASA_TLX:
        v = tlx.get(key)
        if v is None:
            problems.append(label)
        elif v == SKIP:
            skipped.append(key)
    for n, *_ in LIKERT:
        v = likert.get(n)
        if v is None:
            problems.append(f"Statement {n}")
        elif v == SKIP:
            skipped.append(likert_key(n))

    add = None
    if addendum is not None:
        choice = addendum.get("choice")
        reason = (addendum.get("reason") or "").strip()
        add_skipped = []
        if choice is None:
            problems.append("Comparison")
        elif choice == SKIP:
            add_skipped.append("choice")
        if not reason:
            if addendum.get("skip_reason"):
                add_skipped.append("reason")
            else:
                problems.append("Comparison: why")
        values = {label: v for v, label in CHOICES}
        add = {"choice": values.get(choice), "reason": reason or None, "skipped": add_skipped}

    if problems:
        return None, problems
    answers = {
        "participant_id": pid,
        "nasa_tlx": {k: None if v == SKIP else int(v) for k, v in tlx.items()},
        "likert": {n: None if v == SKIP else int(v) for n, v in likert.items()},
        "skipped": skipped,
    }
    if add is not None:
        answers["addendum"] = add
    return answers, []
