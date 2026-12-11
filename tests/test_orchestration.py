"""Orchestration (DESIGN.md §2.4-§2.6, §4.2, task P2): routing every intent in one pass, why-not answers from
the log, scope, chat outline changes, UTF-8 files and the one-item "Add X?" gate.

Everything runs on the fake provider and the mock search: no network, no API key.
"""
import json
import re
import tempfile
import unittest
from pathlib import Path

from harness.agents.proposed.fixtures import FIXTURES
from harness.agents.proposed.log import RunLog
from harness.agents.proposed.prompts import PROMPTS
from harness.config import REPO_ROOT
from harness.contracts import GATE_ADAPTER, Decision, GateResponse, gate_text_errors
from harness.scope import category_scope, in_scope, read_entries
from harness.users.sim_gate import is_add_one_gate, sim_ops

from tests.test_agents_skeleton import TASK, _rec, approve_all, corpus_with_a_preprint, events, log_entries, make_agent
from tests.test_retrieval import agent_on

WHY_T004 = 'Why didn\'t you include "The testing effect in undergraduate engineering statics"?'
NARROW_AND_ADD = "Keep only randomized studies, and add any relevant ones you missed."
DROPPED = "Which studies from your earlier list did you drop, and why?"
WRITE = ("Please write the results section of the review. Group the included studies by setting "
         "(lecture courses, online courses), say what each study found, and cite every included study.")
SPACING = _rec("V1", "Spacing effects in second-language vocabulary learning", "Language Learning Journal",
               "Students who spaced their vocabulary study recalled more words a week later.")
WHY_V1 = 'Why didn\'t you include "Spacing effects in second-language vocabulary learning"?'


def intake_says(*intents, refs=()):
    """An intake fixture that returns these intents after turn 1."""
    def fixture(req):
        out = FIXTURES["intake"](req)
        if json.loads(req["messages"][0]["content"].split("INPUT:\n", 1)[1])["turn"] > 1:
            out.update(intents=list(intents), paper_refs=list(refs))
        return out
    return fixture


def calls_in(rec, turn, actor=None):
    return [e for e in events(rec, "tool_call") if e["turn"] == turn]


def route_of(rec, turn):
    return next(e for e in events(rec, "route") if e["turn"] == turn)


def llm_nodes(agent, turn_marker):
    return [c["node"] for c in agent.llm.calls if turn_marker in c["messages"][0]["content"]]


class TestRouting(unittest.TestCase):
    def test_criteria_and_task_are_one_pass_with_a_re_search(self):
        agent, rec = make_agent()
        agent.respond(TASK, turn=1)
        n_before = len(agent.llm.calls)
        reply = agent.respond(NARROW_AND_ADD, turn=2)
        r = route_of(rec, 2)
        self.assertEqual((r["intents"], r["route"]), (["criteria", "task"], "criteria"))
        nodes = [c["node"] for c in agent.llm.calls[n_before:]]
        self.assertEqual(nodes.count("plan_queries"), 1)                  # the re-search is planned once
        self.assertEqual(nodes.count("intake"), 1)                        # one pass
        self.assertTrue([e for e in calls_in(rec, 2) if e["name"] == "search_papers"])
        gates = [e["gate_id"] for e in events(rec, "gate_request") if e["gate"]["turn"] == 2]
        self.assertEqual(gates, ["gplan-t2-r1", "gpaper_set-t2-r1"])     # at most 2 gates
        self.assertNotIn("Also asked", reply)
        self.assertNotIn("handled only", reply)

    def test_a_log_question_next_to_criteria_is_answered_before_respond(self):
        agent, rec = make_agent(fixtures={"intake": intake_says("why_not", "criteria", refs=[WHY_T004[26:-2]])})
        agent.respond(TASK, turn=1)
        reply = agent.respond("Only randomized studies, please. " + WHY_T004, turn=2)
        r = route_of(rec, 2)
        self.assertEqual((r["intents"], r["route"]), (["criteria", "why_not"], "criteria"))
        self.assertIn("## Your question", reply)
        self.assertIn("[T004]", reply.split("## Your question", 1)[1])
        self.assertLessEqual(len([e for e in events(rec, "gate_request") if e["gate"]["turn"] == 2]), 2)
        self.assertEqual([c["node"] for c in agent.llm.calls].count("answer_from_log"), 1)

    def test_list_decisions_next_to_criteria(self):
        agent, rec = make_agent(fixtures={"intake": intake_says("criteria", "list_decisions")})
        agent.respond(TASK, turn=1)
        reply = agent.respond("Only randomized studies. Which studies did you drop?", turn=2)
        self.assertEqual(route_of(rec, 2)["route"], "criteria")
        self.assertIn("Between the paper set approved under criteria v1 and the one approved under v2", reply)

    def test_writing_report_text_is_revise_text_and_searches_nothing(self):
        text = PROMPTS["intake"]
        self.assertIn("revise_text, never task", text)
        self.assertIn("grouping the included studies", text)
        agent, rec = make_agent()
        agent.respond(TASK, turn=1)
        agent.respond(WRITE, turn=2)
        self.assertEqual(route_of(rec, 2)["intents"], ["revise_text"])
        self.assertEqual(calls_in(rec, 2), [])                              # no searches, no tool calls at all
        self.assertFalse([e for e in events(rec, "gate_request") if e["gate"]["turn"] == 2])

    def test_list_decisions_makes_no_tool_calls(self):
        for intake in (None, intake_says("why_not")):                     # also "why_not" with no paper named
            with self.subTest(intake=bool(intake)):
                agent, rec = make_agent(fixtures={"intake": intake} if intake else None)
                agent.respond(TASK, turn=1)
                reply = agent.respond(DROPPED, turn=2)
                self.assertEqual(route_of(rec, 2)["intents"], ["list_decisions"])
                self.assertEqual(calls_in(rec, 2), [])
                self.assertIn("Excluded under", reply)


