"""The review record behind the Phase 2 panels (DESIGN.md §5): the trace
panel, the criteria-change diff, scope labels and the exports.

Everything is read from the proposed agent's append-only <run_dir>/log.jsonl
(§4.6), as plain dicts in the contracts' shapes. No Streamlit here, so it is
unit tested. The baseline writes no log, so it has no review record (OD13:
it simply shows none of this).
"""
from __future__ import annotations

import csv
import io
import json
import locale
from pathlib import Path

from harness.config import CASES_DIR

LOG_NAME = "log.jsonl"
# Screeners propose; these actors decide (the latest per paper and version wins, contracts.Decision).
SCREENERS = ("screener:A", "screener:B", "screener:C")


# ---------- loading ----------
def load_log(run_dir: str | Path | None) -> list[dict]:
    """The log's entries in order. A line that doesn't parse (the agent may
    be writing the last one) is skipped."""
    if run_dir is None:
        return []
    path = Path(run_dir) / LOG_NAME
    if not path.exists():
        return []
    entries = []
    for raw in path.read_bytes().splitlines():
        try:
            entries.append(json.loads(_decode(raw)))
        except json.JSONDecodeError:
            continue
    return entries


def _decode(raw: bytes) -> str:
    """UTF-8, else the system's default encoding: harness/agents/proposed/log.py
    opens the file without an encoding, so on Windows it is the locale's (e.g. GBK)."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode(locale.getpreferredencoding(False), errors="replace")


def log_bytes(run_dir: str | Path | None) -> bytes:
    path = Path(run_dir) / LOG_NAME if run_dir else None
    return path.read_bytes() if path and path.exists() else b""


def corpus_titles(case_name: str) -> dict[str, str]:
    path = CASES_DIR / case_name / "corpus" / "papers.jsonl"
    if not path.exists():
        return {}
    titles = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            p = json.loads(line)
            titles[p["id"]] = p.get("title") or ""
    return titles


def _of(entries, kind: str) -> list[dict]:
    return [e for e in entries if e.get("kind") == kind]


# ---------- criteria and scope labels ----------
def criteria_versions(entries) -> dict[int, dict]:
    """Version -> its latest logged CriteriaVersion (a version is logged when
    proposed and again when approved at G1)."""
    out = {}
    for e in _of(entries, "criteria_version"):
        out[e["payload"]["version"]] = e["payload"]
    return dict(sorted(out.items()))


def current_version(entries) -> int | None:
    versions = criteria_versions(entries)
    return max(versions) if versions else None


def category_labels(entries, version: int | None = None) -> dict[str, dict]:
    """Category id -> {"label", "in_scope"} in a criteria version (default: the latest)."""
    versions = criteria_versions(entries)
    if not versions:
        return {}
    cv = versions.get(version if version is not None else max(versions)) or {}
    return {k["id"]: {"label": k["label"], "in_scope": k["in_scope"]} for k in cv.get("categories", [])}


def scope_label(category_id: str | None, labels: dict[str, dict]) -> str:
    """The chip text for a paper's category: "K2 · Adjacent topic · outside scope"."""
    if not category_id:
        return ""
    k = labels.get(category_id)
    if k is None:
        return category_id
    return f"{category_id} · {k['label']}" + ("" if k["in_scope"] else " · outside scope")


def criteria_change_rows(old: dict | None, new: dict) -> list[dict]:
    """Criteria and categories that differ between two criteria sets (dicts
    with "criteria" and "categories"). Unchanged ones are left out."""
    def flat(cs):
        items = {}
        for c in (cs or {}).get("criteria", []):
            items[c["id"]] = ("criterion", f"{c['kind']} · {c['field']} · {c['text']}")
        for k in (cs or {}).get("categories", []):
            items[k["id"]] = ("category", f"{k['label']} · {'in scope' if k['in_scope'] else 'outside scope'}")
        return items

    before, after = flat(old), flat(new)
    rows = []
    for cid in list(before) + [i for i in after if i not in before]:
        if cid in before and cid not in after:
            change = "removed"
        elif cid not in before:
            change = "added"
        elif before[cid] != after[cid]:
            change = "changed"
        else:
            continue
        rows.append({"id": cid, "type": (after.get(cid) or before[cid])[0], "change": change,
                     "before": before.get(cid, (None, ""))[1], "after": after.get(cid, (None, ""))[1]})
    return rows


