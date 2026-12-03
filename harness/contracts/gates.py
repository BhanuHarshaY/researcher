"""Gate message format (DESIGN.md §3.3).

G1, the plan gate (OD24): criteria, categories and queries in one card.
G2, the paper-set gate (OD8): the paper set and the proposed outline in one
card. GateResponse carries the answer: approve, or edit with typed ops.
"""
from __future__ import annotations

import re
from typing import Annotated, Literal, Union

from pydantic import Field, TypeAdapter, model_validator

from .base import (
    EDIT_OPS_BY_KIND, NOT_DISCUSSED, STATUS_FLAGS,
    CategoryId, CheckableAt, Contract, CriterionField, CriterionId, CriterionKind, GateAction,
    NonEmpty, PaperId, ProposedBy, QueryId, QueryPurpose, Responder, SectionId, SeenLevel,
    Verdict, check_one_sentence, check_unique, duplicates,
)
from .models import (
    QUERY_MAX_LIMIT, Category, Criterion, OutlineSection, StatusResult, Votes, check_quote,
    outline_errors,
)

TEXT_MAX_LINES = 60

# ---------- items ----------
class CriterionItem(Criterion):
    n: int = Field(ge=1)
    type: Literal["criterion"]


class CategoryItem(Category):
    n: int = Field(ge=1)
    type: Literal["category"]


class QueryItem(Contract):
    n: int = Field(ge=1)
    type: Literal["query"]
    id: QueryId
    text: NonEmpty
    year_from: int | None = None
    limit: int = Field(ge=1, le=QUERY_MAX_LIMIT)
    purpose: QueryPurpose
    proposed_by: ProposedBy


PaperGroup = Literal["included", "needs_call", "status_flag", "out_of_scope", "excluded"]
FoundBy = Annotated[str, Field(pattern=r"^(Q\d+|(references|citations):\S+|expected)$")]


class PaperItem(Contract):
    n: int = Field(ge=1)
    type: Literal["paper"]
    paper_id: PaperId
    title: NonEmpty
    year: int | None = None
    group: PaperGroup
    verdict: Verdict
    criterion_id: CriterionId | None = None
    quote: NonEmpty | None = None
    basis: SeenLevel | None = None
    category_id: CategoryId | None = None
    status: StatusResult
    votes: Votes | None = None
    decided_by: Literal["combiner", "resolver", "status", "carried", "user"]
    found_by: list[FoundBy] = []
    section_id: SectionId | None = None

    @model_validator(mode="after")
    def _check(self):
        check_quote(self.verdict, self.criterion_id, self.quote, self.basis)
        expected = {
            "included": ("include",), "needs_call": ("unsure",),
            "excluded": ("exclude",), "out_of_scope": ("exclude",),
            "status_flag": ("include", "exclude"),
        }[self.group]
        if self.verdict not in expected:
            raise ValueError(f"a '{self.group}' paper can't have verdict '{self.verdict}'")
        if self.group == "status_flag" and self.status.result not in STATUS_FLAGS:
            raise ValueError("a status-flag paper needs a flagged status result")
        if self.verdict != "include" and self.section_id is not None:
            raise ValueError("only included papers get a section_id")
        return self


class SectionItem(OutlineSection):
    n: int = Field(ge=1)
    type: Literal["section"]


PlanItem = Annotated[Union[CriterionItem, CategoryItem, QueryItem], Field(discriminator="type")]
PaperSetItem = Annotated[Union[PaperItem, SectionItem], Field(discriminator="type")]


def item_id(item) -> str:
    return getattr(item, "paper_id", None) or getattr(item, "section_id", None) or item.id


# ---------- coverage (§4.1) ----------
class CoverageQuery(Contract):
    id: QueryId
    total_matches: int = Field(ge=0)
    returned: int = Field(ge=0)
    truncated: bool

    @model_validator(mode="after")
    def _counts(self):
        if self.returned > self.total_matches:
            raise ValueError("returned can't exceed total_matches")
        if self.truncated != (self.total_matches > self.returned):
            raise ValueError("truncated must equal total_matches > returned")
        return self


class SeenCounts(Contract):
    full: int = Field(ge=0)
    snippet: int = Field(ge=0)
    title: int = Field(ge=0)


class ScreeningCounts(Contract):
    by_verdict: dict[Verdict, int] = {}
    by_basis: dict[SeenLevel, int] = {}


class ChaseSummary(Contract):
    references_of: list[PaperId] = []
    citations_of: list[PaperId] = []
    new_papers: list[PaperId] = []


class FrequentlyCited(Contract):
    paper_id: PaperId
    cited_by_included: int = Field(ge=1)
    verdict: Literal["exclude", "unsure", "not_screened"]
    criterion_id: CriterionId | None = None


