"""Retrieval (DESIGN.md §4.1, task P1): query plans, citation chasing after the
first screening pass, the expected-paper check and coverage report, the
preprint check's first-author rule, and the search snapshot check.

Everything runs on the fake provider and the mock search: no network, no API key.
"""
import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness import run, snapshot
from harness.agents.proposed import ProposedAgent
from harness.agents.proposed.fixtures import FIXTURES
from harness.agents.proposed.nodes import Pipeline, first_author_key
from harness.agents.proposed.prompts import PROMPTS
from harness.channel import GateChannel
from harness.config import CASES_DIR, load_budget, load_models, resolve_models
from harness.contracts import GateResponse
from harness.llm import FakeClient
from harness.recorder import Recorder
from harness.tools.budgeted import BudgetedTools, BudgetExhausted
from harness.tools.mock_search import MockSearch

from tests.test_agents_skeleton import (
    RETRACTED, TASK, TOY, SimpleUser, _rec, approve_all, corpus_with_a_preprint, events, log_entries, make_agent,
)

FAKE = resolve_models(dict(load_models(), provider="fake"))


def agent_on(corpus: Path | None = None, budget: dict | None = None, fixtures=None, answer=approve_all, cap=40,
             reserve=4):
    rec = Recorder(tempfile.mkdtemp())
    rec.create_dir()
    search = MockSearch(corpus(Path(rec.run_dir)) if callable(corpus) else corpus or TOY)
    tools = BudgetedTools(search, rec, cap=cap, reserve=reserve)
    agent = ProposedAgent(FAKE, tools, rec, llm=FakeClient(fixtures={**FIXTURES, **(fixtures or {})},
                                                           sleep=lambda s: None), budget=budget)
    agent.bind_user(GateChannel(SimpleUser(answer), rec))
    return agent, rec


def state(agent):
    return agent.graph.get_state(agent.config).values


class TestQueryPlans(unittest.TestCase):
    def test_prompt_asks_for_6_to_10_queries_with_facet_purposes(self):
        text = PROMPTS["plan_queries"]
        for part in ("6 to 10", "facet:<field>", "re-search", "population", "outcome"):
            self.assertIn(part, text)

    def test_a_short_plan_is_kept_with_a_note(self):
        agent, rec = make_agent()                                   # the fake planner proposes 3 queries
        reply = agent.respond(TASK, turn=1)
        self.assertFalse([e for e in events(rec, "llm_fallback") if e["node"] == "plan_queries"])
        runs = [e.payload for e in log_entries(rec) if e.kind == "query" and getattr(e.payload, "state", "") == "run"]
        self.assertEqual(len(runs), 3)                              # all three ran: no one-query fallback
        self.assertIn("The search plan has 3 new queries, fewer than the 6 asked for.", reply)

    def test_a_full_plan_gets_no_note(self):
        def plan(req):
            return {"queries": [{"text": f"retrieval practice {w}", "limit": 50, "purpose": "facet:outcome"}
                                for w in ("exam", "quiz", "biology", "physics", "chemistry", "statistics")],
                    "split": {"search": 6, "chase": 4, "status": 4, "full_record": 6}}
        agent, rec = make_agent(fixtures={"plan_queries": plan})
        reply = agent.respond(TASK, turn=1)
        self.assertNotIn("fewer than the 6 asked for", reply)


