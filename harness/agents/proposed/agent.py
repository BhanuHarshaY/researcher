"""ProposedAgent: one LangGraph StateGraph per run (DESIGN.md §2).

- The harness gives it a BudgetedTools object and nothing else from the
  corpus (§3.6); model calls go through the harness/llm client for the
  configured provider, and every call's usage is recorded.
- One user turn is one pass from intake to respond. G1 and G2 are LangGraph
  interrupts; each is answered through the answer_gate bound by the channel
  (which records the gate events), then the graph resumes.
- State is checkpointed in <run_dir>/checkpoints.sqlite (thread id: the run
  folder name); the record is <run_dir>/log.jsonl.
- respond() never returns an empty message: if the graph fails, the turn
  ends with a code-made reply from the checkpointed state, and the error is
  recorded as agent_error.
- A SessionStopped (harness.channel) raised by answer_gate means the person
  ended the session while a gate was open: it is recorded as session_stopped,
  not agent_error, and the reply says so. Any other exception during a gate
  (API or network errors, a sim-gate bug, the channel's wrong-gate check) is
  an agent_error with its traceback, like any other failure.
"""
from __future__ import annotations

import sqlite3
import traceback
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from harness.channel import Agent, SessionStopped
from harness.cost_guard import CostLimitReached
from harness.config import load_budget
from harness.contracts import GATE_ADAPTER
from harness.contracts.log import ErrorInfo, Message
from harness.llm import make_client
from harness.tools.budgeted import BudgetedTools

from .fixtures import FIXTURES
from .graph import build_graph
from .log import RunLog
from .nodes import Pipeline
from .state import initial_state, turn_input

RECURSION_LIMIT = 120


class ProposedAgent(Agent):
    name = "proposed"

    def __init__(self, models: dict, tools: BudgetedTools, recorder, llm=None, budget: dict | None = None):
        if not isinstance(tools, BudgetedTools):
            raise TypeError("the proposed agent takes BudgetedTools only (DESIGN.md §3.6)")
        self.models, self.tools, self.recorder = models, tools, recorder
        self.budget = budget or load_budget()          # the measured split (config/budget.yaml, §4.5)
        extra = {"fixtures": FIXTURES} if models["provider"] == "fake" else {}
        self.llm = llm or make_client("agent", models, **extra)
        self.pipeline = Pipeline(self)
        self.answer_gate = None
        self.graph = self.log = self.config = self._conn = None
        self._started = self._closed = False

    def bind_user(self, answer_gate) -> None:
        self.answer_gate = answer_gate

    def _setup(self) -> None:
        run_dir = Path(self.recorder.run_dir)
        self.log = RunLog(run_dir / "log.jsonl")
        self.tools.on_call = self._log_tool_call
        self._conn = sqlite3.connect(run_dir / "checkpoints.sqlite", check_same_thread=False)
        self.graph = build_graph(self.pipeline, SqliteSaver(self._conn))
        self.config = {"configurable": {"thread_id": run_dir.name}, "recursion_limit": RECURSION_LIMIT}

    def _log_tool_call(self, name, tool_input, actor, result) -> None:
        from harness.contracts.log import ToolCall, ToolResult
        turn = self.tools.turn
        self.log.append("tool_call", actor, ToolCall(name=name, input=tool_input), turn=turn)
        self.log.append("tool_result", actor, ToolResult(name=name, **result), turn=turn)

    def close(self) -> None:
        """End of the run: close the checkpoint database. run_conversation calls
        this in a finally, so it runs however the run ends. Safe to call twice."""
        self._closed = True
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def respond(self, user_message: str, turn: int) -> str:
        if self._closed:
            raise RuntimeError("the run has ended: this agent's checkpoint database is closed")
        if self.graph is None:
            self._setup()
        self.tools.start_turn(turn)
        inp = turn_input(turn, user_message)
        if not self._started:
            inp = {**initial_state(), **inp}
            self._started = True
        gate = None
        try:
            out = self.graph.invoke(inp, self.config)
            while out.get("__interrupt__"):
                gate = GATE_ADAPTER.validate_python(out["__interrupt__"][0].value)
                if self.answer_gate is None:
                    raise RuntimeError("no user is bound to answer gates (Agent.bind_user)")
                response = self.answer_gate(gate)
                out = self.graph.invoke(Command(resume=response.model_dump(mode="json")), self.config)
                gate = None
            reply = (out.get("reply") or "").strip()
        except SessionStopped as stop:          # the person ended the session at a gate: not an error
            self.recorder.event("session_stopped", turn=turn, gate_id=gate.gate_id if gate else None,
                                error_type=type(stop).__name__, message=str(stop))
            state = self.graph.get_state(self.config).values or inp
            reply = self.pipeline.stopped_reply({**inp, **state}, gate)
            self.log.append("agent_message", "node:respond", Message(text=reply), turn=turn)
        except CostLimitReached:              # --max-cost-usd passed: no more model calls; the code reply
            state = self.graph.get_state(self.config).values or inp
            reply = self.pipeline.template_reply({**inp, **state}, "the run reached its cost limit "
                                                 "(--max-cost-usd), so no more model calls are made")
            self.log.append("agent_message", "node:respond", Message(text=reply), turn=turn)
        except Exception as e:                # never end a turn without a reply
            self.recorder.event("agent_error", turn=turn, error_type=type(e).__name__, message=str(e),
                                traceback=traceback.format_exc())
            self.log.append("error", "node:respond", ErrorInfo(message=f"{type(e).__name__}: {e}"[:1000]), turn=turn)
            state = self.graph.get_state(self.config).values or inp
            reply = self.pipeline.template_reply({**inp, **state}, f"an internal error stopped it ({type(e).__name__})")
        return reply or self.pipeline.template_reply(inp, "the reply came back empty")
