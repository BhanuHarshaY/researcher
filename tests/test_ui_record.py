"""harness/ui/record.py: the review record read from log.jsonl (trace panel,
criteria-change diff, scope labels, exports). Synthetic logs with two
criteria versions, plus one real log from a fake-provider run ($0)."""
import csv
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness import run
from harness.config import load_models, resolve_models
from harness.contracts import LogEntry
from harness.ui import record

V1 = {"version": 1, "parent": None, "created_turn": 1, "source_seq": 0,
      "criteria": [{"id": "C1", "kind": "include", "field": "population", "text": "Undergraduates",
                    "checkable_at": "snippet"},
                   {"id": "C2", "kind": "exclude", "field": "design", "text": "Reviews", "checkable_at": "snippet"}],
      "categories": [{"id": "K1", "label": "Retrieval practice", "in_scope": True},
                     {"id": "K2", "label": "Telepresence", "in_scope": True}]}
V2 = {**V1, "version": 2, "parent": 1, "created_turn": 2, "source_seq": 9,
      "criteria": [V1["criteria"][0], {**V1["criteria"][1], "text": "Reviews and meta-analyses"},
                   {"id": "C3", "kind": "include", "field": "scope", "text": "STEM courses",
                    "checkable_at": "snippet"}],
      "categories": [V1["categories"][0], {**V1["categories"][1], "in_scope": False}],
      "diff": {"added": ["C3"], "removed": [], "changed": ["C2", "K2"]}}


def decision(did, pid, v, actor, verdict, crit=None, cat="K1", quote="a quote", **kw):
    d = {"id": did, "paper_id": pid, "criteria_version": v, "actor": actor, "verdict": verdict,
         "criterion_id": crit, "quote": quote, "basis": "snippet" if quote else None,
         "quote_verified": bool(quote), "category_id": cat, "rationale": "r", "votes": None,
         "carried_from": None, "supersedes": None, "reason": None}
    if actor == "combiner":
        d["votes"] = {"A": verdict, "B": verdict, "C": verdict}
    d.update(kw)
    return d


def log(*payloads):
    """(kind, actor, turn, payload) -> entries with seq and ts."""
    return [{"seq": i + 1, "ts": f"2026-12-09T00:00:{i:02d}+00:00", "turn": turn, "kind": kind,
             "actor": actor, "payload": p} for i, (kind, actor, turn, p) in enumerate(payloads)]


ENTRIES = log(
    ("criteria_version", "node:criteria", 1, V1),
    ("tool_result", "code:retrieve", 1, {"name": "search_papers", "ids": ["P1", "P2", "P3"], "sha256": "0" * 64}),
    ("decision", "node:screen", 1, decision("D1", "P1", 1, "screener:A", "include")),
    ("decision", "node:screen", 1, decision("D2", "P1", 1, "combiner", "include")),
    ("decision", "node:screen", 1, decision("D3", "P2", 1, "combiner", "include", cat="K2")),
    ("decision", "node:screen", 1, decision("D4", "P3", 1, "combiner", "exclude", crit="C2")),
    ("status_check", "code:status", 1, {"result": "retraction", "method": "get_citations",
                                        "evidence_id": "P9", "paper_id": "P1", "checked_turn": 1}),
    ("claim", "node:draft", 1, {"id": "S1-c1", "section_id": "S1", "sentence": "Quizzing helps [P1].",
                                "cited_ids": ["P1"], "evidence": [{"paper_id": "P1", "pid": "P1#p1", "text": "t"}],
                                "check": None, "revision": 0, "outcome": None, "note": None}),
    ("claim", "node:claim_check", 1, {"id": "S1-c1", "section_id": "S1", "sentence": "Quizzing helps [P1].",
                                      "cited_ids": ["P1"], "evidence": [{"paper_id": "P1", "pid": "P1#p1", "text": "t"}],
                                      "check": {"verdict": "supported", "correct_id": None, "compared_with": [],
                                                "rationale": "ok"}, "revision": 0, "outcome": "kept", "note": None}),
    ("agent_message", "node:respond", 1, {"text": "## Report\nQuizzing helps [P1]."}),
    ("gate_response", "user", 2, {"gate_id": "gpaper_set-t2-r1", "action": "edit", "note": "", "responder": "human",
                                  "latency_s": 3.0, "edits": [{"op": "move", "target": "P3",
                                                               "value": {"to": "include"}}]}),
    ("criteria_version", "code:gate", 2, V2),
    ("decision", "node:steer", 2, decision("D5", "P1", 2, "carried", "include", carried_from="D2")),
    ("decision", "node:steer", 2, decision("D6", "P2", 2, "combiner", "exclude", crit="C3", cat="K2")),
    ("decision", "code:gate", 2, decision("D7", "P3", 2, "user", "include", quote=None)),
    ("query", "code:retrieve", 2, {"id": "Q1", "state": "run",
                                   "result": {"ids": ["P1"], "total_matches": 1, "returned": 1, "truncated": False}}),
    ("tool_call", "code:retrieve", 2, {"name": "search_papers", "input": {"query": "x"}}),
)
TITLES = {"P1": "Paper one", "P2": "Paper two", "P3": "Paper three"}


