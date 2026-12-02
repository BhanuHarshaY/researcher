"""Shared building blocks for the contract models: the strict base class, id
types, enums and small text checks.

Every model forbids unknown fields, so ground truth (status, labels,
hidden_from_search) can't slip in through a dict.
"""
from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints


class Contract(BaseModel):
    """Base for every contract model: unknown fields are an error."""

    model_config = ConfigDict(extra="forbid")


# ---------- ids ----------
NonEmpty = Annotated[str, StringConstraints(min_length=1)]
PaperId = Annotated[str, StringConstraints(min_length=1, pattern=r"^\S+$")]
CriterionId = Annotated[str, StringConstraints(pattern=r"^C\d+$")]
CategoryId = Annotated[str, StringConstraints(pattern=r"^K\d+$")]
QueryId = Annotated[str, StringConstraints(pattern=r"^Q\d+$")]
SectionId = Annotated[str, StringConstraints(pattern=r"^S\d+$")]
DecisionId = Annotated[str, StringConstraints(pattern=r"^D\d+$")]
ClaimId = Annotated[str, StringConstraints(pattern=r"^S\d+-c\d+$")]
PassageId = Annotated[str, StringConstraints(pattern=r"^\S+#p\d+$")]
GateId = Annotated[str, StringConstraints(pattern=r"^g(plan|paper_set)-t\d+-r\d+$")]
PaperSetGateId = Annotated[str, StringConstraints(pattern=r"^gpaper_set-t\d+-r\d+$")]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
NOT_DISCUSSED = "not_discussed"

# ---------- enums ----------
SeenLevel = Literal["title", "snippet", "full"]
LEVEL_RANK = {"title": 0, "snippet": 1, "full": 2}
Verdict = Literal["include", "exclude", "unsure"]
CriterionKind = Literal["include", "exclude"]
CRITERION_FIELDS = (
    "design", "population", "intervention", "comparator", "outcome",
    "date", "status", "scope", "other",
)
CriterionField = Literal[
    "design", "population", "intervention", "comparator", "outcome",
    "date", "status", "scope", "other",
]
CheckableAt = Literal["snippet", "full"]
Screener = Literal["A", "B", "C"]
DecisionActor = Literal[
    "screener:A", "screener:B", "screener:C", "resolver", "combiner", "status", "carried", "user",
]
StatusValue = Literal[
    "no_notice_found", "sweep_only", "retraction", "withdrawal",
    "expression_of_concern", "superseded", "unchecked",
]
STATUS_FLAGS = ("retraction", "withdrawal", "expression_of_concern", "superseded")
StatusMethod = Literal["notice_sweep", "get_citations", "title_search"]
QueryPurpose = Annotated[
    str,
    StringConstraints(pattern=r"^(facet:(" + "|".join(CRITERION_FIELDS) + r")|re-search|status|expected-paper)$"),
]
QueryState = Literal["proposed", "approved", "edited", "removed", "run"]
ProposedBy = Literal["agent", "user"]
OutlineSource = Literal["agent", "gate", "chat"]
ClaimVerdict = Literal["supported", "unsupported", "misattributed", "not_a_claim"]
ClaimOutcome = Literal["kept", "rewritten", "removed"]
GateKind = Literal["plan", "paper_set"]
GateAction = Literal["approve", "edit"]
Responder = Literal["sim", "human", "auto"]
ToolName = Literal["search_papers", "get_paper", "get_references", "get_citations"]

PLAN_EDIT_OPS = (
    "edit_criterion", "add_criterion", "remove_criterion", "set_scope",
    "edit_query", "add_query", "remove_query",
)
PAPER_SET_EDIT_OPS = (
    "move", "expect_paper", "set_scope",
    "add_section", "rename_section", "remove_section", "reorder_sections", "assign_section",
)
EDIT_OPS_BY_KIND = {"plan": PLAN_EDIT_OPS, "paper_set": PAPER_SET_EDIT_OPS}


# ---------- small checks ----------
def word_count(text: str) -> int:
    return len(text.split())


def check_words(text: str | None, limit: int, name: str) -> None:
    if text is not None and word_count(text) > limit:
        raise ValueError(f"{name} has {word_count(text)} words; the limit is {limit}")


_SENTENCE_END = re.compile(r"[.!?]+(?=\s+\S)")


def check_one_sentence(text: str, name: str) -> None:
    """At most one sentence: no sentence end followed by more text."""
    if _SENTENCE_END.search(text.strip()):
        raise ValueError(f"{name} must be at most one sentence: {text!r}")


def duplicates(values) -> list:
    seen, dup = set(), []
    for v in values:
        if v in seen and v not in dup:
            dup.append(v)
        seen.add(v)
    return dup


def check_unique(values, name: str) -> None:
    dup = duplicates(values)
    if dup:
        raise ValueError(f"duplicate {name}: {dup}")