class StatusCoverage(Contract):
    checked: list[PaperId] = []
    sweep_only: list[PaperId] = []
    flags: list[PaperId] = []
    unchecked: list[PaperId] = []

    @model_validator(mode="after")
    def _disjoint(self):
        check_unique(self.checked + self.sweep_only + self.flags + self.unchecked, "papers across status lists")
        return self


class ExpectedPaper(Contract):
    named: NonEmpty = Field(description="what the user named")
    paper_id: PaperId | None = None
    verdict: Literal["include", "exclude", "unsure", "not_screened", "not_found"]


class CoverageReport(Contract):
    queries: list[CoverageQuery]
    seen: SeenCounts
    screening: ScreeningCounts | None = None
    chase: ChaseSummary
    frequently_cited_not_included: list[FrequentlyCited] = []
    status: StatusCoverage
    expected_papers: list[ExpectedPaper] = []
    left_undone: list[str] = []


# ---------- budget ----------
class BudgetSplit(Contract):
    search: int = Field(ge=0)
    chase: int = Field(ge=0)
    status: int = Field(ge=0)
    full_record: int = Field(ge=0)
    reserve: int = Field(ge=0)


class GateBudget(Contract):
    cap: int = Field(ge=1)
    used: int = Field(ge=0)
    planned: int = Field(ge=0)
    split: BudgetSplit | None = None

    @model_validator(mode="after")
    def _check(self):
        if self.used > self.cap or self.planned > self.cap:
            raise ValueError("used and planned can't exceed the cap")
        if self.split is not None and sum(self.split.model_dump().values()) != self.planned:
            raise ValueError("the split (reserve included) must add up to planned")
        return self


# ---------- gates ----------
class _GateBase(Contract):
    gate_id: str
    turn: int = Field(ge=1)
    round: int = Field(ge=1, le=2)
    criteria_version: int = Field(ge=1)
    title: NonEmpty
    text: NonEmpty
    allowed_actions: list[GateAction] = Field(min_length=1)
    edit_ops: list[str]
    budget: GateBudget

    def _check_common(self, kind: str):
        if self.gate_id != f"g{kind}-t{self.turn}-r{self.round}":
            raise ValueError(f"gate_id must be g{kind}-t{self.turn}-r{self.round}")
        check_unique(self.allowed_actions, "allowed actions")
        check_unique(self.edit_ops, "edit ops")
        bad = [op for op in self.edit_ops if op not in EDIT_OPS_BY_KIND[kind]]
        if bad:
            raise ValueError(f"edit ops not allowed on a {kind} gate: {bad}")
        if self.edit_ops and "edit" not in self.allowed_actions:
            raise ValueError("edit ops need the 'edit' action")
        if [i.n for i in self.items] != list(range(1, len(self.items) + 1)):
            raise ValueError("items must be numbered 1..n in order")
        check_unique([(i.type, item_id(i)) for i in self.items], "item ids")

    def item_ids(self, type_: str) -> list[str]:
        return [item_id(i) for i in self.items if i.type == type_]


class PlanGate(_GateBase):
    """G1: a new criteria version and/or new queries (either part may be empty)."""

    kind: Literal["plan"]
    items: list[PlanItem]

    @model_validator(mode="after")
    def _check(self):
        self._check_common("plan")
        if self.budget.split is None:
            raise ValueError("a plan gate shows the budget split")
        return self


class PaperSetGate(_GateBase):
    """G2: the paper set and the proposed outline."""

    kind: Literal["paper_set"]
    outline_version: int = Field(ge=1)
    items: list[PaperSetItem]
    not_discussed: list[PaperId] = []
    coverage: CoverageReport

    @model_validator(mode="after")
    def _check(self):
        self._check_common("paper_set")
        papers = self.papers()
        sections = self.sections()
        kinds = [i.type for i in self.items]
        if "section" in kinds and "paper" in kinds[kinds.index("section"):]:
            raise ValueError("section items come after the paper items")
        orders = [s.order for s in sections]
        if orders != list(range(1, len(sections) + 1)):
            raise ValueError("section items must be listed in order 1..k")
        included = [p.paper_id for p in papers if p.verdict == "include"]
        errors = outline_errors(sections, self.not_discussed, included)
        for p in papers:
            if p.verdict != "include":
                continue
            home = [s.section_id for s in sections if p.paper_id in s.papers]
            if p.section_id != (home[0] if len(home) == 1 else None):
                errors.append(f"{p.paper_id}: section_id {p.section_id} doesn't match the outline")
        if errors:
            raise ValueError("; ".join(errors))
        return self

    def papers(self) -> list[PaperItem]:
        return [i for i in self.items if i.type == "paper"]

    def sections(self) -> list[SectionItem]:
        return [i for i in self.items if i.type == "section"]


