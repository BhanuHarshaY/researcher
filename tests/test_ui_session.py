"""StreamlitUser and UISession on the shared run function (harness/ui/session.py).

Runs the proposed agent end to end on _toy with the fake provider ($0, no
network), answering the gates the way the page does.
"""
import json
import queue
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from harness import run
from harness.config import load_models, resolve_models
from harness.ui import gate_edits as ge
from harness.channel import UserAborted
from harness.ui.session import Stopped, StreamlitUser, UISession, turn_activity

FAKE = resolve_models(dict(load_models(), provider="fake"))
WHY = 'Why didn\'t you include "The testing effect in college classrooms: a meta-analysis"?'
ANSWERS = {"participant_id": "P-é01", "nasa_tlx": {"mental_demand": 40, "effort": None},
           "likert": {1: 6, 6: 2, 8: None}, "skipped": ["likert_8", "effort"],
           "addendum": {"choice": "session_1", "reason": "Gates let me check the set.", "skipped": []}}


def run_files(item):
    run_dir = Path(item["run_dir"])
    traj = json.loads((run_dir / "trajectory.json").read_text(encoding="utf-8"))
    return run_dir, traj, [e["type"] for e in traj]


def next_item(session, timeout=30):
    return session.user.outbox.get(timeout=timeout)


class TestStreamlitUser(unittest.TestCase):
    def test_first_message_is_the_fixed_prompt(self):
        user = StreamlitUser({"initial_prompt": "  Hello agent  "})
        self.assertEqual(user.next_message(None), "Hello agent")
        self.assertEqual(user.outbox.get_nowait(), {"kind": "user", "text": "Hello agent", "turn": 1, "fixed": True})

    def test_done_ends_and_stop_aborts(self):
        user = StreamlitUser({"initial_prompt": "x"})
        user.next_message(None)
        user.send("/done")
        self.assertIsNone(user.next_message("reply"))
        user.stop()
        with self.assertRaises(UserAborted) as cm:  # not /done: recorded as user_aborted
            user.next_message("reply 2")
        self.assertEqual(cm.exception.reason, "end_session")

    def test_stop_while_a_gate_is_open_raises(self):
        user = StreamlitUser({"initial_prompt": "x"})
        user.stop()
        with self.assertRaises(Stopped):
            user.answer_gate(mock.Mock(gate_id="gplan-t1-r1"))

    def test_waits_time_out(self):
        user = StreamlitUser({"initial_prompt": "x"}, idle_timeout_s=0.05)
        user.next_message(None)
        with self.assertRaises(Stopped) as cm:
            user.answer_gate(mock.Mock(gate_id="gplan-t1-r1"))
        self.assertEqual(cm.exception.reason, "idle_timeout")
        t0 = time.monotonic()
        with self.assertRaises(UserAborted):  # once timed out, the next wait doesn't wait again
            user.next_message("reply")
        self.assertLess(time.monotonic() - t0, 0.05)


