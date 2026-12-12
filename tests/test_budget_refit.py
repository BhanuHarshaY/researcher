"""The OD2 re-fit (DESIGN.md §12, 11 Dec): the split in config/budget.yaml and the status floor, the calls full
records leave for the notice sweep and the preprint checks, in the agent and in the budget fit.

Everything runs on the fake provider and the mock search: no network, no API key.
"""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness import budget_fit as bf
from harness.agents.proposed.fixtures import FIXTURES
from harness.agents.proposed.nodes import Pipeline
from harness.config import load_budget

from tests.test_agents_skeleton import TASK, _rec, corpus_with_a_preprint, events, log_entries, make_agent
from tests.test_retrieval import agent_on

SWEEP = "retraction withdrawal expression of concern "


def paper(level="snippet", preprint=False):
    return {"seen_level": level, "preprint_like": preprint, "title": "t", "seen_text": {}}


class TestSplit(unittest.TestCase):
    def test_the_refit_split(self):
        b = load_budget()
        self.assertEqual(b["split"], {"search": 10, "chase": 5, "full_record": 19, "status": 2})
        self.assertEqual(sum(b["split"].values()), b["cap"] - b["reserve"])
        self.assertEqual((b["cap"], b["reserve"], b["chase"]["max_seeds"]), (40, 4, 4))
        text = Path("config/budget.yaml").read_text()
        self.assertNotIn("PROVISIONAL", text)


class TestStatusFloor(unittest.TestCase):
    def setUp(self):
        self.pl = make_agent()[0].pipeline

    def state(self, **kw):
        s = {"queries": [{"id": "Q1", "text": "retrieval practice exams"}, {"id": "Q2", "text": "quizzing college"}],
             "ran_this_turn": ["Q1", "Q2"], "sweeps_run": [], "status": {}, "preprint_checked": [],
             "preprint_pending": {}}
        s.update(kw)
        return s

    def test_sweeps_still_to_run(self):
        self.assertEqual(self.pl.pending_sweeps(self.state()), [SWEEP + "quizzing college",
                                                                SWEEP + "retrieval practice exams"])
        self.assertEqual(self.pl.status_floor(self.state(), [], {}), 2)
        done = self.state(sweeps_run=[SWEEP + "quizzing college"])
        self.assertEqual(self.pl.status_floor(done, [], {}), 1)
        self.assertEqual(self.pl.status_floor(self.state(ran_this_turn=[]), [], {}), 0)   # no new queries

    def test_preprint_checks(self):
        papers = {"P1": paper(preprint=True), "P2": paper("full", True), "X": paper(), "P3": paper(preprint=True),
                  "P4": paper(preprint=True), "J4": paper("full"), "P5": paper(preprint=True)}
        s = self.state(ran_this_turn=[], preprint_checked=["P3"], preprint_pending={"P4": "J4"},
                       status={"P5": {"result": "no_notice_found"}})
        # P1: search + own record + journal record = 3; P2 (record open): 2; X not a preprint; P3 checked;
        # P4 pending: its own record (J4 is open) = 1; P5 settled on an earlier turn.
        self.assertEqual(self.pl.status_floor(s, ["P1", "P2", "X", "P3", "P4", "P5", "P1"], papers), 6)
        with mock.patch.dict(self.pl.budget["status"], {"check_preprints": False}):
            self.assertEqual(self.pl.status_floor(s, ["P1", "P2"], papers), 0)

    def test_room_keeps_the_floor(self):
        agent, _ = make_agent()
        pl = agent.pipeline
        agent.tools.start_turn(1)
        avail = agent.tools.available()
        with mock.patch.dict(pl.budget["split"], {"full_record": 100}):
            self.assertEqual(pl.room("full_record"), avail)
            self.assertEqual(pl.room("full_record", keep=5), avail - 5)
        self.assertEqual(pl.room("status"), avail)                          # status takes what is left


def splitting_screen(prefix):
    """Screen fixture: B votes unsure on every paper whose id starts with prefix, so each goes to resolve."""
    def fixture(req):
        p = json.loads(req["messages"][0]["content"].split("INPUT:\n", 1)[1])
        out = FIXTURES["screen"](req)
        if p["screener"] == "B":
            for d in out["decisions"]:
                if d["paper_id"].startswith(prefix):
                    d.update(verdict="unsure", criterion_id=None)
        return out
    return fixture


