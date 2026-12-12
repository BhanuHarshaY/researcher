"""The proposed agent's LangGraph skeleton (DESIGN.md §2, §3.6, §4.5, §4.6).

Everything runs on the fake provider: no network, no API key.
"""
import io
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness import run
from harness.agents.proposed import ProposedAgent
from harness.agents.proposed.fixtures import FIXTURES
from harness.agents.proposed.log import RunLog
from harness.channel import GateChannel, SessionStopped, run_conversation
from harness.config import CASES_DIR, REPO_ROOT, load_models, resolve_models
from harness.contracts import Decision, GateResponse, LogEntry, chain_errors, gate_text_errors, log_errors
from harness.llm import FakeClient
from harness.recorder import Recorder
from harness.tools.budgeted import BudgetedTools, BudgetExhausted
from harness.tools.mock_search import MockSearch
from harness.users.human_user import HumanUser

PACKAGE = REPO_ROOT / "harness" / "agents" / "proposed"
TOY = CASES_DIR / "_toy" / "corpus" / "papers.jsonl"
FAKE = resolve_models(dict(load_models(), provider="fake"))
TASK = ("Systematic review: does retrieval practice improve exam performance in undergraduate STEM courses? "
        "Exclude reviews and meta-analyses.")
WHY = 'Why didn\'t you include "The testing effect in college classrooms: a meta-analysis"?'


def approve_all(gate):
    return GateResponse(gate_id=gate.gate_id, action="approve", responder="sim")


def make_agent(cap=40, reserve=4, fixtures=None, answer=approve_all):
    rec = Recorder(tempfile.mkdtemp())
    rec.create_dir()
    tools = BudgetedTools(MockSearch(TOY), rec, cap=cap, reserve=reserve)
    llm = FakeClient(fixtures={**FIXTURES, **(fixtures or {})}, sleep=lambda s: None)
    agent = ProposedAgent(FAKE, tools, rec, llm=llm)
    agent.bind_user(GateChannel(SimpleUser(answer), rec))
    return agent, rec


class SimpleUser:
    def __init__(self, answer):
        self.answer = answer

    def answer_gate(self, gate):
        return self.answer(gate)


def events(rec, kind):
    return [e for e in rec.events if e["type"] == kind]


def log_entries(rec):
    return [LogEntry.model_validate_json(l) for l in (Path(rec.run_dir) / "log.jsonl").read_text().splitlines()]


class TestToolBoundary(unittest.TestCase):
    """§3.6: the package reaches the corpus only through BudgetedTools."""

    def test_package_never_names_case_files(self):
        banned = ["cases/", "case.yaml", "papers.jsonl", "labels.json"]
        for path in PACKAGE.rglob("*.py"):
            text = path.read_text()
            for word in banned:
                self.assertNotIn(word, text, f"{path.name} mentions {word}")

    def test_agent_takes_budgeted_tools_only(self):
        rec = Recorder(tempfile.mkdtemp())
        with self.assertRaisesRegex(TypeError, "BudgetedTools"):
            ProposedAgent(FAKE, MockSearch(TOY), rec)

    def test_budgeted_tools_expose_no_records(self):
        tools = BudgetedTools(MockSearch(TOY), Recorder(tempfile.mkdtemp()))
        for attr in ("papers", "find_ids", "execute", "rank"):
            self.assertFalse(hasattr(tools, attr), attr)
        self.assertEqual([t["name"] for t in tools.tool_defs],
                         ["search_papers", "get_paper", "get_references", "get_citations"])


class TestBudgetedTools(unittest.TestCase):
    def test_cap_reserve_and_recording(self):
        rec = Recorder(tempfile.mkdtemp())
        tools = BudgetedTools(MockSearch(TOY), rec, cap=5, reserve=2)
        tools.start_turn(1)
        for _ in range(3):
            tools.search_papers("retrieval practice")
        with self.assertRaises(BudgetExhausted):                    # cap - reserve reached
            tools.get_paper("T001")
        tools.get_paper("T001", use_reserve=True)
        tools.get_paper("T002", use_reserve=True)
        with self.assertRaises(BudgetExhausted):                    # the cap itself is never raised
            tools.get_paper("T003", use_reserve=True)
        self.assertEqual((tools.used, rec.tool_calls), (5, 5))       # code calls count (OD2)
        self.assertEqual(len(events(rec, "tool_result")), 5)
        tools.start_turn(2)
        self.assertEqual(tools.available(), 3)


