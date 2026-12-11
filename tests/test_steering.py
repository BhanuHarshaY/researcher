"""Steering (DESIGN.md §4.3, task P3 part B): re-search on facet changes and G1 edits, the partial re-screen,
the researcher's own decisions standing, and the paper-set diff (the reply and "what did you drop").

Everything runs on the fake provider and the mock search: no network, no API key.
"""
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness import run
from harness.agents.proposed import agent as agent_module
from harness.agents.proposed.fixtures import FIXTURES
from harness.agents.proposed.log import RunLog
from harness.agents.proposed.nodes import left_set_errors
from harness.config import load_models, resolve_models
from harness.contracts import Decision, GateResponse, PaperSetVersion
from harness.contracts.log import QueryUpdate

from tests.test_agents_skeleton import TASK, approve_all, events, log_entries, make_agent
from tests.test_retrieval import agent_on

FAKE = resolve_models(dict(load_models(), provider="fake"))
CHANGE = "Please narrow it: only randomized studies."
DROPPED = "Which studies from your earlier list did you drop, and why?"
RANDOMIZED = {"id": "C5", "kind": "include", "field": "design", "text": "Randomized studies only",
              "checkable_at": "snippet"}


def payload(req):
    return json.loads(req["messages"][0]["content"].split("INPUT:\n", 1)[1])


def criteria_changing(change):
    """A criteria fixture: turn 1 as usual; a criteria change applies change(out) to the parent."""
    def fixture(req):
        data = payload(req)
        if not data.get("parent"):
            return FIXTURES["criteria"](req)
        out = json.loads(json.dumps(data["parent"]))
        change(out)
        return out
    return fixture


def add(c):
    return lambda out: out["criteria"].append(dict(c))


def screen_calls(agent, turn_marker=None):
    """(criteria ids shown, candidate ids) per screen call, in order."""
    out = []
    for c in agent.llm.calls:
        if c["node"] == "screen" and len(c["messages"]) == 1:
            p = payload(c)
            out.append(([x["id"] for x in p["criteria"]["criteria"]], [x["id"] for x in p["candidates"]],
                        p["batch_id"]))
    return out


def decisions(rec, pid, version=None):
    return [e.payload for e in log_entries(rec) if e.kind == "decision" and e.payload.paper_id == pid
            and (version is None or e.payload.criteria_version == version)]


