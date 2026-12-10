"""The LangGraph StateGraph and the turn routing (DESIGN.md §2.1, §2.6).

Retrieval runs retrieve (the approved queries) → screen → chase (citations
from the included papers, then the new ids screened) → resolve, once per
turn (§4.1: chasing starts after the first screening pass). A paper named at
G2 (expect_paper) is matched against the papers already seen, with no new
search: round 2 goes back to coverage, not to retrieve."""
from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from .gates import latest_decisions
from .state import State

NODES = ["intake", "criteria", "steer", "plan_queries", "gate_plan", "retrieve", "screen", "chase", "resolve", "status",
         "coverage", "outline", "gate_paper_set", "revise_outline", "draft", "claim_check", "answer_from_log",
         "gate_add_paper", "respond"]
LOG_INTENTS = ("why_not", "list_decisions")


def after_intake(s) -> str:
    """One pass per user turn, whatever the intents (§2.6): the route is the first of criteria, task and
    revise_text that the message carries; why_not and list_decisions alone go straight to the log."""
    route = s["route"]
    if route == "task":
        return "criteria" if s["turn"] == 1 or not s["criteria"] else "plan_queries"   # "add more papers"
    return {"criteria": "criteria", "why_not": "answer_from_log", "list_decisions": "answer_from_log",
            "revise_text": "revise_outline", "other": "respond"}[route]


def to_respond(s) -> str:
    """why_not and list_decisions that came with another route are answered from the log before respond."""
    return "answer_from_log" if any(i in s["intents"] for i in LOG_INTENTS) and not s.get("answered") else "respond"


def after_steer(s) -> str:
    return "plan_queries" if s["needs_search"] else "gate_plan"


def after_coverage(s) -> str:
    return "outline" if latest_decisions(s["decisions"], s["active_version"]) else to_respond(s)


def build_graph(pipeline, checkpointer):
    g = StateGraph(State)
    for name in NODES:
        g.add_node(name, getattr(pipeline, name))
    g.add_edge(START, "intake")
    g.add_conditional_edges("intake", after_intake, ["criteria", "plan_queries", "answer_from_log", "revise_outline",
                                                     "respond"])
    g.add_edge("criteria", "steer")
    g.add_conditional_edges("steer", after_steer, ["plan_queries", "gate_plan"])
    g.add_edge("plan_queries", "gate_plan")
    g.add_conditional_edges("gate_plan", lambda s: s["g1_next"], ["criteria", "retrieve"])
    g.add_edge("retrieve", "screen")
    g.add_edge("screen", "chase")
    g.add_edge("chase", "resolve")
    g.add_edge("resolve", "status")
    g.add_edge("status", "coverage")
    g.add_conditional_edges("coverage", after_coverage, ["outline", "answer_from_log", "respond"])
    g.add_edge("outline", "gate_paper_set")
    g.add_conditional_edges("gate_paper_set", lambda s: s["g2_next"], ["coverage", "revise_outline", "draft"])
    g.add_edge("revise_outline", "draft")
    g.add_edge("draft", "claim_check")
    g.add_conditional_edges("claim_check", to_respond, ["answer_from_log", "respond"])
    g.add_conditional_edges("answer_from_log", lambda s: "gate_add_paper" if s.get("add_candidate") else "respond",
                            ["gate_add_paper", "respond"])
    g.add_edge("gate_add_paper", "respond")
    g.add_edge("respond", END)
    return g.compile(checkpointer=checkpointer)