def gate_criteria(gate) -> dict:
    """A plan gate's proposed criteria set, in CriteriaSet's shape."""
    return {
        "criteria": [{"id": i.id, "kind": i.kind, "field": i.field, "text": i.text}
                     for i in gate.items if i.type == "criterion"],
        "categories": [{"id": i.id, "label": i.label, "in_scope": i.in_scope}
                       for i in gate.items if i.type == "category"],
    }


def approved_before(entries, version: int) -> dict | None:
    """The newest logged criteria version older than `version`: what a plan
    gate's proposal changes."""
    older = {v: cv for v, cv in criteria_versions(entries).items() if v < version}
    return older[max(older)] if older else None


# ---------- decisions ----------
def latest_decisions(entries, version: int) -> dict[str, dict]:
    """Paper id -> the decision that holds under a criteria version (the
    latest non-screener decision; a paper only screeners saw keeps its latest
    proposal)."""
    final, proposed = {}, {}
    for e in _of(entries, "decision"):
        d = e["payload"]
        if d["criteria_version"] != version:
            continue
        (proposed if d["actor"] in SCREENERS else final)[d["paper_id"]] = d
    return {**proposed, **final}


def status_by_paper(entries) -> dict[str, dict]:
    out = {}
    for e in _of(entries, "status_check"):
        out[e["payload"]["paper_id"]] = e["payload"]
    return out


def status_text(check: dict | None) -> str:
    if not check:
        return ""
    r = check["result"]
    return f"{r} ({check['evidence_id']})" if check.get("evidence_id") else r


def _criterion_text(entries, version: int, criterion_id: str | None) -> str:
    if not criterion_id:
        return ""
    cv = criteria_versions(entries).get(version) or {}
    for c in cv.get("criteria", []):
        if c["id"] == criterion_id:
            return f"{criterion_id}: {c['text']}"
    return criterion_id


def _votes(v: dict | None) -> str:
    return "/".join(v[k] for k in ("A", "B", "C")) if v else ""


def decided_version(entries) -> int | None:
    """The newest criteria version with any decision. Right after G1 approves
    a new version, its re-screen hasn't logged anything yet."""
    versions = [e["payload"]["criteria_version"] for e in _of(entries, "decision")]
    return max(versions) if versions else None


def paper_rows(entries, titles: dict[str, str] | None = None) -> list[dict]:
    """Every paper with a decision under the newest decided criteria version,
    with its scope chip and status: the papers table of the review record."""
    version = decided_version(entries)
    if version is None:
        return []
    titles = titles or {}
    labels = category_labels(entries, version)
    status = status_by_paper(entries)
    order = {"include": 0, "unsure": 1, "exclude": 2}
    rows = [{
        "paper_id": pid,
        "title": titles.get(pid, ""),
        "verdict": d["verdict"],
        "criterion": d.get("criterion_id") or "",
        "scope": scope_label(d.get("category_id"), labels),
        "status": status_text(status.get(pid)),
        "decided_by": d["actor"],
    } for pid, d in latest_decisions(entries, version).items()]
    return sorted(rows, key=lambda r: (order.get(r["verdict"], 3), r["paper_id"]))


