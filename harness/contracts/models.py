"""Shared data models (DESIGN.md §3.2).

No model carries ground truth: no publication status from the corpus, no
labels, no hidden_from_search. StatusCheck is the agent's own check, built
only from what the tools returned.
"""
from __future__ import annotations

import re
from typing import Literal

from pydantic import Field, model_validator

from .base import (
    LEVEL_RANK, NOT_DISCUSSED, STATUS_FLAGS,
    CategoryId, CheckableAt, ClaimId, ClaimOutcome, ClaimVerdict, Contract, CriterionField,
    CriterionId, CriterionKind, DecisionActor, DecisionId, GateId, NonEmpty, OutlineSource,
    PaperId, PaperSetGateId, PassageId, ProposedBy, QueryId, QueryPurpose, QueryState,
    SectionId, SeenLevel, StatusMethod, StatusValue, Verdict,
    check_unique, check_words, duplicates,
)

QUOTE_MAX_WORDS = 40
DecisionReason = Literal["budget_exhausted"]
RATIONALE_MAX_WORDS = 25
QUERY_MAX_LIMIT = 50


# ---------- PaperView ----------
class Passage(Contract):
    pid: PassageId
    section: str | None = None
    text: NonEmpty


class SeenText(Contract):
    """Exactly what the tools returned. `abstract` is the full abstract from
    get_paper; `snippet` is the search-result snippet."""

    title: NonEmpty
    snippet: str | None = None
    abstract: str | None = None
    passages: list[Passage] | None = None


def check_seen_text(level: str, seen: SeenText) -> None:
    """The text present must match the seen level."""
    has_full = seen.abstract is not None or seen.passages is not None
    if level == "title" and (seen.snippet is not None or has_full):
        raise ValueError("seen_level 'title' can't carry a snippet, abstract or passages")
    if level == "snippet" and (seen.snippet is None or has_full):
        raise ValueError("seen_level 'snippet' needs a snippet and no full-record text")
    if level == "full" and not has_full:
        raise ValueError("seen_level 'full' needs the abstract or passages from get_paper")


def text_at_basis(seen: SeenText, basis: str) -> list[str]:
    """The texts a quote at this basis may come from."""
    texts = [seen.title]
    if basis in ("snippet", "full") and seen.snippet:
        texts.append(seen.snippet)
    if basis == "full":
        texts += [seen.abstract or ""] + [p.text for p in seen.passages or []]
    return texts


def quote_in_seen_text(quote: str, seen: SeenText, basis: str) -> bool:
    """The code check behind quote_verified: the quote appears verbatim in
    the text seen at its stated basis."""
    return bool(quote) and any(quote in t for t in text_at_basis(seen, basis))


class PaperView(Contract):
    id: PaperId
    title: NonEmpty
    year: int | None = None
    venue: str | None = None
    authors: list[str] = []
    doi: str | None = None
    seen_level: SeenLevel
    seen_text: SeenText
    found_by: list[int] = Field(default=[], description="log seq of the queries or citation lists that surfaced it")
    n_citations: int | None = Field(default=None, ge=0)
    preprint_like: bool = False
    category_id: CategoryId | None = None

    @model_validator(mode="after")
    def _check(self):
        if self.seen_text.title != self.title:
            raise ValueError("seen_text.title must equal title")
        check_seen_text(self.seen_level, self.seen_text)
        if self.seen_text.passages:
            wrong = [p.pid for p in self.seen_text.passages if not p.pid.startswith(f"{self.id}#")]
            if wrong:
                raise ValueError(f"passages {wrong} don't belong to {self.id}")
        return self


# ---------- criteria ----------
class Criterion(Contract):
    id: CriterionId
    kind: CriterionKind
    field: CriterionField
    text: NonEmpty
    checkable_at: CheckableAt


class Category(Contract):
    id: CategoryId
    label: NonEmpty
    in_scope: bool


