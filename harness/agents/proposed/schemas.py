"""Output schemas for the LLM nodes (DESIGN.md §2.2), built from the shared
contracts. Nodes whose output is a shared contract use it directly:
screen and resolve return ScreeningOutput; draft returns ClaimCheckOutput.
claim_check returns ClaimCheckReply: per claim only its id, the check, the
outcome and a rewrite, every field required, so a reply can't leave a claim
unchecked by echoing it (P4). Code builds the logged Claim from it."""
from __future__ import annotations

from typing import Literal

from pydantic import Field

from harness.contracts import Category, Criterion
from harness.contracts.base import ClaimId, ClaimOutcome, ClaimVerdict, Contract, NonEmpty, PaperId, QueryPurpose
from harness.contracts.models import QUERY_MAX_LIMIT, BudgetPlan, ClaimEvidence, SectionPlan

Intent = Literal["task", "criteria", "why_not", "list_decisions", "revise_text", "other"]


class IntakeOutput(Contract):
    intents: list[Intent] = Field(min_length=1)
    criteria_statements: list[str] = []
    paper_refs: list[str] = Field(default=[], description="paper ids or titles the message names")


class CriteriaDraft(Contract):
    criteria: list[Criterion] = Field(min_length=1)
    categories: list[Category] = []


class QueryDraft(Contract):
    text: NonEmpty
    year_from: int | None = None
    limit: int = Field(default=QUERY_MAX_LIMIT, ge=1, le=QUERY_MAX_LIMIT)
    purpose: QueryPurpose


class QueryPlan(Contract):
    queries: list[QueryDraft] = Field(min_length=1)
    split: BudgetPlan


class OutlineDraft(Contract):
    sections: list[SectionPlan] = Field(min_length=1)
    not_discussed: list[PaperId] = []


class AnswerText(Contract):
    text: str


class CheckFields(Contract):
    """ClaimCheckResult with every field required (correct_id null unless misattributed)."""
    verdict: ClaimVerdict
    correct_id: PaperId | None
    compared_with: list[PaperId]
    rationale: NonEmpty


class ClaimRewrite(Contract):
    sentence: NonEmpty
    cited_ids: list[PaperId]
    evidence: list[ClaimEvidence]


class CheckedClaim(Contract):
    id: ClaimId
    check: CheckFields
    outcome: ClaimOutcome
    rewrite: ClaimRewrite | None


class ClaimCheckReply(Contract):
    claims: list[CheckedClaim]