class TestFakeRun(unittest.TestCase):
    def run_session(self, mode, user_factory=None):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(run, "RUNS_DIR", Path(d)):
            result = run.run_session("_toy", mode, "proposed", models=FAKE, user_factory=user_factory,
                                     survey=lambda run_dir, config: None)
            files = {p.name for p in result.run_dir.iterdir()}
            traj = json.loads((result.run_dir / "trajectory.json").read_text())
            lines = (result.run_dir / "log.jsonl").read_text().splitlines()
        return result, files, traj, lines

    def check_common(self, result, files, traj, lines):
        self.assertTrue(result.ok)
        self.assertTrue({"trajectory.json", "reward.json", "config.json", "cost.json", "log.jsonl",
                         "checkpoints.sqlite"} <= files)
        entries = [LogEntry.model_validate_json(l) for l in lines]
        self.assertEqual((log_errors(entries), chain_errors(lines)), ([], []))
        types = [e["type"] for e in traj]
        self.assertNotIn("agent_error", types)
        self.assertNotIn("llm_fallback", types)
        self.assertTrue(all(e["text"].strip() for e in traj if e["type"] == "agent_message"))
        self.assertEqual(result.config["provider"], "fake")
        self.assertIn("proposed_prompts_sha256", result.config)
        self.assertEqual(result.cost["cost_usd"], 0.0)
        self.assertEqual(sum(e["type"] == "usage" and e["role"] == "agent" for e in traj),
                         sum(e["type"] == "usage" and e.get("role") == "agent" and e.get("provider") == "fake"
                             for e in traj))
        return entries

    def test_sim_mode(self):
        result, files, traj, lines = self.run_session("sim")
        entries = self.check_common(result, files, traj, lines)
        gates = [e["gate_id"] for e in traj if e["type"] == "gate_response"]
        self.assertEqual(gates, ["gplan-t1-r1", "gpaper_set-t1-r1"])
        self.assertEqual(result.reward["user_turns"], 2)               # gate answers aren't turns
        kinds = {e.kind for e in entries}
        self.assertTrue({"criteria_version", "query", "decision", "status_check", "coverage_report", "outline",
                         "paper_set", "claim", "gate_request", "gate_response", "tool_call", "agent_message"} <= kinds)
        for e in entries:
            if e.kind == "gate_request":
                self.assertEqual(gate_text_errors(e.payload), [])

    def test_terminal_human_mode(self):
        typed = "\n".join(["2", "C1", "Undergraduate students in STEM courses", "s", "1",
                           "2", "T009", "exclude", "C1", "5", "S1", "Retrieval practice studies", "s",
                           WHY, "", "/done", ""])

        def human(mode, case, tools, models, rec):
            return HumanUser(case["spec"], inp=io.StringIO(typed), out=io.StringIO())
        result, files, traj, lines = self.run_session("human", user_factory=human)
        entries = self.check_common(result, files, traj, lines)
        resp = [(e["gate_id"], e["action"], e["responder"]) for e in traj if e["type"] == "gate_response"]
        self.assertEqual(resp, [("gplan-t1-r1", "edit", "human"), ("gplan-t1-r2", "approve", "human"),
                                ("gpaper_set-t1-r1", "edit", "human")])
        approved = [e.payload for e in entries if e.kind == "criteria_version" and e.payload.approved_by]
        self.assertEqual(approved[0].criteria[0].text, "Undergraduate students in STEM courses")
        ps = next(e.payload for e in entries if e.kind == "paper_set")
        self.assertNotIn("T009", ps.included)
        outline = [e.payload for e in entries if e.kind == "outline" and e.payload.approved_by][-1]
        self.assertEqual((outline.source, outline.sections[0].title), ("gate", "Retrieval practice studies"))
        reply2 = next(e["text"] for e in traj if e["type"] == "agent_message" and e["turn"] == 2)
        self.assertIn("[T008]", reply2)
        self.assertIn("C3", reply2)                                       # the logged reason, with its basis