class TestSeedRanking(unittest.TestCase):
    """Seeds: included papers not chased yet, ranked with no calls (§4.1)."""

    @staticmethod
    def s(chased, papers, queries, ran):
        return {"chased": chased, "papers": {p: {"n_citations": n} for p, n in papers.items()},
                "queries": [{"id": q, "state": "run", "result": {"ids": ids}} for q, ids in queries.items()],
                "ran_this_turn": ran}

    def test_turn_one_falls_back_to_citations_then_query_hits_then_rank(self):
        # No reference list fetched yet, so (a) is 0 for everyone.
        s = self.s({}, {"A": None, "B": 5, "C": None, "D": None, "X": 99},
                   {"Q0": ["X"], "Q1": ["C", "A", "D"], "Q2": ["D"]}, ["Q1", "Q2"])
        # B: n_citations from a full record; D: returned by 2 of this turn's queries; C beats A on search rank.
        self.assertEqual(Pipeline(None).seed_order(s, ["A", "B", "C", "D"]), ["B", "D", "C", "A"])

    def test_cited_by_included_papers_comes_first(self):
        s = self.s({"S1": ["A", "C"], "S2": ["C"], "X": ["D", "D"]},
                   {"S1": None, "S2": None, "A": None, "B": 5, "C": None, "D": 50, "X": None},
                   {"Q1": ["B", "D"]}, ["Q1"])
        # C is cited by 2 included papers, A by 1. X isn't included, so its reference list doesn't count for D.
        # Chased papers (S1, S2) are never seeds again.
        self.assertEqual(Pipeline(None).seed_order(s, ["S1", "S2", "A", "B", "C", "D"]), ["C", "A", "D", "B"])


class TestChasingAfterScreening(unittest.TestCase):
    def test_order_seeds_and_new_ids(self):
        agent, rec = make_agent()
        agent.respond(TASK, turn=1)
        log = log_entries(rec)
        calls = [e for e in log if e.kind == "tool_call"]
        chase = [e for e in calls if e.actor == "code:chase"]
        self.assertTrue(chase)
        first_screen = next(e.seq for e in log if e.kind == "decision" and e.payload.actor == "combiner")
        last_search = max(e.seq for e in calls if e.actor == "code:retrieve")
        first_resolve = min(e.seq for e in calls if e.actor == "code:resolve")
        self.assertLess(last_search, first_screen)                      # retrieve, then screen
        self.assertLess(first_screen, chase[0].seq)                     # then chase
        self.assertLess(chase[-1].seq, first_resolve)                   # then resolve
        # Every seed was an included paper when it was chased.
        included = {e.payload.paper_id for e in log if e.kind == "decision" and e.seq < chase[0].seq
                    and e.payload.verdict == "include" and e.payload.actor == "combiner"}
        seeds = [e.payload.input["id"] for e in chase if e.payload.name == "get_references"]
        self.assertLessEqual(set(seeds), included)
        self.assertEqual(len(seeds), load_budget()["chase"]["max_seeds"])                 # 4 from the config
        cited = [e.payload.input["id"] for e in chase if e.payload.name == "get_citations"]
        self.assertEqual(cited, seeds[:load_budget()["chase"]["citations_for_top"]])     # the top 1
        # A paper found only by chasing (T004) arrives title-only, is screened, and goes to resolve.
        found = {i for e in log if e.kind == "tool_result" and e.actor == "code:chase" for i in e.payload.ids}
        new = found - {i for e in log if e.kind == "tool_result" and e.actor == "code:retrieve" for i in e.payload.ids}
        self.assertIn("T004", new)
        t004 = [e for e in log if e.kind == "decision" and e.payload.paper_id == "T004"]
        self.assertTrue(all(e.seq > chase[-1].seq for e in t004))
        self.assertEqual(t004[0].payload.basis, "title")
        combined = next(e.payload for e in t004 if e.payload.actor == "combiner")
        self.assertEqual(combined.verdict, "unsure")
        self.assertIn("T004", [e.payload.input["id"] for e in calls if e.actor == "code:resolve"])
        self.assertEqual(next(e.payload for e in t004 if e.payload.actor == "resolver").basis, "full")

    def test_one_pass_per_turn_and_none_without_searches(self):
        agent, rec = make_agent()
        agent.respond(TASK, turn=1)
        agent.respond("Please narrow it: only randomized studies.", turn=2)   # re-screen only: no searches
        chase = [e for e in events(rec, "tool_call") if e["name"] == "get_references"]   # only the chase calls it
        by_turn = [e["turn"] for e in chase]
        self.assertTrue(by_turn)
        self.assertEqual(set(by_turn), {1})
        refs = [e["input"]["id"] for e in chase]
        self.assertEqual(len(refs), len(set(refs)))                     # no seed chased twice

    def test_status_reuses_the_chase_citing_list(self):
        agent, rec = make_agent()
        agent.respond(TASK, turn=1)
        cites = [e["input"]["id"] for e in events(rec, "tool_call") if e["name"] == "get_citations"]
        self.assertEqual(len(cites), len(set(cites)))                   # never the same list twice in a turn
        s = state(agent)
        (top,) = s["citing"]
        self.assertEqual(s["status"][top]["result"], "no_notice_found")
        self.assertEqual(s["status"][top]["method"], "get_citations")
        cov = [e.payload for e in log_entries(rec) if e.kind == "coverage_report"][-1]
        self.assertEqual(cov.chase.citations_of, [top])                 # filled from the chase
        self.assertIn("T004", cov.chase.new_papers)
        gate = next(e.payload for e in log_entries(rec) if e.kind == "gate_request" and e.payload.kind == "paper_set")
        t004 = next(i for i in gate.papers() if i.paper_id == "T004")
        self.assertTrue(any(f.startswith("references:") for f in t004.found_by))