class TestPartialRescreen(unittest.TestCase):
    def test_included_papers_are_checked_only_against_the_added_criterion(self):
        agent, rec = make_agent(fixtures={"criteria": criteria_changing(add(RANDOMIZED))})
        agent.respond(TASK, turn=1)
        inc_v1 = set(next(e.payload for e in log_entries(rec) if e.kind == "paper_set").included)
        n = len(screen_calls(agent))
        agent.respond(CHANGE, turn=2)
        calls = screen_calls(agent)[n:]
        partial = [c for c in calls if c[0] == ["C5"]]
        self.assertTrue(partial)
        self.assertEqual({p for c in partial for p in c[1]}, inc_v1)            # exactly the papers included in v1
        self.assertTrue(all(c[2].startswith("t2-b3") for c in partial))         # their own batches
        full = {p for c in calls if c[0] != ["C5"] for p in c[1]}
        self.assertFalse(full & inc_v1)                                          # never screened in full
        # T008 (excluded under C3, untouched) is carried forward, not screened again.
        (t008,) = decisions(rec, "T008", 2)
        (orig,) = [d for d in decisions(rec, "T008", 1) if d.actor == "combiner" or d.actor == "screener:A"][-1:]
        self.assertEqual((t008.actor, t008.verdict, t008.criterion_id, t008.carried_from), ("carried", "exclude", "C3",
                                                                                          orig.id))
        self.assertNotIn("T008", full)

    def test_an_exclude_whose_criterion_changed_is_rescreened_in_full(self):
        def change(out):
            next(c for c in out["criteria"] if c["id"] == "C3")["text"] = "Reviews, meta-analyses and commentaries"
        agent, rec = make_agent(fixtures={"criteria": criteria_changing(change)})
        agent.respond(TASK, turn=1)
        n = len(screen_calls(agent))
        agent.respond(CHANGE, turn=2)
        full = [c for c in screen_calls(agent)[n:] if "C3" in c[0]]
        self.assertTrue(any("T008" in c[1] for c in full))                       # possibly relaxed: full re-screen
        self.assertFalse([d for d in decisions(rec, "T008", 2) if d.actor == "carried"])

    def test_with_nothing_added_or_changed_included_papers_are_carried(self):
        def change(out):
            out["criteria"] = [c for c in out["criteria"] if c["id"] != "C2"]   # a removal only
        agent, rec = make_agent(fixtures={"criteria": criteria_changing(change)})
        agent.respond(TASK, turn=1)
        inc_v1 = next(e.payload for e in log_entries(rec) if e.kind == "paper_set").included
        n = len(screen_calls(agent))
        agent.respond(CHANGE, turn=2)
        self.assertFalse([c for c in screen_calls(agent)[n:] if set(c[1]) & set(inc_v1)])
        for pid in inc_v1:
            self.assertEqual(decisions(rec, pid, 2)[0].actor, "carried")
        self.assertEqual(sorted(next(e.payload for e in reversed(log_entries(rec)) if e.kind == "paper_set").included),
                         sorted(inc_v1))

    def test_a_paper_the_budget_left_unsure_carries_its_screening_decision(self):
        agent, rec = make_agent(cap=6, reserve=1, fixtures={"criteria": criteria_changing(add(RANDOMIZED))})
        agent.respond(TASK, turn=1)
        budget = [d for e in log_entries(rec) if e.kind == "decision" for d in [e.payload] if d.reason]
        self.assertTrue(budget)
        pid = budget[0].paper_id
        screening = [d for d in decisions(rec, pid, 1) if d.quote and not d.reason][-1]
        agent.respond(CHANGE, turn=2)
        first_v2 = decisions(rec, pid, 2)[0]
        self.assertEqual((first_v2.actor, first_v2.verdict, first_v2.carried_from), ("carried", "unsure", screening.id))


class TestReSearch(unittest.TestCase):
    def plan_calls(self, agent, n):
        return [c for c in agent.llm.calls[n:] if c["node"] == "plan_queries"]

    def test_a_facet_criterion_added_triggers_a_re_search(self):
        agent, rec = make_agent(fixtures={"criteria": criteria_changing(add(RANDOMIZED))})
        agent.respond(TASK, turn=1)
        n = len(agent.llm.calls)
        agent.respond(CHANGE, turn=2)
        self.assertEqual(len(self.plan_calls(agent, n)), 1)
        self.assertTrue([e for e in events(rec, "tool_call") if e["turn"] == 2 and e["name"] == "search_papers"
                         and not e["input"]["query"].startswith("retraction")])

    def test_a_status_criterion_alone_needs_no_re_search(self):
        status = {"id": "C5", "kind": "exclude", "field": "status", "text": "Retracted reports",
                  "checkable_at": "full"}
        agent, rec = make_agent(fixtures={"criteria": criteria_changing(add(status))})
        agent.respond(TASK, turn=1)
        n = len(agent.llm.calls)
        agent.respond("Please exclude retracted reports.", turn=2)
        self.assertEqual(self.plan_calls(agent, n), [])

    def test_a_g1_criteria_edit_re_plans_in_round_2_and_searches(self):
        def answer(gate):
            if gate.kind == "plan" and gate.turn == 2 and gate.round == 1:
                return GateResponse(gate_id=gate.gate_id, action="edit", responder="sim", edits=[
                    {"op": "add_criterion", "value": {"kind": "include", "field": "design",
                                                      "text": "Randomized studies only", "checkable_at": "snippet"}}])
            return approve_all(gate)
        agent, rec = make_agent(answer=answer)          # the fake criteria step proposes no change on turn 2
        agent.respond(TASK, turn=1)
        n = len(agent.llm.calls)
        agent.respond(CHANGE, turn=2)
        plans = [g["gate"] for g in events(rec, "gate_request") if g["gate"]["turn"] == 2 and g["gate"]["kind"] == "plan"]
        self.assertEqual([g["gate_id"] for g in plans], ["gplan-t2-r1", "gplan-t2-r2"])
        self.assertFalse([i for i in plans[0]["items"] if i["type"] == "query"])  # round 1 had no searches
        self.assertTrue([i for i in plans[1]["items"] if i["type"] == "query"])   # round 2 re-planned
        self.assertEqual(len(self.plan_calls(agent, n)), 1)
        self.assertTrue([e for e in events(rec, "tool_call") if e["turn"] == 2 and e["name"] == "search_papers"
                         and not e["input"]["query"].startswith("retraction")])
        v2 = [e.payload for e in log_entries(rec) if e.kind == "criteria_version" and e.payload.version == 2]
        self.assertEqual([v.approved_by for v in v2], [None, None, "gplan-t2-r2"])  # logged when proposed and approved


