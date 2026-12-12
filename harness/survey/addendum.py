"""User-study addendum (DESIGN.md §8, OD16): one comparative question after a
participant's second session -> addendum.json in that run folder.

It lives outside shared/survey_interview.md, which stays as submitted; the
question text is in shared/study_addendum.md (a unit test keeps the two in
sync).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from .survey import normalize_participant_id

QUESTION = "Overall, which of the two systems would you rather use for your next literature review?"
# (value saved, label shown)
CHOICES = [
    ("session_1", "The system from my first session"),
    ("session_2", "The system from this session"),
    ("no_preference", "No preference"),
]
REASON = "Why? One or two sentences."
AGENTS = ("baseline", "proposed")


def find_session_1(runs_dir: str | Path, participant_id: str | None) -> list[dict]:
    """The participant's study session 1 runs: every human-mode survey.json
    under runs_dir with this participant id and study_session 1, as
    {"run": path relative to runs_dir, "case", "agent"}, oldest first."""
    pid = normalize_participant_id(participant_id)
    runs_dir = Path(runs_dir)
    if pid is None or not runs_dir.exists():
        return []
    found = []
    for path in sorted(runs_dir.glob("*/*/human/*/survey.json")):
        try:
            survey = json.loads(path.read_text(encoding="utf-8"))
            if survey.get("study_session") != 1 or normalize_participant_id(survey.get("participant_id")) != pid:
                continue
            config = json.loads((path.parent / "config.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        found.append({"run": path.parent.relative_to(runs_dir).as_posix(),
                      "case": config.get("case"), "agent": config.get("agent")})
    return sorted(found, key=lambda r: r["run"].rsplit("/", 1)[-1])   # folder names start with the UTC time


def session_1_problems(session_1: list[dict], config: dict) -> list[str]:
    """What doesn't match the §8 design: session 1 must exist once, with the
    other agent and another case."""
    if not session_1:
        return ["no study session 1 run found for this participant"]
    problems = []
    if len(session_1) > 1:
        problems.append(f"{len(session_1)} study session 1 runs found for this participant")
    first = session_1[-1]
    if first["agent"] == config.get("agent"):
        problems.append(f"session 1 used the same agent ({first['agent']})")
    if first["case"] == config.get("case"):
        problems.append(f"session 1 used the same case ({first['case']})")
    return problems


def preferred_agent(choice: str | None, this_agent: str, session_1_agent: str | None = None) -> str | None:
    """Session 2 is this run. Session 1's agent is the one its run recorded,
    or else the other agent (the §8 design)."""
    if choice == "session_2":
        return this_agent
    if choice == "session_1":
        if session_1_agent:
            return session_1_agent
        if this_agent in AGENTS:
            return AGENTS[1 - AGENTS.index(this_agent)]
    return None


def save_addendum(run_dir: str | Path, participant_id: str | None, config: dict,
                  choice: str | None, reason: str | None, skipped: list[str] | None = None,
                  runs_dir: str | Path | None = None) -> dict:
    """Write addendum.json. choice is a CHOICES value or None (skipped or not
    answered); "skipped" lists "choice" and/or "reason" when the participant
    chose to skip them. With runs_dir, the participant's session 1 run is
    looked up and checked against the §8 design."""
    if choice is not None and choice not in {v for v, _ in CHOICES}:
        raise ValueError(f"unknown choice {choice!r}")
    agent = config.get("agent")
    session_1 = find_session_1(runs_dir, participant_id) if runs_dir is not None else []
    latest = session_1[-1] if session_1 else None
    result = {
        "participant_id": normalize_participant_id(participant_id),
        "study_session": 2,
        "completed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "case": config.get("case"),
        "agent": agent,
        "session_1": latest,
        "session_1_problems": session_1_problems(session_1, config) if runs_dir is not None else [],
        "question": QUESTION,
        "choice": choice,
        "preferred_agent": preferred_agent(choice, agent, latest["agent"] if latest else None),
        "reason": (reason or "").strip() or None,
        "skipped": [k for k in ("choice", "reason") if k in set(skipped or [])],
    }
    with open(Path(run_dir) / "addendum.json", "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)
        f.write("\n")
    return result
