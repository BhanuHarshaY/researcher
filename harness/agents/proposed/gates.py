"""Build, render and apply the two gates (DESIGN.md §2.4, §3.3).

G1 (plan): a criteria version and/or new queries. G2 (paper set): the paper
set and the proposed outline. Building and rendering are pure: the gate node
runs them again when LangGraph resumes it after the interrupt.

Which edits need new work (a second round):
- G1: editing, adding or removing a criterion;
- G2: naming an expected paper.
Everything else (moving papers, setting scope, query and outline edits) is
applied directly and counts as approval of the edited proposal.
"""
from __future__ import annotations

import re

from harness.contracts import NOT_DISCUSSED, PaperSetGate, PlanGate
from harness.contracts.base import STATUS_FLAGS

CRITERION_OPS = {"edit_criterion", "add_criterion", "remove_criterion"}
QUERY_OPS = {"edit_query", "add_query", "remove_query"}
OUTLINE_OPS = {"add_section", "rename_section", "remove_section", "reorder_sections", "assign_section"}
OTHER_SECTION_TITLE = "Other included studies"
MAX_ROUNDS = 2
MAX_GATES_PER_TURN = 2


# ---------- shared helpers ----------
def latest_decisions(decisions: list[dict], version: int | None) -> dict[str, dict]:
    """The latest decision per paper under a criteria version (append order)."""
    out = {}
    for d in decisions:
        if d["criteria_version"] == version:
            out[d["paper_id"]] = d
    return out


def included_ids(decisions, version) -> list[str]:
    return [p for p, d in latest_decisions(decisions, version).items() if d["verdict"] == "include"]


def words(text: str, n: int) -> str:
    return " ".join((text or "").split()[:n])


def short_title(title: str) -> str:
    return title.split(": ")[0] if len(title) > 70 else title


# ---------- G1 ----------
def plan_gate(turn: int, rnd: int, criteria: dict | None, version: int, queries: list[dict],
              budget: dict, split: dict) -> PlanGate:
    items, lines = [], []
    n = 0
    if criteria:
        lines.append(f"Criteria v{criteria['version']}")
        for c in criteria["criteria"]:
            n += 1
            items.append({"n": n, "type": "criterion", **c})
            lines.append(f"{n:>2}. [{c['id']}] {c['kind']} · {c['field']}: {c['text']}")
        lines.append("Categories")
        for k in criteria["categories"]:
            n += 1
            items.append({"n": n, "type": "category", **k})
            lines.append(f"{n:>2}. [{k['id']}] {k['label']} · {'in scope' if k['in_scope'] else 'out of scope'}")
    if queries:
        lines.append("Searches")
        for q in queries:
            n += 1
            items.append({"n": n, "type": "query", "id": q["id"], "text": q["text"], "year_from": q.get("year_from"),
                          "limit": q["limit"], "purpose": q["purpose"], "proposed_by": q.get("proposed_by") or "agent"})
            lines.append(f"{n:>2}. [{q['id']}] {q['text']} · {q['purpose'].split(':')[-1]} · limit {q['limit']}")
    parts = ([f"criteria v{criteria['version']}"] if criteria else []) + (
        [f"{len(queries)} search{'es' if len(queries) != 1 else ''}"] if queries else [])
    title = f"Approve the plan for turn {turn}: {' and '.join(parts) or 'no changes'}"
    on_approve = ("On approve: I run the searches, follow citations from the strongest matches, check status, "
                  f"and screen every result against v{version}." if queries else
                  f"On approve: I re-screen the papers this change affects against v{version}.")
    planned = sum(split.values())
    tail = (f"Planned tool calls: {split['search']} searches, {split['chase']} citation lists, full records: "
            f"{split['full_record']}, plus any searches and citation lists left unused, always leaving the calls "
            f"the notice sweep and preprint checks need; status checks: {split['status']} for the notice sweep, "
            f"then preprint checks, then one-by-one checks with whatever is left; {split['reserve']} in reserve "
            f"({planned} of {budget['cap']}).")
    ops = (["edit_criterion", "add_criterion", "remove_criterion", "set_scope"] if criteria else []) + \
          ["edit_query", "add_query", "remove_query"]
    reply = ("Reply: approve, or edit (" + ("change, add or remove a criterion, a category's scope or a search"
             if criteria else "change, add or remove a search") + ").")
    text = "\n".join([title, on_approve, *lines, tail, reply])
    return PlanGate(gate_id=f"gplan-t{turn}-r{rnd}", kind="plan", turn=turn, round=rnd, criteria_version=version,
                    title=title, text=text, items=items, allowed_actions=["approve", "edit"], edit_ops=ops,
                    budget={"cap": budget["cap"], "used": budget["used"], "planned": planned, "split": split})