class TestFloorInARun(unittest.TestCase):
    """A preprint (P1, journal version J1) among 40 papers the screeners split: resolve's queue could take every
    call left. The floor keeps the sweep and P1's preprint check; per-paper checks give way."""

    @staticmethod
    def corpus(d):
        extra = [_rec(f"E{k:02d}", f"Retrieval practice and exam scores in course {k}", "Teaching Journal",
                      f"Retrieval practice quizzes and exam scores in undergraduate course number {k}.")
                 for k in range(40)]
        return corpus_with_a_preprint(d, extra)

    def run_turn(self):
        budget = copy.deepcopy(load_budget())
        agent, rec = agent_on(corpus=self.corpus, budget=budget, fixtures={"screen": splitting_screen("E")})
        agent.respond(TASK, turn=1)
        work = [{"actor": e.actor, "name": e.payload.name, "input": e.payload.input} for e in log_entries(rec)
                if e.kind == "tool_call" and e.turn == 1 and e.actor != "code:answer"]
        return rec, work

    def test_records_leave_the_sweep_and_the_preprint_check(self):
        rec, work = self.run_turn()
        by = lambda actor: [e for e in work if e["actor"] == actor]
        status = by("code:status")
        self.assertEqual(sum(e["input"].get("query", "").startswith(SWEEP) for e in status), 2)
        self.assertTrue(any(e["name"] == "search_papers" and e["input"]["query"].startswith("Spaced retrieval")
                            for e in status))                              # P1's preprint check ran
        checks = {e.payload.paper_id: e.payload.result for e in log_entries(rec) if e.kind == "status_check"}
        self.assertEqual(checks["P1"], "superseded")
        self.assertLessEqual(len(work), 36)
        left = [e.payload for e in log_entries(rec) if e.kind == "decision" and e.payload.reason == "budget_exhausted"]
        self.assertTrue(left)                                              # the queue was longer than the room
        self.assertFalse([e for e in status if e["name"] == "get_citations"])   # per-paper checks gave way

    def test_without_the_floor_records_take_those_calls(self):
        with mock.patch.object(Pipeline, "status_floor", lambda self, *a: 0):
            rec, work = self.run_turn()
        checks = {e.payload.paper_id: e.payload.result for e in log_entries(rec) if e.kind == "status_check"}
        self.assertNotEqual(checks.get("P1"), "superseded")                # the preprint check was starved


class TestFitMirrorsTheFloor(unittest.TestCase):
    def test_fit_floor(self):
        fit = bf.Fit(Path("cases/_toy"), load_budget(), load_budget()["split"])
        fit.new_topics = ["retrieval practice", "quizzing"]
        fit.seen = {"P": {"level": "snippet", "venue": "arXiv preprint"}, "X": {"level": "snippet", "venue": "J"}}
        self.assertEqual(fit.status_floor(["P", "X"]), 3)                  # 2 sweeps + 1 title search
        fit.preprint_checked.add("P")
        self.assertEqual(fit.status_floor(["P", "X"]), 2)
        fit.sweeps_run.add(SWEEP + "quizzing")
        self.assertEqual(fit.status_floor(["P", "X"]), 1)


def queue_screen(req):
    """Screen fixture: the E papers are a unanimous unsure; Z is a split (B unsure), so it heads resolve's queue."""
    p = json.loads(req["messages"][0]["content"].split("INPUT:\n", 1)[1])
    out = FIXTURES["screen"](req)
    for d in out["decisions"]:
        if d["paper_id"].startswith("E") or (d["paper_id"] == "Z" and p["screener"] == "B"):
            d.update(verdict="unsure", criterion_id=None)
    return out