class CriteriaSet(Contract):
    """The criteria and categories of one version, as screeners see them."""

    version: int = Field(ge=1)
    criteria: list[Criterion] = Field(min_length=1)
    categories: list[Category] = []

    @model_validator(mode="after")
    def _unique(self):
        check_unique([c.id for c in self.criteria], "criterion ids")
        check_unique([k.id for k in self.categories], "category ids")
        return self

    def ids(self) -> set[str]:
        return {c.id for c in self.criteria} | {k.id for k in self.categories}


class CriteriaDiff(Contract):
    """Criterion and category ids, computed by code."""

    added: list[CriterionId | CategoryId] = []
    removed: list[CriterionId | CategoryId] = []
    changed: list[CriterionId | CategoryId] = []


class CriteriaVersion(CriteriaSet):
    parent: int | None = None
    created_turn: int = Field(ge=1)
    source_seq: int = Field(ge=0, description="log seq of the user message or gate response it came from")
    diff: CriteriaDiff = CriteriaDiff()
    approved_by: GateId | None = None

    @model_validator(mode="after")
    def _lineage(self):
        if (self.version == 1) != (self.parent is None):
            raise ValueError("only version 1 has no parent")
        if self.parent is not None and self.parent >= self.version:
            raise ValueError("parent must be an earlier version")
        ids = self.ids()
        missing = [i for i in self.diff.added + self.diff.changed if i not in ids]
        if missing:
            raise ValueError(f"diff names ids not in this version: {missing}")
        still = [i for i in self.diff.removed if i in ids]
        if still:
            raise ValueError(f"diff removes ids still in this version: {still}")
        if self.approved_by is not None and not self.approved_by.startswith("gplan-"):
            raise ValueError("criteria are approved at a plan gate (G1)")
        return self


# ---------- queries ----------
class QueryResult(Contract):
    ids: list[PaperId]
    total_matches: int = Field(ge=0)
    returned: int = Field(ge=0)
    truncated: bool

    @model_validator(mode="after")
    def _counts(self):
        check_unique(self.ids, "result ids")
        if self.returned != len(self.ids):
            raise ValueError("returned must equal len(ids)")
        if self.returned > self.total_matches:
            raise ValueError("returned can't exceed total_matches")
        if self.truncated != (self.total_matches > self.returned):
            raise ValueError("truncated must equal total_matches > returned")
        return self


def check_run_result(state: str, result) -> None:
    if (state == "run") != (result is not None):
        raise ValueError("a query has a result exactly when its state is 'run'")


class Query(Contract):
    id: QueryId
    text: NonEmpty
    year_from: int | None = None
    limit: int = Field(default=QUERY_MAX_LIMIT, ge=1, le=QUERY_MAX_LIMIT)
    purpose: QueryPurpose
    criteria_version: int | None = Field(default=None, ge=1)
    proposed_by: ProposedBy | None = None
    state: QueryState = "proposed"
    result: QueryResult | None = None

    @model_validator(mode="after")
    def _state(self):
        check_run_result(self.state, self.result)
        return self


class QueryUpdate(Contract):
    """A state change of a logged query, e.g. when it runs."""

    id: QueryId
    state: QueryState
    result: QueryResult | None = None

    @model_validator(mode="after")
    def _state(self):
        check_run_result(self.state, self.result)
        return self


# ---------- screening decisions ----------
class Votes(Contract):
    A: Verdict
    B: Verdict
    C: Verdict


def check_quote(verdict: str, criterion_id, quote, basis) -> None:
    if verdict == "exclude" and criterion_id is None:
        raise ValueError("an exclude needs criterion_id")
    if (quote is None) != (basis is None):
        raise ValueError("quote and basis go together")
    check_words(quote, QUOTE_MAX_WORDS, "quote")