class TestResearcherDecisionsStand(unittest.TestCase):
    def run_two(self, move, change):
        def answer(gate):
            if gate.kind == "paper_set" and gate.turn == 1:
                return GateResponse(gate_id=gate.gate_id, action="edit", responder="sim", edits=[move])
            return approve_all(gate)
        agent, rec = make_agent(answer=answer, fixtures={"criteria": criteria_changing(change)})
        agent.respond(TASK, turn=1)
        n = len(screen_calls(agent))
        agent.respond(CHANGE, turn=2)
        return agent, rec, screen_calls(agent)[n:]

    def test_a_g2_move_survives_a_later_change(self):
        move = {"op": "move", "target": "T002", "value": {"to": "exclude", "criterion_id": "C3"}}
        agent, rec, calls = self.run_two(move, add(RANDOMIZED))
        user_v1 = [d for d in decisions(rec, "T002", 1) if d.actor == "user"][-1]
        (v2,) = decisions(rec, "T002", 2)
        self.assertEqual((v2.actor, v2.verdict, v2.criterion_id, v2.carried_from), ("user", "exclude", "C3", user_v1.id))
        self.assertTrue(v2.rationale.startswith("Your decision stands from v1"))
        self.assertFalse([c for c in calls if "T002" in c[1]])                   # not screened again
        self.assertNotIn("T002", [e.payload for e in log_entries(rec) if e.kind == "paper_set"][-1].included)

    def test_an_include_move_survives_too(self):
        move = {"op": "move", "target": "T008", "value": {"to": "include"}}
        agent, rec, calls = self.run_two(move, add(RANDOMIZED))
        self.assertEqual(decisions(rec, "T008", 2)[-1].actor, "user")
        self.assertIn("T008", [e.payload for e in log_entries(rec) if e.kind == "paper_set"][-1].included)

    def test_a_move_whose_criterion_is_removed_is_rescreened(self):
        move = {"op": "move", "target": "T002", "value": {"to": "exclude", "criterion_id": "C3"}}
        def change(out):
            out["criteria"] = [c for c in out["criteria"] if c["id"] != "C3"]
        agent, rec, calls = self.run_two(move, change)
        self.assertTrue([c for c in calls if "T002" in c[1]])                    # contradicted: screened in full
        self.assertFalse([d for d in decisions(rec, "T002", 2) if d.actor == "user"])


def screen_dropping(pids, when_criterion="C5"):
    """Screener fixture: papers in pids are excluded under when_criterion whenever it is shown."""
    def fixture(req):
        out = FIXTURES["screen"](req)
        shown = {c["id"] for c in payload(req)["criteria"]["criteria"]}
        for d in out["decisions"]:
            if d["paper_id"] in pids and when_criterion in shown:
                d.update(verdict="exclude", criterion_id=when_criterion)
        return out
    return fixture


