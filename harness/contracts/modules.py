"""Module inputs and outputs (DESIGN.md §3.7), built from the shared models.
The files in design/samples/ are instances of these."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from .base import (
    CategoryId, Contract, CriterionId, NonEmpty, OutlineSource, PaperId, PaperSetGateId,
    Screener, SectionId, SeenLevel, check_unique, check_words, duplicates,
)
from .models import (
    QUOTE_MAX_WORDS, RATIONALE_MAX_WORDS, BudgetState, Claim, CriteriaSet, Criterion, Passage,
    Query, ScreenerVerdict, SectionClaim, SectionPlan, SeenText, check_outline_approval, check_seen_text,
    outline_errors,
)

BatchId = Annotated[str, StringConstraints(pattern=r"^t\d+-b\d+$")]


# ---------- retrieval ----------
class ChaseSettings(Contract):
    max_seeds: int = Field(ge=0)
    seed_rank: list[Literal["cited_by_included", "n_citations"]]
    references: bool
    citations_for_top: int = Field(ge=0)
    expected_paper_min_citers: int = Field(ge=1)


class StatusSettings(Contract):
    notice_sweep_queries: int = Field(ge=1, le=3)
    notice_terms: list[NonEmpty] = Field(min_length=1)
    check_preprints: bool
    get_citations_for_included: Literal["as_budget_allows"] | int


class RetrievalInput(Contract):
    turn: int = Field(ge=1)
    criteria_version: int = Field(ge=1)
    budget: BudgetState
    approved_queries: list[Query]
    chase: ChaseSettings
    status: StatusSettings

    @model_validator(mode="after")
    def _check(self):
        check_unique([q.id for q in self.approved_queries], "query ids")
        bad = [q.id for q in self.approved_queries if q.state not in ("approved", "edited")]
        if bad:
            raise ValueError(f"only approved or edited queries run: {bad}")
        other = [q.id for q in self.approved_queries if q.criteria_version not in (None, self.criteria_version)]
        if other:
            raise ValueError(f"queries from another criteria version: {other}")
        return self


# ---------- screening ----------
class ScreeningCandidate(Contract):
    id: PaperId
    seen_level: SeenLevel
    year: int | None = None
    title: NonEmpty
    snippet: str | None = None
    abstract: str | None = None
    passages: list[Passage] | None = None

    @model_validator(mode="after")
    def _check(self):
        check_seen_text(self.seen_level, self.seen_text())
        return self

    def seen_text(self) -> SeenText:
        return SeenText(title=self.title, snippet=self.snippet, abstract=self.abstract, passages=self.passages)


class ScreeningInput(Contract):
    batch_id: BatchId
    screener: Screener
    criteria: CriteriaSet
    candidates: list[ScreeningCandidate] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self):
        check_unique([c.id for c in self.candidates], "candidate ids")
        return self


class ScreeningOutput(Contract):
    batch_id: BatchId
    screener: Screener
    decisions: list[ScreenerVerdict]

    @model_validator(mode="after")
    def _unique(self):
        check_unique([d.paper_id for d in self.decisions], "papers decided")
        return self


# ---------- steering ----------
class CriteriaChange(Contract):
    """The criteria change steering acts on, with the full new criteria."""

    added: list[Criterion] = []
    removed: list[CriterionId | CategoryId] = []
    changed: list[Criterion] = []


class PriorExclusion(Contract):
    paper_id: PaperId
    criterion_id: CriterionId


class SteeringInput(Contract):
    from_version: int = Field(ge=1)
    to_version: int = Field(ge=2)
    diff: CriteriaChange
    user_asked_for_missed_papers: bool
    prior_included: list[PaperId]
    prior_excluded: list[PriorExclusion]

    @model_validator(mode="after")
    def _check(self):
        if self.to_version <= self.from_version:
            raise ValueError("to_version must be later than from_version")
        ids = self.prior_included + [e.paper_id for e in self.prior_excluded]
        check_unique(ids, "papers across prior_included and prior_excluded")
        return self


class SteeringChange(Contract):
    paper_id: PaperId
    criterion_id: CriterionId | None = None
    quote: NonEmpty
    basis: SeenLevel
    rationale: str | None = None

    @model_validator(mode="after")
    def _words(self):
        check_words(self.quote, QUOTE_MAX_WORDS, "quote")
        check_words(self.rationale, RATIONALE_MAX_WORDS, "rationale")
        return self


class SteeringOutput(Contract):
    from_version: int = Field(ge=1)
    to_version: int = Field(ge=2)
    rescreen_set: list[PaperId]
    rescreen_against: list[CriterionId]
    kept: list[PaperId]
    dropped: list[SteeringChange]
    unsure: list[SteeringChange]
    added: list[PaperId] = []
    carried: list[PaperId]
    re_search: bool
    re_search_reason: NonEmpty

    @model_validator(mode="after")
    def _check(self):
        if self.to_version <= self.from_version:
            raise ValueError("to_version must be later than from_version")
        dropped = [d.paper_id for d in self.dropped]
        if any(d.criterion_id is None for d in self.dropped):
            raise ValueError("a dropped paper names the criterion that drops it")
        unsure = [u.paper_id for u in self.unsure]
        outcome = self.kept + dropped + unsure
        if duplicates(outcome) or set(outcome) != set(self.rescreen_set):
            raise ValueError("kept, dropped and unsure must split the re-screen set exactly")
        both = set(self.carried) & set(self.rescreen_set)
        if both:
            raise ValueError(f"carried papers can't be re-screened: {sorted(both)}")
        if self.added and not self.re_search:
            raise ValueError("papers are added only by a re-search")
        return self


# ---------- synthesis and claim check ----------
class Confusable(Contract):
    paper_id: PaperId
    neighbour_id: PaperId
    why: NonEmpty
    neighbour_text: list[Passage] = []

    @model_validator(mode="after")
    def _check(self):
        if self.neighbour_id == self.paper_id:
            raise ValueError("a paper isn't its own neighbour")
        wrong = [p.pid for p in self.neighbour_text if not p.pid.startswith(f"{self.neighbour_id}#")]
        if wrong:
            raise ValueError(f"neighbour_text passages {wrong} aren't from {self.neighbour_id}")
        return self


class SynthesisInput(Contract):
    paper_set_version: int = Field(ge=1)
    criteria_version: int = Field(ge=1)
    outline_version: int = Field(ge=1)
    outline_approved_by: PaperSetGateId | int
    outline_source: OutlineSource
    included: list[PaperId]
    not_discussed: list[PaperId] = []
    outline: list[SectionPlan]
    evidence: dict[PaperId, list[Passage]]
    confusable: list[Confusable] = []

    @model_validator(mode="after")
    def _check(self):
        check_unique(self.included, "included ids")
        errors = outline_errors(self.outline, self.not_discussed, self.included)
        if errors:
            raise ValueError("; ".join(errors))
        check_outline_approval(self.outline_source, self.outline_approved_by)
        extra = sorted(set(self.evidence) - set(self.included))
        if extra:
            raise ValueError(f"evidence for papers outside the approved set: {extra}")
        for pid, passages in self.evidence.items():
            wrong = [p.pid for p in passages if not p.pid.startswith(f"{pid}#")]
            if wrong:
                raise ValueError(f"evidence for {pid} links passages of other papers: {wrong}")
        not_in = [c.paper_id for c in self.confusable if c.paper_id not in self.included]
        if not_in:
            raise ValueError(f"confusable entries for papers outside the set: {not_in}")
        return self

    def section(self, section_id: str) -> SectionPlan | None:
        return next((s for s in self.outline if s.section_id == section_id), None)


class ClaimCheckOutput(Contract):
    """The claims of one section after the claim checker. A claim may omit
    section_id; it belongs to the batch's section."""

    section_id: SectionId
    claims: list[SectionClaim]

    @model_validator(mode="after")
    def _check(self):
        check_unique([c.id for c in self.claims], "claim ids")
        other = [c.id for c in self.claims
                 if c.section_id not in (None, self.section_id) or not c.id.startswith(f"{self.section_id}-")]
        if other:
            raise ValueError(f"claims from another section: {other}")
        return self

    def full_claims(self) -> list[Claim]:
        """The claims with section_id filled in, as logged."""
        return [Claim.model_validate({**c.model_dump(), "section_id": self.section_id}) for c in self.claims]


__all__ = [
    "ChaseSettings", "StatusSettings", "RetrievalInput", "ScreeningCandidate", "ScreeningInput",
    "ScreeningOutput", "CriteriaChange", "PriorExclusion", "SteeringInput", "SteeringChange",
    "SteeringOutput", "Confusable", "SynthesisInput", "ClaimCheckOutput",
]