class TestQueuedPreprint(unittest.TestCase):
    """A preprint-like paper in resolve's queue (Z, SSRN) adds its preprint check to the floor only once resolve
    opens it, and is opened only if its check still fits after it. The fake planner runs 3 searches and nothing
    is included before resolve, so nothing is chased: with reserve 1, cap 8 leaves 4 calls after the searches
    and cap 10 leaves 6; the floor starts at the 2 sweep queries."""

    @staticmethod
    def corpus(d):
        papers = [_rec("Z", "Retrieval practice quizzes in undergraduate STEM exam performance: working paper",
                       "SSRN Electronic Journal", "Retrieval practice quizzes and undergraduate STEM exam performance.")]
        papers += [_rec(f"E{k:02d}", f"Retrieval practice and exam scores in course {k}", "Teaching Journal",
                        f"Retrieval practice quizzes and exam scores in undergraduate course number {k}.")
                   for k in range(10)]
        path = d / "papers.jsonl"
        path.write_text("\n".join(json.dumps(x) for x in papers) + "\n")
        return path

    def run_turn(self, cap):
        budget = copy.deepcopy(load_budget())
        budget["cap"], budget["reserve"] = cap, 1
        agent, rec = agent_on(corpus=self.corpus, budget=budget, fixtures={"screen": queue_screen}, cap=cap, reserve=1)
        agent.respond(TASK, turn=1)
        log = log_entries(rec)
        calls = [(e.actor, e.payload.name, e.payload.input) for e in log if e.kind == "tool_call"]
        opened = [i["id"] for a, n, i in calls if a == "code:resolve"]
        left = [e.payload.paper_id for e in log if e.kind == "decision" and e.payload.reason == "budget_exhausted"]
        return calls, opened, left

    def test_a_queued_preprint_reserves_nothing_until_opened(self):
        calls, opened, left = self.run_turn(cap=8)
        self.assertEqual([a for a, n, i in calls if a == "code:retrieve"], ["code:retrieve"] * 3)
        self.assertIn("Z", left)                    # 4 calls: Z (1) plus its check (2) would leave the sweep 1 of 2
        self.assertEqual(opened, ["E00", "E01"])    # reserved up front (3 for Z), nothing would have been opened
        sweeps = [i for a, n, i in calls if a == "code:status" and i.get("query", "").startswith(SWEEP)]
        self.assertEqual(len(sweeps), 2)

    def test_an_opened_preprint_keeps_its_check(self):
        calls, opened, left = self.run_turn(cap=10)
        self.assertEqual(opened[0], "Z")            # 6 calls: Z and its check fit, then one more record
        self.assertEqual(opened, ["Z", "E00"])
        status = [(n, i) for a, n, i in calls if a == "code:status"]
        self.assertTrue(any(n == "search_papers" and i["query"].startswith("Retrieval practice quizzes in")
                            for n, i in status))    # Z's preprint check ran
        self.assertEqual(sum(i.get("query", "").startswith(SWEEP) for n, i in status), 2)

    def test_preprint_calls(self):
        pl = make_agent()[0].pipeline
        s = {"status": {}, "preprint_checked": [], "preprint_pending": {}}
        papers = {"Z": paper(preprint=True), "F": paper("full", True), "X": paper()}
        self.assertEqual([pl.preprint_calls(s, p, papers) for p in ("Z", "F", "X")], [3, 2, 0])
        self.assertEqual(pl.preprint_calls(s, "Z", papers, opened=True), 2)


class TestOwnIdsAreNotPapers(unittest.TestCase):
    """answer_from_log's stray-id check: criterion, category, section and query ids (C10, C12, K3, S4, Q11)
    aren't papers; an unknown paper-like id still is."""

    QUESTION = "Please list the exclusions and why."

    def ask(self, text):
        agent, rec = make_agent(fixtures={"answer_from_log": {"text": text}})
        agent.respond(TASK, turn=1)
        answer = agent.respond(self.QUESTION, turn=2)
        calls = [c for c in agent.llm.calls if c["node"] == "answer_from_log"]
        return answer, calls, rec

    def test_our_own_ids_pass(self):
        text = "Two papers were excluded under C10 and C12 (category K3); they aren't in section S4 or query Q11."
        answer, calls, rec = self.ask(text)
        self.assertEqual(len(calls), 1)                                        # no retry
        self.assertIn(text, answer)
        self.assertFalse([e for e in events(rec, "llm_fallback") if e["node"] == "answer_from_log"])

    def test_an_unknown_paper_id_is_still_stray(self):
        answer, calls, rec = self.ask("One paper, X99, was excluded under C10.")
        self.assertEqual(len(calls), 2)
        self.assertIn("names papers with no log entry: ['X99']", calls[1]["messages"][-1]["content"])


if __name__ == "__main__":
    unittest.main()
