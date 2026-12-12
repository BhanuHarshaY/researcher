"""Graph state (DESIGN.md §2.3). Everything is plain JSON (contract models
dumped with mode="json"), so the SQLite checkpointer can store it and the log
can rebuild it."""
from __future__ import annotations

from typing import Any, TypedDict


class State(TypedDict, total=False):
    # persistent across turns
    criteria: list[dict]          # approved CriteriaVersion
    active_version: int | None
    queries: list[dict]           # Query
    papers: dict[str, dict]       # id -> PaperView
    decisions: list[dict]         # Decision (append-only)
    status: dict[str, dict]       # id -> StatusCheck
    paper_sets: list[dict]        # PaperSetVersion
    outlines: list[dict]          # OutlineVersion (approved)
    coverage: dict | None         # CoverageReport
    claims: list[dict]            # Claim
    claim_counts: dict | None     # the claim checker's counts for those claims (drafted, checked, kept, ...)
    chased: dict[str, list[str]]  # seed -> reference ids fetched
    citing: dict[str, list[str]]  # seed -> citing ids fetched by the chase (get_citations)
    expected_named: list[dict]    # papers the user named at G2 (expect_paper values), matched by coverage
    preprint_pending: dict[str, str]  # preprint -> possible journal version whose authors aren't compared yet
    scope: dict[str, bool]        # category id -> in scope (G2 set_scope edits)
    sweeps_run: list[str]         # notice-sweep queries already run (never repeated)
    notices: list[dict]           # notices those sweeps found: {id, title}
    preprint_checked: list[str]   # papers whose preprint check (title search) has run
    messages: list[dict]          # chat history
    # this user turn
    turn: int
    user_message: str
    user_seq: int
    intents: list[str]
    route: str
    paper_refs: list[str]
    pending_criteria: dict | None     # CriteriaVersion proposed at G1
    carry: list[dict]                 # unused (the re-screen plan is made when G1 approves the version)
    g1_replan: bool                   # G1 edits touched a facet criterion: round 2 re-plans the searches
    partial: list[str]                # papers included under the previous version, checked only against ...
    partial_criteria: list[str]       # ... the added or changed criteria
    needs_search: bool
    new_query_ids: list[str]
    ran_this_turn: list[str]          # ids of the queries run this turn (the notice sweep's topics)
    outline_draft: dict | None        # OutlineVersion proposed at G2
    split: dict | None                # budget split proposed with the queries
    claims_draft: list[dict]          # claims before the claim check
    g1_next: str
    g2_next: str
    gates_this_turn: int
    g1_round: int
    g2_round: int
    g1_edits: list[dict]
    budget_exhausted: bool
    notes: list[str]                  # what wasn't done this turn
    answer: str
    answered: bool                    # why_not / list_decisions answered from the log this turn
    add_candidate: str | None         # a why-not paper found eligible: the one-item "Add X?" gate asks
    reply: str


def initial_state() -> dict[str, Any]:
    return {"criteria": [], "active_version": None, "queries": [], "papers": {}, "decisions": [],
            "status": {}, "paper_sets": [], "outlines": [], "coverage": None, "claims": [], "claim_counts": None,
            "chased": {},
            "citing": {}, "expected_named": [], "preprint_pending": {}, "scope": {}, "sweeps_run": [], "notices": [],
            "preprint_checked": [], "messages": []}


def turn_input(turn: int, message: str) -> dict[str, Any]:
    """What each user turn resets."""
    return {"turn": turn, "user_message": message, "intents": [], "route": "", "paper_refs": [],
            "pending_criteria": None, "carry": [], "g1_replan": False, "partial": [], "partial_criteria": [], "needs_search": False, "new_query_ids": [], "ran_this_turn": [],
            "outline_draft": None, "split": None, "claims_draft": [], "g1_next": "", "g2_next": "",
            "gates_this_turn": 0, "g1_round": 1, "g2_round": 1, "g1_edits": [],
            "budget_exhausted": False, "notes": [], "answer": "", "answered": False, "add_candidate": None,
            "reply": ""}
