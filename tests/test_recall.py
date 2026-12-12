"""Recall fixes (task P3, part A): the screeners see the venue (and authors and DOI from a full record), and
full records also use the calls search and chase left unused this turn (OD2, 10 Dec).

Everything runs on the fake provider and the mock search: no network, no API key.
"""
import copy
import json
import re
import tempfile
import unittest
from pathlib import Path

from harness import budget_fit
from harness.agents.proposed.fixtures import FIXTURES
from harness.agents.proposed.prompts import PROMPTS
from harness.config import CASES_DIR, load_budget

from tests.test_agents_skeleton import TASK, _rec, corpus_with_a_preprint, events, log_entries, make_agent
from tests.test_retrieval import agent_on

PUBLICATION_TYPE = {"id": "C5", "kind": "exclude", "field": "status", "checkable_at": "snippet",
                    "text": "Preprints, theses, reports and working papers"}


def payload(req):
    return json.loads(req["messages"][0]["content"].split("INPUT:\n", 1)[1])


class TestScreenersSeeTheVenue(unittest.TestCase):
    def test_the_candidates_carry_the_venue_and_full_record_details(self):
        agent, rec = make_agent()
        agent.respond(TASK, turn=1)
        screen = [payload(c) for c in agent.llm.calls if c["node"] == "screen"]
        snippet = next(c for p in screen for c in p["candidates"] if c["seen_level"] == "snippet")
        self.assertTrue(snippet["venue"])                              # search results give the venue
        self.assertNotIn("authors", snippet)                            # only a full record gives authors
        resolve = [c for c in agent.llm.calls if c["node"] == "resolve"]
        full = next(c for p in map(payload, resolve) for c in p["candidates"])
        self.assertEqual(full["seen_level"], "full")
        self.assertTrue(full["venue"] and full["authors"])
        self.assertIn("doi", full)
        title_only = [c for p in screen for c in p["candidates"] if c["seen_level"] == "title"]
        self.assertTrue(title_only and all(c["venue"] is None for c in title_only))   # citation lists give no venue

    def test_the_prompt_says_how_to_use_it(self):
        for node in ("screen", "screen_recall", "resolve"):                # every screening role
            for part in ("venue", "peer-reviewed journal article", "the venue is not quotable", "quotes the title"):
                self.assertIn(part, PROMPTS[node], node)

    def test_an_exclusion_judged_from_the_venue_quotes_the_title_and_passes(self):
        def criteria(req):
            out = FIXTURES["criteria"](req)
            out["criteria"].append(PUBLICATION_TYPE)
            return out

        def screen(req):
            out = FIXTURES["screen"](req)
            cands = {c["id"]: c for c in payload(req)["candidates"]}
            for d in out["decisions"]:
                c = cands[d["paper_id"]]
                if "preprint" in (c.get("venue") or "").lower():
                    d.update(verdict="exclude", criterion_id="C5", basis="title",
                             quote=" ".join(c["title"].split()[:8]))
            return out
        agent, rec = agent_on(corpus_with_a_preprint, fixtures={"criteria": criteria, "screen": screen})
        agent.respond(TASK, turn=1)
        self.assertFalse(events(rec, "llm_fallback"))                   # the title quote passes the check
        latest = [e.payload for e in log_entries(rec) if e.kind == "decision" and e.payload.paper_id == "P1"][-1]
        self.assertEqual((latest.verdict, latest.criterion_id, latest.basis), ("exclude", "C5", "title"))
        self.assertTrue(latest.quote.startswith("Spaced retrieval practice"))


# A paper whose snippet (the first 300 characters of the abstract) holds well over 40 words.
LONG = _rec("L1", "Retrieval practice quizzes and exam performance in long lecture courses", "Teaching Journal",
            "Kids ate more peas when the peas were put first in the line at lunch. " * 5)


def screen_once(change):
    """Screener fixture: the default verdicts, changed by change(decision, candidate, retry, screener).
    On a retry it answers only for the papers the retry message lists."""
    def fixture(req):
        out = FIXTURES["screen"](req)
        retry = len(req["messages"]) > 1
        cands = {c["id"]: c for c in payload(req)["candidates"]}
        if retry:
            asked = re.findall(r"\b[A-Z]+\d+\b", req["messages"][-1]["content"].split("only for these papers", 1)[1])
            out["decisions"] = [d for d in out["decisions"] if d["paper_id"] in asked]
        for d in out["decisions"]:
            change(d, cands[d["paper_id"]], retry, payload(req)["screener"])
        return out
    return fixture