# ---------- trace panel ----------
def paper_trace(entries, paper_id: str) -> list[dict]:
    """Every log entry about one paper, in order: decisions across versions
    (screeners included), status checks, gate edits that name it, and the
    queries and lookups that returned it (one "found by" row per turn)."""
    rows, found = [], {}   # turn -> its "found by" row
    for e in entries:
        kind, p = e.get("kind"), e.get("payload") or {}
        row = None
        if kind == "decision" and p.get("paper_id") == paper_id:
            detail = p.get("rationale") or ""
            if p.get("votes"):
                detail = f"votes {_votes(p['votes'])}. {detail}".strip()
            if p.get("carried_from"):
                detail = f"carried from {p['carried_from']}. {detail}".strip()
            if p.get("reason"):
                detail = f"{p['reason']}. {detail}".strip()
            row = {"what": f"decision {p['id']} by {p['actor']} (v{p['criteria_version']})", "verdict": p["verdict"],
                   "criterion": _criterion_text(entries, p["criteria_version"], p.get("criterion_id")),
                   "quote": p.get("quote") or "",
                   "basis": (p.get("basis") or "") + (" ✓" if p.get("quote_verified") else ""),
                   "detail": detail}
        elif kind == "status_check" and p.get("paper_id") == paper_id:
            row = {"what": "status check", "verdict": "", "criterion": "", "quote": "", "basis": "",
                   "detail": f"{status_text(p)} via {p.get('method') or '-'}"}
        elif kind == "gate_response":
            hits = [x for x in p.get("edits", []) if x.get("target") == paper_id]
            for x in hits:
                rows.append({"seq": e["seq"], "turn": e["turn"], "actor": e["actor"],
                             "what": f"gate edit {x['op']} ({p['gate_id']})", "verdict": "", "criterion": "",
                             "quote": "", "basis": "", "detail": json.dumps(x.get("value"), ensure_ascii=False)})
        elif kind == "tool_result" and paper_id in (p.get("ids") or []):
            hit = found.get(e["turn"])
            if hit is None:
                hit = found[e["turn"]] = {"seq": e["seq"], "turn": e["turn"], "actor": e["actor"],
                                          "what": "found by", "verdict": "", "criterion": "", "quote": "",
                                          "basis": "", "detail": "", "_tools": {}, "_seqs": []}
                rows.append(hit)
            hit["_tools"][p["name"]] = hit["_tools"].get(p["name"], 0) + 1
            hit["_seqs"].append(e["seq"])
            actors = set(hit["actor"].split(", ")) | {e["actor"]}
            hit["actor"] = ", ".join(sorted(actors))
        if row is not None:
            rows.append({"seq": e["seq"], "turn": e["turn"], "actor": e["actor"], **row})
    for hit in found.values():
        tools = ", ".join(f"{name} ×{n}" if n > 1 else name for name, n in hit.pop("_tools").items())
        hit["detail"] = f"{tools} (log seq {', '.join(map(str, hit.pop('_seqs')))})"
    return rows


def claims(entries) -> dict[str, dict]:
    """Claim id -> its latest revision."""
    out = {}
    for e in _of(entries, "claim"):
        out[e["payload"]["id"]] = e["payload"]
    return out


def claim_rows(entries) -> list[dict]:
    return [{
        "claim_id": c["id"], "section": c["section_id"], "sentence": c["sentence"],
        "check": (c.get("check") or {}).get("verdict", ""), "outcome": c.get("outcome") or "",
    } for c in claims(entries).values()]


def claim_trace(entries, claim_id: str) -> dict:
    """A claim's evidence and check, and its earlier revisions."""
    revisions = [e for e in _of(entries, "claim") if e["payload"]["id"] == claim_id]
    if not revisions:
        return {}
    c = revisions[-1]["payload"]
    check = c.get("check") or {}
    return {
        "sentence": c["sentence"],
        "evidence": [{"paper_id": ev["paper_id"], "passage": ev["pid"], "text": ev.get("text") or ""}
                     for ev in c.get("evidence", [])],
        "check": {"verdict": check.get("verdict", ""), "correct_id": check.get("correct_id"),
                  "compared_with": ", ".join(check.get("compared_with", [])),
                  "rationale": check.get("rationale", "")},
        "outcome": c.get("outcome"), "note": c.get("note"),
        "revisions": [{"seq": e["seq"], "revision": e["payload"].get("revision", 0),
                       "sentence": e["payload"]["sentence"],
                       "check": (e["payload"].get("check") or {}).get("verdict", "")} for e in revisions],
    }


