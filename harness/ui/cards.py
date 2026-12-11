"""Streamlit gate cards (DESIGN.md §3.4, §5).

``render_gate_card(gate)`` draws G1 (plan card) or G2 (review queue and
outline). On submit it stores the GateResponse and reruns the page;
``submitted_response(gate)`` returns it from then on.
Every edit in the tables becomes one GateResponse op (gate_edits.py). Only the
gate's ``allowed_actions`` and ``edit_ops`` are offered. Latency runs from the
first render of the card to the submit.
"""
from __future__ import annotations

import json
import time

import pandas as pd
import streamlit as st

from harness.contracts.base import CRITERION_FIELDS

from . import gate_edits as ge
from . import record

GROUP_LABELS = {
    "included": "Included",
    "needs_call": "Needs your call",
    "status_flag": "Status flag",
    "out_of_scope": "Outside your scope",
    "excluded": "Excluded",
}
QUERY_PURPOSES = [f"facet:{f}" for f in CRITERION_FIELDS] + ["re-search", "status", "expected-paper"]


def _state(gate, name):
    """Session-state key for one widget or value of a card. The key carries the
    card's revision: st.data_editor keeps its edits in the browser, so a reset
    has to give the widgets new keys for them to start over."""
    rev = st.session_state.get(f"{gate.gate_id}#rev", 0)
    return f"{gate.gate_id}:{rev}:{name}"


def reset_card(gate) -> None:
    """Drop the card's edits and any sent response; the card starts over."""
    prefix = f"{gate.gate_id}:"
    for key in [k for k in st.session_state if str(k).startswith(prefix)]:
        del st.session_state[key]
    st.session_state[f"{gate.gate_id}#rev"] = st.session_state.get(f"{gate.gate_id}#rev", 0) + 1


def _editor(rows, key, columns, *, dynamic=False, disabled=(), order=None):
    df = pd.DataFrame(rows, columns=order or (list(rows[0].keys()) if rows else list(columns)))
    edited = st.data_editor(
        df, key=key, column_config=columns, hide_index=True, width="stretch",
        num_rows="dynamic" if dynamic else "fixed", disabled=list(disabled), column_order=order,
    )
    return edited.to_dict("records")


def _budget(gate):
    b = gate.budget
    st.progress(min(b.planned / b.cap, 1.0),
                text=f"Tool calls: {b.used} used · {b.planned} planned · cap {b.cap}")
    if b.split is not None:
        s = b.split
        st.caption(f"Plan: {s.search} searches · {s.chase} citation lists · {s.status} status checks · "
                   f"{s.full_record} full records · {s.reserve} in reserve")


def _header(gate):
    lines = gate.text.split("\n")
    st.markdown(f"**{gate.title}**")
    if len(lines) > 1:
        st.caption(lines[1])
    _budget(gate)


# ---------- G1 ----------
def _criteria_changes(gate, previous: dict | None) -> None:
    """The criteria-change diff on a plan card: this proposal against the
    criteria approved before it (DESIGN.md §5)."""
    if previous is None:
        return
    rows = record.criteria_change_rows(previous, record.gate_criteria(gate))
    with st.container(border=True):
        st.markdown(f"**Changes from the approved criteria v{previous['version']}**")
        if not rows:
            parts = " or ".join(k for k in ("criteria", "categories") if k in record.gate_criteria(gate))
            st.caption(f"No change to the {parts}.")
            return
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch",
                     column_config={"id": "Id", "type": "Type", "change": "Change",
                                    "before": st.column_config.TextColumn("Before", width="large"),
                                    "after": st.column_config.TextColumn("After", width="large")})
        st.caption("Papers kept, dropped and added show in the review record after the re-screen.")