class TestFakeSession(unittest.TestCase):
    """The page's loop, scripted: approve G1, move T009 out at G2, ask why-not, /done."""

    def test_proposed_agent_end_to_end(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d, \
                mock.patch.object(run, "RUNS_DIR", Path(d)):
            session = UISession("_toy", "proposed", FAKE, study_session=2).start()
            seen, agent_turns = [], 0
            while True:
                item = next_item(session)
                seen.append(item["kind"])
                if item["kind"] == "gate":
                    gate = item["gate"]
                    edits = []
                    if gate.kind == "paper_set" and "T009" in {p.paper_id for p in gate.papers()}:
                        rows = ge.paper_rows(gate)
                        row = next(r for r in rows if r["paper_id"] == "T009")
                        if row["verdict"] != "exclude":
                            row.update(verdict="exclude", criterion_id="C1")
                        edits = ge.paper_set_edits(gate, rows, ge.section_rows(gate)).edits
                    response, problems = ge.build_response(gate, edits, latency_s=1.0)
                    self.assertEqual(problems, [])
                    session.user.answer(response)
                elif item["kind"] == "agent":
                    agent_turns += 1
                    session.user.send(WHY if agent_turns == 1 else "/done")
                elif item["kind"] == "survey":
                    self.assertEqual(item["study_session"], 2)
                    session.survey_inbox.put(ANSWERS)
                elif item["kind"] == "finished":
                    break
            session._thread.join(timeout=30)

            self.assertIsNone(session.error)
            self.assertTrue(item["ok"], item)
            self.assertEqual((item["aborted"], item["survey"]), (None, "completed"))
            self.assertEqual(seen[0], "user")
            self.assertIn("gate", seen)
            self.assertIn("survey", seen)
            run_dir, traj, _ = run_files(item)
            config = json.loads((run_dir / "config.json").read_text())
            survey = json.loads((run_dir / "survey.json").read_text(encoding="utf-8"))
            notes = (run_dir / "interview_notes.md").read_text(encoding="utf-8")
            addendum = json.loads((run_dir / "addendum.json").read_text(encoding="utf-8"))
            study = json.loads((run_dir / "study.json").read_text(encoding="utf-8"))
            self.assertTrue((run_dir / "cost.json").exists())

        self.assertEqual((survey["participant_id"], survey["completed"]), ("P-É01", True))   # normalised
        self.assertEqual(survey["study_session"], 2)
        self.assertEqual(survey["nasa_tlx"]["mental_demand"], 40)
        self.assertIsNone(survey["nasa_tlx"]["effort"])                   # skipped
        self.assertEqual([x["response"] for x in survey["likert"]][:2], [6, None])
        self.assertEqual(survey["scores"]["item6_reversed"], 6)
        self.assertIn("P-É01", notes)
        self.assertEqual(survey["skipped"], ["effort", "likert_8"])       # in question order
        self.assertEqual((addendum["participant_id"], addendum["choice"], addendum["preferred_agent"]),
                         ("P-É01", "session_1", "baseline"))                # no session 1 run: the other agent
        self.assertEqual(addendum["session_1_problems"], ["no study session 1 run found for this participant"])
        self.assertEqual(study, {"study_session": 2, "participant_id": "P-É01", "case": "_toy", "agent": "proposed",
                                 "ended": "done", "survey": "completed"})
        self.assertEqual((addendum["agent"], addendum["case"]), ("proposed", "_toy"))

        self.assertEqual((config["mode"], config["agent"], config["provider"]), ("human", "proposed", "fake"))
        responses = [e for e in traj if e["type"] == "gate_response"]
        self.assertTrue(responses)
        self.assertTrue(all(e["responder"] == "human" for e in responses))
        self.assertEqual(responses[0]["latency_s"], 1.0)                 # the card's own latency is kept
        users = [e for e in traj if e["type"] == "user_message"]
        self.assertEqual([e["turn"] for e in users], [1, 2])              # gate answers aren't turns
        self.assertEqual(users[1]["text"], WHY)
        self.assertTrue(turn_activity(session.activity, 1))              # tool calls reached the feed

    def test_stop_mid_gate_is_an_aborted_run(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d, \
                mock.patch.object(run, "RUNS_DIR", Path(d)):
            session = UISession("_toy", "proposed", FAKE).start()
            seen, shown = [], []
            while True:
                item = next_item(session)
                seen.append(item["kind"])
                if item["kind"] == "gate":
                    gate = item["gate"]
                    session.stop()
                if item["kind"] == "agent":
                    shown.append(item["text"])
                if item["kind"] == "finished":
                    break
            session._thread.join(timeout=30)
            self.assertFalse(session.running)
            run_dir, traj, types = run_files(item)
            self.assertTrue((run_dir / "cost.json").exists())
            self.assertFalse((run_dir / "survey.json").exists())
            self.assertFalse((run_dir / "study.json").exists())       # not a study session
        self.assertNotIn("survey", seen)                                  # no survey after a stop
        self.assertEqual((item["ok"], item["aborted"]), (False, "end_session"))
        aborted = [e for e in traj if e["type"] == "user_aborted"]
        self.assertEqual([e["reason"] for e in aborted], ["end_session"])
        self.assertNotIn("user_done", types)
        self.assertNotIn("gate_response", types)
        self.assertNotIn("agent_error", types)                            # a stop is not an error
        self.assertNotIn("error", types)
        self.assertEqual(next(e for e in traj if e["type"] == "run_end")["ok"], False)

        # The stop at the gate is session_stopped, then the run ends with user_aborted.
        (stopped,) = [e for e in traj if e["type"] == "session_stopped"]
        self.assertEqual((stopped["turn"], stopped["gate_id"], stopped["error_type"]), (1, gate.gate_id, "Stopped"))
        after = types[types.index("gate_request"):]
        self.assertEqual([x for x in after if x in ("session_stopped", "agent_message", "user_aborted", "run_end")],
                         ["session_stopped", "agent_message", "user_aborted", "run_end"])
        # One reply for the turn: the agent's "the session ended" reply, not a stock error reply.
        replies = [e["text"] for e in traj if e["type"] == "agent_message"]
        self.assertEqual(len(replies), 1)
        self.assertTrue(replies[0].startswith("The session ended while the plan card"), replies[0])
        self.assertNotIn("couldn't finish this turn", replies[0])
        self.assertEqual(shown, replies)                                  # the page showed only that reply
        self.assertIn("session_stopped", [e["type"] for e in session.activity])

    def test_idle_timeout_aborts_and_writes_the_files(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d, \
                mock.patch.object(run, "RUNS_DIR", Path(d)):
            session = UISession("_toy", "proposed", FAKE, idle_timeout_s=0.2).start()
            while (item := next_item(session))["kind"] != "finished":
                pass                                                      # nobody answers anything
            session._thread.join(timeout=30)
            run_dir, traj, types = run_files(item)
            self.assertTrue((run_dir / "cost.json").exists())
            self.assertTrue((run_dir / "reward.json").exists())
        self.assertEqual(item["aborted"], "idle_timeout")
        self.assertIn("user_aborted", types)

    def test_survey_timeout_still_writes_notes_and_cost(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d, \
                mock.patch.object(run, "RUNS_DIR", Path(d)):
            session = UISession("_toy", "proposed", FAKE, survey_timeout_s=0.2).start()
            while (item := next_item(session))["kind"] != "finished":
                if item["kind"] == "gate":
                    session.user.answer(ge.build_response(item["gate"], [])[0])
                elif item["kind"] == "agent":
                    session.user.send("/done")
            session._thread.join(timeout=30)
            run_dir, _, types = run_files(item)
            survey = json.loads((run_dir / "survey.json").read_text(encoding="utf-8"))
            self.assertTrue((run_dir / "interview_notes.md").exists())
            self.assertTrue((run_dir / "cost.json").exists())
        self.assertEqual((item["ok"], item["survey"]), (True, "timed_out"))
        self.assertEqual((survey["completed"], survey["participant_id"]), (False, None))
        self.assertIn("user_done", types)


class TestSurveyForm(unittest.TestCase):
    def test_every_question_needs_an_answer_or_skip(self):
        from harness.survey.survey import LIKERT, NASA_TLX
        from harness.ui.survey_form import SKIP, survey_answers
        tlx = {k: None for k, *_ in NASA_TLX}
        likert = {n: None for n, *_ in LIKERT}
        answers, missing = survey_answers(" ", tlx, likert)
        self.assertIsNone(answers)
        self.assertEqual(len(missing), 1 + len(NASA_TLX) + len(LIKERT))
        tlx = {k: SKIP for k in tlx} | {"effort": 55}
        likert = {n: 4 for n in likert} | {6: SKIP}
        answers, missing = survey_answers(" P07 ", tlx, likert)
        self.assertEqual(missing, [])
        self.assertEqual(answers["participant_id"], "P07")
        self.assertEqual((answers["nasa_tlx"]["effort"], answers["nasa_tlx"]["mental_demand"]), (55, None))
        self.assertEqual((answers["likert"][1], answers["likert"][6]), (4, None))
        self.assertEqual(answers["skipped"], [k for k, *_ in NASA_TLX if k != "effort"] + ["likert_6"])
        self.assertNotIn("addendum", answers)

    def test_addendum_needs_choice_and_reason_or_skips(self):
        from harness.survey.survey import LIKERT, NASA_TLX
        from harness.ui.survey_form import CHOICE_LABELS, SKIP, survey_answers
        tlx = {k: 50 for k, *_ in NASA_TLX}
        likert = {n: 4 for n, *_ in LIKERT}
        _, missing = survey_answers("P1", tlx, likert, {"choice": None, "reason": " ", "skip_reason": False})
        self.assertEqual(missing, ["Comparison", "Comparison: why"])
        answers, missing = survey_answers("P1", tlx, likert,
                                          {"choice": CHOICE_LABELS[1], "reason": " Clearer. ", "skip_reason": False})
        self.assertEqual(answers["addendum"], {"choice": "session_2", "reason": "Clearer.", "skipped": []})
        answers, _ = survey_answers("P1", tlx, likert, {"choice": SKIP, "reason": "", "skip_reason": True})
        self.assertEqual(answers["addendum"], {"choice": None, "reason": None, "skipped": ["choice", "reason"]})
        self.assertEqual(answers["skipped"], [])

if __name__ == "__main__":
    unittest.main()