def apply_plan_edits(criteria: dict | None, queries: list[dict], edits: list[dict], next_query_n: int):
    """Returns (criteria, queries, criteria_changed)."""
    criteria = None if criteria is None else {**criteria, "criteria": [dict(c) for c in criteria["criteria"]],
                                              "categories": [dict(k) for k in criteria["categories"]]}
    queries = [dict(q) for q in queries]
    changed = False
    for e in edits:
        op, target, value = e["op"], e.get("target"), e.get("value") or {}
        if op in CRITERION_OPS and criteria is not None:
            changed = True
            if op == "edit_criterion":
                c = next(c for c in criteria["criteria"] if c["id"] == target)
                c.update({k: v for k, v in value.items() if v is not None})
            elif op == "add_criterion":
                n = max(int(c["id"][1:]) for c in criteria["criteria"]) + 1
                criteria["criteria"].append({"id": f"C{n}", **value})
            else:
                criteria["criteria"] = [c for c in criteria["criteria"] if c["id"] != target]
        elif op == "set_scope" and criteria is not None:
            next(k for k in criteria["categories"] if k["id"] == target)["in_scope"] = value["in_scope"]
        elif op == "edit_query":
            q = next(q for q in queries if q["id"] == target)
            q.update({k: v for k, v in value.items() if v is not None})
            q["state"] = "edited"
        elif op == "add_query":
            queries.append({"id": f"Q{next_query_n}", "text": value["text"], "year_from": value.get("year_from"),
                            "limit": value.get("limit", 50), "purpose": value["purpose"],
                            "criteria_version": criteria["version"] if criteria else None,
                            "proposed_by": "user", "state": "approved", "result": None})
            next_query_n += 1
        elif op == "remove_query":
            next(q for q in queries if q["id"] == target)["state"] = "removed"
    return criteria, queries, changed


# ---------- G2 ----------
GROUP_ORDER = ["included", "needs_call", "status_flag", "out_of_scope", "excluded"]


def paper_group(decision: dict, status: dict | None, scope: dict[str, bool]) -> str:
    if status and status["result"] in STATUS_FLAGS and decision["verdict"] != "unsure":
        return "status_flag"
    if decision["verdict"] == "include":
        return "included"
    if decision["verdict"] == "unsure":
        return "needs_call"
    in_scope = scope.get(decision.get("category_id") or "", True)
    return "excluded" if in_scope else "out_of_scope"


def found_by(pid: str, queries: list[dict], chased: dict[str, list[str]], citing: dict | None = None) -> list[str]:
    out = [q["id"] for q in queries if q.get("result") and pid in q["result"]["ids"]]
    out += [f"references:{seed}" for seed, refs in chased.items() if pid in refs]
    return out + [f"citations:{seed}" for seed, ids in (citing or {}).items() if pid in ids]


def votes_for(decisions: list[dict], pid: str, version: int) -> dict | None:
    for d in reversed(decisions):
        if d["paper_id"] == pid and d["criteria_version"] == version and d.get("votes"):
            return d["votes"]
    return None


