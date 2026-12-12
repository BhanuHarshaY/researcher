"""Fake-provider fixtures for the LLM nodes (tier 0, DESIGN.md §6).

Each fixture reads the node's INPUT JSON from the request and returns a
deterministic reply that matches the node's schema and passes the code
checks (quotes copied from the text shown, ids from the input). No network,
no API key and no corpus access: only what the node sent.
"""
from __future__ import annotations

import json
import re

STOP = {"a", "an", "and", "the", "of", "or", "in", "on", "for", "to", "with", "does", "do", "is", "are", "i",
        "i'm", "im", "my", "me", "only", "that", "this", "it", "by", "as", "at", "be", "small", "doing",
        "question", "include", "exclude", "list", "their", "key", "briefly", "evidence", "studies", "study"}


def payload(req: dict) -> dict:
    text = req["messages"][0]["content"]
    return json.loads(text.split("INPUT:\n", 1)[1])


def words(text: str, n: int) -> str:
    return " ".join(text.split()[:n])


def intake(req):
    """Every intent the message carries (DESIGN.md §2.6); code orders them."""
    p = payload(req)
    msg, low = p["message"], p["message"].lower()
    refs = re.findall(r'"([^"]+)"', msg) + re.findall(r"\b[A-Z]\d{2,}\b", msg)
    intents = ["task"] if p["turn"] == 1 else []
    if re.search(r"\bwhy\b.*\b(include|exclude|left out|leave out|miss)", low) and refs:
        intents.append("why_not")
    if re.search(r"\b(drop|dropped)\b", low) or re.search(r"\b(list|show)\b.*\b(exclu|drop)", low):
        intents.append("list_decisions")
    if p["turn"] > 1 and re.search(r"\b(only|exclude|tighten|narrow|restrict|also include|my criteria)\b", low):
        intents.append("criteria")
    if p["turn"] > 1 and re.search(r"\b(missed|find more|add any|add more)\b", low):
        intents.append("task")
    if re.search(r"\b(rewrite|revise|paragraph|section|write)\b", low) and "task" not in intents:
        intents.append("revise_text")
    intents = intents or ["other"]
    return {"intents": intents, "criteria_statements": [msg] if {"task", "criteria"} & set(intents) else [],
            "paper_refs": refs if "why_not" in intents else []}


def criteria(req):
    p = payload(req)
    if p.get("parent"):
        return {"criteria": p["parent"]["criteria"], "categories": p["parent"]["categories"]}
    msg = words(p["message"], 30)
    return {"criteria": [
        {"id": "C1", "kind": "include", "field": "population", "text": f"Population and setting as asked: {msg}",
         "checkable_at": "snippet"},
        {"id": "C2", "kind": "include", "field": "outcome", "text": "Reports a learning outcome",
         "checkable_at": "snippet"},
        {"id": "C3", "kind": "exclude", "field": "design", "text": "Reviews and meta-analyses",
         "checkable_at": "snippet"}],
        "categories": [{"id": "K1", "label": "Matches the request", "in_scope": True},
                       {"id": "K2", "label": "Adjacent topic", "in_scope": False}]}


def plan_queries(req):
    p = payload(req)
    terms = [w.strip(".,?()") for w in p["message"].lower().split()]
    terms = [w for w in terms if w and w not in STOP and not w.isdigit()]
    chunks = [" ".join(terms[i:i + 4]) for i in range(0, min(len(terms), 12), 4)] or ["literature review"]
    facets = ["intervention", "population", "outcome"]
    return {"queries": [{"text": c, "limit": 50, "purpose": f"facet:{facets[k % 3]}"} for k, c in enumerate(chunks)],
            "split": {"search": len(chunks), "chase": 4, "status": 4, "full_record": 6}}


# The fake screener files papers on these topics under the first out-of-scope category (an adjacent topic).
ADJACENT_RE = re.compile(r"\b(medical|residents?|clinical|hospital|nursing|worksite|workplace|employees?)\b", re.I)