class TestDiff(unittest.TestCase):
    def test_the_reply_names_every_drop_and_list_decisions_uses_the_same_diff(self):
        agent, rec = make_agent(fixtures={"criteria": criteria_changing(add(RANDOMIZED)),
                                          "screen": screen_dropping({"T002", "T005"})})
        agent.respond(TASK, turn=1)
        reply = agent.respond(CHANGE, turn=2)
        section = reply.split("## What changed in the paper set (criteria v1 to v2)", 1)[1].split("\n## ", 1)[0]
        self.assertIn("Dropped (2):", section)
        for pid in ("T002", "T005"):
            self.assertRegex(section, rf"- \[{pid}\] .*: excluded under C5 \(Randomized studies only\), based on the")
        self.assertIn("Kept (", section)
        diff = RunLog(Path(rec.run_dir) / "log.jsonl").paper_set_diff()
        self.assertEqual([x["paper_id"] for x in diff["dropped"]], ["T002", "T005"])
        answer = agent.respond(DROPPED, turn=3)
        self.assertEqual([e for e in events(rec, "tool_call") if e["turn"] == 3], [])
        for pid in ("T002", "T005"):
            self.assertIn(pid, answer)
        self.assertIn("2 dropped", answer)

    def test_the_answer_must_name_every_drop(self):
        agent, rec = make_agent(fixtures={"criteria": criteria_changing(add(RANDOMIZED)),
                                          "screen": screen_dropping({"T002", "T005"}),
                                          "answer_from_log": {"text": "I dropped [T002] under C5."}})
        agent.respond(TASK, turn=1)
        agent.respond(CHANGE, turn=2)
        answer = agent.respond(DROPPED, turn=3)
        calls = [c for c in agent.llm.calls if c["node"] == "answer_from_log"]
        self.assertEqual(len(calls), 2)                                          # one retry, then the facts
        self.assertIn("missing: T005", calls[1]["messages"][-1]["content"])
        self.assertIn("T005", answer)

    def test_the_answer_names_papers_still_to_decide_apart_from_the_drops(self):
        """T003 leaves the set unsure under v2 (screeners and resolver stay unsure): it is still to decide, not a
        drop. An answer that leaves it out, or calls it dropped, gets one retry and then the code-made answer."""
        def screen(req):
            out = screen_dropping({"T002"})(req)
            if "C5" in {c["id"] for c in payload(req)["criteria"]["criteria"]}:
                for d in out["decisions"]:
                    if d["paper_id"] == "T003":
                        d.update(verdict="unsure", criterion_id=None)
            return out
        for bad in ("I dropped [T002] under C5.",                                   # T003 left out
                    "I dropped [T002] and [T003] under C5."):                       # T003 called a drop
            with self.subTest(bad=bad):
                agent, rec = make_agent(fixtures={"criteria": criteria_changing(add(RANDOMIZED)), "screen": screen,
                                                  "resolve": screen, "answer_from_log": {"text": bad}})
                agent.respond(TASK, turn=1)
                agent.respond(CHANGE, turn=2)
                diff = RunLog(Path(rec.run_dir) / "log.jsonl").paper_set_diff()
                self.assertEqual([x["paper_id"] for x in diff["dropped"]], ["T002"])
                self.assertEqual([x["paper_id"] for x in diff["unsure"]], ["T003"])
                answer = agent.respond(DROPPED, turn=3)
                calls = [c for c in agent.llm.calls if c["node"] == "answer_from_log"]
                self.assertEqual(len(calls), 2)                                     # one retry, then the code
                retry = calls[1]["messages"][-1]["content"]
                self.assertIn("missing: T003 (still to decide)" if "T003" not in bad else
                              "[T003] left the set but was not dropped", retry)
                self.assertRegex(answer, r"(?m)^Dropped: \[T002\] .*excluded under C5")
                self.assertRegex(answer, r"(?m)^Left the set, not dropped: \[T003\] .*still to decide")
                self.assertEqual(left_set_errors(answer, ["T002"], ["T003"], {}), [])

    def test_left_set_errors_reads_the_groups(self):
        ok = ["Of the 3 papers that left the set, 2 were dropped ([A1], [A2]) and 1 is still to decide ([B1]).",
              "Dropped:\n1. [A1] Title one: excluded under C3, based on the full record: 'It was a pending trial "
              "of children.'\n2. [A2] Title two: excluded under C3.\nStill to decide (not dropped):\n- [B1] Three",
              "[A1] and [A2] were excluded under C3. [B1] left the set but wasn't dropped: the tool budget ran out."]
        for text in ok:
            with self.subTest(text=text):
                self.assertEqual(left_set_errors(text, ["A1", "A2"], ["B1"], {}), [])
        self.assertEqual(left_set_errors("[A1] and [A2] were dropped.", ["A1", "A2"], ["B1"], {}),
                         ["the answer must name every paper that left the set; missing: B1 (still to decide)"])
        self.assertEqual(left_set_errors("Dropped: [A1], [A2] and [B1].", ["A1", "A2"], ["B1"], {}),
                         ["[B1] left the set but was not dropped: name it separately, as still to decide, never "
                          "as dropped"])
        self.assertEqual(left_set_errors("Still to decide: [A1], [A2], [B1].", ["A1", "A2"], ["B1"], {}),
                         [f"[{p}] was dropped: name it among the dropped papers, not as still to decide"
                          for p in ("A1", "A2")])
        # A title's own words don't count: "Removed" in B1's title doesn't make it a drop.
        self.assertEqual(left_set_errors("Still to decide: [B1] Removed fryers in schools.", [], ["B1"],
                                         {"B1": "Removed fryers in schools"}), [])

    def test_budget_unsure_is_never_a_drop(self):
        log = RunLog(Path(tempfile.mkdtemp()) / "log.jsonl")
        d = lambda i, pid, v, verdict, **kw: Decision(id=f"D{i}", paper_id=pid, criteria_version=v, verdict=verdict,
                                                       **kw)
        common = dict(quote="Students", basis="snippet", quote_verified=True)
        for i, x in enumerate([
                d(1, "A", 1, "include", actor="screener:A", **common), d(2, "B", 1, "include", actor="screener:A", **common),
                d(3, "C", 1, "include", actor="screener:A", **common), d(4, "D", 1, "include", actor="screener:A", **common),
                d(5, "A", 2, "include", actor="carried", carried_from="D1", **common),
                d(6, "B", 2, "exclude", actor="screener:A", criterion_id="C5", **common),
                d(7, "C", 2, "unsure", actor="combiner", reason="budget_exhausted",
                  rationale="Budget ran out before the full record was opened."),
                d(8, "D", 2, "unsure", actor="combiner", votes={"A": "include", "B": "unsure", "C": "include"}, **common),
                d(9, "E", 2, "include", actor="screener:A", **common)], 1):
            log.append("decision", "node:screen", x, turn=1)
        log.append("query", "code:retrieve", QueryUpdate(id="Q4", state="run", result={
            "ids": ["E"], "total_matches": 1, "returned": 1, "truncated": False}), turn=2)
        log.append("paper_set", "code:gate", PaperSetVersion(version=1, criteria_version=1, included=list("ABCD"),
                                                             excluded_count=0, approved_by="gpaper_set-t1-r1"), turn=1)
        log.append("paper_set", "code:gate", PaperSetVersion(version=2, criteria_version=2, included=["A", "E"],
                                                             unsure=["C", "D"], excluded_count=1,
                                                             approved_by="gpaper_set-t2-r1"), turn=2)
        diff = log.paper_set_diff()
        self.assertEqual(diff["kept"], ["A"])
        self.assertEqual([x["paper_id"] for x in diff["dropped"]], ["B"])        # C (budget) is not a drop
        self.assertEqual(diff["dropped"][0]["criterion_id"], "C5")
        self.assertEqual(diff["unsure"], [{"paper_id": "C", "reason": "budget"},
                                          {"paper_id": "D", "reason": "needs_full_record"}])
        self.assertEqual(diff["added"], [{"paper_id": "E", "found_by": ["Q4"]}])