def paper_set_gate(turn: int, rnd: int, version: int, criteria: dict, papers: dict, decisions: list[dict],
                   status: dict, outline: dict, coverage: dict, budget: dict, queries: list[dict],
                   chased: dict, scope: dict, citing: dict | None = None) -> PaperSetGate:
    latest = latest_decisions(decisions, version)
    scope = {**{k["id"]: k["in_scope"] for k in criteria["categories"]}, **scope}
    section_of = {p: s["section_id"] for s in outline["sections"] for p in s["papers"]}
    rows = []
    for pid, d in latest.items():
        st = status.get(pid) or {"result": "unchecked", "method": None, "evidence_id": None}
        rows.append((GROUP_ORDER.index(paper_group(d, st, scope)), pid, d, st))
    rows.sort(key=lambda r: (r[0], r[1]))
    items, lines, n = [], [], 0
    counts = {g: 0 for g in GROUP_ORDER}
    for _, pid, d, st in rows:
        counts[GROUP_ORDER[_]] += 1
    headers = {"included": f"Included ({counts['included']})", "needs_call": f"Needs your call ({counts['needs_call']})",
               "status_flag": f"Status flags ({counts['status_flag']})",
               "out_of_scope": f"Outside your scope ({counts['out_of_scope']})", "excluded": "Excluded by criterion"}
    current = None
    for g, pid, d, st in rows:
        group = GROUP_ORDER[g]
        if group != current:
            lines.append(headers[group])
            current = group
        n += 1
        p = papers[pid]
        decided_by = {"screener:A": "combiner", "screener:B": "combiner", "screener:C": "combiner"}.get(
            d["actor"], d["actor"])
        status_obj = {"result": st["result"], "method": st.get("method"), "evidence_id": st.get("evidence_id")}
        items.append({"n": n, "type": "paper", "paper_id": pid, "title": p["title"], "year": p.get("year"),
                      "group": group, "verdict": d["verdict"], "criterion_id": d.get("criterion_id"),
                      "quote": d.get("quote"), "basis": d.get("basis"), "category_id": d.get("category_id"),
                      "status": status_obj, "votes": votes_for(decisions, pid, version), "decided_by": decided_by,
                      "found_by": found_by(pid, queries, chased, citing),
                      "section_id": section_of.get(pid) if d["verdict"] == "include" else None})
        label = f"{n:>2}. [{pid}] {short_title(p['title'])} ({p.get('year')})"
        if group == "included":
            lines.append(f"{label} · {p['seen_level']} · status: {st['result'].replace('_', ' ')} · "
                         f"{section_of.get(pid, 'not discussed')}")
        elif group == "excluded":
            lines.append(f"{label} · {d.get('criterion_id')} · {d.get('basis')}: \"{words(d.get('quote') or '', 12)}\"")
        else:
            why = d.get("rationale") or d.get("reason") or ""
            lines.append(f"{label} · {d['verdict']} · {d.get('criterion_id') or '-'} · {why}")
    sec_lines = []
    for k, s in enumerate(outline["sections"], 1):
        n += 1
        items.append({"n": n, "type": "section", "section_id": s["section_id"], "title": s["title"],
                      "order": k, "papers": s["papers"]})
        sec_lines.append(f"{n:>2}. [{s['section_id']}] {s['title']}: {', '.join(s['papers']) or '(no papers)'}")
    inc = [r for r in rows if r[2]["verdict"] == "include"]
    excl = len(rows) - len(inc)
    nd = outline.get("not_discussed") or []
    title = (f"Approve the paper set and outline for criteria v{version}: {len(inc)} included, {excl} not included, "
             f"{len(outline['sections'])} section{'s' if len(outline['sections']) != 1 else ''}")
    cov = coverage
    truncated = [q["id"] for q in cov["queries"] if q["truncated"]]
    trunc = f"{len(truncated)} truncated ({', '.join(truncated)})" if truncated else "none truncated"
    cov_line = (f"Coverage: {len(cov['queries'])} searches, {trunc}; "
                f"{sum(cov['seen'].values())} papers seen ({cov['seen']['full']} full records, "
                f"{cov['seen']['snippet']} snippets, {cov['seen']['title']} titles only); citations followed from "
                f"{len(cov['chase']['references_of'])} papers. Status: {len(cov['status']['checked'])} checked one by "
                f"one, {len(cov['status']['sweep_only'])} sweep only, {len(cov['status']['unchecked'])} unchecked.")
    text = "\n".join([
        title, f"On approve: I write the review from the {len(inc)} included papers only, following the outline below.",
        *lines, f"Outline ({len(outline['sections'])} section{'s' if len(outline['sections']) != 1 else ''}; "
                f"{len(nd)} not discussed)", *sec_lines, cov_line, *expected_line(cov),
        "Reply: approve, or edit (move a paper, name a paper you expected, change a category's scope, or change the "
        "outline: add, rename, remove or reorder sections, or move a paper to another section or to \"not discussed\")."])
    return PaperSetGate(
        gate_id=f"gpaper_set-t{turn}-r{rnd}", kind="paper_set", turn=turn, round=rnd, criteria_version=version,
        outline_version=outline["version"], title=title, text=text, items=items, not_discussed=nd, coverage=coverage,
        allowed_actions=["approve", "edit"],
        edit_ops=["move", "expect_paper", "set_scope", "add_section", "rename_section", "remove_section",
                  "reorder_sections", "assign_section"],
        budget={"cap": budget["cap"], "used": budget["used"], "planned": budget["used"]})