class TestBudgetExhaustion(unittest.TestCase):
    def test_forced_exhaustion_still_replies(self):
        agent, rec = make_agent(cap=2, reserve=1)                          # one call allowed
        reply = agent.respond(TASK, turn=1)
        self.assertTrue(reply.strip())
        self.assertIn("Not done this turn", reply)
        self.assertIn("tool budget for this turn ran out", reply)
        self.assertLessEqual(rec.tool_calls, 1)
        self.assertTrue(events(rec, "budget_exhausted"))
        self.assertFalse(events(rec, "agent_error"))
        decisions = [e.payload for e in log_entries(rec) if e.kind == "decision"]
        self.assertTrue(any(d.reason == "budget_exhausted" for d in decisions)
                        or not any(d.verdict == "unsure" for d in decisions))

    def test_unopened_records_get_budget_exhausted_decisions(self):
        # 3 searches + 2 reference lists fit; no call is left for full records
        agent, rec = make_agent(cap=6, reserve=1)
        agent.respond(TASK, turn=1)
        made = [e.payload for e in log_entries(rec) if e.kind == "decision" and e.payload.reason]
        for d in made:
            self.assertEqual((d.actor, d.verdict, d.reason, d.quote), ("combiner", "unsure", "budget_exhausted", None))

    def test_empty_llm_reply_gets_the_code_reply(self):
        agent, rec = make_agent(fixtures={"respond": {"text": ""}, "intake": {"intents": ["other"]}})
        agent.respond(TASK, turn=1)
        reply = agent.respond("Thanks.", turn=2)                           # route "other": no body, no notes
        self.assertTrue(reply.strip())

    def test_a_graph_failure_still_replies(self):
        agent, rec = make_agent()
        with mock.patch.object(agent.pipeline, "screen", side_effect=RuntimeError("boom")):
            agent.graph = None                                             # rebuild with the patched node
            reply = agent.respond(TASK, turn=1)
        self.assertTrue(reply.strip())
        self.assertIn("internal error", reply)
        self.assertTrue(events(rec, "agent_error"))


class TestInvalidOutputFallsBack(unittest.TestCase):
    def test_invalid_screener_reply(self):
        bad = {"batch_id": "t1-b01", "screener": "A", "decisions": [
            {"paper_id": "T001", "verdict": "include", "quote": "words that appear nowhere", "basis": "snippet",
             "category_id": "K1", "rationale": "x"}]}
        agent, rec = make_agent(fixtures={"screen": lambda req: bad if '"A"' in req["messages"][0]["content"]
                                          else FIXTURES["screen"](req)})
        reply = agent.respond(TASK, turn=1)
        self.assertTrue(reply.strip())
        self.assertFalse(events(rec, "agent_error"))
        fb = [e for e in events(rec, "llm_fallback") if e["node"] == "screen"]
        self.assertTrue(fb)
        a = [e.payload for e in log_entries(rec) if e.kind == "decision" and e.payload.actor == "screener:A"]
        self.assertTrue(all(d.verdict == "unsure" and d.basis == "title" for d in a))
        self.assertTrue(any(e.kind == "error" for e in log_entries(rec)))

    def test_unparseable_replies(self):
        for node in ("intake", "criteria", "plan_queries", "outline", "draft", "claim_check", "respond"):
            with self.subTest(node):
                agent, rec = make_agent(fixtures={node: "this is not JSON"})
                reply = agent.respond(TASK, turn=1)
                self.assertTrue(reply.strip())
                self.assertFalse(events(rec, "agent_error"))
                self.assertEqual([e["node"] for e in events(rec, "llm_fallback")], [node])
                calls = [c for c in agent.llm.calls if c["node"] == node]
                inputs = {c["messages"][0]["content"] for c in calls}
                self.assertEqual(len(calls), 2 * len(inputs))             # one retry per input, then fallback

    def test_every_call_is_recorded(self):
        agent, rec = make_agent(fixtures={"outline": "not JSON"})
        agent.respond(TASK, turn=1)
        self.assertEqual(len([e for e in events(rec, "usage") if e["role"] == "agent"]), len(agent.llm.calls))


