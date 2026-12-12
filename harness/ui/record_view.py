"""The review record panel (DESIGN.md §5, Phase 2): papers with scope chips
and their trace, claims with their evidence and check, the criteria-change
diff between versions, and the exports. Read-only; it reads the run's
log.jsonl through record.py.
"""
from __future__ import annotations

import hashlib
import json

import pandas as pd
import streamlit as st

from . import record


@st.cache_data(show_spinner=False)
def _titles(case_name: str) -> dict[str, str]:
    return record.corpus_titles(case_name)


def _table(rows: list[dict], key: str | None = None, columns: dict | None = None, select: str | None = None):
    """A read-only table; with select (the id column), one row can be picked
    and is returned."""
    df = pd.DataFrame(rows)
    if not select:
        st.dataframe(df, hide_index=True, width="stretch", column_config=columns)
        return None
    # Selection is by row position: key the table by its rows, so a pick is dropped (not moved to
    # another paper) when the rows change after a new turn.
    digest = hashlib.sha1("|".join(str(r[select]) for r in rows).encode("utf-8")).hexdigest()[:10]
    event = st.dataframe(df, hide_index=True, width="stretch", column_config=columns, key=f"{key}-{digest}",
                         on_select="rerun", selection_mode="single-row")
    picked = event.selection.rows if event is not None else []
    return rows[picked[0]] if picked and picked[0] < len(rows) else None


def _papers(entries, titles) -> None:
    rows = record.paper_rows(entries, titles)
    if not rows:
        st.caption("No screening decisions yet.")
        return
    version, newest = record.decided_version(entries), record.current_version(entries)
    note = ""
    if newest != version:
        note = (f" Criteria v{newest} is approved; its re-screen hasn't logged decisions yet."
                if record.is_approved(entries, newest) else f" Criteria v{newest} is proposed, waiting for your approval.")
    st.caption(f"Under criteria v{version}.{note} Select a paper to see its trace.")
    picked = _table(rows, "record-papers", {
        "paper_id": "Id", "title": st.column_config.TextColumn("Title", width="medium"), "verdict": "Verdict",
        "criterion": "Criterion", "scope": st.column_config.TextColumn("Scope", width="medium"),
        "status": "Status", "decided_by": "Decided by"}, select="paper_id")
    if picked is None:
        return
    st.markdown(f"**Trace · {picked['paper_id']}** {picked['title']}")
    trace = record.paper_trace(entries, picked["paper_id"])
    _table(trace, columns={"seq": "Log seq", "turn": "Turn", "actor": "Actor", "what": "Entry",
                           "verdict": "Verdict", "criterion": "Criterion",
                           "quote": st.column_config.TextColumn("Quote", width="medium"),
                           "basis": "Basis", "detail": st.column_config.TextColumn("Detail", width="medium")})


def _claims(entries) -> None:
    rows = record.claim_rows(entries)
    if not rows:
        st.caption("No claims yet: they appear once the report is drafted.")
        return
    st.caption("Select a claim to see its evidence and check.")
    picked = _table(rows, "record-claims", {
        "claim_id": "Claim", "section": "Section", "sentence": st.column_config.TextColumn("Sentence", width="large"),
        "check": "Check", "outcome": "Outcome"}, select="claim_id")
    if picked is None:
        return
    t = record.claim_trace(entries, picked["claim_id"])
    st.markdown(f"**{picked['claim_id']}** {t['sentence']}")
    st.markdown("Evidence the drafter linked")
    _table(t["evidence"], columns={"paper_id": "Paper", "passage": "Passage",
                                   "text": st.column_config.TextColumn("Text", width="large")})
    c = t["check"]
    line = f"Check: **{c['verdict'] or 'not checked'}**"
    if c["correct_id"]:
        line += f" · credited to the wrong paper; correct: {c['correct_id']}"
    if c["compared_with"]:
        line += f" · compared with {c['compared_with']}"
    st.markdown(line)
    if c["rationale"]:
        st.caption(c["rationale"])
    if t["outcome"]:
        st.caption(f"Outcome: {t['outcome']}" + (f" · {t['note']}" if t["note"] else ""))
    if len(t["revisions"]) > 1:
        st.markdown("Revisions")
        _table(t["revisions"], columns={"seq": "Log seq", "revision": "Revision",
                                        "sentence": st.column_config.TextColumn("Sentence", width="large"),
                                        "check": "Check"})