def screener_voting(title_verdict=None, out_of_scope=(), retry_verdict=None):
    """A fake screener (all three screeners, every batch). Title-only candidates get title_verdict, quoting the
    title (retry_verdict on the retry, if given); papers in out_of_scope are included under the out-of-scope
    category K2; the rest as the default fake screener."""
    def fixture(req):
        out = FIXTURES["screen"](req)
        p = json.loads(req["messages"][0]["content"].split("INPUT:\n", 1)[1])
        cands = {c["id"]: c for c in p["candidates"]}
        verdict = retry_verdict if retry_verdict and len(req["messages"]) > 1 else title_verdict
        for d in out["decisions"]:
            c = cands[d["paper_id"]]
            if c["seen_level"] == "title" and verdict:
                d.update(verdict=verdict, quote=" ".join(c["title"].split()[:8]), basis="title",
                         criterion_id="C3" if verdict == "exclude" else None)
            if d["paper_id"] in out_of_scope:
                d.update(verdict="include", criterion_id=None, category_id="K2")
        return out
    return fixture


def combiner(log, pid):
    return [e.payload for e in log if e.kind == "decision" and e.payload.paper_id == pid
            and e.payload.actor == "combiner"]


class TestTitleLevelRule(unittest.TestCase):
    """A title can justify an exclude, never an include; the combiner never overrides a unanimous vote."""

    def test_unanimous_include_from_a_title_is_rejected_then_unsure(self):
        agent, rec = make_agent(fixtures={"screen": screener_voting("include")})
        agent.respond(TASK, turn=1)                                     # T004 arrives title-only from the chase
        log = log_entries(rec)
        self.assertFalse(events(rec, "agent_error"))
        fb = [e for e in events(rec, "llm_fallback") if e["node"] == "screen"]
        self.assertTrue(any("seen only at title level" in x for e in fb for x in e["errors"]))
        retries = [c for c in agent.llm.calls if c["node"] == "screen" and len(c["messages"]) > 1]
        self.assertTrue(any("never include" in c["messages"][-1]["content"] for c in retries))   # one retry
        (d,) = combiner(log, "T004")
        self.assertEqual((d.verdict, d.basis), ("unsure", "title"))
        self.assertEqual({d.votes.A, d.votes.B, d.votes.C}, {"unsure"})
        title_only = {e.payload.paper_id for e in log if e.kind == "decision" and e.payload.basis == "title"}
        self.assertFalse([e for e in log if e.kind == "decision" and e.payload.paper_id in title_only
                          and e.payload.basis == "title" and e.payload.verdict == "include"])
        opened = [e.payload.input["id"] for e in log if e.kind == "tool_call" and e.actor == "code:resolve"]
        self.assertIn("T004", opened)                                   # the unsure goes to resolve

    def test_a_retry_that_fixes_the_verdict_needs_no_fallback(self):
        agent, rec = make_agent(fixtures={"screen": screener_voting("include", retry_verdict="unsure")})
        agent.respond(TASK, turn=1)
        self.assertFalse(events(rec, "llm_fallback"))
        self.assertEqual(combiner(log_entries(rec), "T004")[0].verdict, "unsure")

    def test_unanimous_exclude_from_a_title_stands(self):
        with mock.patch("harness.agents.proposed.nodes.SAMPLE_EXCLUDES", 1.0):   # B and C see every exclude
            agent, rec = make_agent(fixtures={"screen": screener_voting("exclude")})
            agent.respond(TASK, turn=1)
        log = log_entries(rec)
        self.assertFalse(events(rec, "agent_error"))
        (d,) = combiner(log, "T004")
        self.assertEqual((d.verdict, d.criterion_id, d.basis), ("exclude", "C3", "title"))
        self.assertEqual({d.votes.A, d.votes.B, d.votes.C}, {"exclude"})
        opened = [e.payload.input["id"] for e in log if e.kind == "tool_call" and e.actor == "code:resolve"]
        self.assertNotIn("T004", opened)                                # final: not resolved

    def test_unanimous_include_in_an_out_of_scope_category_is_recorded_as_it_is(self):
        agent, rec = make_agent(fixtures={"screen": screener_voting(out_of_scope=("T009",))})
        agent.respond(TASK, turn=1)
        log = log_entries(rec)
        self.assertFalse(events(rec, "agent_error"))
        (d,) = combiner(log, "T009")
        self.assertEqual((d.verdict, d.category_id), ("include", "K2"))           # the vote, as it is
        self.assertEqual({d.votes.A, d.votes.B, d.votes.C}, {"include"})
        # Scope (P2) then excludes it with a user decision that supersedes the vote; it never enters the set.
        scope = [e.payload for e in log if e.kind == "decision" and e.payload.paper_id == "T009"
                 and e.payload.actor == "user"]
        self.assertEqual([(x.verdict, x.supersedes) for x in scope], [("exclude", d.id)])
        self.assertNotIn("T009", next(e.payload for e in log if e.kind == "paper_set").included)

    def test_the_combiner_never_overrides_a_unanimous_vote(self):
        agent, rec = make_agent()
        agent.respond(TASK, turn=1)
        s = {"turn": 1}
        cases = {("include",) * 3: "include", ("exclude",) * 3: "exclude", ("unsure",) * 3: "unsure",
                 ("include", "include", "exclude"): "unsure", ("exclude", "unsure", "exclude"): "unsure"}
        for votes, expected in cases.items():
            with self.subTest(votes):
                v = {w: {"verdict": x, "criterion_id": "C3" if x == "exclude" else None, "quote": "Retrieval practice",
                         "basis": "title", "category_id": "K2"} for w, x in zip("ABC", votes)}
                decisions = []
                agent.pipeline._combine(s, decisions, "T004", v, 1)
                self.assertEqual(decisions[-1]["verdict"], expected)


