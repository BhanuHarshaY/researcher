"""The scope of each topical category, from a proposed-agent run's log.jsonl
(DESIGN.md §2.5, §4.2). One rule, shared by the agent and the interface:

    A category's scope is whichever comes last in the log: the in_scope of the
    latest approved criteria version (a criteria_version entry with
    approved_by set), or a later set_scope edit in a paper-set gate response.

Plan-gate set_scope edits need no rule of their own: code applies them to the
criteria version that gate approves, which is logged after the response.

Works on plain dicts (json.loads of each log line), so the Streamlit record
panel can use it without importing the agent. No case files, no tools.
"""
from __future__ import annotations

import json
from pathlib import Path


def read_entries(path: str | Path) -> list[dict]:
    """log.jsonl as a list of dicts (empty if the file doesn't exist)."""
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def category_scope(entries: list[dict]) -> dict[str, dict]:
    """Category id -> {"in_scope", "label", "set_by", "seq"}.

    set_by names what decided it: the gate that approved the criteria version
    ("gplan-t1-r1"), or the paper-set gate whose set_scope edit came later
    ("gpaper_set-t2-r1"). label comes from the latest approved version that
    has the category.
    """
    out: dict[str, dict] = {}
    for e in sorted(entries, key=lambda e: e["seq"]):
        p = e.get("payload") or {}
        if e.get("kind") == "criteria_version" and p.get("approved_by"):
            for k in p.get("categories") or []:
                out[k["id"]] = {"in_scope": bool(k["in_scope"]), "label": k["label"], "set_by": p["approved_by"],
                                "seq": e["seq"]}
        elif e.get("kind") == "gate_response" and str(p.get("gate_id", "")).startswith("gpaper_set"):
            for edit in p.get("edits") or []:
                if edit.get("op") == "set_scope" and edit.get("target"):
                    old = out.get(edit["target"], {})
                    out[edit["target"]] = {"in_scope": bool((edit.get("value") or {}).get("in_scope")),
                                           "label": old.get("label", edit["target"]), "set_by": p["gate_id"],
                                           "seq": e["seq"]}
    return out


def in_scope(entries: list[dict]) -> dict[str, bool]:
    """Category id -> in scope, by the rule above."""
    return {k: v["in_scope"] for k, v in category_scope(entries).items()}