def _diff(entries, titles) -> None:
    versions = list(record.criteria_versions(entries))
    if len(versions) < 2:
        st.caption("Only one criteria version so far. A change of criteria (in chat or at the plan card) "
                   "shows here as vN against vN+1.")
        return
    c1, c2 = st.columns(2)
    old = c1.selectbox("From", versions[:-1], index=len(versions) - 2, format_func=lambda v: f"v{v}",
                       key="record-diff-old")
    newer = [v for v in versions if v > old]
    new = c2.selectbox("To", newer, index=len(newer) - 1, format_func=lambda v: f"v{v}", key="record-diff-new")
    d = record.criteria_diff(entries, old, new, titles)
    st.markdown("**Criteria and categories**")
    if d["criteria"]:
        _table(d["criteria"], columns={"id": "Id", "type": "Type", "change": "Change",
                                       "before": st.column_config.TextColumn("Before", width="large"),
                                       "after": st.column_config.TextColumn("After", width="large")})
    else:
        st.caption("No change.")
    n = d["counts"]
    st.markdown(f"**Papers** · {n['kept']} kept, {n['dropped']} dropped, {n['added']} added")
    if d["papers"]:
        _table(d["papers"], columns={"paper_id": "Id", "title": st.column_config.TextColumn("Title", width="medium"),
                                     "change": "Change", "now": f"Under v{new}",
                                     "reason": st.column_config.TextColumn("Reason", width="large")})


def _exports(entries, run_dir, titles, meta) -> None:
    stem = meta.get("run") or "run"
    c1, c2 = st.columns(2)
    c1.download_button("Report (Markdown)", record.report_markdown(entries, meta, titles),
                       file_name=f"{stem}_report.md", mime="text/markdown", key="record-dl-report")
    c2.download_button("Screening record (CSV)", record.screening_csv(entries, titles),
                       file_name=f"{stem}_screening.csv", mime="text/csv", key="record-dl-csv")
    c1.download_button("Log (JSONL)", record.log_bytes(run_dir), file_name=f"{stem}_log.jsonl",
                       mime="application/jsonl", key="record-dl-log")
    c2.download_button("Counts (JSON)", json.dumps(record.counts(entries), indent=2),
                       file_name=f"{stem}_counts.json", mime="application/json", key="record-dl-counts")
    st.caption("The exports are what the log holds right now; download again after a new turn.")


def render_record(run_dir, case_name: str, agent: str, attention: str | None = None) -> None:
    """attention: a notice that the Chat tab needs the participant (an open
    card, the survey), so they don't wait here."""
    if attention:
        st.warning(attention)
    entries = record.load_log(run_dir)
    if not entries:
        st.caption("The review record appears here once the agent starts logging.")
        return
    st.caption("Updated each time the agent replies or asks for your approval.")
    titles = _titles(case_name)
    meta = {"case": case_name, "agent": agent, "run": run_dir.name if run_dir else None}
    papers, claims, diff, exports = st.tabs(["Papers and trace", "Claims", "Criteria changes", "Export"])
    with papers:
        _papers(entries, titles)
    with claims:
        _claims(entries)
    with diff:
        _diff(entries, titles)
    with exports:
        _exports(entries, run_dir, titles, meta)


def gate_context(run_dir, gate) -> dict:
    """What a gate card shows from the log: scope labels, and for a plan gate
    the criteria approved before its proposal."""
    entries = record.as_of_gate(record.load_log(run_dir), gate.gate_id)   # an answered card stays as it was
    labels = record.category_labels(entries, gate.criteria_version) or record.category_labels(entries)
    previous = None
    if gate.kind == "plan" and record.gate_criteria(gate):   # a gate proposing only searches has no diff
        previous = record.approved_before(entries, gate.criteria_version)
    return {"labels": labels, "previous": previous}