class TestGateRounds(unittest.TestCase):
    def test_g1_criteria_edits_get_a_second_round_then_auto(self):
        def answer(gate):
            if gate.kind == "plan":
                return GateResponse(gate_id=gate.gate_id, action="edit", responder="sim", edits=[
                    {"op": "edit_criterion", "target": "C2", "value": {"text": f"Outcome edit r{gate.round}"}}])
            return approve_all(gate)
        agent, rec = make_agent(answer=answer)
        agent.respond(TASK, turn=1)
        self.assertEqual([e["gate_id"] for e in events(rec, "gate_request")],
                         ["gplan-t1-r1", "gplan-t1-r2", "gpaper_set-t1-r1"])
        self.assertEqual([e["gate_id"] for e in events(rec, "gate_auto_after_rounds")], ["gplan-t1-r2"])
        autos = [e for e in log_entries(rec) if e.kind == "gate_response" and e.payload.responder == "auto"]
        self.assertEqual([a.payload.note for a in autos], ["auto_after_rounds"])
        approved = [e.payload for e in log_entries(rec) if e.kind == "criteria_version" and e.payload.approved_by]
        self.assertEqual(approved[-1].criteria[1].text, "Outcome edit r2")

    def test_g2_expected_paper_gets_a_second_round(self):
        """A paper named at G2 is matched against the papers already seen (no search), shown in round 2."""
        def answer(gate):
            if gate.kind == "paper_set":
                return GateResponse(gate_id=gate.gate_id, action="edit", responder="sim", edits=[
                    {"op": "expect_paper", "value": {"title": "engineering statics testing effect"}},
                    {"op": "expect_paper", "value": {"title": f"A paper nobody has seen r{gate.round}"}}])
            return approve_all(gate)
        agent, rec = make_agent(answer=answer)
        reply = agent.respond(TASK, turn=1)
        requests = [e["gate"] for e in events(rec, "gate_request")]
        self.assertEqual([g["gate_id"] for g in requests], ["gplan-t1-r1", "gpaper_set-t1-r1", "gpaper_set-t1-r2"])
        queries = [e.payload for e in log_entries(rec) if e.kind == "query" and getattr(e.payload, "purpose", None)]
        self.assertNotIn("expected-paper", [q.purpose for q in queries])         # no new search for it
        calls = events(rec, "tool_call")
        g2 = next(k for k, e in enumerate(rec.events) if e["type"] == "gate_request" and e["gate"]["round"] == 1
                  and e["gate"]["kind"] == "paper_set")
        self.assertEqual([e for e in rec.events[g2:] if e["type"] == "tool_call"], [])  # no calls after G2
        self.assertTrue(calls)
        self.assertEqual(requests[1]["coverage"]["expected_papers"], [])
        self.assertEqual(requests[2]["coverage"]["expected_papers"], [
            {"named": "engineering statics testing effect", "paper_id": "T004", "verdict": "include"},
            {"named": "A paper nobody has seen r1", "paper_id": None, "verdict": "not_found"}])
        self.assertIn('Papers you named: "engineering statics testing effect": T004, include; '
                      '"A paper nobody has seen r1": not found among the papers seen.', requests[2]["text"])
        self.assertEqual(len(events(rec, "gate_auto_after_rounds")), 1)
        self.assertIn('Papers named at the last paper-set round (matched, not shown again): '
                      '"engineering statics testing effect": T004 (include); '
                      '"A paper nobody has seen r2": not found among the papers seen', reply)
        final = [e.payload for e in log_entries(rec) if e.kind == "coverage_report"][-1]
        self.assertEqual([x.named for x in final.expected_papers],
                         ["engineering statics testing effect", "A paper nobody has seen r1",
                          "A paper nobody has seen r2"])

    def test_no_new_work_edits_count_as_approval(self):
        def answer(gate):
            if gate.kind == "paper_set":
                return GateResponse(gate_id=gate.gate_id, action="edit", responder="sim", edits=[
                    {"op": "rename_section", "target": "S1", "value": {"title": "Renamed"}}])
            return GateResponse(gate_id=gate.gate_id, action="edit", responder="sim",
                                edits=[{"op": "remove_query", "target": "Q3"}])
        agent, rec = make_agent(answer=answer)
        agent.respond(TASK, turn=1)
        self.assertEqual([e["gate_id"] for e in events(rec, "gate_request")], ["gplan-t1-r1", "gpaper_set-t1-r1"])
        self.assertEqual([e["action"] for e in events(rec, "gate_response")], ["edit", "edit"])   # recorded as edits
        runs = [e.payload.id for e in log_entries(rec) if e.kind == "query" and getattr(e.payload, "state", "") == "run"]
        self.assertNotIn("Q3", runs)

    def test_gate_limit_per_turn(self):
        agent, rec = make_agent()
        from harness.agents.proposed.gates import MAX_GATES_PER_TURN
        gate = mock.Mock(gate_id="gplan-t1-r1")
        resp, why = agent.pipeline._gate_response({"gates_this_turn": MAX_GATES_PER_TURN}, gate, 1)
        self.assertEqual((resp.action, resp.responder, why), ("approve", "auto", "limit"))