def screen(req):
    p = payload(req)
    crit = p["criteria"]
    # An ordinary exclusion never cites the scope criterion (valid only for an out-of-scope category).
    exclude_id = next((c["id"] for c in crit["criteria"] if c["kind"] == "exclude" and c["field"] != "scope"),
                      crit["criteria"][0]["id"])
    in_scope = next((k["id"] for k in crit["categories"] if k["in_scope"]), None)
    adjacent = next((k["id"] for k in crit["categories"] if not k["in_scope"]), in_scope)
    out = []
    for c in p["candidates"]:
        category = adjacent if ADJACENT_RE.search(f"{c['title']} {c.get('snippet') or ''}") else in_scope
        text, basis = (c.get("snippet"), "snippet") if c.get("snippet") else (c.get("abstract"), "full")
        if text and (basis == "snippet" or c["seen_level"] == "full"):
            quote = words(text, 8)
            verdict = "exclude" if re.search(r"meta-analy|review", c["title"], re.I) else "include"
        else:
            quote, basis, verdict = words(c["title"], 8), "title", "unsure"
        out.append({"paper_id": c["id"], "verdict": verdict,
                    "criterion_id": exclude_id if verdict == "exclude" else None, "quote": quote, "basis": basis,
                    "category_id": category, "rationale": "Fake screener verdict."})
    return {"batch_id": p["batch_id"], "screener": p["screener"], "decisions": out}


def outline(req):
    p = payload(req)
    ids = [x["id"] for x in p["papers"]]
    return {"sections": [{"section_id": "S1", "title": "Included studies", "papers": ids}], "not_discussed": []}


def revise_outline(req):
    """Regroups when asked to "group ... (a, b, c)": one section per listed group, papers in turn; otherwise
    returns the current outline."""
    p = payload(req)
    groups = re.search(r"\bgroup\b[^(]*\(([^)]*)\)", p["message"], re.I)
    names = [g.strip() for g in groups.group(1).split(",") if g.strip()] if groups else []
    if len(names) < 2:
        return {k: p["outline"][k] for k in ("sections", "not_discussed")}
    ids = [x["id"] for x in p["papers"]]
    return {"sections": [{"section_id": f"S{k + 1}", "title": n[:1].upper() + n[1:], "papers": ids[k::len(names)]}
                         for k, n in enumerate(names)], "not_discussed": []}


def draft(req):
    p = payload(req)
    claims = []
    for k, x in enumerate(p["papers"], 1):
        pid = x["evidence"][0]["pid"] if x["evidence"] else "snippet"
        title = x["title"].replace("[", "(").replace("]", ")")
        claims.append({"id": f"{p['section_id']}-c{k}", "sentence": f"{title} ({x['year']}) [{x['id']}].",
                       "cited_ids": [x["id"]], "evidence": [{"paper_id": x["id"], "pid": pid}]})
    return {"section_id": p["section_id"], "claims": claims}


def claim_check(req):
    p = payload(req)
    return {"claims": [{"id": c["id"], "check": {"verdict": "supported", "correct_id": None, "compared_with": [],
                                                 "rationale": "Fake check."}, "outcome": "kept", "rewrite": None}
                       for c in p["claims"]]}


def answer_from_log(req):
    return {"text": " ".join(payload(req)["facts"]) or "I have no record of that."}


def respond(req):
    p = payload(req)
    sm = json.loads(p["summary"])
    return {"text": f"Here is what I did this turn ({sm['route']}): {sm['included']} papers in the approved set, "
                    f"{sm['claims']} checked claims in the report."}


FIXTURES = {"intake": intake, "criteria": criteria, "plan_queries": plan_queries, "screen": screen,
            "resolve": screen, "outline": outline, "revise_outline": revise_outline, "draft": draft,
            "claim_check": claim_check,
            "answer_from_log": answer_from_log, "respond": respond}