def add_paper_gate(turn: int, version: int, paper: dict, decision: dict, status: dict | None, outline: dict,
                   coverage: dict, budget: dict, found: list[str]) -> PaperSetGate:
    """The one-item paper-set gate (DESIGN.md §2.4): "Add X to the set?", when a why-not check finds X eligible.
    Exactly one paper item (that is how the sim user's rules recognise it, with no new gate field), then the
    approved outline's sections, with X proposed under "Other included studies" (§4.4). Approve adds X there;
    assign_section picks another section or "not discussed"; a move to exclude leaves X out."""
    pid = paper["id"]
    sections = [dict(s, papers=[]) for s in outline["sections"]]
    home = other_section(sections)
    home["papers"] = [pid]
    for k, s in enumerate(sections, 1):
        s["order"] = k
    st = status or {"result": "unchecked", "method": None, "evidence_id": None}
    decided_by = {"screener:A": "combiner", "screener:B": "combiner", "screener:C": "combiner"}.get(
        decision["actor"], decision["actor"])
    items = [{"n": 1, "type": "paper", "paper_id": pid, "title": paper["title"], "year": paper.get("year"),
              "group": "included", "verdict": "include", "criterion_id": None, "quote": decision.get("quote"),
              "basis": decision.get("basis"), "category_id": decision.get("category_id"),
              "status": {"result": st["result"], "method": st.get("method"), "evidence_id": st.get("evidence_id")},
              "votes": decision.get("votes"), "decided_by": decided_by, "found_by": found,
              "section_id": home["section_id"]}]
    items += [{"n": k + 1, "type": "section", "section_id": s["section_id"], "title": s["title"], "order": s["order"],
               "papers": s["papers"]} for k, s in enumerate(sections, 1)]
    title = f"Add [{pid}] to the paper set for criteria v{version}?"
    why = (f"{BASIS_LABEL.get(decision.get('basis'), decision.get('basis'))}: \"{words(decision.get('quote') or '', 20)}\""
           if decision.get("quote") else (decision.get("rationale") or ""))
    lines = [title,
             f"On approve: I add [{pid}] to the approved set, in [{home['section_id']}] {home['title']}, and the "
             "report includes it when it is next drafted.",
             "Paper",
             f" 1. [{pid}] {short_title(paper['title'])} ({paper.get('year')}) · {paper.get('seen_level')} · meets the "
             f"criteria; {why} · status: {st['result'].replace('_', ' ')} · {home['section_id']}",
             "Sections (the paper goes in the one marked with its id)"]
    lines += [f"{k + 1:>2}. [{s['section_id']}] {s['title']}: {', '.join(s['papers']) or '-'}"
              for k, s in enumerate(sections, 1)]
    lines.append("Reply: approve, or edit (move the paper to exclude to leave it out, or assign it to another section "
                 "or to \"not discussed\").")
    return PaperSetGate(
        gate_id=f"gpaper_set-t{turn}-r1", kind="paper_set", turn=turn, round=1, criteria_version=version,
        outline_version=outline["version"] + 1, title=title, text="\n".join(lines), items=items, not_discussed=[],
        coverage=coverage, allowed_actions=["approve", "edit"], edit_ops=["move", "assign_section"],
        budget={"cap": budget["cap"], "used": budget["used"], "planned": budget["used"]})