class TestDev1Turns4And5(unittest.TestCase):
    """dev1's turn 4 (narrowing plus "add any you missed") and turn 5 (the drop question), fake provider."""

    OUTCOME = "Measured consumption or plate waste"

    def test_the_narrowing_re_searches_rescreens_in_part_and_the_drop_answer_matches_the_sets(self):
        base_criteria, base_screen = FIXTURES["criteria"], FIXTURES["screen"]       # before the patch below

        def criteria(req):
            data = payload(req)
            out = base_criteria(req)
            if data.get("parent") and "consumption or plate waste" in data["message"]:
                out = json.loads(json.dumps(data["parent"]))
                next(c for c in out["criteria"] if c["field"] == "outcome")["text"] = self.OUTCOME
            return out

        def screen(req):                     # under the narrowed outcome, papers that never mention eating fail it
            out = base_screen(req)
            crit = payload(req)["criteria"]["criteria"]
            narrow = next((c["id"] for c in crit if c["text"] == self.OUTCOME), None)
            cands = {c["id"]: c for c in payload(req)["candidates"]}
            for d in out["decisions"]:
                text = f"{cands[d['paper_id']]['title']} {cands[d['paper_id']].get('snippet') or ''}".lower()
                if narrow and d["verdict"] == "include" and not re.search(r"consum|waste|intake|eat|ate\b", text):
                    d.update(verdict="exclude", criterion_id=narrow)
            return out
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(run, "RUNS_DIR", Path(tmp)), \
                mock.patch.dict(agent_module.FIXTURES, {"criteria": criteria, "screen": screen}):
            result = run.run_session("dev1_school_meal_nudges", "sim", "proposed", models=FAKE, survey=lambda *a: None)
            traj = json.loads((result.run_dir / "trajectory.json").read_text(encoding="utf-8"))
            log = RunLog(result.run_dir / "log.jsonl")
            entries = log.entries()
            diff = log.paper_set_diff()
        self.assertTrue(result.ok)
        self.assertFalse([e for e in traj if e["type"] == "agent_error"])
        route4 = next(e for e in traj if e["type"] == "route" and e["turn"] == 4)
        self.assertEqual((route4["intents"], route4["route"]), (["criteria", "task"], "criteria"))
        searches4 = [e for e in traj if e["type"] == "tool_call" and e["turn"] == 4 and e["name"] == "search_papers"
                     and not e["input"]["query"].startswith("retraction")]
        self.assertTrue(searches4)                                              # the re-search ran
        sets = [e.payload for e in entries if e.kind == "paper_set"]
        v_before, v_after = sets[-2], sets[-1]
        self.assertEqual((v_after.criteria_version, v_before.criteria_version), (3, 2))
        actually_dropped = set(v_before.included) - set(v_after.included)
        self.assertTrue(actually_dropped)
        reply4 = next(e["text"] for e in traj if e["type"] == "agent_message" and e["turn"] == 4)
        self.assertIn("## What changed in the paper set (criteria v2 to v3)", reply4)
        dropped = {x["paper_id"] for x in diff["dropped"]}
        unsure = {x["paper_id"] for x in diff["unsure"]}
        self.assertEqual(dropped | unsure, actually_dropped)                     # every paper that left the set
        for pid in dropped:
            self.assertIn(f"[{pid}]", reply4)
        self.assertEqual([e for e in traj if e["type"] == "tool_call" and e["turn"] == 5], [])
        reply5 = next(e["text"] for e in traj if e["type"] == "agent_message" and e["turn"] == 5)
        named = set(re.findall(r"\b(W\d+)\b", reply5.split("Still to decide", 1)[0]))
        self.assertEqual(named & actually_dropped, dropped)                      # the answer names exactly the drops


if __name__ == "__main__":
    unittest.main()
