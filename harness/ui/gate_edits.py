"""Turn the edited gate-card tables into GateResponse edits (DESIGN.md §3.3-3.4).

The Streamlit cards show each gate as editable tables. This module holds the
logic with no Streamlit import, so it can be unit tested:

- ``*_rows(gate)`` build the table rows a card starts from.
- ``plan_edits`` / ``paper_set_edits`` compare the edited rows with the gate
  and return one edit op per change, as plain dicts, in an order that
  ``response_errors`` accepts.
- ``build_response`` validates the edits against the contracts and the gate.

Only ops listed in the gate's ``edit_ops`` are produced. A change the gate
doesn't allow, or an incomplete row, is reported as a problem instead.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from pydantic import ValidationError

from harness.contracts import NOT_DISCUSSED, GateResponse, response_errors

CRITERION_KEYS = ("kind", "field", "text", "checkable_at")
QUERY_KEYS = ("text", "year_from", "limit")
NEW_QUERY_PURPOSE = "re-search"
NEW_QUERY_LIMIT = 50


@dataclass
class EditResult:
    edits: list[dict] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


# ---------- cell cleaning ----------
def clean(value):
    """Empty cells come back from st.data_editor as None, NaN or ''."""
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


def clean_int(value):
    value = clean(value)
    if value is None:
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return value  # left as is so validation reports it


def clean_bool(value):
    value = clean(value)
    if isinstance(value, str):
        return value.lower() in ("true", "yes", "1")
    return bool(value)


# ---------- starting rows ----------
def criterion_rows(gate) -> list[dict]:
    return [
        {"id": i.id, "kind": i.kind, "field": i.field, "text": i.text, "checkable_at": i.checkable_at}
        for i in gate.items if i.type == "criterion"
    ]


def category_rows(gate) -> list[dict]:
    return [{"id": i.id, "label": i.label, "in_scope": i.in_scope} for i in gate.items if i.type == "category"]


def query_rows(gate) -> list[dict]:
    return [
        {"id": i.id, "text": i.text, "year_from": i.year_from, "limit": i.limit, "purpose": i.purpose}
        for i in gate.items if i.type == "query"
    ]


def paper_rows(gate) -> list[dict]:
    rows = []
    for p in gate.papers():
        rows.append({
            "paper_id": p.paper_id,
            "group": p.group,
            "title": p.title,
            "year": p.year,
            "verdict": p.verdict,
            "criterion_id": p.criterion_id,
            "section_id": p.section_id or (NOT_DISCUSSED if p.paper_id in gate.not_discussed else None),
            "quote": p.quote,
            "basis": p.basis,
            "category_id": p.category_id,
            "status": status_label(p.status),
            "votes": votes_label(p.votes),
            "found_by": ", ".join(p.found_by),
        })
    return rows


def section_rows(gate) -> list[dict]:
    return [{"section_id": s.section_id, "title": s.title, "order": s.order} for s in gate.sections()]


def scope_rows(gate) -> list[dict]:
    """Scope toggles for the paper-set card. G2 has no category items: its
    categories are the papers' category_id (as in response_errors). A category
    is in scope when any of its papers is outside the 'out_of_scope' group,
    the same rule as the terminal gate menu (harness/users/gate_menu.py)."""
    seen: dict[str, bool] = {}
    for p in gate.papers():
        if p.category_id:
            seen[p.category_id] = seen.get(p.category_id, False) or p.group != "out_of_scope"
    return [{"id": k, "in_scope": v} for k, v in sorted(seen.items(), key=lambda kv: _id_number(kv[0]))]


def status_label(status) -> str:
    label = status.result.replace("_", " ")
    if status.evidence_id:
        label += f" ({status.evidence_id})"
    return label


def votes_label(votes) -> str:
    if votes is None:
        return ""
    return " ".join(f"{k}:{getattr(votes, k)[0].upper()}" for k in ("A", "B", "C"))


def _id_number(identifier: str) -> int:
    digits = "".join(ch for ch in identifier if ch.isdigit())
    return int(digits) if digits else 0


def next_id(prefix: str, taken) -> str:
    n = max((_id_number(t) for t in taken if t and t.startswith(prefix)), default=0)
    return f"{prefix}{n + 1}"


# ---------- G1: plan gate ----------
def plan_edits(gate, criteria: list[dict], categories: list[dict], queries: list[dict]) -> EditResult:
    res = EditResult()
    allowed = set(gate.edit_ops)

    def add(op, problem_label, **edit):
        if op in allowed:
            res.edits.append({"op": op, **edit})
        else:
            res.problems.append(f"{problem_label}: this gate doesn't allow '{op}'")

    # criteria
    original = {r["id"]: r for r in criterion_rows(gate)}
    kept = set()
    for row in criteria:
        cid = clean(row.get("id"))
        values = {k: clean(row.get(k)) for k in CRITERION_KEYS}
        if cid in original:
            kept.add(cid)
            changed = {k: v for k, v in values.items() if v is not None and v != original[cid][k]}
            if values["text"] is None:
                res.problems.append(f"{cid}: the criterion text can't be empty (delete the row to remove it)")
            elif changed:
                add("edit_criterion", cid, target=cid, value=changed)
        elif any(v is not None for v in values.values()):
            missing = [k for k, v in values.items() if v is None]
            if missing:
                res.problems.append(f"new criterion: fill in {', '.join(missing)}")
            else:
                add("add_criterion", "new criterion", value=values)
    for cid in original:
        if cid not in kept:
            add("remove_criterion", cid, target=cid)

    # categories: only the scope can change
    scope = {r["id"]: r["in_scope"] for r in category_rows(gate)}
    for row in categories:
        kid = clean(row.get("id"))
        if kid in scope and clean_bool(row.get("in_scope")) != scope[kid]:
            add("set_scope", kid, target=kid, value={"in_scope": clean_bool(row.get("in_scope"))})

    # queries
    original_q = {r["id"]: r for r in query_rows(gate)}
    kept_q = set()
    for row in queries:
        qid = clean(row.get("id"))
        values = {"text": clean(row.get("text")), "year_from": clean_int(row.get("year_from")),
                  "limit": clean_int(row.get("limit"))}
        if qid in original_q:
            kept_q.add(qid)
            if values["text"] is None:
                res.problems.append(f"{qid}: the search text can't be empty (delete the row to remove it)")
                continue
            changed = {}
            for k in QUERY_KEYS:
                if values[k] != original_q[qid][k] and not (k == "limit" and values[k] is None):
                    changed[k] = values[k]
            if changed:
                add("edit_query", qid, target=qid, value=changed)
        elif values["text"] is not None:
            purpose = clean(row.get("purpose")) or NEW_QUERY_PURPOSE
            add("add_query", "new search", value={
                "text": values["text"], "year_from": values["year_from"],
                "limit": values["limit"] or NEW_QUERY_LIMIT, "purpose": purpose,
            })
        elif any(v is not None for v in values.values()):
            res.problems.append("new search: fill in the search text")
    for qid in original_q:
        if qid not in kept_q:
            add("remove_query", qid, target=qid)
    return res


# ---------- G2: paper-set gate ----------
def resolve_sections(gate, sections: list[dict]) -> list[dict]:
    """The outline rows that count, with an id for every new section. Rows
    without an id and without a title are ignored; a new row gets the next
    free S-number. The card uses this for its section dropdown, so the ids
    it offers are the ids the edits will use."""
    original = {s.section_id for s in gate.sections()}
    taken = set(original)
    out = []
    for row in sections:
        sid, title = clean(row.get("section_id")), clean(row.get("title"))
        if sid in original:
            out.append({**row, "section_id": sid, "title": title, "new": False})
        elif title is not None:
            if not (sid and sid not in taken and sid[:1] == "S" and sid[1:].isdigit()):
                sid = next_id("S", taken)
            taken.add(sid)
            out.append({**row, "section_id": sid, "title": title, "new": True})
    return out


def paper_set_edits(gate, papers: list[dict], sections: list[dict], scopes: list[dict] | None = None,
                    expected: list[str] | None = None) -> EditResult:
    """Ops come out in the order response_errors replays them: section adds,
    renames and removes, then a reorder, then paper moves, then section
    assignments, then scope changes and expected papers."""
    res = EditResult()
    allowed = set(gate.edit_ops)
    buckets = {k: [] for k in ("add", "rename", "remove", "reorder", "move", "assign", "scope", "expect")}

    def add(bucket, op, problem_label, **edit):
        if op in allowed:
            buckets[bucket].append({"op": op, **edit})
        else:
            res.problems.append(f"{problem_label}: this gate doesn't allow '{op}'")

    # sections
    original_s = {r["section_id"]: r for r in section_rows(gate)}
    final = []  # (order, position, section_id)
    for pos, row in enumerate(resolve_sections(gate, sections)):
        sid, title, order = row["section_id"], row["title"], clean_int(row.get("order"))
        if not row["new"]:
            if title is None:
                res.problems.append(f"{sid}: a section needs a title (delete the row to remove it)")
            elif title != original_s[sid]["title"]:
                add("rename", "rename_section", sid, target=sid, value={"title": title})
        else:
            add("add", "add_section", f"new section '{title}'", target=sid, value={"title": title})
        final.append((order if isinstance(order, int) else 10_000, pos, sid))
    final_ids = [sid for _, _, sid in final]
    for sid in original_s:
        if sid not in final_ids:
            add("remove", "remove_section", sid, target=sid)
    wanted = [sid for _, _, sid in sorted(final)]
    # what the order would be with no reorder: survivors in their old order, then additions
    survivors = [s for s in sorted(original_s, key=lambda s: original_s[s]["order"]) if s in final_ids]
    default = survivors + [s for s in final_ids if s not in original_s]
    if wanted != default:
        add("reorder", "reorder_sections", "section order", value={"order": wanted})
    valid_sections = set(final_ids) | {NOT_DISCUSSED}
    # A removed section's papers go to "Other included studies" (DESIGN.md §3.3):
    # remove_section moves them, so a row still showing that section needs no edit.
    removed = set(original_s) - set(final_ids)

    # papers
    original_p = {r["paper_id"]: r for r in paper_rows(gate)}
    for row in papers:
        pid = clean(row.get("paper_id"))
        if pid not in original_p:
            continue
        before = original_p[pid]
        verdict, crit, section = clean(row.get("verdict")), clean(row.get("criterion_id")), clean(row.get("section_id"))
        if verdict is None:
            res.problems.append(f"{pid}: pick a verdict")
            continue
        if verdict != "include" or section in removed:
            section = None  # only included papers have a section; a stale or removed one is ignored
        if section is not None and section not in valid_sections:
            res.problems.append(f"{pid}: there is no section {section}")
            continue
        if verdict != before["verdict"]:
            value = {"to": verdict}
            if verdict == "exclude":
                if crit is None:
                    res.problems.append(f"{pid}: moving a paper to exclude needs the criterion it fails")
                    continue
                value["criterion_id"] = crit
            if verdict == "include" and section is not None:
                value["section_id"] = section
            add("move", "move", pid, target=pid, value=value)
        elif verdict == "include" and section != before["section_id"] and section is not None:
            add("assign", "assign_section", pid, target=pid, value={"section_id": section})
        elif (verdict == "include" and section is None and before["section_id"] is not None
              and before["section_id"] not in removed):
            res.problems.append(f"{pid}: pick a section or 'not_discussed' for an included paper")
        elif verdict == "exclude" and crit != before["criterion_id"]:
            res.problems.append(f"{pid}: the reason for an exclusion can only change by moving the paper")

    # category scope
    original_scope = {r["id"]: r["in_scope"] for r in scope_rows(gate)}
    for row in scopes or []:
        kid = clean(row.get("id"))
        if kid in original_scope and clean_bool(row.get("in_scope")) != original_scope[kid]:
            add("scope", "set_scope", kid, target=kid, value={"in_scope": clean_bool(row.get("in_scope"))})

    # expected papers: one per line, title only
    for title in expected or []:
        title = clean(title)
        if title:
            add("expect", "expect_paper", f"expected paper '{title}'", value={"title": title})

    for k in buckets:
        res.edits.extend(buckets[k])
    return res


# ---------- response ----------
def build_response(gate, edits: list[dict], note: str = "", responder: str = "human",
                   latency_s: float | None = None) -> tuple[GateResponse | None, list[str]]:
    """Approve when there are no edits, otherwise edit. Returns the validated
    response, or None and a list of problems."""
    data = {
        "gate_id": gate.gate_id,
        "action": "edit" if edits else "approve",
        "edits": edits,
        "note": (note or "").strip(),
        "responder": responder,
        "latency_s": None if latency_s is None else round(max(latency_s, 0.0), 1),
    }
    try:
        response = GateResponse.model_validate(data)
    except ValidationError as exc:
        return None, [_friendly(e) for e in exc.errors()]
    problems = response_errors(response, gate)
    return (None, problems) if problems else (response, [])


def _friendly(error: dict) -> str:
    loc = ".".join(str(p) for p in error.get("loc", ()))
    msg = error.get("msg", "invalid value").removeprefix("Value error, ")
    return f"{loc}: {msg}" if loc else msg