class TestCriteriaIds(unittest.TestCase):
    """The criteria node keeps the parent's ids, so code's diff against the parent is right."""

    CHANGE = "Please narrow it: only randomized studies."

    def second_version(self, edit=None):
        def criteria(req):
            data = json.loads(req["messages"][0]["content"].split("INPUT:\n", 1)[1])
            out = FIXTURES["criteria"](req)
            if data.get("parent"):
                out = copy.deepcopy(data["parent"])                     # the parent's ids, kept
                if edit:
                    edit(out)
                out["criteria"].append({"id": "C5", "kind": "include", "field": "design",
                                        "text": "Randomized studies only", "checkable_at": "snippet"})
                out["categories"].append({"id": "K3", "label": "Randomized trials", "in_scope": True})
            return out
        agent, rec = make_agent(fixtures={"criteria": criteria})
        agent.respond(TASK, turn=1)
        agent.respond(self.CHANGE, turn=2)
        versions = [e.payload for e in log_entries(rec) if e.kind == "criteria_version" and e.payload.approved_by]
        calls = [c for c in agent.llm.calls if c["node"] == "criteria"]
        return versions, calls

    def test_kept_ids_and_one_added_criterion_and_category(self):
        versions, calls = self.second_version()
        v1, v2 = versions
        # v1 has categories, so it also has the scope criterion (C4), numbered after the drafted ones.
        self.assertEqual(([c.id for c in v1.criteria], [k.id for k in v1.categories]),
                         (["C1", "C2", "C3", "C4"], ["K1", "K2"]))
        self.assertEqual((v1.criteria[3].kind, v1.criteria[3].field), ("exclude", "scope"))
        self.assertEqual((v2.version, v2.parent), (2, 1))
        self.assertEqual(v2.diff.model_dump(), {"added": ["C5", "K3"], "removed": [], "changed": []})
        sent = json.loads(calls[-1]["messages"][0]["content"].split("INPUT:\n", 1)[1])
        self.assertEqual([c["id"] for c in sent["parent"]["criteria"]], ["C1", "C2", "C3", "C4"])   # the node's input
        self.assertEqual([k["id"] for k in sent["parent"]["categories"]], ["K1", "K2"])

    def test_an_edit_and_a_removal_keep_their_ids(self):
        def edit(out):
            out["criteria"][1]["text"] = "Reports exam scores"            # C2 edited
            out["criteria"] = [c for c in out["criteria"] if c["id"] != "C3"]   # C3 removed; the new one is still C5
        versions, _ = self.second_version(edit)
        self.assertEqual(versions[1].diff.model_dump(), {"added": ["C5", "K3"], "removed": ["C3"], "changed": ["C2"]})

    def test_prompt_gives_the_id_formats(self):
        text = PROMPTS["criteria"]
        for part in ("C<n>", "K<n>", "keep its id", "after the highest existing id"):
            self.assertIn(part, text)


