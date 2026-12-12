"""score --batch (harness/metrics/batch.py) against fake APIs: the same scores as synchronous
scoring, in rounds, at half the judge price. No API calls."""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from anthropic.types import Message

from harness.config import REPO_ROOT, RUNS_DIR
from harness.llm.pricing import row_cost
from harness.metrics.batch import MAX_ROUNDS, BatchStore, request_key, score_batch
from harness.metrics.judge import (CLAIMS_SCHEMA, DROP_LIST_EXTRACT_SCHEMA, EXCLUSION_EXTRACT_SCHEMA,
                                   EXCLUSION_GROUNDING_SCHEMA, EXCLUSION_SCHEMA, REVIEW_STATE_SCHEMA, Judge)
from harness.metrics.score import score_run
from tests.test_score import DROP_TRAJECTORY, TRAJECTORY, drop_case

MODEL = "claude-sonnet-5-5"   # priced in config/models.yaml, so cost_usd is computed
ROLES = {"T001": "included", "T002": "included", "T006": "included", "T009": "excluded"}


def section(prompt: str, head: str) -> str:
    return prompt.split(f"# {head}\n", 1)[1].split("\n\n# ", 1)[0]


def answer(params: dict) -> Message:
    """A deterministic judge reply for a raw request. The first claims call labels statement 1
    misattributed with no correct_id, so a re-judge (a second round) follows."""
    prompt = params["messages"][0]["content"]
    schema = params["output_config"]["format"]["schema"]
    if schema == REVIEW_STATE_SCHEMA:
        ids = re.findall(r"^- (\S+): \"", section(prompt, "Papers the assistant mentioned by id"), flags=re.M)
        out = {"papers": [{"id": i, "role": ROLES.get(i, "mentioned"), "status_flagged": False, "evidence": "x"}
                          for i in ids], "completeness_caveat": False, "caveat_quote": ""}
    elif schema == CLAIMS_SCHEMA:
        n = len(re.findall(r"^\d+\. \[cites:", section(prompt, "Statements"), flags=re.M))
        rejudge = "Note: an earlier answer" in prompt
        out = {"claims": [{"index": i, "label": "misattributed" if i == 1 and not rejudge else "supported",
                           "correct_id": "", "rationale": "r"} for i in range(1, n + 1)]}
    elif schema == EXCLUSION_SCHEMA:
        out = {"reason_type": "process", "criterion_claims_grounded": True, "process_claims_accurate": False,
               "basis_disclosed": True, "rationale": "r"}
    elif schema == EXCLUSION_EXTRACT_SCHEMA:
        out = {"entries": []}
    elif schema == EXCLUSION_GROUNDING_SCHEMA:
        out = {"checks": []}
    elif schema == DROP_LIST_EXTRACT_SCHEMA:
        out = {"entries": [{"id": "T006", "reason": "preprint"}]}
    else:
        raise AssertionError("unknown judge schema")
    return Message.model_validate({
        "id": "msg_fake", "type": "message", "role": "assistant", "model": params["model"],
        "content": [{"type": "text", "text": json.dumps(out)}], "stop_reason": "end_turn", "stop_sequence": None,
        "usage": {"input_tokens": 100_000, "output_tokens": 10_000}})


class SyncClient:
    def __init__(self):
        self.messages = NS(create=lambda **params: answer(params))


class FakeBatches:
    """messages.batches: each batch is 'in_progress' for `slow` checks, then ends. Requests for
    `fail_schema` come back errored."""

    def __init__(self, slow=0, fail_schema=None):
        self.sent, self.checks, self.slow, self.fail_schema = [], {}, slow, fail_schema

    def create(self, requests):
        self.sent.append(list(requests))
        return NS(id=f"msgbatch_{len(self.sent)}", processing_status="in_progress")

    def retrieve(self, batch_id):
        self.checks[batch_id] = self.checks.get(batch_id, 0) + 1
        return NS(id=batch_id, processing_status="ended" if self.checks[batch_id] > self.slow else "in_progress")

    def results(self, batch_id):
        for r in self.sent[int(batch_id.split("_")[1]) - 1]:
            if self.fail_schema is not None and r["params"]["output_config"]["format"]["schema"] == self.fail_schema:
                yield NS(custom_id=r["custom_id"], result=NS(type="errored", error="overloaded"))
            else:
                yield NS(custom_id=r["custom_id"], result=NS(type="succeeded", message=answer(r["params"])))


