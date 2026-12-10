"""User-study addendum (DESIGN.md §8, OD16): one comparative question after a
participant's second session -> addendum.json in that run folder.

It lives outside shared/survey_interview.md, which stays as submitted; the
question text is in shared/study_addendum.md (a unit test keeps the two in
sync). survey.json is unchanged by it.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

QUESTION = "Overall, which of the two systems would you rather use for your next literature review?"
# (value saved, label shown)
CHOICES = [
    ("session_1", "The system from my first session"),
    ("session_2", "The system from this session"),
    ("no_preference", "No preference"),
]
REASON = "Why? One or two sentences."
AGENTS = ("baseline", "proposed")


def preferred_agent(choice: str | None, this_agent: str) -> str | None:
    """Session 2 is this run; within-subjects, session 1 used the other agent (§8)."""
    if choice == "session_2":
        return this_agent
    if choice == "session_1" and this_agent in AGENTS:
        return AGENTS[1 - AGENTS.index(this_agent)]
    return None


def save_addendum(run_dir: str | Path, participant_id: str | None, config: dict,
                  choice: str | None, reason: str | None, skipped: list[str] | None = None) -> dict:
    """Write addendum.json. choice is a CHOICES value or None (skipped or not
    answered); "skipped" lists "choice" and/or "reason" when the participant
    chose to skip them."""
    if choice is not None and choice not in {v for v, _ in CHOICES}:
        raise ValueError(f"unknown choice {choice!r}")
    agent = config.get("agent")
    result = {
        "participant_id": participant_id,
        "study_session": 2,
        "completed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "case": config.get("case"),
        "agent": agent,
        "question": QUESTION,
        "choice": choice,
        "preferred_agent": preferred_agent(choice, agent),
        "reason": (reason or "").strip() or None,
        "skipped": [k for k in ("choice", "reason") if k in set(skipped or [])],
    }
    with open(Path(run_dir) / "addendum.json", "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)
        f.write("\n")
    return result