def _plan_tables(gate, context: dict):
    _criteria_changes(gate, context.get("previous"))
    allowed = set(gate.edit_ops)
    can_edit = "edit" in gate.allowed_actions
    crit_dynamic = can_edit and bool({"add_criterion", "remove_criterion"} & allowed)
    crit_locked = not (can_edit and "edit_criterion" in allowed)

    st.markdown("**Criteria**")
    criteria = _editor(
        ge.criterion_rows(gate), _state(gate, "criteria"),
        {
            "id": st.column_config.TextColumn("Id", width="small", help="New rows get an id from the agent"),
            "kind": st.column_config.SelectboxColumn("Kind", options=["include", "exclude"], width="small"),
            "field": st.column_config.SelectboxColumn("Field", options=list(CRITERION_FIELDS), width="small"),
            "text": st.column_config.TextColumn("Criterion", width="large"),
            "checkable_at": st.column_config.SelectboxColumn(
                "Checkable at", options=["snippet", "full"], width="small",
                help="Whether a snippet is enough to check it, or the full record is needed"),
        },
        dynamic=crit_dynamic,
        disabled=["id"] + (["kind", "field", "text", "checkable_at"] if crit_locked else []),
        order=["id", "kind", "field", "text", "checkable_at"],
    )

    st.markdown("**Categories** · untick a category to put it out of scope")
    categories = _editor(
        ge.category_rows(gate), _state(gate, "categories"),
        {
            "id": st.column_config.TextColumn("Id", width="small"),
            "label": st.column_config.TextColumn("Category", width="large"),
            "in_scope": st.column_config.CheckboxColumn("In scope", width="small"),
        },
        disabled=["id", "label"] + ([] if can_edit and "set_scope" in allowed else ["in_scope"]),
        order=["id", "label", "in_scope"],
    )

    st.markdown("**Searches**")
    queries = _editor(
        ge.query_rows(gate), _state(gate, "queries"),
        {
            "id": st.column_config.TextColumn("Id", width="small"),
            "text": st.column_config.TextColumn("Search", width="large"),
            "year_from": st.column_config.NumberColumn("From year", min_value=1900, max_value=2100,
                                                       step=1, format="%d", width="small"),
            "limit": st.column_config.NumberColumn("Limit", min_value=1, max_value=50, step=1, format="%d",
                                                   width="small", help="At most 50 results"),
            "purpose": st.column_config.TextColumn("Purpose", width="small",
                                                   help="Searches you add are recorded as 're-search'"),
        },
        dynamic=can_edit and bool({"add_query", "remove_query"} & allowed),
        disabled=["id", "purpose"] + ([] if can_edit and "edit_query" in allowed else ["text", "year_from", "limit"]),
        order=["id", "text", "year_from", "limit", "purpose"],
    )
    return ge.plan_edits(gate, criteria, categories, queries)


# ---------- G2 ----------
def _coverage(gate):
    c = gate.coverage
    with st.expander("Coverage report"):
        rows = [{"search": q.id, "matches": q.total_matches, "returned": q.returned,
                 "truncated": "yes" if q.truncated else "no"} for q in c.queries]
        if rows:
            st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        st.markdown(f"- **Seen:** {c.seen.full} full records, {c.seen.snippet} snippets, {c.seen.title} titles only")
        chase = c.chase
        st.markdown(f"- **Citations followed:** references of {', '.join(chase.references_of) or 'none'}; "
                    f"citing papers of {', '.join(chase.citations_of) or 'none'}; "
                    f"new papers found this way: {', '.join(chase.new_papers) or 'none'}")
        for f in c.frequently_cited_not_included:
            reason = f" ({f.criterion_id})" if f.criterion_id else ""
            st.markdown(f"- **Cited by {f.cited_by_included} included papers but not included:** "
                        f"{f.paper_id} · {f.verdict}{reason}")
        s = c.status
        st.markdown(f"- **Status:** checked one by one: {', '.join(s.checked) or 'none'}; "
                    f"notice sweep only: {', '.join(s.sweep_only) or 'none'}; "
                    f"flagged: {', '.join(s.flags) or 'none'}; unchecked: {', '.join(s.unchecked) or 'none'}")
        for e in c.expected_papers:
            st.markdown(f"- **Expected paper** \"{e.named}\": {e.paper_id or '—'} · {e.verdict.replace('_', ' ')}")
        if c.left_undone:
            st.markdown("- **Left undone:** " + "; ".join(c.left_undone))