class TestPaperByPaperValidation(unittest.TestCase):
    def test_an_over_long_quote_is_trimmed_and_every_other_verdict_kept(self):
        def change(d, c, retry, who):
            if d["paper_id"] == "L1":
                d.update(quote=" ".join(c["snippet"].split()[:45]), basis="snippet")
        agent, rec = agent_on(lambda d: corpus_with_a_preprint(d, [LONG]), fixtures={"screen": screen_once(change)})
        agent.respond(TASK, turn=1)
        self.assertFalse(events(rec, "llm_fallback"))
        self.assertFalse([c for c in agent.llm.calls if c["node"] == "screen" and len(c["messages"]) > 1])  # no retry
        fixes = [e for e in events(rec, "screener_fix") if e["paper_id"] == "L1"]
        self.assertEqual({(e["screener"], e["fix"]) for e in fixes}, {(w, "trimmed quote") for w in "ABC"})
        log = log_entries(rec)
        (a,) = [e.payload for e in log if e.kind == "decision" and e.payload.paper_id == "L1"
                and e.payload.actor == "screener:A"]
        snippet_words = LONG["abstract"].split()
        self.assertEqual(a.quote.split(), snippet_words[:40])           # the first 40 words: still verbatim
        by_a = {e.payload.paper_id: e.payload for e in log if e.kind == "decision" and e.payload.actor == "screener:A"}
        self.assertGreater(len(by_a), 1)
        self.assertTrue(all(d.rationale == "Fake screener verdict." for d in by_a.values()))   # none fell back

    def test_one_invalid_verdict_retries_only_that_paper(self):
        def change(d, c, retry, who):
            if d["paper_id"] == "X1" and who == "A" and not retry:
                d.update(quote="words that appear nowhere", basis="snippet")
        agent, rec = agent_on(corpus_with_a_preprint, fixtures={"screen": screen_once(change)})
        agent.respond(TASK, turn=1)
        retries = [c for c in agent.llm.calls if c["node"] == "screen" and len(c["messages"]) > 1]
        self.assertEqual(len(retries), 1)                               # screener A, for X1 only
        ask = retries[0]["messages"][-1]["content"]
        self.assertIn("X1: the quote isn't in the text seen at basis snippet", ask)
        self.assertTrue(ask.endswith("only for these papers, in the same format (batch_id t1-b01, screener A): X1."))
        self.assertFalse(events(rec, "llm_fallback"))
        a = {e.payload.paper_id: e.payload for e in log_entries(rec) if e.kind == "decision"
             and e.payload.actor == "screener:A"}
        self.assertEqual(a["X1"].verdict, "include")                    # fixed by the retry
        self.assertTrue(all(d.rationale == "Fake screener verdict." for d in a.values()))

    def test_a_paper_still_invalid_after_its_retry_is_the_only_one_left_unsure(self):
        def change(d, c, retry, who):
            if d["paper_id"] == "X1" and who == "A":
                d.update(quote="words that appear nowhere", basis="snippet")
        agent, rec = agent_on(corpus_with_a_preprint, fixtures={"screen": screen_once(change)})
        agent.respond(TASK, turn=1)
        a = {e.payload.paper_id: e.payload for e in log_entries(rec) if e.kind == "decision"
             and e.payload.actor == "screener:A"}
        fell = sorted(p for p, d in a.items() if d.rationale == "Screener reply failed the checks twice; left unsure.")
        self.assertEqual(fell, ["X1"])
        self.assertEqual((a["X1"].verdict, a["X1"].basis), ("unsure", "title"))


class TestFullRecordsUseSpareCalls(unittest.TestCase):
    def test_the_agent_opens_more_records_when_search_and_chase_leave_calls(self):
        budget = copy.deepcopy(load_budget())
        budget["split"]["full_record"] = 1                              # a tiny share

        def screen(req):                                                # every snippet paper splits 2-1
            out = FIXTURES["screen"](req)
            if payload(req)["screener"] == "C":
                for d in out["decisions"]:
                    if d["verdict"] == "include":
                        d.update(verdict="unsure", criterion_id=None)
            return out
        agent, rec = agent_on(budget=budget, fixtures={"screen": screen})
        agent.respond(TASK, turn=1)
        tools = agent.tools
        spare = (budget["split"]["search"] - tools.used_by("code:retrieve")) + (
            budget["split"]["chase"] - tools.used_by("code:chase"))
        self.assertGreater(spare, 0)                                    # 3 searches of 10: 7 spare
        opened = tools.used_by("code:resolve")
        log = log_entries(rec)
        first = min(e.seq for e in log if e.kind == "tool_call" and e.actor == "code:resolve")
        latest = {}
        for e in log:
            if e.kind == "decision" and e.seq < first:
                latest[e.payload.paper_id] = e.payload
        waiting = [p for p, d in latest.items() if d.verdict == "unsure" and not d.reason]   # when resolve began
        self.assertGreater(opened, budget["split"]["full_record"])      # more than the share alone
        self.assertEqual(opened, min(len(waiting), budget["split"]["full_record"] + spare))
        # Status keeps its own share: search, chase and full records together stay within theirs.
        work = sum(tools.used_by(a) for a in ("code:retrieve", "code:chase", "code:resolve"))
        self.assertLessEqual(work, tools.cap - tools.reserve - budget["split"]["status"])

    def test_the_spare_is_only_what_search_and_chase_left(self):
        agent, rec = make_agent()
        p = agent.pipeline
        agent.tools.start_turn(1)
        self.assertEqual(p.spare(), 15)                                 # nothing run yet
        for _ in range(4):
            agent.tools.search_papers("retrieval practice", actor="code:retrieve")
        agent.tools.get_references("T001", actor="code:chase")
        self.assertEqual(p.spare(), 6 + 4)
        self.assertEqual(p.room("full_record"), 13 + 10)
        for _ in range(3):
            agent.tools.get_citations("T001", actor="code:status")      # status calls don't add to the spare
        self.assertEqual(p.spare(), 10)
        self.assertEqual(p.room("status"), agent.tools.available())

    def test_the_fit_uses_the_same_rule(self):
        b = copy.deepcopy(load_budget())
        b["split"]["full_record"] = 1
        fit = budget_fit.Fit(CASES_DIR / "_toy", b, b["split"])
        row = fit.turn(1, "task")
        spare = (b["split"]["search"] - row["by_step"]["search"]) + (b["split"]["chase"] - row["by_step"]["chase"])
        uncapped = budget_fit.Fit(CASES_DIR / "_toy", b, None).turn(1, "task")
        self.assertGreater(spare, 0)
        self.assertEqual(row["by_step"]["full_record"],
                         min(uncapped["by_step"]["full_record"], b["split"]["full_record"] + spare))


if __name__ == "__main__":
    unittest.main()