class TestLogAndCheckpoints(unittest.TestCase):
    def test_why_and_dropped(self):
        log = RunLog(Path(tempfile.mkdtemp()) / "log.jsonl")
        def dec(i, pid, v, verdict, crit=None):
            return Decision(id=f"D{i}", paper_id=pid, criteria_version=v, actor="screener:A", verdict=verdict,
                            criterion_id=crit, quote="Retrieval practice", basis="title", quote_verified=True)
        for i, d in enumerate([dec(1, "T1", 1, "include"), dec(2, "T2", 1, "include"),
                               dec(3, "T1", 2, "include"), dec(4, "T2", 2, "exclude", "C6")], 1):
            log.append("decision", "node:screen", d, turn=1)
        self.assertEqual([x["paper_id"] for x in log.dropped(1, 2)], ["T2"])
        w = log.why("T2")
        self.assertEqual((w["latest"][2]["verdict"], len(w["decisions"])), ("exclude", 2))
        self.assertEqual([d["paper_id"] for d in log.exclusions(2)], ["T2"])
        self.assertEqual(RunLog(log.path).seq, 4)                         # reopening continues the chain

    def test_state_is_checkpointed_across_turns(self):
        agent, rec = make_agent()
        agent.respond(TASK, turn=1)
        agent.respond(WHY, turn=2)
        state = agent.graph.get_state(agent.config).values
        self.assertEqual((state["turn"], state["route"], state["active_version"]), (2, "why_not", 1))
        self.assertTrue(state["paper_sets"])
        self.assertTrue((Path(rec.run_dir) / "checkpoints.sqlite").exists())

    def test_checkpoints_are_gitignored(self):
        out = subprocess.run(["git", "check-ignore", "-q", "runs/x/proposed/sim/r_1/checkpoints.sqlite"],
                             cwd=REPO_ROOT)
        self.assertEqual(out.returncode, 0)


class TestRetrievalDetails(unittest.TestCase):
    def test_notice_sweeps_are_never_repeated_across_turns(self):
        agent, rec = make_agent()
        agent.respond(TASK, turn=1)
        agent.respond("Please narrow it: only randomized studies.", turn=2)       # a criteria turn
        sweeps = [e["input"]["query"] for e in events(rec, "tool_call") if e["input"].get("query", "").startswith(
            "retraction")]
        self.assertTrue(sweeps)
        self.assertEqual(len(sweeps), len(set(sweeps)))

    def test_a_turn_without_new_queries_makes_no_sweep(self):
        agent, rec = make_agent()
        agent.respond(TASK, turn=1)
        agent.respond("Please narrow it: only randomized studies.", turn=2)       # re-screen only, no new queries
        calls = events(rec, "tool_call")
        sweeps = [e for e in calls if e["name"] == "search_papers" and e["input"]["query"].startswith("retraction")]
        self.assertTrue([e for e in sweeps if e["turn"] == 1])
        self.assertEqual([e for e in sweeps if e["turn"] == 2], [])                # no sweep on turn 2

    def test_settled_status_carries_forward(self):
        agent, rec = make_agent()
        agent.respond(TASK, turn=1)
        before = dict(agent.graph.get_state(agent.config).values["status"])
        agent.respond("Please narrow it: only randomized studies.", turn=2)
        after = agent.graph.get_state(agent.config).values["status"]
        self.assertTrue(before)
        self.assertEqual({p: after[p] for p in before}, before)                    # no re-check, no downgrade
        self.assertEqual([e for e in events(rec, "tool_call") if e["turn"] == 2], [])   # every paper was settled
        self.assertFalse([e for e in log_entries(rec) if e.kind == "status_check" and e.turn == 2])

    def test_plan_card_describes_the_status_share(self):
        agent, rec = make_agent()
        agent.respond(TASK, turn=1)
        text = next(e["gate"]["text"] for e in events(rec, "gate_request") if e["gate"]["kind"] == "plan")
        self.assertIn("full records: 19, plus any searches and citation lists left unused, always leaving the calls "
                      "the notice sweep and preprint checks need; status checks: 2 for the notice sweep, then preprint "
                      "checks, then one-by-one checks with whatever is left; 4 in reserve", text)
        self.assertNotIn("2 status checks", text)

    def test_note_when_only_a_seeds_citations_were_skipped(self):
        from harness.config import load_budget
        budget = load_budget()
        budget["split"] = {**budget["split"], "chase": 1}
        budget["chase"] = {**budget["chase"], "max_seeds": 2, "citations_for_top": 1}
        rec = Recorder(tempfile.mkdtemp())
        rec.create_dir()
        tools = BudgetedTools(MockSearch(TOY), rec)
        agent = ProposedAgent(FAKE, tools, rec, llm=FakeClient(fixtures=FIXTURES), budget=budget)
        agent.bind_user(GateChannel(SimpleUser(approve_all), rec))
        reply = agent.respond(TASK, turn=1)
        self.assertEqual(tools.used_by("code:chase"), 1)                      # one reference list, nothing else
        self.assertRegex(reply, r"Citing papers not fetched for T\d+ \(its reference list was fetched\); "
                                r"reference lists not fetched for: T\d+ \(the chase share of the budget is used\)")