def _paper_set_tables(gate, context: dict):
    labels = context.get("labels") or {}
    allowed = set(gate.edit_ops)
    can_edit = "edit" in gate.allowed_actions
    outline_ops = {"add_section", "rename_section", "remove_section", "reorder_sections"}

    st.markdown("**Outline** · add, rename, delete or reorder sections")
    sections = _editor(
        ge.section_rows(gate), _state(gate, "sections"),
        {
            "section_id": st.column_config.TextColumn("Id", width="small", help="New rows get the next S-number"),
            "title": st.column_config.TextColumn("Section", width="large"),
            "order": st.column_config.NumberColumn("Order", min_value=1, step=1, format="%d", width="small"),
        },
        dynamic=can_edit and bool({"add_section", "remove_section"} & allowed),
        disabled=["section_id"] + ([] if can_edit and outline_ops & allowed else ["title", "order"]),
        order=["section_id", "title", "order"],
    )
    section_ids = [r["section_id"] for r in ge.resolve_sections(gate, sections)]

    st.markdown("**Papers** · change a verdict to move a paper; pick a section for included papers")
    rows = ge.paper_rows(gate)
    for r in rows:
        r["group"] = GROUP_LABELS[r["group"]]
        r["category_id"] = record.scope_label(r["category_id"], labels)  # scope chip (display only)
    criteria_seen = sorted({r["criterion_id"] for r in rows if r["criterion_id"]}, key=ge._id_number)
    papers = _editor(
        rows, _state(gate, "papers"),
        {
            "group": st.column_config.TextColumn("Group", width="small"),
            "paper_id": st.column_config.TextColumn("Id", width="small"),
            "title": st.column_config.TextColumn("Title", width="large"),
            "year": st.column_config.NumberColumn("Year", format="%d", width="small"),
            "verdict": st.column_config.SelectboxColumn("Verdict", options=["include", "unsure", "exclude"],
                                                        width="small"),
            "criterion_id": st.column_config.TextColumn(
                "Criterion", width="small", validate=r"^C\d+$",
                help=f"The criterion an excluded paper fails. In this set: {', '.join(criteria_seen)}"),
            "section_id": st.column_config.SelectboxColumn(
                "Section", options=section_ids + [ge.NOT_DISCUSSED], width="small"),
            "quote": st.column_config.TextColumn("Quote", width="medium"),
            "basis": st.column_config.TextColumn("Basis", width="small"),
            "status": st.column_config.TextColumn("Status", width="small"),
            "category_id": st.column_config.TextColumn("Scope", width="medium"),
            "votes": st.column_config.TextColumn("Votes", width="small", help="Screeners A, B, C"),
            "found_by": st.column_config.TextColumn("Found by", width="small"),
        },
        disabled=[c for c in rows[0] if c not in (
            (["verdict", "criterion_id"] if can_edit and "move" in allowed else [])
            + (["section_id"] if can_edit and {"assign_section", "move"} & allowed else []))] if rows else [],
        order=["group", "paper_id", "verdict", "criterion_id", "section_id", "title", "category_id", "year",
               "quote", "basis", "status", "votes", "found_by"],
    )

    scopes = None
    if ge.scope_rows(gate) and can_edit and "set_scope" in allowed:
        st.markdown("**Categories** · untick a category to put its papers outside your scope")
        scopes = _editor(
            [{**r, "label": (labels.get(r["id"]) or {}).get("label", "")} for r in ge.scope_rows(gate)],
            _state(gate, "scopes"),
            {"id": st.column_config.TextColumn("Category", width="small"),
             "label": st.column_config.TextColumn("Label", width="medium"),
             "in_scope": st.column_config.CheckboxColumn("In scope", width="small")},
            disabled=["id", "label"], order=["id", "label", "in_scope"],
        )

    expected = []
    if can_edit and "expect_paper" in allowed:
        text = st.text_area("A paper you expected to see (one per line: title, author or year)",
                            key=_state(gate, "expected"), height=68)
        expected = text.splitlines()

    _coverage(gate)
    return ge.paper_set_edits(gate, papers, sections, scopes, expected)


# ---------- card ----------
def _describe(edit: dict) -> str:
    value = edit.get("value")
    target = edit.get("target")
    detail = json.dumps(value, ensure_ascii=False) if value else ""
    return " ".join(x for x in (edit["op"], target or "", detail) if x)


def render_gate_card(gate, responder: str = "human", context: dict | None = None) -> None:
    """Draw the card, or the sent response once it was submitted. context
    (from the run's log, optional): "labels" {category id: {label, in_scope}}
    for the scope chips, "previous" the criteria set approved before a plan
    gate's proposal, for the criteria-change diff."""
    context = context or {}
    shown_key, done_key = _state(gate, "shown_at"), _state(gate, "response")
    st.session_state.setdefault(shown_key, time.monotonic())

    with st.container(border=True):
        _header(gate)
        if done_key in st.session_state:
            response = st.session_state[done_key]
            st.success(f"Sent: {response.action}" + (f" with {len(response.edits)} edit(s)" if response.edits else ""))
            return None

        result = _plan_tables(gate, context) if gate.kind == "plan" else _paper_set_tables(gate, context)

        with st.expander("View as text"):
            st.code(gate.text, language=None, wrap_lines=True)

        if result.edits:
            st.markdown(f"**Your edits ({len(result.edits)})**")
            st.code("\n".join(_describe(e) for e in result.edits), language=None, wrap_lines=True)
        for p in result.problems:
            st.warning(p)

        note = st.text_input("Note to the agent (optional, one sentence)", key=_state(gate, "note"))
        latency = time.monotonic() - st.session_state[shown_key]
        response, problems = ge.build_response(gate, result.edits, note, responder, latency)
        if problems and not result.problems:  # e.g. a note longer than one sentence blocks Approve too
            for p in problems:
                st.warning(p)

        left, right = st.columns(2)
        approve = left.button("Approve", type="primary", key=_state(gate, "approve"),
                              disabled=bool(result.edits) or "approve" not in gate.allowed_actions or response is None,
                              help="Clear your edits to approve as proposed" if result.edits
                              else "Fix the problem shown above to approve" if response is None else None)
        send = right.button("Send edits", key=_state(gate, "send"),
                            disabled=not result.edits or bool(result.problems) or response is None
                            or "edit" not in gate.allowed_actions)
        if (approve or send) and response is not None:
            st.session_state[done_key] = response
            st.rerun()
    return None


def submitted_response(gate):
    """The response the card stored, if it was submitted."""
    return st.session_state.get(_state(gate, "response"))


def restore_response(gate, response) -> None:
    """Show a card as sent after a page refresh: the sent response lives with
    the session, the card's widget state lived in the old browser session."""
    st.session_state.setdefault(_state(gate, "response"), response)
