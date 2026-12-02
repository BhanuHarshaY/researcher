"""LogEntry: one line of <run_dir>/log.jsonl (DESIGN.md §3.2, §4.6).

The payload's model is fixed by `kind`. Tool results are stored as ids plus a
sha256 of the content, not the content itself.
"""
from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Annotated, Any, Literal, Union

from pydantic import Field, TypeAdapter, model_validator

from .base import Contract, NonEmpty, PaperId, Sha256, ToolName
from .gates import GATE_ADAPTER, CoverageReport, Gate, GateResponse, PaperSetGate, PlanGate
from .models import (
    Claim, CriteriaVersion, Decision, OutlineVersion, PaperSetVersion, Query, QueryUpdate,
    StatusCheck,
)

LogKind = Literal[
    "user_message", "agent_message", "criteria_version", "query", "gate_request",
    "gate_response", "tool_call", "tool_result", "decision", "status_check",
    "coverage_report", "paper_set", "outline", "claim", "budget", "error",
]
Actor = Annotated[str, Field(pattern=r"^(node:[a-z_]+|code:[a-z_]+|user|sim_user)$")]


class Message(Contract):
    text: str


class ToolCall(Contract):
    name: ToolName
    input: dict[str, Any]


class ToolResult(Contract):
    name: ToolName
    ids: list[PaperId] = []
    sha256: Sha256 = Field(description="sha256 of the tool's JSON output")
    is_error: bool = False


class BudgetEvent(Contract):
    cap: int = Field(ge=1)
    used: int = Field(ge=0)
    reserve: int = Field(ge=0)
    event: NonEmpty

    @model_validator(mode="after")
    def _check(self):
        if self.used > self.cap:
            raise ValueError("used can't exceed cap")
        return self


class ErrorInfo(Contract):
    message: NonEmpty
    node: str | None = None


class Usage(Contract):
    model: NonEmpty
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cache_read_input_tokens: int = Field(default=0, ge=0)
    cache_creation_input_tokens: int = Field(default=0, ge=0)


PAYLOAD_BY_KIND: dict[str, Any] = {
    "user_message": Message,
    "agent_message": Message,
    "criteria_version": CriteriaVersion,
    "query": Union[Query, QueryUpdate],
    "gate_request": Gate,
    "gate_response": GateResponse,
    "tool_call": ToolCall,
    "tool_result": ToolResult,
    "decision": Decision,
    "status_check": StatusCheck,
    "coverage_report": CoverageReport,
    "paper_set": PaperSetVersion,
    "outline": OutlineVersion,
    "claim": Claim,
    "budget": BudgetEvent,
    "error": ErrorInfo,
}
_ADAPTERS = {k: (GATE_ADAPTER if k == "gate_request" else TypeAdapter(v)) for k, v in PAYLOAD_BY_KIND.items()}
_CLASSES = {
    k: ((PlanGate, PaperSetGate) if k == "gate_request" else getattr(v, "__args__", (v,)))
    for k, v in PAYLOAD_BY_KIND.items()
}

Payload = Union[
    Message, CriteriaVersion, Query, QueryUpdate, Gate, GateResponse, ToolCall, ToolResult,
    Decision, StatusCheck, CoverageReport, PaperSetVersion, OutlineVersion, Claim, BudgetEvent,
    ErrorInfo,
]
RESPONDER_ACTOR = {"sim": "sim_user", "human": "user"}


class LogEntry(Contract):
    seq: int = Field(ge=0, description="increases monotonically")
    ts: datetime
    turn: int = Field(ge=1)
    kind: LogKind
    actor: Actor
    payload: Payload = Field(description="the model fixed by `kind`")
    prev_sha256: str | None = Field(default=None, description="sha256 of the previous line (stretch, §4.6)")
    usage: Usage | None = Field(default=None, description="LLM entries only")

    @model_validator(mode="before")
    @classmethod
    def _payload_by_kind(cls, data):
        if isinstance(data, dict) and data.get("kind") in _ADAPTERS and isinstance(data.get("payload"), dict):
            data = {**data, "payload": _ADAPTERS[data["kind"]].validate_python(data["payload"])}
        return data

    @model_validator(mode="after")
    def _check(self):
        if type(self.payload) not in _CLASSES[self.kind]:
            raise ValueError(f"a '{self.kind}' entry can't carry a {type(self.payload).__name__} payload")
        if self.usage is not None and (self.actor.startswith("code:") or self.actor == "user"):
            raise ValueError("usage belongs to LLM entries only")
        if self.kind == "gate_response":
            want = RESPONDER_ACTOR.get(self.payload.responder)
            ok = self.actor == want if want else self.actor.startswith("code:")
            if not ok:
                raise ValueError(f"responder '{self.payload.responder}' doesn't match actor '{self.actor}'")
        return self


def line_sha256(line: str) -> str:
    return hashlib.sha256(line.rstrip("\n").encode("utf-8")).hexdigest()


def log_errors(entries: list[LogEntry]) -> list[str]:
    """seq strictly increases; ts and turn never go back."""
    errors = []
    for a, b in zip(entries, entries[1:]):
        if b.seq <= a.seq:
            errors.append(f"seq {b.seq} doesn't increase after {a.seq}")
        if b.ts < a.ts:
            errors.append(f"seq {b.seq}: timestamp goes back")
        if b.turn < a.turn:
            errors.append(f"seq {b.seq}: turn goes back")
    return errors


def chain_errors(lines: list[str]) -> list[str]:
    """Check the prev_sha256 chain of a complete log (consecutive lines)."""
    errors = []
    for i in range(1, len(lines)):
        entry = LogEntry.model_validate_json(lines[i])
        if entry.prev_sha256 != line_sha256(lines[i - 1]):
            errors.append(f"line {i + 1}: prev_sha256 doesn't match line {i}")
    return errors
