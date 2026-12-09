"""Chat channel shared by the simulated user and the human user.

One interface: user.next_message(agent_message) -> str | None.
None means the user is done. Both user types implement it, so the agent sees
exactly the same channel in sim and human mode.

Gates (DESIGN.md §3.1, §3.3): user.answer_gate(gate) -> GateResponse. The
agent gets it once through agent.bind_user() before turn 1 and calls it from
inside a user turn. Gate answers are not user turns: they don't advance the
turn number or the sim user's script. Every gate is recorded as a
gate_request event and its answer as a gate_response event.
"""
from __future__ import annotations

import time
from abc import ABC, abstractmethod
from typing import Callable

DONE = "/done"


class SessionStopped(Exception):
    """Raised by a User's answer_gate when the person ends the session while a
    gate is open (for example the Streamlit page's stop button). Agents record
    it as session_stopped, not as an error. Raise only this (or a subclass)
    for a deliberate stop: any other exception from answer_gate is an error."""


class User(ABC):
    source: str = "user"  # recorded on each user_message event ("sim" | "human")

    @abstractmethod
    def next_message(self, agent_message: str | None) -> str | None:
        """Return the next user message, or None when finished.

        agent_message is None on the very first call (no agent reply yet).
        """

    def answer_gate(self, gate):
        """Answer a plan gate (G1) or paper-set gate (G2) with a GateResponse."""
        raise NotImplementedError(f"{type(self).__name__} can't answer gates")

    def close(self, agent_message: str | None) -> None:
        """Called once when the conversation ends because the turn cap was hit."""


class Agent(ABC):
    @abstractmethod
    def respond(self, user_message: str, turn: int) -> str:
        """Handle one user turn (including any tool loop) and return the reply text."""

    def bind_user(self, answer_gate: Callable) -> None:
        """Called once before turn 1 with the function that answers gates.
        Agents without gates (the baseline) ignore it."""

    def close(self) -> None:
        """Called once when the run ends, however it ends (the user is done,
        the turn cap, an error, a stop). Release files and connections here.
        Agents with nothing to release (the baseline) ignore it."""


def is_done(msg: str | None) -> bool:
    return msg is None or msg.strip().lower().startswith(DONE)


class UserAborted(SessionStopped):
    """Raised by a User when the person ends the session without /done (the
    Streamlit page's "End session now" button, or no answer before a time
    limit). run_session records it as a user_aborted event, not as an error
    and not as user_done, and skips the survey. ``reason`` says which.

    A SessionStopped subclass, so one raised from answer_gate (the UI's
    Stopped) is recorded by the agent as session_stopped, not agent_error;
    the run then ends with user_aborted when the user is next asked for a
    message."""

    def __init__(self, reason: str, message: str = ""):
        super().__init__(message or f"session aborted: {reason}")
        self.reason = reason


class GateChannel:
    """Wraps user.answer_gate: records gate_request / gate_response events with
    the current user turn, and checks the answer is for the gate asked."""

    def __init__(self, user: User, recorder):
        self.user, self.recorder, self.turn = user, recorder, 0

    def __call__(self, gate):
        self.recorder.gate_request(gate, turn=self.turn)
        t0 = time.monotonic()
        response = self.user.answer_gate(gate)
        waited = time.monotonic() - t0
        if response.gate_id != gate.gate_id:
            raise ValueError(f"answer is for {response.gate_id}, not {gate.gate_id}")
        self.recorder.gate_response(response, turn=self.turn, waited_s=waited)
        return response


def run_conversation(agent: Agent, user: User, recorder, max_user_turns: int) -> None:
    gates = GateChannel(user, recorder)
    agent.bind_user(gates)
    try:
        agent_message: str | None = None
        for turn in range(1, max_user_turns + 1):
            msg = user.next_message(agent_message)
            if is_done(msg):
                recorder.event("user_done", after_turn=turn - 1)
                return
            recorder.user_message(msg, turn=turn, source=user.source)
            gates.turn = turn
            agent_message = agent.respond(msg, turn=turn)
            recorder.agent_message(agent_message, turn=turn)
        recorder.event("max_user_turns_reached", max_user_turns=max_user_turns)
        user.close(agent_message)
    finally:
        agent.close()                  # also on errors, a stop raised from a gate, and Ctrl-C