# ---------- criteria-change diff ----------
def criteria_diff(entries, old: int, new: int, titles: dict[str, str] | None = None) -> dict:
    """vOld vs vNew: changed criteria and categories, and the papers kept,
    dropped and added, each with the reason from its decision."""
    versions = criteria_versions(entries)
    titles = titles or {}
    before, after = latest_decisions(entries, old), latest_decisions(entries, new)
    inc_before = {p for p, d in before.items() if d["verdict"] == "include"}
    inc_after = {p for p, d in after.items() if d["verdict"] == "include"}
    labels = category_labels(entries, new)

    def reason(d: dict | None, version: int) -> str:
        if d is None:
            return "not screened under this version"
        bits = [d["actor"]]
        if d.get("criterion_id"):
            bits.append(_criterion_text(entries, version, d["criterion_id"]))
        if d.get("category_id") and not labels.get(d["category_id"], {}).get("in_scope", True):
            bits.append(f"outside scope ({scope_label(d['category_id'], labels)})")
        if d.get("quote"):
            bits.append(f"“{d['quote']}”")
        return " · ".join(bits)

    papers = []
    for pid in sorted(inc_before | inc_after):
        change = "kept" if pid in inc_before and pid in inc_after else (
            "dropped" if pid in inc_before else "added")
        papers.append({"paper_id": pid, "title": titles.get(pid, ""), "change": change,
                       "now": (after.get(pid) or {}).get("verdict", "not screened"),
                       "reason": reason(after.get(pid), new)})
    order = {"dropped": 0, "added": 1, "kept": 2}
    papers.sort(key=lambda r: (order[r["change"]], r["paper_id"]))
    return {"criteria": criteria_change_rows(versions.get(old), versions.get(new) or {}),
            "papers": papers,
            "counts": {k: sum(r["change"] == k for r in papers) for k in ("kept", "dropped", "added")}}


# ---------- exports ----------
def counts(entries) -> dict:
    """Per criteria version: decisions by verdict, exclusions by criterion and
    outside scope; plus status flags, claims by check verdict, queries run and
    tool calls."""
    per_version = {}
    for v in criteria_versions(entries):
        decided = latest_decisions(entries, v)
        labels = category_labels(entries, v)
        by_criterion = {}
        for d in decided.values():
            if d["verdict"] == "exclude" and d.get("criterion_id"):
                by_criterion[d["criterion_id"]] = by_criterion.get(d["criterion_id"], 0) + 1
        per_version[f"v{v}"] = {
            "include": sum(d["verdict"] == "include" for d in decided.values()),
            "unsure": sum(d["verdict"] == "unsure" for d in decided.values()),
            "exclude": sum(d["verdict"] == "exclude" for d in decided.values()),
            "excluded_by_criterion": dict(sorted(by_criterion.items())),
            "outside_scope": sum(1 for d in decided.values() if d.get("category_id")
                                 and not labels.get(d["category_id"], {}).get("in_scope", True)),
        }
    checks = {}
    for c in claims(entries).values():
        verdict = (c.get("check") or {}).get("verdict", "unchecked")
        checks[verdict] = checks.get(verdict, 0) + 1
    flags = {}
    for s in status_by_paper(entries).values():
        if s.get("evidence_id"):
            flags[s["result"]] = flags.get(s["result"], 0) + 1
    queries = {e["payload"]["id"] for e in _of(entries, "query") if e["payload"].get("state") == "run"}
    return {"criteria_versions": per_version, "status_flags": flags, "claims": checks,
            "queries_run": len(queries), "tool_calls": len(_of(entries, "tool_call"))}


CSV_FIELDS = ["seq", "turn", "decision_id", "paper_id", "title", "criteria_version", "actor", "verdict",
              "criterion_id", "quote", "basis", "quote_verified", "category_id", "scope", "votes",
              "rationale", "carried_from", "supersedes", "reason"]


