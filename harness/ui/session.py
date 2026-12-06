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

``UISession`` owns one run: the user, the thread and a feed of recorder events
(tool calls, errors) for the activity panel. No Streamlit import here, so it is
unit tested with the fake provider.
"""
from __future__ import annotations

import queue
import threading
import time
from collections import deque

from ..channel import DONE, User, is_done


class Stopped(Exception):
    """The page ended the session while the agent waited on a gate."""


_STOP = object()


class StreamlitUser(User):
    source = "human"

    def __init__(self, case_spec: dict):
        self.case = case_spec
        self.outbox: queue.Queue = queue.Queue()
        self.inbox: queue.Queue = queue.Queue()
        self.gate_inbox: queue.Queue = queue.Queue()
        self.turn = 0

    # ---------- called by the agent's thread ----------
    def next_message(self, agent_message: str | None) -> str | None:
        if agent_message is None:
            # Turn 1 sends the case's fixed first message, as in HumanUser and SimUser.
            msg = self.case["initial_prompt"].strip()
            self.turn = 1
            self.outbox.put({"kind": "user", "text": msg, "turn": 1, "fixed": True})
            return msg
        self.outbox.put({"kind": "agent", "text": agent_message, "turn": self.turn})
        msg = self.inbox.get()
        if msg is _STOP or is_done(msg):
            return None
        self.turn += 1
        return msg

    def answer_gate(self, gate):
        self.outbox.put({"kind": "gate", "gate": gate, "turn": self.turn})
        response = self.gate_inbox.get()
        if response is _STOP:
            raise Stopped("the session was ended while a gate was open")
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

    def stop(self) -> None:
        """Unblock the agent's thread: /done if it waits for a message, Stopped
        if it waits on a gate."""
        self.inbox.put(_STOP)
        self.gate_inbox.put(_STOP)


class UISession:
    """One run in a background thread, on the shared run function."""

    ACTIVITY = ("tool_call", "gate_request", "gate_response", "budget_exhausted", "error", "agent_error",
                "user_done", "max_user_turns_reached", "run_end")

    def __init__(self, case_name: str, agent_name: str, models: dict, run_session=None,
                 survey_timeout_s: float | None = None):
        if run_session is None:
            from ..run import run_session
        from ..run import load_case
        self.case_name, self.agent_name, self.models = case_name, agent_name, models
        self.case = load_case(case_name)
        self.user = StreamlitUser(self.case["spec"])
        self.activity: deque = deque(maxlen=500)
        self.survey_inbox: queue.Queue = queue.Queue()
        self.survey_timeout_s = survey_timeout_s
        self.result = None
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

    def stop(self) -> None:
        self.user.stop()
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

    def _survey(self, run_dir, config) -> None:
        """run_session calls this after a successful human session. The page
        shows the survey and puts the answers (or None) on survey_inbox."""
        self.user.outbox.put({"kind": "survey", "run_dir": str(run_dir), "config": config})
        answers = self.survey_inbox.get(timeout=self.survey_timeout_s)
        if callable(answers):
            answers(run_dir, config)

    def _run(self) -> None:
        try:
            self.result = self._run_session(
                self.case_name, "human", self.agent_name, models=self.models, case=self.case,
                user_factory=lambda *a: self.user, survey=self._survey, score=False, on_event=self._on_event,
            )
        except BaseException as e:  # shown on the page; the run folder keeps the partial trajectory
            self.error = e
        finally:
            ok = self.result.ok if self.result is not None else False
            run_dir = str(self.result.run_dir) if self.result is not None else None
            self.user.outbox.put({"kind": "finished", "ok": ok, "run_dir": run_dir,
                                  "error": None if self.error is None else f"{type(self.error).__name__}: {self.error}"})


def turn_activity(activity, turn: int) -> list[dict]:
    """The tool calls of one user turn, for the activity feed and the budget meter."""
    return [ev for ev in activity if ev["type"] == "tool_call" and ev.get("turn") == turn]


__all__ = ["DONE", "Stopped", "StreamlitUser", "UISession", "turn_activity"]
