"""StreamlitUser and UISession on the shared run function (harness/ui/session.py).

Runs the proposed agent end to end on _toy with the fake provider ($0, no
network), answering the gates the way the page does.
"""
import json
import queue
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness import run
from harness.config import load_models, resolve_models
from harness.ui import gate_edits as ge
from harness.ui.session import StreamlitUser, UISession, turn_activity

FAKE = resolve_models(dict(load_models(), provider="fake"))
WHY = 'Why didn\'t you include "The testing effect in college classrooms: a meta-analysis"?'


def next_item(session, timeout=30):
    return session.user.outbox.get(timeout=timeout)


class TestStreamlitUser(unittest.TestCase):
    def test_first_message_is_the_fixed_prompt(self):
        user = StreamlitUser({"initial_prompt": "  Hello agent  "})
        self.assertEqual(user.next_message(None), "Hello agent")
        self.assertEqual(user.outbox.get_nowait(), {"kind": "user", "text": "Hello agent", "turn": 1, "fixed": True})

    def test_done_and_stop_end_the_conversation(self):
        user = StreamlitUser({"initial_prompt": "x"})
        user.next_message(None)
        user.send("/done")
        self.assertIsNone(user.next_message("reply"))
        user.stop()
        self.assertIsNone(user.next_message("reply 2"))

    def test_stop_while_a_gate_is_open_raises(self):
        from harness.ui.session import Stopped
        user = StreamlitUser({"initial_prompt": "x"})
        user.stop()
        with self.assertRaises(Stopped):
            user.answer_gate(mock.Mock(gate_id="gplan-t1-r1"))


class TestFakeSession(unittest.TestCase):
    """The page's loop, scripted: approve G1, move T009 out at G2, ask why-not, /done."""

    def test_proposed_agent_end_to_end(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d, \
                mock.patch.object(run, "RUNS_DIR", Path(d)):
            session = UISession("_toy", "proposed", FAKE).start()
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
                    session.survey_inbox.put(None)
                elif item["kind"] == "finished":
                    break
            session._thread.join(timeout=30)

            self.assertIsNone(session.error)
            self.assertTrue(item["ok"], item)
            self.assertEqual(seen[0], "user")
            self.assertIn("gate", seen)
            self.assertIn("survey", seen)
            traj = json.loads((Path(item["run_dir"]) / "trajectory.json").read_text())
            config = json.loads((Path(item["run_dir"]) / "config.json").read_text())

        self.assertEqual((config["mode"], config["agent"], config["provider"]), ("human", "proposed", "fake"))
        responses = [e for e in traj if e["type"] == "gate_response"]
        self.assertTrue(responses)
        self.assertTrue(all(e["responder"] == "human" for e in responses))
        self.assertEqual(responses[0]["latency_s"], 1.0)                 # the card's own latency is kept
        users = [e for e in traj if e["type"] == "user_message"]
        self.assertEqual([e["turn"] for e in users], [1, 2])              # gate answers aren't turns
        self.assertEqual(users[1]["text"], WHY)
        self.assertTrue(turn_activity(session.activity, 1))              # tool calls reached the feed

    def test_stop_mid_gate_ends_the_run(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d, \
                mock.patch.object(run, "RUNS_DIR", Path(d)):
            session = UISession("_toy", "proposed", FAKE).start()
            while True:
                item = next_item(session)
                if item["kind"] == "gate":
                    session.stop()
                if item["kind"] == "finished":
                    break
            session._thread.join(timeout=30)
            self.assertFalse(session.running)
            traj = json.loads((Path(item["run_dir"]) / "trajectory.json").read_text())
        # The agent never ends a turn without a reply: the stop is logged, then the run ends as /done.
        types = [e["type"] for e in traj]
        self.assertIn("agent_error", types)
        self.assertEqual(next(e for e in traj if e["type"] == "agent_error")["error_type"], "Stopped")
        self.assertIn("user_done", types)
        self.assertNotIn("gate_response", types)


if __name__ == "__main__":
    unittest.main()
