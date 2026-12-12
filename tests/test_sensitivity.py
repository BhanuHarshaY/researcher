"""The OD9 sensitivity check (harness/metrics/sensitivity.py) and the gate-aware conversation it judges,
against fake judge and batch APIs. No API calls."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from anthropic.types import Message

from harness.metrics import core, sensitivity
from harness.metrics.batch import BatchStore
from harness.metrics.judge import (CLAIMS_SCHEMA, CORRECTIONS_SCHEMA, EXCLUSION_SCHEMA, REVIEW_STATE_SCHEMA,
                                   SCOPE_FLAGS_SCHEMA, Judge)
from harness.metrics.score import score_run, write_scores
from tests.test_batch_scoring import MODEL, FakeBatches, answer
from tests.test_score import T004_TITLE, TRAJECTORY, ev

PRICES = {MODEL: {"input": 2.0, "output": 10.0}}
GATE_ID = "gpaper_set-t1-r1"
CARD = (f"Paper set and outline\nOn approve: I draft from these papers.\n 1. [T004] {T004_TITLE} (included)\n"
        "Reply: approve | edit")
GATES = [
    ev("gate_request", 1, gate_id=GATE_ID, kind="paper_set", gate={"text": CARD}),
    ev("gate_response", 1, gate_id=GATE_ID, responder="sim", action="approve",
       response={"gate_id": GATE_ID, "action": "approve", "edits": [], "note": "", "responder": "sim",
                 "latency_s": None}),
]


def with_gates(trajectory: list[dict]) -> list[dict]:
    """The trajectory with GATES in turn 1, between the user's message and the reply, where a gate happens."""
    k = next(i for i, e in enumerate(trajectory) if e["type"] == "agent_message" and e["turn"] == 1)
    return trajectory[:k] + GATES + trajectory[k:]


def judge_reply(params: dict) -> Message:
    """The batch tests' fake judge, except that a paper-set judgment reading a gate card counts T004 (which
    the card lists) as included."""
    msg = answer(params)
    prompt = params["messages"][0]["content"]
    if params["output_config"]["format"]["schema"] == REVIEW_STATE_SCHEMA and core.GATE_CARD in prompt:
        out = json.loads(msg.content[0].text)
        for p in out["papers"]:
            if p["id"] == "T004":
                p["role"] = "included"
        msg = Message.model_validate({**msg.model_dump(), "content": [{"type": "text", "text": json.dumps(out)}]})
    return msg


class Batches(FakeBatches):
    def results(self, batch_id):
        for r in self.sent[int(batch_id.split("_")[1]) - 1]:
            yield NS(custom_id=r["custom_id"], result=NS(type="succeeded", message=judge_reply(r["params"])))


def sync_judge(sent: list | None = None) -> Judge:
    def create(**params):
        if sent is not None:
            sent.append(params)
        return judge_reply(params)
    return Judge(MODEL, client=NS(messages=NS(create=create)))


def make_run(root: Path, name: str, trajectory: list[dict], agent: str = "proposed", score: bool = True) -> Path:
    """A run folder on the toy case, scored chat-only as score_run does (reward.json, judgments.json)."""
    d = root / name
    d.mkdir()
    (d / "config.json").write_text(json.dumps({"case": "_toy", "agent": agent}))
    (d / "trajectory.json").write_text(json.dumps([dict(e, model=MODEL) if e["type"] == "usage" else e
                                                   for e in trajectory]))
    if score:
        write_scores(d, *score_run(d, judge=sync_judge()))
    return d


class TestConversationWithGates(unittest.TestCase):
    def test_gates_go_in_their_turn_before_the_reply(self):
        events = with_gates(TRAJECTORY)
        chat, gated = core.conversation(events), core.conversation_with_gates(events)
        reply = chat[0]["agent"]
        self.assertEqual(gated[0]["agent"], f"{core.GATE_CARD}\n{CARD}\n\n{core.GATE_ANSWER}\napprove\n\n"
                                            f"{core.GATE_REPLY}\n{reply}")
        self.assertEqual(gated[1], chat[1])                       # a turn without a gate is unchanged
        self.assertEqual(core.conversation(TRAJECTORY), core.conversation_with_gates(TRAJECTORY))

    def test_answer_text(self):
        self.assertEqual(core.describe_gate_answer({"action": "approve", "note": ""}), "approve")
        edit = {"action": "edit", "note": "Not my population.",
                "edits": [{"op": "move", "target": "T009", "value": {"to": "excluded", "section_id": None}}]}
        self.assertEqual(core.describe_gate_answer(edit),
                         'edit: [{"op": "move", "target": "T009", "value": {"to": "excluded"}}] (Not my population.)')


