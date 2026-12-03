"""Output schemas for the LLM nodes (DESIGN.md §2.2), built from the shared
contracts. Nodes whose output is a shared contract use it directly:
screen and resolve return ScreeningOutput; draft and claim_check return
ClaimCheckOutput."""
from __future__ import annotations

from typing import Literal

from pydantic import Field

from harness.contracts import Category, Criterion
from harness.contracts.base import Contract, NonEmpty, PaperId, QueryPurpose
from harness.contracts.models import QUERY_MAX_LIMIT, BudgetPlan, SectionPlan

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