def _rec(pid, title, venue, abstract, **kw):
    return {"id": pid, "doi": None, "title": title, "abstract": abstract, "year": 2021, "venue": venue,
            "authors": ["A. Author"], "source": "openalex", "status": "published", "published_version_id": None,
            "references": [], "cited_by": [], "passages": [], "hidden_from_search": False, "synthetic": True, **kw}


def corpus_with_a_preprint(d: Path, extra=()) -> Path:
    """Four papers; P1 is a preprint whose journal version J1 has nearly the same title."""
    rec = _rec
    papers = [
        rec("P1", "Spaced retrieval practice improves exam scores in chemistry", "arXiv preprint",
            "Retrieval practice spaced across a chemistry course improved exam scores for undergraduate students."),
        rec("J1", "Spaced retrieval practice improves exam scores in chemistry: a randomized trial",
            "Journal of Chemical Education",
            "In a randomized trial, spaced retrieval practice improved chemistry exam scores for undergraduates."),
        rec("X1", "Retrieval practice and exam performance in physics", "Physics Education",
            "Weekly retrieval practice quizzes raised physics exam performance in a large undergraduate course."),
        rec("X2", "Retrieval practice in middle school science", "Science Teacher",
            "Middle school students practised retrieval before unit tests."),
    ] + list(extra)
    path = d / "papers.jsonl"
    path.write_text("\n".join(json.dumps(p) for p in papers) + "\n")
    return path


# R1 is retracted: its retraction notice N1 cites it (found by get_citations); N1 itself isn't searchable.
RETRACTED = [
    _rec("R1", "Weekly quizzing improves exam scores in statistics courses", "Statistics Education Journal",
         "Weekly retrieval practice quizzes improved exam scores for undergraduate statistics students."),
    _rec("N1", "Retraction notice: Weekly quizzing improves exam scores in statistics courses",
         "Statistics Education Journal", "", references=["R1"], hidden_from_search=True),
]
STATUS_CRITERION = {"id": "C9", "kind": "exclude", "field": "status", "checkable_at": "full",
                    "text": "Retracted reports, or a preprint whose journal version exists"}


def criteria_adding_status_on_change(req):
    """Turn 1: no status criterion. The criteria change (a parent exists) adds one."""
    out = FIXTURES["criteria"](req)
    if json.loads(req["messages"][0]["content"].split("INPUT:\n", 1)[1]).get("parent"):
        out["criteria"] = [c for c in out["criteria"] if c["id"] != "C9"] + [STATUS_CRITERION]
    return out


class TestStatusExclusionAddedLater(unittest.TestCase):
    """A status criterion added by a later criteria change applies to status carried forward."""

    CHANGE = "Please narrow it: exclude retracted papers and preprints that have a journal version."

    def two_turns(self, extra=()):
        rec = Recorder(tempfile.mkdtemp())
        rec.create_dir()
        tools = BudgetedTools(MockSearch(corpus_with_a_preprint(Path(rec.run_dir), extra)), rec)
        llm = FakeClient(fixtures={**FIXTURES, "criteria": criteria_adding_status_on_change})
        agent = ProposedAgent(FAKE, tools, rec, llm=llm)
        agent.bind_user(GateChannel(SimpleUser(approve_all), rec))
        agent.respond(TASK, turn=1)
        agent.respond(self.CHANGE, turn=2)
        self.assertFalse(events(rec, "agent_error"))
        return rec, log_entries(rec)

    def check(self, log, pid, result, kept):
        checks = [e for e in log if e.kind == "status_check" and e.payload.paper_id == pid]
        self.assertEqual([(e.turn, e.payload.result) for e in checks], [(1, result)])   # carried, not re-checked
        v1, v2 = [e.payload for e in log if e.kind == "paper_set"]
        self.assertEqual((v1.criteria_version, v2.criteria_version), (1, 2))
        self.assertIn(pid, v1.included)                                   # turn 1: flagged and kept
        self.assertNotIn(pid, v2.included)                                # turn 2: excluded under C9
        for k in kept:
            self.assertIn(k, v2.included)
        (d,) = [e.payload for e in log if e.kind == "decision" and e.payload.actor == "status"
                and e.payload.paper_id == pid]
        self.assertEqual((d.criteria_version, d.verdict, d.criterion_id), (2, "exclude", "C9"))

    def test_superseded_preprint(self):
        rec, log = self.two_turns()
        self.check(log, "P1", "superseded", kept=["J1"])
        title_searches = [e for e in events(rec, "tool_call") if e["name"] == "search_papers"
                          and e["input"]["query"].startswith("Spaced retrieval practice improves")]
        self.assertEqual([e["turn"] for e in title_searches], [1])        # the preprint check isn't repeated

    def test_retraction(self):
        rec, log = self.two_turns(RETRACTED)
        self.check(log, "R1", "retraction", kept=["J1", "X1"])
        (c,) = [e.payload for e in log if e.kind == "status_check" and e.payload.paper_id == "R1"]
        self.assertEqual((c.method, c.evidence_id), ("get_citations", "N1"))