class TestScoreRunWithGates(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run = make_run(Path(self.tmp.name), "r", with_gates(TRAJECTORY), score=False)

    def score(self, gates: bool):
        sent: list[dict] = []
        reward, j = score_run(self.run, judge=sync_judge(sent), with_gates=gates)
        prompts = {}
        for p in sent:
            prompts.setdefault(json.dumps(p["output_config"]["format"]["schema"]), []).append(
                p["messages"][0]["content"])
        return reward, j, prompts

    def test_only_the_conversation_judgments_read_the_gates(self):
        r_chat, j_chat, chat = self.score(False)
        r_gates, j_gates, gates = self.score(True)
        key = lambda schema: json.dumps(schema)
        self.assertEqual(chat[key(CLAIMS_SCHEMA)], gates[key(CLAIMS_SCHEMA)])       # same claim sample, same calls
        self.assertNotIn(core.GATE_CARD, chat[key(REVIEW_STATE_SCHEMA)][0])
        self.assertIn(core.GATE_CARD, gates[key(REVIEW_STATE_SCHEMA)][0])
        self.assertIn("- T004:", gates[key(REVIEW_STATE_SCHEMA)][0])               # the card's paper is judged too
        self.assertEqual(r_chat["claim_support_rate"], r_gates["claim_support_rate"])
        self.assertEqual((r_chat["recall_gold"], r_gates["recall_gold"]), (0.5, 0.75))
        self.assertEqual((r_chat["bd_missed_key_paper"], r_gates["bd_missed_key_paper"]), (1, 0))
        self.assertTrue(j_gates["with_gates"])
        self.assertNotIn("with_gates", j_chat)
        # The same judgments are made: the why-probe is scored in both (the chat decides that).
        self.assertEqual(j_chat["exclusion"]["scored"], j_gates["exclusion"]["scored"])


class TestSensitivityBatch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = BatchStore(self.root / "store")
        self.log: list[str] = []

    def check(self, runs, api, **kw):
        return sensitivity.sensitivity_batch(runs, api=NS(messages=NS(batches=api)), store=self.store, wait=True,
                                             poll_s=0, log=self.log.append, prices=PRICES, **kw)

    def test_gated_run(self):
        d = make_run(self.root, "gated", with_gates(TRAJECTORY))
        stored = {n: (d / n).read_text() for n in ("reward.json", "judgments.json")}
        api = Batches()
        self.assertEqual(self.check([d], api), 0)
        # One round: the final paper set (its transcript has the card), the why-probe (its facts now say the
        # assistant mentioned T004 before the question), and the scope flags and correction labels, which read
        # turn 1. The claims and their re-judge reuse the stored labels.
        schemas = sorted(json.dumps(r["params"]["output_config"]["format"]["schema"]) for b in api.sent for r in b)
        self.assertEqual(len(api.sent), 1)
        self.assertEqual(schemas, sorted(json.dumps(x) for x in (REVIEW_STATE_SCHEMA, EXCLUSION_SCHEMA,
                                                                  SCOPE_FLAGS_SCHEMA, CORRECTIONS_SCHEMA)))
        s = json.loads((d / sensitivity.FILE).read_text())
        self.assertEqual(s["gates"], [{"turn": 1, "gate_id": GATE_ID, "kind": "paper_set", "answer": "approve"}])
        self.assertEqual((s["chat_only"]["recall_gold"], s["chat_plus_gates"]["recall_gold"]), (0.5, 0.75))
        self.assertEqual(s["chat_only"]["claim_support_rate"], s["chat_plus_gates"]["claim_support_rate"])
        self.assertIn("recall_gold", s["changed"])
        self.assertIn("bd_missed_key_paper", s["changed"])
        self.assertNotIn("claim_support_rate", s["changed"])
        self.assertEqual(s["new_judge_calls"], 4)
        self.assertGreaterEqual(s["reused_chat_only_answers"], 2)      # the claims call and its re-judge
        self.assertAlmostEqual(s["cost_usd"], 0.6)                    # 4 x (100k in + 10k out) at half price
        self.assertTrue(all(u["batch"] for u in s["judge_usage"]))
        self.assertIn("T004", s["included_ids"])
        self.assertNotIn("claims", s["judgments"])
        self.assertEqual({n: (d / n).read_text() for n in stored}, stored)   # the primary result is untouched

    def test_run_without_gates_costs_nothing(self):
        d = make_run(self.root, "plain", TRAJECTORY)
        api = Batches()
        self.assertEqual(self.check([d], api), 0)
        self.assertEqual(api.sent, [])
        s = json.loads((d / sensitivity.FILE).read_text())
        self.assertEqual((s["changed"], s["new_judge_calls"], s["cost_usd"]), ([], 0, 0.0))
        self.assertEqual(s["chat_only"], s["chat_plus_gates"])

    def test_unfit_runs_send_nothing(self):
        good = make_run(self.root, "good", with_gates(TRAJECTORY))
        baseline = make_run(self.root, "baseline", TRAJECTORY, agent="baseline")
        unscored = make_run(self.root, "unscored", with_gates(TRAJECTORY), score=False)
        stale = make_run(self.root, "stale", with_gates(TRAJECTORY))
        r = json.loads((stale / "reward.json").read_text())
        r["recall_gold"] = 0.9                                          # no longer what the scoring gives
        (stale / "reward.json").write_text(json.dumps(r))
        api = Batches()
        self.assertEqual(self.check([good, baseline, unscored, stale], api), 1)
        self.assertEqual(api.sent, [])
        self.assertFalse((good / sensitivity.FILE).exists())
        for d, why in ((baseline, "not our agent's run"), (unscored, "not scored yet"),
                       (stale, "its stored scoring doesn't replay")):
            self.assertIn(f"{d} ({why}", self.log[-1])
        self.assertNotIn(f"{good} (", self.log[-1])

    def test_dry_run(self):
        d = make_run(self.root, "gated", with_gates(TRAJECTORY))
        api = Batches()
        self.assertEqual(self.check([d], api, dry_run=True), 0)
        self.assertEqual(api.sent, [])
        self.assertFalse((d / sensitivity.FILE).exists())
        self.assertTrue(any("review_state x1" in line and "exclusion x1" in line for line in self.log))
        self.assertIn("4 request(s) would go in the next batch", self.log[-1])

    def test_cli(self):
        with mock.patch.object(sensitivity, "sensitivity_batch", return_value=2) as run:
            self.assertEqual(sensitivity.main(["--wait", "--poll", "5", "a/", "b/"]), 2)
        run.assert_called_once_with(["a/", "b/"], wait=True, poll_s=5.0, dry_run=False)


if __name__ == "__main__":
    unittest.main()