def screening_csv(entries, titles: dict[str, str] | None = None) -> str:
    """The screening record: every decision, one row each, in log order."""
    titles = titles or {}
    labels = {v: category_labels(entries, v) for v in criteria_versions(entries)}
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=CSV_FIELDS, lineterminator="\n")
    w.writeheader()
    for e in _of(entries, "decision"):
        d = e["payload"]
        w.writerow({
            "seq": e["seq"], "turn": e["turn"], "decision_id": d["id"], "paper_id": d["paper_id"],
            "title": titles.get(d["paper_id"], ""), "criteria_version": d["criteria_version"],
            "actor": d["actor"], "verdict": d["verdict"], "criterion_id": d.get("criterion_id") or "",
            "quote": d.get("quote") or "", "basis": d.get("basis") or "",
            "quote_verified": d.get("quote_verified", False), "category_id": d.get("category_id") or "",
            "scope": scope_label(d.get("category_id"), labels.get(d["criteria_version"], {})),
            "votes": _votes(d.get("votes")), "rationale": d.get("rationale") or "",
            "carried_from": d.get("carried_from") or "", "supersedes": d.get("supersedes") or "",
            "reason": d.get("reason") or "",
        })
    return buf.getvalue()


def draft_turn(entries) -> int | None:
    """The latest turn that drafted (and checked) a report."""
    turns = [e["turn"] for e in _of(entries, "claim")]
    return max(turns) if turns else None


def final_claims(entries) -> list[dict]:
    """The claims of the latest report as the claim checker left them: the
    latest revision per claim in the drafting turn, without removed or failed
    ones (as the agent's claim_check node keeps them)."""
    turn = draft_turn(entries)
    latest = {}
    for e in _of(entries, "claim"):
        if e["turn"] == turn:
            latest[e["payload"]["id"]] = e["payload"]
    keep = []
    for c in latest.values():
        check = c.get("check") or {}
        if c.get("outcome") == "removed" or (check and check.get("verdict") not in ("supported", "not_a_claim")):
            continue
        keep.append(c)
    return keep


def report_markdown(entries, meta: dict | None = None, titles: dict[str, str] | None = None) -> str:
    """The latest report: the agent's reply in the turn that drafted it (a
    later reply, e.g. to "why not X", isn't the report), with the run's
    details, the papers it cites and the counts."""
    meta = meta or {}
    titles = titles or {}
    messages = _of(entries, "agent_message")
    turn = draft_turn(entries)
    chosen = [m for m in messages if m["turn"] == turn] or messages
    report = chosen[-1]["payload"]["text"] if chosen else "(no report yet)"
    lines = ["# Literature review report", ""]
    details = [f"{k}: {meta[k]}" for k in ("case", "agent", "run") if meta.get(k)]
    if details:
        lines += [f"_{' · '.join(details)}_", ""]
    lines += [report.strip(), ""]
    cited = sorted({i for c in final_claims(entries) for i in c.get("cited_ids", [])})
    if cited:
        lines += ["## Papers cited", ""] + [f"- [{p}] {titles.get(p, '')}".rstrip() for p in cited] + [""]
    c = counts(entries)
    lines += ["## Counts", ""]
    for v, n in c["criteria_versions"].items():
        lines.append(f"- Criteria {v}: {n['include']} included, {n['unsure']} unsure, {n['exclude']} excluded "
                     f"({n['outside_scope']} outside scope)")
    if c["claims"]:
        lines.append("- Claims checked: " + ", ".join(f"{k} {n}" for k, n in sorted(c["claims"].items())))
    if c["status_flags"]:
        lines.append("- Status flags: " + ", ".join(f"{k} {n}" for k, n in sorted(c["status_flags"].items())))
    lines.append(f"- Queries run: {c['queries_run']}; tool calls: {c['tool_calls']}")
    return "\n".join(lines) + "\n"