class TestSupersededPreprint(unittest.TestCase):
    """The preprint check (§4.1): a preprint-like paper whose journal version is found is superseded."""

    def run_on_corpus(self, criteria_fixture=None):
        rec = Recorder(tempfile.mkdtemp())
        rec.create_dir()
        tools = BudgetedTools(MockSearch(corpus_with_a_preprint(Path(rec.run_dir))), rec)
        fixtures = {**FIXTURES, **({"criteria": criteria_fixture} if criteria_fixture else {})}
        agent = ProposedAgent(FAKE, tools, rec, llm=FakeClient(fixtures=fixtures))
        agent.bind_user(GateChannel(SimpleUser(approve_all), rec))
        reply = agent.respond(TASK, turn=1)
        return reply, rec, log_entries(rec)

    def test_flagged_and_kept_without_a_status_criterion(self):
        reply, rec, log = self.run_on_corpus()
        checks = {e.payload.paper_id: e.payload for e in log if e.kind == "status_check"}
        self.assertEqual((checks["P1"].result, checks["P1"].method, checks["P1"].evidence_id),
                         ("superseded", "title_search", "J1"))
        self.assertNotEqual(checks["J1"].result, "superseded")           # the journal version isn't a preprint
        gate = next(e.payload for e in log if e.kind == "gate_request" and e.payload.kind == "paper_set")
        p1 = next(i for i in gate.papers() if i.paper_id == "P1")
        self.assertEqual((p1.group, p1.verdict, p1.status.result), ("status_flag", "include", "superseded"))

    def test_excluded_under_a_status_criterion(self):
        def criteria(req):
            out = FIXTURES["criteria"](req)
            out["criteria"].append({"id": "C9", "kind": "exclude", "field": "status", "checkable_at": "full",
                                    "text": "Retracted reports, or a preprint whose journal version exists"})
            return out
        reply, rec, log = self.run_on_corpus(criteria)
        status_decisions = [e.payload for e in log if e.kind == "decision" and e.payload.actor == "status"]
        self.assertEqual([(d.paper_id, d.verdict, d.criterion_id) for d in status_decisions], [("P1", "exclude", "C9")])
        ps = next(e.payload for e in log if e.kind == "paper_set")
        self.assertNotIn("P1", ps.included)
        self.assertIn("J1", ps.included)


class Stopped(SessionStopped):
    """Like harness.ui.session.Stopped: the page ended the session while a gate was open."""


class ScriptedUser:
    """A minimal channel user: sends `messages` in turn, then /done."""
    source = "sim"

    def __init__(self, messages, answer=approve_all, fail_on_turn=None):
        self.messages, self.answer, self.fail_on_turn, self.turn = list(messages), answer, fail_on_turn, 0

    def next_message(self, agent_message):
        self.turn += 1
        if self.turn == self.fail_on_turn:
            raise RuntimeError("the user side broke")
        return self.messages.pop(0) if self.messages else None

    def answer_gate(self, gate):
        return self.answer(gate)

    def close(self, agent_message):
        pass


