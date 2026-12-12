"""The Streamlit side of the shared chat channel (DESIGN.md §3.1, §3.4).

StreamlitUser implements the same two methods as HumanUser and SimUser, so the
agent can't tell them apart. It runs inside a background thread that calls the
one shared run function, ``harness.run.run_session``. The page and the thread
talk through queues:

- ``outbox`` (thread -> page): what the page should show. Each item is a dict
  with a ``kind``: ``user`` (the fixed first message), ``agent`` (a reply),
  ``gate`` (a Gate to answer), ``closed`` (the turn cap ended the session),
  ``survey`` (the session ended; the page runs the survey), ``finished``.
- ``inbox`` (page -> thread): the person's next message, or None for /done.
- ``gate_inbox`` (page -> thread): the GateResponse for the open gate.

Every wait has a time limit, so a closed tab never leaves the thread waiting
forever: no message or gate answer within ``idle_timeout_s`` aborts the
session, and no survey within ``survey_timeout_s`` saves it as not completed.
An aborted session (the "End session now" button or a time limit) raises
UserAborted, which run_session records as user_aborted; trajectory, reward and
cost are still written. A stop while a gate is open raises Stopped, a
UserAborted and so a SessionStopped: the agent records session_stopped and
replies that the session ended, then the next message wait raises UserAborted
at once, so the run ends with user_aborted.

``UISession`` owns one run: the user, the thread and a feed of recorder events
(tool calls, errors) for the activity panel. No Streamlit import here, so it is
unit tested with the fake provider.
"""
from __future__ import annotations

import json
import queue
import sys
import threading
import time
from collections import deque
from pathlib import Path

from ..channel import DONE, User, UserAborted, is_done

IDLE_TIMEOUT_S = 30 * 60     # no message or gate answer for this long ends the session
SURVEY_TIMEOUT_S = 30 * 60   # no survey for this long saves it as not completed


class Stopped(UserAborted):
    """The session was ended (button or time limit) while the agent waited on a
    gate. A SessionStopped (through UserAborted), so the agent records it as
    session_stopped, not agent_error."""


_STOP = object()


class StreamlitUser(User):
    source = "human"

    def __init__(self, case_spec: dict, idle_timeout_s: float | None = IDLE_TIMEOUT_S):
        self.case = case_spec
        self.outbox: queue.Queue = queue.Queue()
        self.inbox: queue.Queue = queue.Queue()
        self.gate_inbox: queue.Queue = queue.Queue()
        self.turn = 0
        self.idle_timeout_s = idle_timeout_s
        self.stop_reason: str | None = None

    def _wait(self, q: queue.Queue):
        if self.stop_reason is not None:  # already stopped (e.g. timed out at a gate): don't wait again
            return _STOP
        try:
            return q.get(timeout=self.idle_timeout_s)
        except queue.Empty:
            self.stop_reason = self.stop_reason or "idle_timeout"
            return _STOP

    # ---------- called by the agent's thread ----------
    def next_message(self, agent_message: str | None) -> str | None:
        if agent_message is None:
            # Turn 1 sends the case's fixed first message, as in HumanUser and SimUser.
            msg = self.case["initial_prompt"].strip()
            self.turn = 1
            self.outbox.put({"kind": "user", "text": msg, "turn": 1, "fixed": True})
            return msg
        self.outbox.put({"kind": "agent", "text": agent_message, "turn": self.turn})
        msg = self._wait(self.inbox)
        if msg is _STOP:
            raise UserAborted(self.stop_reason or "end_session",
                              f"the session was ended after turn {self.turn} without {DONE}")
        if is_done(msg):
            return None
        self.turn += 1
        return msg

    def answer_gate(self, gate):
        self.outbox.put({"kind": "gate", "gate": gate, "turn": self.turn})
        response = self._wait(self.gate_inbox)
        if response is _STOP:
            raise Stopped(self.stop_reason or "end_session", "the session was ended while a gate was open")
        return response

    def close(self, agent_message: str | None) -> None:
        if agent_message is not None:
            self.outbox.put({"kind": "agent", "text": agent_message, "turn": self.turn})
        self.outbox.put({"kind": "closed"})

    # ---------- called by the page ----------
    def send(self, text: str) -> None:
        self.inbox.put(text)

    def answer(self, response) -> None:
        self.gate_inbox.put(response)

    def stop(self, reason: str = "end_session") -> None:
        """Unblock the agent's thread: it raises UserAborted (Stopped at a gate)."""
        self.stop_reason = self.stop_reason or reason
        self.inbox.put(_STOP)
        self.gate_inbox.put(_STOP)