BASIS_LABEL = {"title": "title", "snippet": "snippet", "full": "full record"}


def expected_line(coverage: dict) -> list[str]:
    """One line for the papers the user named (coverage.expected_papers), or none."""
    shown = []
    for x in coverage.get("expected_papers") or []:
        what = ("not found among the papers seen" if x["verdict"] == "not_found" else
                f"{x['paper_id']}, {x['verdict'].replace('_', ' ')}")
        shown.append(f"\"{words(x['named'], 12)}\": {what}")
    return ["Papers you named: " + "; ".join(shown) + "."] if shown else []


def apply_outline_edits(outline: dict, edits: list[dict], included: set[str]) -> dict:
    """Apply moves' section placement and outline ops; papers moved in without a
    section go to "Other included studies"."""
    sections = [dict(s, papers=list(s["papers"])) for s in outline["sections"]]
    nd = list(outline.get("not_discussed") or [])

    def unplace(pid):
        for s in sections:
            if pid in s["papers"]:
                s["papers"].remove(pid)
        if pid in nd:
            nd.remove(pid)

    def place(pid, sid):
        if sid == NOT_DISCUSSED:
            nd.append(pid)
            return
        target = next((s for s in sections if s["section_id"] == sid), None)
        if target is None:
            target = other_section(sections)
        target["papers"].append(pid)

    for e in edits:
        op, t, v = e["op"], e.get("target"), e.get("value") or {}
        if op == "move":
            unplace(t)
            if v["to"] == "include":
                place(t, v.get("section_id") or other_section(sections)["section_id"])
        elif op == "add_section":
            sections.append({"section_id": t, "title": v["title"], "papers": []})
        elif op == "rename_section":
            next(s for s in sections if s["section_id"] == t)["title"] = v["title"]
        elif op == "remove_section":
            gone = next(s for s in sections if s["section_id"] == t)
            sections.remove(gone)
            for pid in gone["papers"]:
                place(pid, other_section(sections)["section_id"])
        elif op == "reorder_sections":
            order = {sid: k for k, sid in enumerate(v["order"])}
            sections.sort(key=lambda s: order.get(s["section_id"], len(order)))
        elif op == "assign_section":
            unplace(t)
            place(t, v["section_id"])
    for s in sections:                                    # only papers in the set are placed (scope, moves out)
        s["papers"] = [p for p in s["papers"] if p in included]
    nd = [p for p in nd if p in included]
    sections = [s for s in sections if s["papers"] or s["title"] != OTHER_SECTION_TITLE]
    for pid in included:                                  # nothing approved goes unplaced
        if not any(pid in s["papers"] for s in sections) and pid not in nd:
            other_section(sections)["papers"].append(pid)
    for k, s in enumerate(sections, 1):
        s["order"] = k
    return {**outline, "sections": sections, "not_discussed": nd}


def other_section(sections: list[dict]) -> dict:
    found = next((s for s in sections if s["title"] == OTHER_SECTION_TITLE), None)
    if found is None:
        used = [int(re.sub(r"\D", "", s["section_id"]) or 0) for s in sections]
        found = {"section_id": f"S{max(used + [0]) + 1}", "title": OTHER_SECTION_TITLE, "papers": []}
        sections.append(found)
    return found