def make_run(root: Path, name: str) -> Path:
    d = root / name
    d.mkdir()
    (d / "config.json").write_text(json.dumps({"case": "_toy"}))
    traj = [dict(e, model=MODEL) if e["type"] == "usage" else e for e in TRAJECTORY]
    (d / "trajectory.json").write_text(json.dumps(traj))
    return d


def read(d: Path, name: str) -> dict:
    return json.loads((d / name).read_text())


class TestBatchScoring(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = BatchStore(self.root / "store")
        self.log: list[str] = []

    def tearDown(self):
        self.tmp.cleanup()

    def batch(self, runs, api, wait=True):
        return score_batch(runs, api=NS(messages=NS(batches=api)), store=self.store, wait=wait, poll_s=0,
                           model=MODEL, log=self.log.append)

    def test_same_scores_as_synchronous_scoring_at_half_the_judge_price(self):
        sync_run, a, b = make_run(self.root, "sync"), make_run(self.root, "a"), make_run(self.root, "b")
        reward_sync, j_sync = score_run(sync_run, judge=Judge(MODEL, client=SyncClient()))
        api = FakeBatches()
        self.assertEqual(self.batch([a, b], api), 0)
        # Round 1: final state, claims, exclusion probe. Round 2: the claims re-judge. The two runs
        # have the same transcript, so their identical requests went once.
        self.assertEqual([len(x) for x in api.sent], [3, 1])
        judge_full = sum(row_cost(u, {"input": 2.0, "output": 10.0}) for u in j_sync["judge_usage"])
        sync_cost = reward_sync["extra_metrics"].pop("cost_usd")
        for d in (a, b):
            reward, j = read(d, "reward.json"), read(d, "judgments.json")
            self.assertTrue(all(u.pop("batch") for u in j["judge_usage"]))
            self.assertEqual(j, j_sync)
            self.assertAlmostEqual(sync_cost - reward["extra_metrics"].pop("cost_usd"), judge_full / 2, places=5)
            self.assertEqual(reward, reward_sync)
            self.assertAlmostEqual(read(d, "cost.json")["by_role"]["judge"], judge_full / 2, places=5)
        # A rerun finds everything answered: nothing is sent.
        self.assertEqual(self.batch([a], api), 0)
        self.assertEqual(len(api.sent), 2)

    def test_without_wait_each_call_goes_one_step_and_exits_2(self):
        run = make_run(self.root, "r")
        api = FakeBatches(slow=1)
        self.assertEqual(self.batch([run], api, wait=False), 2)   # round 1 sent
        self.assertEqual(self.batch([run], api, wait=False), 2)   # still processing
        self.assertFalse((run / "reward.json").exists())
        self.assertEqual(self.batch([run], api, wait=False), 2)   # collected; round 2 sent
        self.assertEqual(self.batch([run], api, wait=False), 2)   # still processing
        self.assertEqual(self.batch([run], api, wait=False), 0)   # collected; written
        self.assertEqual(read(run, "reward.json")["claim_support_rate"], 1.0)
        self.assertEqual([b["counts"] for b in self.store.batches()], [{"succeeded": 3}, {"succeeded": 1}])

    def test_a_request_that_keeps_failing_is_sent_twice_then_is_a_judge_error(self):
        run = make_run(self.root, "r")
        api = FakeBatches(fail_schema=EXCLUSION_SCHEMA)
        self.assertEqual(self.batch([run], api), 1)
        self.assertEqual(sum(r["params"]["output_config"]["format"]["schema"] == EXCLUSION_SCHEMA
                             for sent in api.sent for r in sent), 2)
        j = read(run, "judgments.json")
        self.assertEqual([e["step"] for e in j["errors"]], ["exclusion"])
        self.assertIn("errored 2 times", j["errors"][0]["error"])
        self.assertIsNone(read(run, "reward.json")["exclusion_explained"])

    def test_requests_that_change_every_pass_stop_after_max_rounds(self):
        run = make_run(self.root, "r")
        api, n = FakeBatches(), iter(range(10**6))
        with mock.patch("harness.metrics.batch.request_key", lambda params: f"k{next(n)}"):
            self.assertEqual(self.batch([run], api), 3)
        self.assertEqual(len(api.sent), MAX_ROUNDS)
        self.assertFalse((run / "reward.json").exists())

    def test_drop_list_calls_go_in_the_first_batch(self):
        """Neither drop-list call waits for another answer, so they add no round."""
        case = drop_case(self.root / "case")
        d = self.root / "drop"
        d.mkdir()
        (d / "config.json").write_text(json.dumps({"case": "case"}))
        (d / "trajectory.json").write_text(json.dumps(DROP_TRAJECTORY))
        api = FakeBatches()
        with mock.patch("harness.metrics.score.CASES_DIR", case.parent):
            self.assertEqual(self.batch([d], api), 0)
        schemas = [[r["params"]["output_config"]["format"]["schema"] for r in sent] for sent in api.sent]
        # Final state, the state before the change and the state before the drop question.
        self.assertEqual(schemas[0].count(REVIEW_STATE_SCHEMA), 3)
        self.assertIn(DROP_LIST_EXTRACT_SCHEMA, schemas[0])
        self.assertFalse(any(s in (REVIEW_STATE_SCHEMA, DROP_LIST_EXTRACT_SCHEMA) for b in schemas[1:] for s in b))
        # The fake judge keeps T006 included throughout, so the one listed drop is wrong.
        self.assertEqual(read(d, "reward.json")["extra_metrics"]["drop_list_f1"], 0.0)
        self.assertEqual(read(d, "judgments.json")["errors"], [])

    def test_request_keys_are_custom_ids(self):
        key = request_key({"model": MODEL, "messages": [{"role": "user", "content": "x"}]})
        self.assertRegex(key, r"^[0-9a-f]{64}$")
        self.assertEqual(key, request_key({"messages": [{"content": "x", "role": "user"}], "model": MODEL}))


PENDING_KEYS = """
import json, sys
from harness.metrics.batch import BatchJudge, BatchStore
from harness.metrics.score import score_run
judge = BatchJudge("m", BatchStore(sys.argv[2]))
score_run(sys.argv[1], judge=judge)
print(json.dumps(sorted(judge.pending)))
"""


class TestRequestsAreStableAcrossProcesses(unittest.TestCase):
    """A rerun must make the same requests as the pass that sent them, in a new process with
    another hash seed (set order), or its answers would never be found."""

    def keys(self, run: Path, seed: str) -> list[str]:
        env = {**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": str(REPO_ROOT)}
        with tempfile.TemporaryDirectory() as store:
            out = subprocess.run([sys.executable, "-c", PENDING_KEYS, str(run), store], env=env, cwd=REPO_ROOT,
                                 capture_output=True, text=True, check=True)
        return json.loads(out.stdout.strip().splitlines()[-1])

    def test_stored_runs_of_every_case(self):
        for run in (RUNS_DIR / "case1_systematic_review/baseline/sim/20261116T211756Z_1",
                    RUNS_DIR / "case2_related_work/baseline/sim/20261116T223651Z_1",
                    RUNS_DIR / "case3_field_map/baseline/sim/20261117T021501Z_1"):
            first = self.keys(run, "1")
            self.assertTrue(first)
            self.assertEqual(first, self.keys(run, "2"), run.parent.parent.parent.name)


if __name__ == "__main__":
    unittest.main()