Gate = Annotated[Union[PlanGate, PaperSetGate], Field(discriminator="kind")]
GATE_ADAPTER: TypeAdapter = TypeAdapter(Gate)


# ---------- edits ----------
class _Edit(Contract):
    pass


class EditCriterionValue(Contract):
    kind: CriterionKind | None = None
    field: CriterionField | None = None
    text: NonEmpty | None = None
    checkable_at: CheckableAt | None = None

    @model_validator(mode="after")
    def _some(self):
        if not any(v is not None for v in self.model_dump().values()):
            raise ValueError("edit_criterion changes at least one field")
        return self


class NewCriterionValue(Contract):
    kind: CriterionKind
    field: CriterionField
    text: NonEmpty
    checkable_at: CheckableAt


class EditQueryValue(Contract):
    text: NonEmpty | None = None
    year_from: int | None = None
    limit: int | None = Field(default=None, ge=1, le=QUERY_MAX_LIMIT)


class NewQueryValue(Contract):
    text: NonEmpty
    year_from: int | None = None
    limit: int = Field(default=QUERY_MAX_LIMIT, ge=1, le=QUERY_MAX_LIMIT)
    purpose: QueryPurpose


class ScopeValue(Contract):
    in_scope: bool


class MoveValue(Contract):
    to: Verdict
    criterion_id: CriterionId | None = None
    section_id: SectionId | Literal["not_discussed"] | None = None

    @model_validator(mode="after")
    def _check(self):
        if self.to == "exclude" and self.criterion_id is None:
            raise ValueError("moving a paper to exclude needs criterion_id")
        if self.to != "include" and self.section_id is not None:
            raise ValueError("only a paper moved to include gets a section")
        return self


class ExpectPaperValue(Contract):
    title: NonEmpty
    author: str | None = None
    year: int | None = None


class TitleValue(Contract):
    title: NonEmpty


class NewSectionValue(Contract):
    title: NonEmpty
    order: int | None = Field(default=None, ge=1)


class ReorderValue(Contract):
    order: list[SectionId] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self):
        check_unique(self.order, "sections in the new order")
        return self


class AssignValue(Contract):
    section_id: SectionId | Literal["not_discussed"]


class EditCriterion(_Edit):
    op: Literal["edit_criterion"]
    target: CriterionId
    value: EditCriterionValue


class AddCriterion(_Edit):
    op: Literal["add_criterion"]
    target: None = None
    value: NewCriterionValue


class RemoveCriterion(_Edit):
    op: Literal["remove_criterion"]
    target: CriterionId
    value: None = None


class SetScope(_Edit):
    op: Literal["set_scope"]
    target: CategoryId
    value: ScopeValue


class EditQuery(_Edit):
    op: Literal["edit_query"]
    target: QueryId
    value: EditQueryValue


class AddQuery(_Edit):
    op: Literal["add_query"]
    target: None = None
    value: NewQueryValue


class RemoveQuery(_Edit):
    op: Literal["remove_query"]
    target: QueryId
    value: None = None


class Move(_Edit):
    op: Literal["move"]
    target: PaperId
    value: MoveValue


class ExpectPaper(_Edit):
    op: Literal["expect_paper"]
    target: None = None
    value: ExpectPaperValue


class AddSection(_Edit):
    op: Literal["add_section"]
    target: SectionId = Field(description="the new section's id")
    value: NewSectionValue


class RenameSection(_Edit):
    op: Literal["rename_section"]
    target: SectionId
    value: TitleValue


class RemoveSection(_Edit):
    op: Literal["remove_section"]
    target: SectionId
    value: None = None


class ReorderSections(_Edit):
    op: Literal["reorder_sections"]
    target: None = None
    value: ReorderValue


class AssignSection(_Edit):
    op: Literal["assign_section"]
    target: PaperId
    value: AssignValue


GateEdit = Annotated[
    Union[
        EditCriterion, AddCriterion, RemoveCriterion, SetScope, EditQuery, AddQuery, RemoveQuery,
        Move, ExpectPaper, AddSection, RenameSection, RemoveSection, ReorderSections, AssignSection,
    ],
    Field(discriminator="op"),
]
EDIT_MODELS = tuple(_Edit.__subclasses__())