class TestWhyNot(unittest.TestCase):
    def test_a_seen_paper_is_answered_from_the_logged_decision(self):
        agent, rec = make_agent()
        agent.respond(TASK, turn=1)
        reply = agent.respond('Why didn\'t you include "The testing effect in college classrooms: a meta-analysis"?',
                              turn=2)
        self.assertEqual(calls_in(rec, 2), [])
        d = RunLog(Path(rec.run_dir) / "log.jsonl").why("T008")["latest"][1]
        self.assertEqual(d["verdict"], "exclude")
        for part in (f"under {d['criterion_id']}", f"\"{d['quote']}\"", "based on the search snippet"):
            self.assertIn(part, reply)

    def test_a_never_seen_paper_is_found_opened_and_screened_from_the_reserve(self):
        agent, rec = agent_on(lambda d: corpus_with_a_preprint(d, [SPACING]), answer=lambda g: (
            GateResponse(gate_id=g.gate_id, action="edit", responder="sim",
                         edits=[{"op": "move", "target": "V1", "value": {"to": "exclude", "criterion_id": "C3"}}])
            if is_add_one_gate(g) else approve_all(g)))
        agent.respond(TASK, turn=1)
        self.assertNotIn("V1", agent.graph.get_state(agent.config).values["papers"])     # never seen on turn 1
        reply = agent.respond(WHY_V1, turn=2)
        log = log_entries(rec)
        calls = [e for e in log if e.kind == "tool_call" and e.turn == 2]
        self.assertEqual([(e.payload.name, e.actor) for e in calls],
                         [("search_papers", "code:answer"), ("get_paper", "code:answer")])
        self.assertIn('I hadn\'t seen "Spacing effects in second-language vocabulary learning" before', reply)
        self.assertIn("I opened its full record and screened it now", reply)
        screened = [e.payload for e in log if e.kind == "decision" and e.payload.paper_id == "V1"]
        self.assertTrue(screened and all(x.criteria_version == 1 for x in screened))   # the active criteria

    def test_the_answer_must_say_the_paper_was_not_seen_before(self):
        # An answer that turns "I hadn't seen it, screened it now" into "it was included" is retried, then the
        # facts are used as they are.
        bad = {"text": "The log shows the paper was actually included (decision under v1: include)."}
        agent, rec = agent_on(lambda d: corpus_with_a_preprint(d, [SPACING]), fixtures={"answer_from_log": bad})
        agent.respond(TASK, turn=1)
        reply = agent.respond(WHY_V1, turn=2)
        answers = [c for c in agent.llm.calls if c["node"] == "answer_from_log"]
        self.assertEqual(len(answers), 2)                                  # one retry, then the facts as they are
        self.assertIn("hadn't been seen before this turn", answers[1]["messages"][-1]["content"])
        self.assertIn('I hadn\'t seen "Spacing effects in second-language vocabulary learning" before', reply)
        self.assertNotIn("actually included", reply)
        good = {"text": "I had not seen that paper before this turn; I found it now, opened it and screened it."}
        agent, rec = agent_on(lambda d: corpus_with_a_preprint(d, [SPACING]), fixtures={"answer_from_log": good})
        agent.respond(TASK, turn=1)
        self.assertIn(good["text"], agent.respond(WHY_V1, turn=2))

    def test_a_never_seen_paper_that_no_search_finds(self):
        agent, rec = make_agent()
        agent.respond(TASK, turn=1)
        reply = agent.respond('Why didn\'t you include "Quantum annealing for protein folding benchmarks"?', turn=2)
        self.assertEqual([e["name"] for e in calls_in(rec, 2)], ["search_papers"])        # no record opened
        self.assertIn("found no matching paper", reply)