class TestCheckpointerIsClosed(unittest.TestCase):
    """The SQLite checkpoint connection is closed however the run ends."""

    def run_agent(self, user, expect=None):
        import sqlite3
        opened, real = [], sqlite3.connect

        def spy(*a, **kw):
            conn = real(*a, **kw)
            opened.append(conn)
            return conn
        agent, rec = make_agent()
        with mock.patch.object(sqlite3, "connect", side_effect=spy):
            if expect:
                with self.assertRaises(expect):
                    run_conversation(agent, user, rec, max_user_turns=6)
            else:
                run_conversation(agent, user, rec, max_user_turns=6)
        self.assertEqual(len(opened), 1)
        with self.assertRaises(sqlite3.ProgrammingError):          # closed: any use fails
            opened[0].execute("select 1")
        return agent, rec

    def test_closed_after_a_normal_run(self):
        agent, rec = self.run_agent(ScriptedUser([TASK, WHY]))
        self.assertEqual(len(events(rec, "agent_message")), 2)
        agent.close()                                                # a second close is harmless
        with self.assertRaisesRegex(RuntimeError, "run has ended"):
            agent.respond("More, please.", turn=3)

    def test_closed_when_the_run_fails(self):
        self.run_agent(ScriptedUser([TASK, WHY], fail_on_turn=2), expect=RuntimeError)

    def test_closed_when_answer_gate_raises_stopped(self):
        def stop(gate):
            raise Stopped("the session was ended while a gate was open")
        agent, rec = self.run_agent(ScriptedUser([TASK], answer=stop))
        reply = events(rec, "agent_message")[0]["text"]
        self.assertIn("session ended", reply)
        self.assertEqual(events(rec, "gate_response"), [])


class TestSessionStopped(unittest.TestCase):
    """Only SessionStopped (and subclasses) raised at a gate is the session
    stopping; every other exception during a gate is an agent error."""

    def respond_with(self, exc):
        def answer(gate):
            raise exc
        agent, rec = make_agent(answer=answer)
        return agent.respond(TASK, turn=1), rec

    def test_session_stopped_and_subclasses(self):
        for exc in (SessionStopped("stopped"), Stopped("the session was ended while a gate was open")):
            with self.subTest(type(exc).__name__):
                reply, rec = self.respond_with(exc)
                self.assertIn("The session ended while the plan card (gplan-t1-r1) was waiting", reply)
                self.assertEqual(events(rec, "agent_error"), [])
                (ev,) = events(rec, "session_stopped")
                self.assertEqual((ev["turn"], ev["gate_id"], ev["error_type"]),
                                 (1, "gplan-t1-r1", type(exc).__name__))
                log = log_entries(rec)
                self.assertFalse([e for e in log if e.kind == "error"])
                self.assertEqual((log[-1].kind, log[-1].payload.text), ("agent_message", reply))

    def test_other_errors_during_a_gate_are_agent_errors(self):
        for exc in (ConnectionError("the API connection dropped"), RuntimeError("sim-gate bug"),
                    ValueError("answer is for gplan-t9-r1, not gplan-t1-r1")):
            with self.subTest(type(exc).__name__):
                reply, rec = self.respond_with(exc)
                self.assertTrue(reply.strip())
                self.assertIn("internal error", reply)
                self.assertEqual(events(rec, "session_stopped"), [])
                (err,) = events(rec, "agent_error")
                self.assertEqual(err["error_type"], type(exc).__name__)
                self.assertIn("Traceback", err["traceback"])
                self.assertTrue([e for e in log_entries(rec) if e.kind == "error"])

    def test_the_channels_wrong_gate_check_is_an_agent_error(self):
        def wrong(gate):
            return GateResponse(gate_id="gplan-t9-r1", action="approve", responder="sim")
        agent, rec = make_agent(answer=wrong)                         # GateChannel raises ValueError
        reply = agent.respond(TASK, turn=1)
        self.assertIn("internal error", reply)
        self.assertEqual(events(rec, "agent_error")[0]["error_type"], "ValueError")
        self.assertEqual(events(rec, "session_stopped"), [])

    def test_internal_errors_are_still_agent_errors(self):
        agent, rec = make_agent()
        with mock.patch.object(agent.pipeline, "screen", side_effect=RuntimeError("boom")):
            agent.graph = None
            reply = agent.respond(TASK, turn=1)
        self.assertTrue(reply.strip())
        self.assertIn("internal error", reply)
        self.assertEqual(len(events(rec, "agent_error")), 1)
        self.assertEqual(events(rec, "session_stopped"), [])

if __name__ == "__main__":
    unittest.main()