class ScreenerVerdict(Contract):
    """One screener's proposal for one paper (an LLM output). Code adds the
    decision id, version, actor and quote_verified when it logs a Decision."""

    paper_id: PaperId
    verdict: Verdict
    criterion_id: CriterionId | None = None
    quote: NonEmpty
    basis: SeenLevel
    category_id: CategoryId | None = None
    rationale: NonEmpty

    @model_validator(mode="after")
    def _check(self):
        check_quote(self.verdict, self.criterion_id, self.quote, self.basis)
        check_words(self.rationale, RATIONALE_MAX_WORDS, "rationale")
        return self


class Decision(Contract):
    """Append-only. The latest decision per paper and criteria version wins."""

    id: DecisionId
    paper_id: PaperId
    criteria_version: int = Field(ge=1)
    actor: DecisionActor
    verdict: Verdict
    criterion_id: CriterionId | None = None
    quote: NonEmpty | None = None
    basis: SeenLevel | None = None
    quote_verified: bool = False
    category_id: CategoryId | None = None
    rationale: str | None = None
    votes: Votes | None = None
    carried_from: DecisionId | None = None
    supersedes: DecisionId | None = None
    reason: DecisionReason | None = Field(
        default=None,
        description="set by code when no screener verdict decided the paper; "
                    "'budget_exhausted': the turn's tool budget ran out before screening finished")

    @model_validator(mode="after")
    def _check(self):
        check_quote(self.verdict, self.criterion_id, self.quote, self.basis)
        check_words(self.rationale, RATIONALE_MAX_WORDS, "rationale")
        budget_left = self.reason == "budget_exhausted"
        if budget_left and (self.actor != "combiner" or self.verdict != "unsure"):
            raise ValueError("'budget_exhausted' is a combiner decision with verdict 'unsure'")
        if self.quote is None and self.actor != "user" and not budget_left:
            raise ValueError("only a user move, or a paper left unscreened when the budget "
                             "ran out (reason 'budget_exhausted'), may have no quote")
        if self.quote_verified and self.quote is None:
            raise ValueError("quote_verified needs a quote")
        if self.votes is not None and self.actor != "combiner":
            raise ValueError("votes are set only on combiner decisions")
        if self.actor == "combiner" and self.votes is None and not budget_left:
            raise ValueError("a combiner decision needs votes, unless the budget ran out first")
        if self.votes is not None:
            v = {self.votes.A, self.votes.B, self.votes.C}
            if len(v) == 1 and self.verdict not in v:
                raise ValueError("a unanimous vote is final: verdict must match it")
        if self.actor == "carried" and self.carried_from is None:
            raise ValueError("a carried decision needs carried_from")
        if self.id in (self.carried_from, self.supersedes):
            raise ValueError("a decision can't point to itself")
        return self


# ---------- status ----------
class StatusResult(Contract):
    result: StatusValue
    method: StatusMethod | None = None
    evidence_id: PaperId | None = Field(default=None, description="the notice or journal version")

    @model_validator(mode="after")
    def _check(self):
        r, m = self.result, self.method
        if r == "unchecked" and (m is not None or self.evidence_id is not None):
            raise ValueError("'unchecked' has no method or evidence")
        if r == "sweep_only" and m != "notice_sweep":
            raise ValueError("'sweep_only' means only the notice sweep covered it")
        if r == "no_notice_found" and m not in ("get_citations", "title_search"):
            raise ValueError("'no_notice_found' needs a per-paper check")
        if r in STATUS_FLAGS and (self.evidence_id is None or m is None):
            raise ValueError(f"'{r}' needs evidence_id and method")
        if r not in STATUS_FLAGS and self.evidence_id is not None:
            raise ValueError(f"'{r}' has no evidence_id")
        return self


class StatusCheck(StatusResult):
    paper_id: PaperId
    checked_turn: int = Field(ge=1)

    @model_validator(mode="after")
    def _self_evidence(self):
        if self.evidence_id == self.paper_id:
            raise ValueError("evidence_id must be another record")
        return self