class TestScopeRule(unittest.TestCase):
    """The rule shared with the interface: whichever comes last in the log."""

    @staticmethod
    def entries(*steps):
        out = []
        for k, (kind, payload) in enumerate(steps, 1):
            out.append({"seq": k, "kind": kind, "payload": payload})
        return out

    def test_whichever_comes_last(self):
        v1 = ("criteria_version", {"version": 1, "approved_by": "gplan-t1-r1",
                                   "categories": [{"id": "K1", "label": "Main", "in_scope": True},
                                                  {"id": "K2", "label": "Adjacent", "in_scope": False}]})
        proposed = ("criteria_version", {"version": 2, "approved_by": None,
                                         "categories": [{"id": "K2", "label": "Adjacent", "in_scope": False}]})
        g2 = ("gate_response", {"gate_id": "gpaper_set-t1-r1", "edits": [
            {"op": "set_scope", "target": "K2", "value": {"in_scope": True}}]})
        g1 = ("gate_response", {"gate_id": "gplan-t2-r1", "edits": [
            {"op": "set_scope", "target": "K1", "value": {"in_scope": False}}]})   # applied via the version
        v2 = ("criteria_version", {"version": 2, "approved_by": "gplan-t2-r1",
                                   "categories": [{"id": "K1", "label": "Main", "in_scope": True},
                                                  {"id": "K2", "label": "Adjacent", "in_scope": False}]})
        self.assertEqual(in_scope(self.entries(v1)), {"K1": True, "K2": False})
        self.assertEqual(in_scope(self.entries(v1, proposed)), {"K1": True, "K2": False})   # unapproved: ignored
        self.assertEqual(category_scope(self.entries(v1, g2))["K2"], {"in_scope": True, "label": "Adjacent",
                                                                      "set_by": "gpaper_set-t1-r1", "seq": 2})
        self.assertEqual(in_scope(self.entries(v1, g2, g1)), {"K1": True, "K2": True})      # G1 edits: not on their own
        self.assertEqual(category_scope(self.entries(v1, g2, g1, v2))["K2"]["set_by"], "gplan-t2-r1")