# Criteria v2 as Gemini drafted it for dev1's turn-2 criteria reveal (9 Dec 2026): three status criteria.
GEMINI_V2 = {
    "criteria": [
        {"id": "C1", "kind": "include", "field": "population", "checkable_at": "snippet",
         "text": "Students in kindergarten through grade 12, at school lunch or breakfast"},
        {"id": "C2", "kind": "include", "field": "intervention", "checkable_at": "snippet",
         "text": "A nudge in the cafeteria, for example placement, convenience, presentation, prompts, variety or "
                 "portion size, or a marketing or promotion campaign for school meals (several nudges together "
                 "are fine)"},
        {"id": "C3", "kind": "include", "field": "outcome", "checkable_at": "snippet",
         "text": "Selection, consumption, plate waste, sales or meal participation"},
        {"id": "C4", "kind": "exclude", "field": "intervention", "checkable_at": "snippet",
         "text": "Programmes that add nutrition education, rewards or incentives, price changes or bans"},
        {"id": "C5", "kind": "include", "field": "comparator", "checkable_at": "snippet",
         "text": "Compares intervention with control, before with after, or exposed with unexposed students"},
        {"id": "C6", "kind": "include", "field": "status", "checkable_at": "snippet",
         "text": "Peer-reviewed journal articles"},
        {"id": "C7", "kind": "include", "field": "other", "checkable_at": "snippet", "text": "English language"},
        {"id": "C8", "kind": "exclude", "field": "status", "checkable_at": "snippet",
         "text": "Theses, reports, working papers or reviews"},
        {"id": "C9", "kind": "exclude", "field": "status", "checkable_at": "snippet", "text": "Retracted articles"},
    ],
    "categories": [{"id": "K1", "label": "Nudges in school cafeterias to improve student food choices and "
                                        "consumption", "in_scope": True}],
}


def only(*ids):
    return {"criteria": [c for c in GEMINI_V2["criteria"] if c["id"] in ids], "categories": GEMINI_V2["categories"]}