# ---------- paper set and outline ----------
class PaperSetVersion(Contract):
    version: int = Field(ge=1)
    criteria_version: int = Field(ge=1)
    included: list[PaperId]
    unsure: list[PaperId] = []
    excluded_count: int = Field(ge=0)
    approved_by: PaperSetGateId | None = None

    @model_validator(mode="after")
    def _check(self):
        check_unique(self.included, "included ids")
        check_unique(self.unsure, "unsure ids")
        both = set(self.included) & set(self.unsure)
        if both:
            raise ValueError(f"papers both included and unsure: {sorted(both)}")
        return self


class SectionPlan(Contract):
    section_id: SectionId
    title: NonEmpty
    papers: list[PaperId] = []


class OutlineSection(SectionPlan):
    order: int = Field(ge=1)


def placement_errors(sections, not_discussed) -> list[str]:
    """Section ids are unique and no paper is placed twice."""
    errors = []
    section_ids = [s.section_id for s in sections]
    if duplicates(section_ids):
        errors.append(f"duplicate section ids: {duplicates(section_ids)}")
    placed = [p for s in sections for p in s.papers] + list(not_discussed)
    for pid in duplicates(placed):
        where = [s.section_id for s in sections if pid in s.papers]
        if pid in not_discussed:
            where.append(NOT_DISCUSSED)
        errors.append(f"{pid} is placed more than once: {where}")
    return errors


def outline_errors(sections, not_discussed, included) -> list[str]:
    """Every included paper sits in exactly one section or in not_discussed,
    and nothing outside the approved set is placed. Returns the problems
    (empty if fine)."""
    errors = placement_errors(sections, not_discussed)
    placed = {p for s in sections for p in s.papers} | set(not_discussed)
    missing = [p for p in included if p not in placed]
    if missing:
        errors.append(f"included papers not placed in the outline: {missing}")
    extra = sorted(placed - set(included))
    if extra:
        errors.append(f"outline places papers outside the approved set: {extra}")
    return errors


def check_outline_approval(source: str, approved_by) -> None:
    if source == "chat":
        if not isinstance(approved_by, int):
            raise ValueError("a chat change is approved by the log seq of the chat message")
    else:
        if isinstance(approved_by, int):
            raise ValueError(f"source '{source}' is approved at a paper-set gate, not by a log seq")
        if source == "gate" and approved_by is None:
            raise ValueError("an outline edited at G2 needs the gate id")


class OutlineVersion(Contract):
    version: int = Field(ge=1)
    paper_set_version: int = Field(ge=1)
    sections: list[OutlineSection]
    not_discussed: list[PaperId] = []
    source: OutlineSource
    approved_by: PaperSetGateId | int | None = Field(
        default=None, description="paper-set gate id, or the log seq of the chat message")

    @model_validator(mode="after")
    def _check(self):
        errors = placement_errors(self.sections, self.not_discussed)
        if errors:
            raise ValueError("; ".join(errors))
        orders = sorted(s.order for s in self.sections)
        if orders != list(range(1, len(self.sections) + 1)):
            raise ValueError(f"section order must be 1..{len(self.sections)}, got {orders}")
        check_outline_approval(self.source, self.approved_by)
        return self

    def errors_against(self, paper_set: PaperSetVersion) -> list[str]:
        """Check the outline against the paper set it was built for."""
        errors = outline_errors(self.sections, self.not_discussed, paper_set.included)
        if self.paper_set_version != paper_set.version:
            errors.append(f"outline is for paper set v{self.paper_set_version}, not v{paper_set.version}")
        return errors


# ---------- claims ----------
class ClaimEvidence(Contract):
    paper_id: PaperId
    pid: PassageId | Literal["snippet"]
    text: str | None = Field(default=None, description="the linked text the drafter used")

    @model_validator(mode="after")
    def _owner(self):
        if self.pid != "snippet" and not self.pid.startswith(f"{self.paper_id}#"):
            raise ValueError(f"passage {self.pid} doesn't belong to {self.paper_id}")
        return self