class TestScope(unittest.TestCase):
    """T010 (medical residents) is filed under K2, the fake criteria's out-of-scope adjacent topic."""

    def setUp(self):
        self.agent, self.rec = make_agent(answer=self.answer)
        self.g2_edits = []

    def answer(self, gate):
        if gate.kind == "paper_set" and self.g2_edits:
            edits, self.g2_edits = self.g2_edits, []
            return GateResponse(gate_id=gate.gate_id, action="edit", responder="sim", edits=edits)
        return approve_all(gate)

    def decisions(self, pid):
        return [e.payload for e in log_entries(self.rec) if e.kind == "decision" and e.payload.paper_id == pid]

    def test_an_out_of_scope_paper_never_enters_the_set_outline_or_draft(self):
        reply = self.agent.respond(TASK, turn=1)
        log = log_entries(self.rec)
        v1 = next(e.payload for e in log if e.kind == "criteria_version" and e.payload.approved_by)
        scope_crit = next(c for c in v1.criteria if c.kind == "exclude" and c.field == "scope")
        self.assertEqual(scope_crit.text, "Papers on topics outside the categories marked in scope")
        screened = next(d for d in self.decisions("T010") if d.actor == "combiner")
        (scoped,) = [d for d in self.decisions("T010") if d.actor == "user"]
        self.assertEqual((screened.verdict, screened.category_id), ("include", "K2"))
        self.assertEqual((scoped.verdict, scoped.criterion_id, scoped.supersedes, scoped.category_id),
                         ("exclude", scope_crit.id, screened.id, "K2"))
        self.assertIn("gplan-t1-r1", scoped.rationale)                     # the gate that set the scope
        ps = next(e.payload for e in log if e.kind == "paper_set")
        outline = [e.payload for e in log if e.kind == "outline" and e.payload.approved_by][-1]
        claims = [e.payload for e in log if e.kind == "claim"]
        self.assertNotIn("T010", ps.included)
        self.assertNotIn("T010", [p for s in outline.sections for p in s.papers] + outline.not_discussed)
        self.assertFalse([c for c in claims if "T010" in c.cited_ids])
        gate = next(e.payload for e in log if e.kind == "gate_request" and e.payload.kind == "paper_set")
        t010 = next(i for i in gate.papers() if i.paper_id == "T010")
        self.assertEqual((t010.group, t010.verdict), ("out_of_scope", "exclude"))
        self.assertIn("Outside your scope (1)", gate.text)
        self.assertEqual(gate_text_errors(gate), [])
        section = reply.split("## Outside your scope (set aside, not included)", 1)[1]
        self.assertRegex(section, r"- \[T010\] .*\(2021\) · K2 Adjacent topic")
        self.assertNotIn("[T010]", reply.split("## Outside your scope", 1)[0])   # not cited in the report

    def test_back_in_scope_returns_to_the_screening_verdict(self):
        self.g2_edits = [{"op": "set_scope", "target": "K2", "value": {"in_scope": True}}]
        self.agent.respond(TASK, turn=1)
        log = log_entries(self.rec)
        screened, scoped, restored = [d for d in self.decisions("T010") if d.actor in ("combiner", "user")]
        self.assertEqual((restored.actor, restored.verdict, restored.supersedes, restored.quote),
                         ("user", "include", scoped.id, screened.quote))
        self.assertIn("gpaper_set-t1-r1", restored.rationale)
        ps = next(e.payload for e in log if e.kind == "paper_set")
        self.assertIn("T010", ps.included)                                 # in the set approved at the same gate
        outline = [e.payload for e in log if e.kind == "outline" and e.payload.approved_by][-1]
        self.assertIn("T010", [p for s in outline.sections for p in s.papers])
        # The next criteria step sees K2 as the researcher left it: in scope.
        n = len(self.agent.llm.calls)
        self.agent.respond("Please narrow it: only randomized studies.", turn=2)
        sent = next(json.loads(c["messages"][0]["content"].split("INPUT:\n", 1)[1])
                    for c in self.agent.llm.calls[n:] if c["node"] == "criteria")
        self.assertEqual({k["id"]: k["in_scope"] for k in sent["parent"]["categories"]}, {"K1": True, "K2": True})

    def test_a_move_by_the_researcher_stands(self):
        self.g2_edits = [{"op": "move", "target": "T010", "value": {"to": "include"}}]
        self.agent.respond(TASK, turn=1)
        ps = next(e.payload for e in log_entries(self.rec) if e.kind == "paper_set")
        self.assertIn("T010", ps.included)
        self.assertEqual(self.decisions("T010")[-1].rationale, "Moved by the researcher at the paper-set gate.")

    def test_a_new_version_applies_scope_again(self):
        # Under v2 the screening decision behind the scope exclusion is carried forward (part B's re-screen plan),
        # then scope is applied again under v2: a new exclusion naming v2's gate. The scope exclusion itself is
        # never carried.
        self.agent.respond(TASK, turn=1)
        self.agent.respond("Please narrow it: only randomized studies.", turn=2)
        v2 = [d for d in self.decisions("T010") if d.criteria_version == 2]
        self.assertFalse([d for d in v2 if d.actor == "carried" and d.verdict == "exclude"])
        self.assertEqual((v2[-1].actor, v2[-1].verdict), ("user", "exclude"))
        self.assertIn("gplan-t2-r1", v2[-1].rationale)

    def test_the_agent_and_the_interface_read_the_same_scope(self):
        self.g2_edits = [{"op": "set_scope", "target": "K2", "value": {"in_scope": True}}]
        self.agent.respond(TASK, turn=1)
        entries = read_entries(Path(self.rec.run_dir) / "log.jsonl")
        self.assertEqual(self.agent.log.scope(), category_scope(entries))
        self.assertEqual(in_scope(entries), {"K1": True, "K2": True})


def screener_citing_scope(category, retry_category=None, pid="T002"):
    """Every screener excludes pid under the scope criterion (C4 in the fake criteria) in this category; on a
    retry, in retry_category if given."""
    def fixture(req):
        out = FIXTURES["screen"](req)
        cat = retry_category if retry_category and len(req["messages"]) > 1 else category
        for d in out["decisions"]:
            if d["paper_id"] == pid:
                d.update(verdict="exclude", criterion_id="C4", category_id=cat)
        return out
    return fixture