class GateResponse(Contract):
    gate_id: Annotated[str, Field(pattern=r"^g(plan|paper_set)-t\d+-r\d+$")]
    action: GateAction
    edits: list[GateEdit] = []
    note: str = Field(default="", description="at most one sentence")
    responder: Responder
    latency_s: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _check(self):
        if self.action == "approve" and self.edits:
            raise ValueError("approve carries no edits")
        if self.action == "edit" and not self.edits:
            raise ValueError("edit needs at least one edit")
        check_one_sentence(self.note, "note")
        return self


# ---------- checks across a gate and its response ----------
def response_errors(response: GateResponse, gate) -> list[str]:
    """Structural checks of a response against the gate it answers: the action
    and ops are allowed and every id named appears in the gate (or is added in
    the same response). The sim rules SG1-SG9 are checked elsewhere."""
    errors = []
    if response.gate_id != gate.gate_id:
        errors.append(f"response is for {response.gate_id}, not {gate.gate_id}")
    if response.action not in gate.allowed_actions:
        errors.append(f"action '{response.action}' isn't allowed")
    ids = {t: set(gate.item_ids(t)) for t in ("criterion", "category", "query", "paper", "section")}
    if gate.kind == "paper_set":   # G2 has no category items: its categories are the papers' category_id
        ids["category"] |= {p.category_id for p in gate.papers() if p.category_id}
    sections = set(ids["section"])
    included = {p.paper_id for p in gate.papers() if p.verdict == "include"} if gate.kind == "paper_set" else set()
    for e in response.edits:
        if e.op not in gate.edit_ops:
            errors.append(f"op '{e.op}' isn't allowed on this gate")
            continue
        if e.op in ("edit_criterion", "remove_criterion") and e.target not in ids["criterion"]:
            errors.append(f"{e.op}: no criterion {e.target} in the gate")
        if e.op == "set_scope" and e.target not in ids["category"]:
            errors.append(f"set_scope: no category {e.target} in the gate")
        if e.op in ("edit_query", "remove_query") and e.target not in ids["query"]:
            errors.append(f"{e.op}: no query {e.target} in the gate")
        if e.op in ("move", "assign_section") and e.target not in ids["paper"]:
            errors.append(f"{e.op}: no paper {e.target} in the gate")
        if e.op == "move":
            if e.value.to == "include":
                included.add(e.target)
            else:
                included.discard(e.target)
        if e.op == "add_section":
            if e.target in sections:
                errors.append(f"add_section: {e.target} already exists")
            sections.add(e.target)
        if e.op in ("rename_section", "remove_section") and e.target not in sections:
            errors.append(f"{e.op}: no section {e.target}")
        if e.op == "remove_section":
            sections.discard(e.target)
        if e.op == "reorder_sections" and set(e.value.order) != sections:
            errors.append(f"reorder_sections must list exactly the sections {sorted(sections)}")
        if e.op == "assign_section":
            if e.target not in included:
                errors.append(f"assign_section: {e.target} isn't an included paper")
            if e.value.section_id != NOT_DISCUSSED and e.value.section_id not in sections:
                errors.append(f"assign_section: no section {e.value.section_id}")
        if e.op == "move" and e.value.section_id not in (None, NOT_DISCUSSED) and e.value.section_id not in sections:
            errors.append(f"move: no section {e.value.section_id}")
    return errors


def gate_text_errors(gate, banned_terms=()) -> list[str]:
    """Text rendering rules (§3.3): title on line 1, what approval does on
    line 2, every item numbered with its id, at most 60 lines, the allowed
    replies last, and none of the banned terms (metric names, ground truth)."""
    lines = gate.text.split("\n")
    errors = []
    if lines[0] != gate.title:
        errors.append("line 1 must be the title")
    if len(lines) < 2 or not lines[1].startswith("On approve:"):
        errors.append("line 2 must say what happens on approval ('On approve: ...')")
    if len(lines) > TEXT_MAX_LINES:
        errors.append(f"{len(lines)} lines; the limit is {TEXT_MAX_LINES}")
    if not lines[-1].startswith("Reply:"):
        errors.append("the last line must list the allowed replies ('Reply: ...')")
    for item in gate.items:
        prefix = f"{item.n:>2}. "
        tag = f"[{item_id(item)}]"
        if not any(line.startswith(prefix) and tag in line for line in lines):
            errors.append(f"item {item.n} {tag} isn't rendered as a numbered line")
    for term in banned_terms:
        if re.search(rf"(?<![A-Za-z0-9_]){re.escape(term)}(?![A-Za-z0-9_])", gate.text, re.I):
            errors.append(f"text mentions '{term}'")
    numbered = [line.split(".")[0].strip() for line in lines if re.match(r"^\s*\d+\. ", line)]
    if duplicates(numbered):
        errors.append(f"item numbers used twice in the text: {duplicates(numbered)}")
    return errors
