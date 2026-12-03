"""Shared data contracts for the proposed agent (DESIGN.md §3.2, §3.3, §3.7).

Pydantic v2 models used by the agent, the interface and the sim gate
validator. JSON Schemas are exported to harness/contracts/schemas/ with
`python -m harness.contracts.export_schemas`.

- models:  PaperView, CriteriaVersion, Query, Decision, StatusCheck,
           PaperSetVersion, OutlineVersion, Claim, BudgetState
- gates:   PlanGate (G1), PaperSetGate (G2), Gate, GateResponse and its edits,
           CoverageReport
- log:     LogEntry (one line of log.jsonl)
- modules: the module inputs and outputs shown in design/samples/

No model carries ground truth (corpus status, labels, hidden_from_search).
"""
from .base import EDIT_OPS_BY_KIND, NOT_DISCUSSED, PAPER_SET_EDIT_OPS, PLAN_EDIT_OPS
from .gates import (
    GATE_ADAPTER, CoverageReport, Gate, GateEdit, GateResponse, PaperItem, PaperSetGate,
    PlanGate, SectionItem, gate_text_errors, response_errors,
)
from .log import LogEntry, chain_errors, line_sha256, log_errors
from .models import (
    BudgetState, Category, Claim, CriteriaSet, CriteriaVersion, Criterion, Decision,
    OutlineSection, OutlineVersion, Passage, PaperSetVersion, PaperView, Query, QueryUpdate,
    ScreenerVerdict, SeenText, StatusCheck, StatusResult, cited_in_sentence, cited_outside_set,
    outline_errors, quote_in_seen_text,
)
from .modules import (
    ClaimCheckOutput, RetrievalInput, ScreeningInput, ScreeningOutput, SteeringInput,
    SteeringOutput, SynthesisInput,
)