class TestRecord(unittest.TestCase):
    def test_versions_labels_and_scope_chips(self):
        self.assertEqual(list(record.criteria_versions(ENTRIES)), [1, 2])
        self.assertEqual(record.current_version(ENTRIES), 2)
        labels = record.category_labels(ENTRIES)
        self.assertEqual(record.scope_label("K2", labels), "K2 · Telepresence · outside scope")
        self.assertEqual(record.scope_label("K1", record.category_labels(ENTRIES, 1)), "K1 · Retrieval practice")
        self.assertEqual(record.scope_label("K9", labels), "K9")
        self.assertEqual(record.scope_label(None, labels), "")

    def test_paper_rows_hold_the_latest_decision(self):
        rows = {r["paper_id"]: r for r in record.paper_rows(ENTRIES, TITLES)}
        self.assertEqual((rows["P1"]["verdict"], rows["P1"]["decided_by"]), ("include", "carried"))
        self.assertEqual((rows["P2"]["verdict"], rows["P2"]["criterion"]), ("exclude", "C3"))
        self.assertEqual(rows["P2"]["scope"], "K2 · Telepresence · outside scope")
        self.assertEqual(rows["P1"]["status"], "retraction (P9)")
        self.assertEqual([r["verdict"] for r in record.paper_rows(ENTRIES)], ["include", "include", "exclude"])

    def test_screener_proposals_do_not_override_the_combiner(self):
        entries = ENTRIES[:4] + log(("decision", "node:screen", 1, decision("D9", "P1", 1, "screener:B", "exclude",
                                                                             crit="C2")))
        self.assertEqual(record.latest_decisions(entries, 1)["P1"]["id"], "D2")

    def test_paper_trace_across_versions(self):
        trace = record.paper_trace(ENTRIES, "P3")
        what = [r["what"] for r in trace]
        self.assertEqual(what, ["found by", "decision D4 by combiner (v1)", "gate edit move (gpaper_set-t2-r1)",
                                "decision D7 by user (v2)"])
        self.assertEqual(trace[0]["detail"], "search_papers (log seq 2)")
        self.assertEqual(trace[1]["criterion"], "C2: Reviews")
        self.assertEqual(trace[1]["basis"], "snippet ✓")
        p1 = record.paper_trace(ENTRIES, "P1")
        self.assertIn("status check", [r["what"] for r in p1])
        self.assertTrue(any("carried from D2" in r["detail"] for r in p1))
        self.assertEqual([r["seq"] for r in p1], sorted(r["seq"] for r in p1))

    def test_claim_trace(self):
        self.assertEqual(record.claim_rows(ENTRIES)[0]["check"], "supported")
        t = record.claim_trace(ENTRIES, "S1-c1")
        self.assertEqual(t["evidence"], [{"paper_id": "P1", "passage": "P1#p1", "text": "t"}])
        self.assertEqual((t["check"]["verdict"], t["outcome"]), ("supported", "kept"))
        self.assertEqual(len(t["revisions"]), 2)
        self.assertEqual(record.claim_trace(ENTRIES, "nope"), {})

    def test_criteria_diff(self):
        d = record.criteria_diff(ENTRIES, 1, 2, TITLES)
        self.assertEqual({(r["id"], r["change"]) for r in d["criteria"]},
                         {("C2", "changed"), ("C3", "added"), ("K2", "changed")})
        k2 = next(r for r in d["criteria"] if r["id"] == "K2")
        self.assertEqual((k2["before"], k2["after"]), ("Telepresence · in scope", "Telepresence · outside scope"))
        papers = {r["paper_id"]: r for r in d["papers"]}
        self.assertEqual({p: r["change"] for p, r in papers.items()}, {"P1": "kept", "P2": "dropped", "P3": "added"})
        self.assertIn("C3: STEM courses", papers["P2"]["reason"])
        self.assertIn("outside scope", papers["P2"]["reason"])
        self.assertEqual(d["counts"], {"kept": 1, "dropped": 1, "added": 1})
        self.assertEqual([r["paper_id"] for r in d["papers"]], ["P2", "P3", "P1"])  # dropped, added, kept

    def test_plan_gate_proposal_against_the_approved_version(self):
        self.assertIsNone(record.approved_before(ENTRIES, 1))
        self.assertEqual(record.approved_before(ENTRIES, 2)["version"], 1)
        gate = mock.Mock(items=[
            mock.Mock(type="criterion", id="C1", kind="include", field="population", text="Undergraduates"),
            mock.Mock(type="category", id="K1", label="Retrieval practice", in_scope=True),
        ])
        rows = record.criteria_change_rows(V1, record.gate_criteria(gate))
        self.assertEqual({(r["id"], r["change"]) for r in rows}, {("C2", "removed"), ("K2", "removed")})

    def test_exports(self):
        c = record.counts(ENTRIES)
        self.assertEqual(c["criteria_versions"]["v1"], {"include": 2, "unsure": 0, "exclude": 1,
                                                        "excluded_by_criterion": {"C2": 1}, "outside_scope": 0})
        self.assertEqual(c["criteria_versions"]["v2"]["outside_scope"], 1)
        self.assertEqual((c["status_flags"], c["claims"], c["queries_run"], c["tool_calls"]),
                         ({"retraction": 1}, {"supported": 1}, 1, 1))
        rows = list(csv.DictReader(io.StringIO(record.screening_csv(ENTRIES, TITLES))))
        self.assertEqual([r["decision_id"] for r in rows], ["D1", "D2", "D3", "D4", "D5", "D6", "D7"])
        self.assertEqual(rows[5]["scope"], "K2 · Telepresence · outside scope")
        self.assertEqual(rows[1]["votes"], "include/include/include")
        md = record.report_markdown(ENTRIES, {"case": "c", "run": "r1"}, TITLES)
        self.assertTrue(md.startswith("# Literature review report"))
        self.assertIn("Quizzing helps [P1].", md)
        self.assertIn("- [P1] Paper one", md)
        self.assertIn("Criteria v2: 2 included, 0 unsure, 1 excluded (1 outside scope)", md)

    def test_report_is_the_drafting_turns_reply(self):
        removed = {"id": "S1-c2", "section_id": "S1", "sentence": "Wrong [P2].", "cited_ids": ["P2"],
                   "evidence": [{"paper_id": "P2", "pid": "snippet", "text": None}],
                   "check": {"verdict": "unsupported", "correct_id": None, "compared_with": [], "rationale": "no"},
                   "revision": 0, "outcome": "removed", "note": None}
        entries = ENTRIES[:9] + log(("claim", "node:claim_check", 1, removed)) + ENTRIES[9:] + log(
            ("agent_message", "node:respond", 3, {"text": "P2 was dropped because of C3."}))
        for i, e in enumerate(entries):
            e = dict(e, seq=i + 1)
            entries[i] = e
        self.assertEqual(record.draft_turn(entries), 1)
        self.assertEqual([c["id"] for c in record.final_claims(entries)], ["S1-c1"])
        md = record.report_markdown(entries, {}, TITLES)
        self.assertIn("Quizzing helps [P1].", md)                       # not the later why-answer
        self.assertNotIn("P2 was dropped", md)
        self.assertNotIn("- [P2]", md)                                 # a removed claim's paper isn't listed

    def test_papers_table_waits_for_the_re_screen(self):
        entries = ENTRIES[:12]                                         # v2 approved, nothing re-screened yet
        self.assertEqual((record.current_version(entries), record.decided_version(entries)), (2, 1))
        self.assertEqual({r["paper_id"] for r in record.paper_rows(entries)}, {"P1", "P2", "P3"})
        self.assertIsNone(record.decided_version([]))

    def test_load_log_skips_a_partial_line(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / record.LOG_NAME
            path.write_text("\n".join(json.dumps(e) for e in ENTRIES[:2]) + '\n{"seq": 3, "ki', encoding="utf-8")
            self.assertEqual(len(record.load_log(d)), 2)
            self.assertTrue(record.log_bytes(d).startswith(b'{"seq": 1'))
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(record.locale, "getpreferredencoding", return_value="gbk"):
            line = json.dumps({**ENTRIES[-1], "payload": {"text": "a — b"}}, ensure_ascii=False)
            (Path(d) / record.LOG_NAME).write_bytes(json.dumps(ENTRIES[0]).encode() + b"\n" + line.encode("gbk"))
            loaded = record.load_log(d)                          # the agent's log on Windows is not UTF-8
            self.assertEqual(loaded[1]["payload"]["text"], "a — b")
        self.assertEqual(record.load_log(None), [])
        self.assertEqual(record.log_bytes(None), b"")

    def test_synthetic_log_is_contract_valid(self):
        for e in ENTRIES:
            LogEntry.model_validate(e)


class TestRealLog(unittest.TestCase):
    def test_fake_run_log(self):
        fake = resolve_models(dict(load_models(), provider="fake"))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d, mock.patch.object(run, "RUNS_DIR", Path(d)):
            result = run.run_session("_toy", "sim", "proposed", models=fake, score=False, on_event=lambda e: None)
            entries = record.load_log(result.run_dir)
            titles = record.corpus_titles("_toy")
            rows = record.paper_rows(entries, titles)
            self.assertTrue(rows)
            self.assertTrue(all(r["title"] and r["scope"] for r in rows))
            self.assertTrue(record.claim_rows(entries))
            self.assertTrue(record.paper_trace(entries, rows[0]["paper_id"]))
            self.assertIn("## Counts", record.report_markdown(entries, {}, titles))
            self.assertEqual(len(record.screening_csv(entries).splitlines()) - 1,
                             sum(e["kind"] == "decision" for e in entries))


if __name__ == "__main__":
    unittest.main()