class TestScopeCriterionCheck(unittest.TestCase):
    """An exclusion under the scope criterion is valid only for a paper in an out-of-scope category."""

    def decision(self, rec, actor):
        return [e.payload for e in log_entries(rec) if e.kind == "decision" and e.payload.paper_id == "T002"
                and e.payload.actor == actor]

    def test_in_an_in_scope_category_it_fails_the_check_then_unsure(self):
        agent, rec = make_agent(fixtures={"screen": screener_citing_scope("K1")})
        agent.respond(TASK, turn=1)
        fb = [x for e in events(rec, "llm_fallback") if e["node"] == "screen" for x in e["errors"]]
        self.assertTrue(any("T002: excluded under the scope criterion C4, but its category K1" in x for x in fb))
        (a,) = self.decision(rec, "screener:A")
        self.assertEqual((a.verdict, a.basis), ("unsure", "title"))       # one retry, then unsure
        self.assertFalse([d for e in log_entries(rec) if e.kind == "decision"
                          for d in [e.payload] if d.criterion_id == "C4" and d.category_id == "K1"])

    def test_a_retry_that_fixes_the_category_is_kept(self):
        agent, rec = make_agent(fixtures={"screen": screener_citing_scope("K1", retry_category="K2")})
        agent.respond(TASK, turn=1)
        (a,) = self.decision(rec, "screener:A")
        self.assertEqual((a.verdict, a.criterion_id, a.category_id), ("exclude", "C4", "K2"))
        self.assertFalse([e for e in events(rec, "llm_fallback") if e["node"] == "screen"])

    def test_in_an_out_of_scope_category_it_is_valid(self):
        agent, rec = make_agent(fixtures={"screen": screener_citing_scope("K2")})
        agent.respond(TASK, turn=1)
        self.assertFalse(events(rec, "llm_fallback"))
        (a,) = self.decision(rec, "screener:A")
        self.assertEqual((a.verdict, a.criterion_id, a.category_id), ("exclude", "C4", "K2"))
        gate = next(e.payload for e in log_entries(rec) if e.kind == "gate_request" and e.payload.kind == "paper_set")
        self.assertEqual(next(i for i in gate.papers() if i.paper_id == "T002").group, "out_of_scope")


class TestChatOutline(unittest.TestCase):
    def test_a_structure_change_is_a_chat_outline_version_and_drafting_follows_it(self):
        agent, rec = make_agent()
        agent.respond(TASK, turn=1)
        reply = agent.respond(WRITE, turn=2)
        log = log_entries(rec)
        msg = next(e for e in log if e.kind == "user_message" and e.turn == 2)
        chat = [e.payload for e in log if e.kind == "outline" and e.turn == 2]
        self.assertEqual(len(chat), 1)
        self.assertEqual((chat[0].source, chat[0].approved_by), ("chat", msg.seq))
        self.assertEqual([s.title for s in chat[0].sections], ["Lecture courses", "Online courses"])
        self.assertFalse([e for e in events(rec, "gate_request") if e["gate"]["turn"] == 2])   # G2 not reopened
        drafted = {c.section_id for c in (e.payload for e in log if e.kind == "claim" and e.turn == 2)}
        self.assertEqual(drafted, {s.section_id for s in chat[0].sections})
        self.assertIn("## Lecture courses", reply)
        self.assertIn("## Online courses", reply)

    def test_a_request_that_keeps_the_structure_makes_no_new_version(self):
        agent, rec = make_agent()
        agent.respond(TASK, turn=1)
        agent.respond("Please rewrite the results section more concisely.", turn=2)
        self.assertFalse([e for e in log_entries(rec) if e.kind == "outline" and e.turn == 2])