class UISession:
    """One run in a background thread, on the shared run function."""

    ACTIVITY = ("tool_call", "gate_request", "gate_response", "budget_exhausted", "error", "agent_error",
                "session_stopped", "user_done", "user_aborted", "max_user_turns_reached", "run_end")

    def __init__(self, case_name: str, agent_name: str, models: dict, run_session=None,
                 survey_timeout_s: float | None = SURVEY_TIMEOUT_S,
                 idle_timeout_s: float | None = IDLE_TIMEOUT_S, study_session: int | None = None):
        if run_session is None:
            from ..run import run_session
        from ..run import load_case
        self.case_name, self.agent_name, self.models = case_name, agent_name, models
        self.study_session = study_session   # 1 or 2 in the user study (§8); 2 adds the addendum question
        self.participant_id: str | None = None   # from the survey
        self.case = load_case(case_name)
        self.user = StreamlitUser(self.case["spec"], idle_timeout_s=idle_timeout_s)
        self.activity: deque = deque(maxlen=500)
        self.survey_inbox: queue.Queue = queue.Queue()
        self.survey_timeout_s = survey_timeout_s
        self.survey_status: str | None = None   # completed | not_completed | timed_out
        self.result = None
        self.run_dir: Path | None = None   # known once run_session builds the user (the log lives here)
        self.error: BaseException | None = None
        self._run_session = run_session
        self._thread = threading.Thread(target=self._run, name=f"ui-{case_name}-{agent_name}", daemon=True)

    def start(self) -> "UISession":
        self.started = time.monotonic()
        self._thread.start()
        return self

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    def stop(self, reason: str = "end_session") -> None:
        self.user.stop(reason)
        self.survey_inbox.put(None)

    def drain(self) -> list[dict]:
        """Everything the page hasn't shown yet, in order."""
        items = []
        while True:
            try:
                items.append(self.user.outbox.get_nowait())
            except queue.Empty:
                return items

    # ---------- thread ----------
    def _on_event(self, ev: dict) -> None:
        if ev["type"] in self.ACTIVITY:
            self.activity.append(ev)

    def _write_study(self) -> None:
        """study.json in every user-study run, finished or not: which session
        it was, even when it was aborted before the survey (§8, OD16)."""
        if self.study_session is None or self.run_dir is None or not self.run_dir.is_dir():
            return
        from ..survey.survey import normalize_participant_id
        ended = ("error" if self.error is not None else
                 f"aborted: {self.user.stop_reason}" if self.user.stop_reason else "done")
        study = {"study_session": self.study_session, "participant_id": normalize_participant_id(self.participant_id),
                 "case": self.case_name, "agent": self.agent_name, "ended": ended, "survey": self.survey_status}
        try:
            with open(self.run_dir / "study.json", "w", encoding="utf-8") as f:
                json.dump(study, f, indent=2, ensure_ascii=False)
                f.write("\n")
        except OSError as e:
            print(f"study.json not written ({type(e).__name__}: {e})", file=sys.stderr)

    def _survey(self, run_dir, config) -> None:
        """run_session calls this after a session that ended with /done or the
        turn cap. The page shows the survey form and puts the answers on
        survey_inbox: a dict with participant_id, nasa_tlx {key: 0-100 or None},
        likert {item: 1-7 or None}, skipped [question keys] and, in study
        session 2, addendum {choice, reason, skipped}; or None (stopped).
        survey.json and interview_notes.md are always written (addendum.json
        when answered), and this never raises, so run_session goes on to
        write cost.json."""
        from ..survey.addendum import save_addendum
        from ..survey.survey import save_survey, write_interview_template
        self.user.outbox.put({"kind": "survey", "run_dir": str(run_dir), "config": config,
                              "study_session": self.study_session})
        try:
            answers = self.survey_inbox.get(timeout=self.survey_timeout_s)
            self.survey_status = "completed" if answers else "not_completed"
        except queue.Empty:
            answers, self.survey_status = None, "timed_out"
        answers = answers or {}
        pid = answers.get("participant_id")
        self.participant_id = pid
        try:
            save_survey(run_dir, pid, answers.get("nasa_tlx", {}), answers.get("likert", {}),
                        completed=bool(answers), skipped=answers.get("skipped"), study_session=self.study_session)
        except Exception as e:  # never lose cost.json over the survey
            print(f"survey not saved ({type(e).__name__}: {e})", file=sys.stderr)
        if answers.get("addendum") is not None:
            add = answers["addendum"]
            try:
                save_addendum(run_dir, pid, config, add.get("choice"), add.get("reason"), add.get("skipped"),
                              runs_dir=Path(run_dir).parents[3])   # runs/<case>/<agent>/human/<run>
            except Exception as e:
                print(f"addendum not saved ({type(e).__name__}: {e})", file=sys.stderr)
        try:
            write_interview_template(run_dir, config, pid)
        except Exception as e:
            print(f"interview notes not written ({type(e).__name__}: {e})", file=sys.stderr)

    def _user_factory(self, mode, case, tools, models, recorder) -> StreamlitUser:
        self.run_dir = Path(recorder.run_dir)
        return self.user

    def _run(self) -> None:
        try:
            self.result = self._run_session(
                self.case_name, "human", self.agent_name, models=self.models, case=self.case,
                user_factory=self._user_factory, survey=self._survey, score=False, on_event=self._on_event,
            )
        except BaseException as e:  # shown on the page; the run folder keeps the partial trajectory
            self.error = e
        finally:
            self._write_study()
            ok = self.result.ok if self.result is not None else False
            run_dir = str(self.result.run_dir) if self.result is not None else None
            self.user.outbox.put({"kind": "finished", "ok": ok, "run_dir": run_dir,
                                  "aborted": self.user.stop_reason, "survey": self.survey_status,
                                  "error": None if self.error is None else f"{type(self.error).__name__}: {self.error}"})


def turn_activity(activity, turn: int) -> list[dict]:
    """The tool calls of one user turn, for the activity feed and the budget meter."""
    return [ev for ev in activity if ev["type"] == "tool_call" and ev.get("turn") == turn]


__all__ = ["DONE", "IDLE_TIMEOUT_S", "SURVEY_TIMEOUT_S", "Stopped", "StreamlitUser", "UISession",
           "UserAborted", "turn_activity"]