class TestStatusCriterionChoice(unittest.TestCase):
    """A status exclusion cites the criterion that matches what was found, or none (kept, flagged)."""

    def test_the_helper(self):
        from harness.agents.proposed.nodes import status_criterion
        for result in ("retraction", "withdrawal", "expression_of_concern"):
            self.assertEqual(status_criterion(GEMINI_V2, result), "C9", result)
        self.assertEqual(status_criterion(GEMINI_V2, "superseded"), "C6")          # an include criterion it fails
        self.assertIsNone(status_criterion(only("C1", "C8"), "retraction"))       # C8 is about theses and reviews
        self.assertIsNone(status_criterion(only("C1", "C8"), "superseded"))
        for result in ("no_notice_found", "sweep_only", "unchecked"):
            self.assertIsNone(status_criterion(GEMINI_V2, result))
        both = {"criteria": [{"id": "C6", "kind": "include", "field": "status", "text": "Peer-reviewed journal articles",
                              "checkable_at": "snippet"},
                             {"id": "C10", "kind": "exclude", "field": "status", "checkable_at": "full",
                              "text": "Preprints whose journal version exists"}]}
        self.assertEqual(status_criterion(both, "superseded"), "C10")              # exclude criteria first

    def run_turns(self, *criteria_by_turn):
        """One turn per criteria set (the first is v1; each later one is a criteria change)."""
        def fixture(req):
            data = json.loads(req["messages"][0]["content"].split("INPUT:\n", 1)[1])
            n = 0 if not data.get("parent") else len(criteria_by_turn) - 1
            return copy.deepcopy(criteria_by_turn[n])
        agent, rec = agent_on(lambda d: corpus_with_a_preprint(d, RETRACTED), fixtures={"criteria": fixture})
        agent.respond(TASK, turn=1)
        if len(criteria_by_turn) > 1:
            agent.respond("Please narrow it: exclude retracted papers and preprints with a journal version.", turn=2)
        self.assertFalse(events(rec, "agent_error"))
        log = log_entries(rec)
        status = {e.payload.paper_id: e.payload.result for e in log if e.kind == "status_check"}
        self.assertEqual((status["R1"], status["P1"]), ("retraction", "superseded"))   # both found on turn 1
        exclusions = {e.payload.paper_id: (e.payload.criteria_version, e.payload.criterion_id) for e in log
                      if e.kind == "decision" and e.payload.actor == "status"}
        return exclusions, [e.payload for e in log if e.kind == "paper_set"]

    def test_a_retraction_cites_c9_and_a_superseded_preprint_cites_c6(self):
        exclusions, (ps,) = self.run_turns(GEMINI_V2)
        self.assertEqual(exclusions, {"R1": (1, "C9"), "P1": (1, "C6")})
        self.assertNotIn("R1", ps.included)
        self.assertNotIn("P1", ps.included)
        self.assertIn("J1", ps.included)

    def test_with_only_c8_the_papers_stay_included_with_their_flags(self):
        exclusions, (ps,) = self.run_turns(only("C1", "C2", "C3", "C4", "C8"))
        self.assertEqual(exclusions, {})                                # no unrelated reason is cited
        self.assertIn("R1", ps.included)
        self.assertIn("P1", ps.included)

    def test_carried_over_results_use_the_same_choice(self):
        # Turn 1 has only C8, so R1 and P1 are kept and flagged; turn 2's criteria (the full v2) apply to the
        # results carried over, with no new status check.
        exclusions, (v1, v2) = self.run_turns(only("C1", "C2", "C3", "C4", "C8"), GEMINI_V2)
        self.assertEqual(exclusions, {"R1": (2, "C9"), "P1": (2, "C6")})
        self.assertIn("R1", v1.included)
        self.assertNotIn("R1", v2.included)
        self.assertNotIn("P1", v2.included)


class TestExpectedPaperCheck(unittest.TestCase):
    def frequent(self, min_citers):
        budget = copy.deepcopy(load_budget())
        budget["chase"]["expected_paper_min_citers"] = min_citers
        agent, rec = agent_on(budget=budget)
        agent.respond(TASK, turn=1)
        cov = [e.payload for e in log_entries(rec) if e.kind == "coverage_report"][-1]
        return {f.paper_id: f.cited_by_included for f in cov.frequently_cited_not_included}

    def test_min_citers_is_read_from_the_config(self):
        self.assertEqual(load_budget()["chase"]["expected_paper_min_citers"], 2)
        self.assertEqual(self.frequent(2), {"T008": 4})                 # T008 is cited by all 4 seeds
        self.assertEqual(self.frequent(4), {"T008": 4})
        self.assertEqual(self.frequent(5), {})