class TestUtf8(unittest.TestCase):
    FILES = [REPO_ROOT / "harness" / "agents" / "proposed" / name for name in ("log.py", "agent.py", "nodes.py")] + [
        REPO_ROOT / "harness" / f for f in ("scope.py", "snapshot.py", "recorder.py")]

    def test_every_text_file_is_opened_as_utf8(self):
        for path in self.FILES:
            text = path.read_text(encoding="utf-8")
            for m in re.finditer(r"\b(open|read_text|write_text)\(([^)]*)\)", text):
                if m.group(1) == "open" and ("sqlite" in m.group(2) or '"rb"' in m.group(2)):
                    continue
                with self.subTest(path.name, call=m.group(0)):
                    self.assertIn('encoding="utf-8"', m.group(0))

    def test_non_ascii_round_trips(self):
        log = RunLog(Path(tempfile.mkdtemp()) / "log.jsonl")
        log.append("decision", "node:screen", Decision(id="D1", paper_id="T1", criteria_version=1, actor="screener:A",
                                                       verdict="include", quote="Élèves de 5ᵉ — résultats", basis="title",
                                                       quote_verified=True), turn=1)
        self.assertEqual(log.entries("decision")[0].payload.quote, "Élèves de 5ᵉ — résultats")
        self.assertIn("Élèves", (log.path).read_bytes().decode("utf-8"))


class TestAddPaperGate(unittest.TestCase):
    def run_why(self, answer=approve_all, first=TASK):
        agent, rec = agent_on(lambda d: corpus_with_a_preprint(d, [SPACING]), answer=answer)
        agent.respond(first, turn=1)
        reply = agent.respond(WHY_V1, turn=2)
        self.assertFalse(events(rec, "agent_error"))
        log = log_entries(rec)
        gates = [e.payload for e in log if e.kind == "gate_request" and e.turn == 2]
        return agent, reply, log, gates

    def test_approve_adds_x_under_other_included_studies(self):
        agent, reply, log, (gate,) = self.run_why()
        self.assertTrue(is_add_one_gate(gate))                             # exactly one paper item
        self.assertEqual(sim_ops(gate), ["move"])
        self.assertEqual(gate_text_errors(gate), [])
        self.assertEqual(GATE_ADAPTER.validate_python(gate.model_dump(mode="json")).gate_id, "gpaper_set-t2-r1")
        ps = [e.payload for e in log if e.kind == "paper_set"]
        self.assertEqual([("V1" in p.included, p.approved_by) for p in ps],
                         [(False, "gpaper_set-t1-r1"), (True, "gpaper_set-t2-r1")])
        outline = [e.payload for e in log if e.kind == "outline"][-1]
        self.assertEqual((outline.source, outline.approved_by), ("gate", "gpaper_set-t2-r1"))
        self.assertEqual(next(s.title for s in outline.sections if "V1" in s.papers), "Other included studies")
        self.assertIn("Added [V1] to the approved set (Other included studies)", reply)

    def test_a_section_choice(self):
        def answer(g):
            if is_add_one_gate(g):
                return GateResponse(gate_id=g.gate_id, action="edit", responder="human", edits=[
                    {"op": "assign_section", "target": "V1", "value": {"section_id": "S1"}}])
            return approve_all(g)
        _, reply, log, _ = self.run_why(answer)
        outline = [e.payload for e in log if e.kind == "outline"][-1]
        self.assertIn("V1", outline.sections[0].papers)
        self.assertNotIn("Other included studies", [s.title for s in outline.sections])

    def test_a_move_to_exclude_leaves_it_out(self):
        def answer(g):
            if is_add_one_gate(g):
                return GateResponse(gate_id=g.gate_id, action="edit", responder="sim", edits=[
                    {"op": "move", "target": "V1", "value": {"to": "exclude", "criterion_id": "C1"}}])
            return approve_all(g)
        _, reply, log, _ = self.run_why(answer)
        self.assertEqual(len([e for e in log if e.kind == "paper_set"]), 1)
        last = [e.payload for e in log if e.kind == "decision" and e.payload.paper_id == "V1"][-1]
        self.assertEqual((last.actor, last.verdict, last.criterion_id), ("user", "exclude", "C1"))
        self.assertIn("[V1] stays out of the set", reply)

    def test_no_third_gate_the_reply_offers_instead(self):
        agent, rec = agent_on(lambda d: corpus_with_a_preprint(d, [SPACING]),
                              fixtures={"intake": intake_says("criteria", "why_not", refs=[WHY_V1[26:-2]])})
        agent.respond(TASK, turn=1)
        reply = agent.respond("Only randomized studies. " + WHY_V1, turn=2)
        gates = [e["gate_id"] for e in events(rec, "gate_request") if e["gate"]["turn"] == 2]
        self.assertEqual(gates, ["gplan-t2-r1", "gpaper_set-t2-r1"])
        self.assertIn("[V1] meets the criteria but isn't in the approved set", reply)


if __name__ == "__main__":
    unittest.main()