class ClaimCheckResult(Contract):
    verdict: ClaimVerdict
    correct_id: PaperId | None = None
    compared_with: list[PaperId] = []
    rationale: str = ""

    @model_validator(mode="after")
    def _check(self):
        if (self.verdict == "misattributed") != (self.correct_id is not None):
            raise ValueError("correct_id is set exactly when the verdict is 'misattributed'")
        return self


_CITE_RE = re.compile(r"\[([^\[\]]+)\]")


def cited_in_sentence(sentence: str) -> list[str]:
    """Ids cited inline as [id] or [id1, id2] / [id1; id2]."""
    out = []
    for group in _CITE_RE.findall(sentence):
        out += [p.strip() for p in re.split(r"[;,]", group) if p.strip()]
    return list(dict.fromkeys(out))


class Claim(Contract):
    id: ClaimId
    section_id: SectionId
    sentence: NonEmpty
    cited_ids: list[PaperId]
    evidence: list[ClaimEvidence]
    check: ClaimCheckResult | None = None
    revision: int = Field(default=0, ge=0)
    outcome: ClaimOutcome | None = None
    note: str | None = None

    @model_validator(mode="after")
    def _check(self):
        if self.section_id is not None and not self.id.startswith(f"{self.section_id}-"):
            raise ValueError(f"claim {self.id} isn't in section {self.section_id}")
        check_unique(self.cited_ids, "cited ids")
        if set(cited_in_sentence(self.sentence)) != set(self.cited_ids):
            raise ValueError("cited_ids must match the ids cited inline in the sentence")
        linked = {e.paper_id for e in self.evidence}
        if linked - set(self.cited_ids):
            raise ValueError(f"evidence for papers the claim doesn't cite: {sorted(linked - set(self.cited_ids))}")
        if set(self.cited_ids) - linked:
            raise ValueError(f"cited papers with no linked text: {sorted(set(self.cited_ids) - linked)}")
        not_a_claim = self.check is not None and self.check.verdict == "not_a_claim"
        if not self.cited_ids and not not_a_claim:
            raise ValueError("a claim needs at least one cited paper")
        if self.check is not None and self.check.correct_id in self.cited_ids:
            raise ValueError("correct_id must be a paper the claim doesn't already cite")
        if self.outcome is not None and self.check is None:
            raise ValueError("an outcome needs a check")
        if self.outcome == "kept" and self.check.verdict not in ("supported", "not_a_claim"):
            raise ValueError(f"a '{self.check.verdict}' claim can't be kept")
        return self


class SectionClaim(Claim):
    """A claim inside a per-section batch; it may leave section_id to the batch."""

    section_id: SectionId | None = None


def cited_outside_set(claims, approved_ids) -> list[str]:
    """Ids cited by claims that aren't in the approved paper set."""
    approved = set(approved_ids)
    return sorted({i for c in claims for i in c.cited_ids if i not in approved})


# ---------- budget ----------
class BudgetPlan(Contract):
    search: int = Field(ge=0)
    chase: int = Field(ge=0)
    status: int = Field(ge=0)
    full_record: int = Field(ge=0)


class BudgetState(Contract):
    """Tool-call budget for the current user turn (OD2: every executed call counts)."""

    cap: int = Field(ge=1)
    used: int = Field(ge=0)
    reserve: int = Field(ge=0)
    plan: BudgetPlan | None = None

    @model_validator(mode="after")
    def _check(self):
        if self.used > self.cap:
            raise ValueError("used can't exceed cap")
        planned = self.reserve + (sum(self.plan.model_dump().values()) if self.plan else 0)
        if planned > self.cap:
            raise ValueError(f"plan plus reserve ({planned}) exceeds the cap ({self.cap})")
        return self

    def remaining(self) -> int:
        return self.cap - self.used


def level_at_least(level: str, basis: str) -> bool:
    return LEVEL_RANK[level] >= LEVEL_RANK[basis]