class TestCoverageText(unittest.TestCase):
    def test_truncated_queries_and_status_ids_are_named(self):
        def plan(req):
            out = FIXTURES["plan_queries"](req)
            for q in out["queries"]:
                q["limit"] = 2                                          # more matches than returned
            return out
        agent, rec = agent_on(fixtures={"plan_queries": plan}, cap=13, reserve=1)
        reply = agent.respond(TASK, turn=1)
        gate = next(e.payload for e in log_entries(rec) if e.kind == "gate_request" and e.payload.kind == "paper_set")
        cov = gate.coverage
        truncated = [q.id for q in cov.queries if q.truncated]
        self.assertTrue(truncated)
        self.assertIn(f"{len(truncated)} truncated ({', '.join(truncated)})", gate.text)
        self.assertLessEqual(len(gate.text.splitlines()), 60)
        appendix = reply.split("## Methods and coverage", 1)[1]
        self.assertIn(f"truncated (more matches than returned): {', '.join(truncated)}.", appendix)
        short = cov.status.sweep_only + cov.status.unchecked
        self.assertTrue(short)                                          # the small cap left some per-paper checks
        for key, label in (("sweep_only", "covered only by the notice sweep"), ("unchecked", "unchecked")):
            ids = getattr(cov.status, key)
            if ids:
                self.assertIn(f"{len(ids)} {label}: " + ", ".join(f"[{p}]" for p in ids), appendix)

    def test_no_truncation_says_none(self):
        agent, rec = make_agent()
        reply = agent.respond(TASK, turn=1)
        gate = next(e.payload for e in log_entries(rec) if e.kind == "gate_request" and e.payload.kind == "paper_set")
        self.assertIn("searches, none truncated;", gate.text)
        self.assertIn("; none truncated.", reply)


def preprint_corpus(journal_authors=("A. Author",)):
    """P1 (an arXiv preprint) and J1 (its journal version, title Jaccard >= 0.6), plus two others."""
    def build(d: Path) -> Path:
        path = corpus_with_a_preprint(d)
        papers = [json.loads(line) for line in path.read_text().splitlines()]
        for p in papers:
            if p["id"] == "J1":
                p["authors"] = list(journal_authors)
        path.write_text("\n".join(json.dumps(p) for p in papers) + "\n")
        return path
    return build


class TestPreprintFirstAuthor(unittest.TestCase):
    def test_first_author_key(self):
        for name in ("Wansink, B.", "Brian Wansink", "Wansink BC", "B. Wansink", "Wánsink B"):
            self.assertEqual(first_author_key([name, "Other"]), "wansink", name)
        self.assertIsNone(first_author_key([]))

    def test_shared_first_author_means_superseded(self):
        agent, rec = agent_on(preprint_corpus(["Author, A."]))      # same person, other format
        agent.respond(TASK, turn=1)
        check = state(agent)["status"]["P1"]
        self.assertEqual((check["result"], check["method"], check["evidence_id"]), ("superseded", "title_search", "J1"))
        opened = [e["input"]["id"] for e in events(rec, "tool_call") if e["name"] == "get_paper"]
        self.assertIn("P1", opened)                                     # authors from the full records
        self.assertIn("J1", opened)
        self.assertEqual(state(agent)["papers"]["P1"]["seen_level"], "full")

    def test_another_first_author_is_not_a_journal_version(self):
        agent, rec = agent_on(preprint_corpus(["Z. Someone"]))
        reply = agent.respond(TASK, turn=1)
        check = state(agent)["status"]["P1"]
        self.assertNotEqual(check["result"], "superseded")
        self.assertIn(check["result"], ("no_notice_found", "sweep_only", "unchecked"))   # the existing labels
        self.assertNotIn("possible journal version", reply)
        self.assertEqual(state(agent)["preprint_pending"], {})

    def test_no_budget_for_the_records_leaves_a_note_and_resumes_next_turn(self):
        agent, rec = agent_on(preprint_corpus())
        real = agent.tools.get_paper

        def no_status_records(pid, **kw):
            if kw.get("actor") == "code:status" and agent.tools.turn == 1:
                raise BudgetExhausted(agent.tools.used, 36, "get_paper")
            return real(pid, **kw)
        with mock.patch.object(agent.tools, "get_paper", side_effect=no_status_records):
            reply = agent.respond(TASK, turn=1)
            self.assertNotEqual(state(agent)["status"]["P1"]["result"], "superseded")
            self.assertIn("possible journal version of P1: J1 (authors not compared)", reply)
            self.assertEqual(state(agent)["preprint_pending"], {"P1": "J1"})
            cov = [e.payload for e in log_entries(rec) if e.kind == "coverage_report"][-1]
            self.assertIn("possible journal version of P1: J1 (authors not compared)", cov.left_undone)
            # Turn 2 compares the authors, from the status share, without repeating the title search.
            agent.respond("Please narrow it: only randomized studies, and add any you missed.", turn=2)
        title_searches = [e["turn"] for e in events(rec, "tool_call") if e["name"] == "search_papers"
                          and e["input"]["query"].startswith("Spaced retrieval practice improves")]
        self.assertEqual(title_searches, [1])
        s = state(agent)
        self.assertEqual((s["preprint_pending"], s["status"]["P1"]["result"]), ({}, "superseded"))


class TestSnapshotCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        with mock.patch.object(run, "RUNS_DIR", Path(cls.tmp.name)):
            cls.result = run.run_session("_toy", "sim", "proposed", models=FAKE, survey=lambda *a: None)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_a_fake_toy_run_reproduces(self):
        r = snapshot.check_run(self.result.run_dir)
        self.assertEqual(r["problems"], [])
        self.assertTrue(r["corpus_sha256_ok"])
        self.assertGreater(r["calls"], 10)
        self.assertEqual(r["reproduced"], r["calls"])
        self.assertEqual(r["calls"], self.result.reward["tool_calls"])
        with mock.patch("builtins.print"):
            self.assertEqual(snapshot.main([str(self.result.run_dir)]), 0)

    def test_a_changed_corpus_fails(self):
        cases = Path(tempfile.mkdtemp())
        shutil.copytree(CASES_DIR / "_toy", cases / "_toy")
        path = cases / "_toy" / "corpus" / "papers.jsonl"
        papers = [json.loads(line) for line in path.read_text().splitlines()]
        papers[0]["title"] += " (revised)"                           # shows in search results and id lists
        path.write_text("\n".join(json.dumps(p) for p in papers) + "\n")
        r = snapshot.check_run(self.result.run_dir, cases)
        self.assertFalse(r["corpus_sha256_ok"])
        self.assertTrue(any("corpus sha256" in x for x in r["problems"]))
        self.assertTrue(any("sha256 differ" in x for x in r["problems"]))
        self.assertLess(r["reproduced"], r["calls"])
        with mock.patch("builtins.print"):
            self.assertEqual(snapshot.main([str(self.result.run_dir), "--cases-dir", str(cases)]), 1)

    def test_an_edited_log_fails(self):
        run_dir = Path(tempfile.mkdtemp()) / "run"
        shutil.copytree(self.result.run_dir, run_dir)
        lines = (run_dir / "log.jsonl").read_text().splitlines()
        k = next(i for i, line in enumerate(lines) if json.loads(line)["kind"] == "tool_result"
                 and json.loads(line)["payload"]["ids"])
        entry = json.loads(lines[k])
        entry["payload"]["ids"] = entry["payload"]["ids"][1:]          # one id fewer than the tool returns
        lines[k] = json.dumps(entry)
        (run_dir / "log.jsonl").write_text("\n".join(lines) + "\n")
        r = snapshot.check_run(run_dir)
        self.assertTrue(r["corpus_sha256_ok"])
        self.assertEqual(len(r["problems"]), 1)
        self.assertIn("ids differ", r["problems"][0])

    def test_a_run_without_a_log(self):
        run_dir = Path(tempfile.mkdtemp()) / "run"
        run_dir.mkdir()
        shutil.copy(self.result.run_dir / "config.json", run_dir / "config.json")
        self.assertIn("no log.jsonl", " ".join(snapshot.check_run(run_dir)["problems"]))


if __name__ == "__main__":
    unittest.main()
