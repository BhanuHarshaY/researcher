"""score --batch (harness/metrics/batch.py) against fake APIs: the same scores as synchronous
scoring, in rounds, at half the judge price. No API calls."""
import contextlib
import io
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
from harness.metrics import core
from harness.metrics.batch import MAX_ROUNDS, BatchStore, request_key, score_batch
from harness.metrics.judge import (CLAIMS_SCHEMA, CORRECTIONS_SCHEMA, DROP_LIST_EXTRACT_SCHEMA,
                                   EXCLUSION_EXTRACT_SCHEMA, EXCLUSION_GROUNDING_SCHEMA, EXCLUSION_SCHEMA,
                                   REVIEW_STATE_SCHEMA, SCOPE_FLAGS_SCHEMA, Judge)
from harness.metrics.score import main as score_main
from harness.metrics.score import score_run, write_scores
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
    elif schema == SCOPE_FLAGS_SCHEMA:
        listing = section(prompt, "Papers, each with the turn of the assistant message to judge")
        ids = re.findall(r"^- (\S+): \"", listing, flags=re.M)
        out = {"papers": [{"id": i, "presented_as": "outside_scope", "evidence": "x"} for i in ids]}
    elif schema == CORRECTIONS_SCHEMA:
        turns = [int(n) for n in section(prompt, "Researcher messages to label (turns)").split(", ")]
        out = {"messages": [{"turn": n, "correction": True, "rationale": "r"} for n in turns]}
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

    def batch(self, runs, api, wait=True, **kw):
        return score_batch(runs, api=NS(messages=NS(batches=api)), store=self.store, wait=wait, poll_s=0,
                           model=MODEL, log=self.log.append, **kw)

    def test_same_scores_as_synchronous_scoring_at_half_the_judge_price(self):
        sync_run, a, b = make_run(self.root, "sync"), make_run(self.root, "a"), make_run(self.root, "b")
        reward_sync, j_sync = score_run(sync_run, judge=Judge(MODEL, client=SyncClient()))
        api = FakeBatches()
        self.assertEqual(self.batch([a, b], api), 0)
        # Round 1: final state, claims, exclusion probe. Round 2: the claims re-judge. The two runs
        # have the same transcript, so their identical requests went once.
        self.assertEqual([len(x) for x in api.sent], [5, 1])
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
        self.assertEqual([b["counts"] for b in self.store.batches()], [{"succeeded": 5}, {"succeeded": 1}])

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

    def test_dry_run_lists_the_first_round_and_sends_nothing(self):
        run, api = make_run(self.root, "r"), FakeBatches()
        self.assertEqual(self.batch([run], api, dry_run=True), 0)
        self.assertEqual(len(self.log), 2, self.log)
        self.assertEqual(self.log[0],
                         f"{run}: review_state x1, claims x1, exclusion x1, scope_flags x1, corrections x1")
        self.assertTrue(self.log[1].startswith("Dry run: 5 request(s) would go in the next batch"), self.log[1])
        self.assertEqual(api.sent, [])
        self.assertFalse((run / "reward.json").exists())
        self.assertFalse(self.store.root.exists())

    def test_request_keys_are_custom_ids(self):
        key = request_key({"model": MODEL, "messages": [{"role": "user", "content": "x"}]})
        self.assertRegex(key, r"^[0-9a-f]{64}$")
        self.assertEqual(key, request_key({"messages": [{"content": "x", "role": "user"}], "model": MODEL}))


class TestOnlyNew(unittest.TestCase):
    """--only-new on a run scored before the drop list existed: its stored answers are reused as they are, and
    only the drop list's two calls (the paper set before the question, the extraction) go out."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = BatchStore(self.root / "store")
        self.log: list[str] = []
        case = drop_case(self.root / "case")
        patch = mock.patch("harness.metrics.score.CASES_DIR", case.parent)
        patch.start()
        self.addCleanup(patch.stop)
        self.run = self.root / "run"
        self.run.mkdir()
        (self.run / "config.json").write_text(json.dumps({"case": "case"}))
        (self.run / "trajectory.json").write_text(json.dumps(DROP_TRAJECTORY))
        # Scored synchronously by code that had no drop list.
        find = core.classify_followups
        with mock.patch("harness.metrics.core.classify_followups", lambda c: {**find(c), "drop_list": None}):
            reward, j = score_run(self.run, judge=Judge(MODEL, client=SyncClient()))
        write_scores(self.run, reward, j)
        self.stored = self.files()

    def tearDown(self):
        self.tmp.cleanup()

    def files(self) -> dict:
        return {n: (self.run / n).read_text() for n in ("reward.json", "judgments.json")}

    def set_judgments(self, change) -> None:
        j = json.loads(self.stored["judgments.json"])
        change(j)
        (self.run / "judgments.json").write_text(json.dumps(j))

    def batch(self, api, **kw):
        return score_batch([self.run], api=NS(messages=NS(batches=api)), store=self.store, wait=True, poll_s=0,
                           model=MODEL, log=self.log.append, only_new=True, **kw)

    def test_only_the_new_calls_are_sent(self):
        api = FakeBatches()
        self.assertEqual(self.batch(api), 0)
        self.assertEqual([[r["params"]["output_config"]["format"]["schema"] for r in b] for b in api.sent],
                         [[REVIEW_STATE_SCHEMA, DROP_LIST_EXTRACT_SCHEMA]])
        old_j, j = json.loads(self.stored["judgments.json"]), read(self.run, "judgments.json")
        for k in ("judge_model", "final_state", "pre_change_state", "claims", "errors"):
            self.assertEqual(j[k], old_j[k], k)                          # the stored answers, as they were
        self.assertEqual((j["post_change_state"]["upto_turn"], j["drop_list"]["listed"]), (2, ["T006"]))
        n = len(old_j["judge_usage"])
        self.assertEqual(j["judge_usage"][:n], old_j["judge_usage"])
        new = j["judge_usage"][n:]
        self.assertEqual([(u["tag"], u.get("batch")) for u in new],
                         [("review_state", True), ("drop_list_extract", True)])
        old_r, r = json.loads(self.stored["reward.json"]), read(self.run, "reward.json")
        old_extra, extra = old_r.pop("extra_metrics"), r.pop("extra_metrics")
        self.assertEqual(r, old_r)                                          # every core metric as it was
        # The fake judge keeps T006 included, so the one listed drop is wrong.
        self.assertEqual((old_extra["drop_list_f1"], extra["drop_list_f1"]), (None, 0.0))
        self.assertAlmostEqual(extra["cost_usd"] - old_extra["cost_usd"],
                               sum(row_cost(u, {"input": 2.0, "output": 10.0}) for u in new), places=5)
        self.assertFalse((self.run / "cost.json").exists())                 # the run had none
        # A second pass finds nothing new: nothing is sent, and the files come out the same.
        after = self.files()
        self.assertEqual(self.batch(api), 0)
        self.assertEqual((len(api.sent), self.files()), (1, after))

    def test_dry_run_lists_the_new_calls_and_sends_nothing(self):
        api = FakeBatches()
        self.assertEqual(self.batch(api, dry_run=True), 0)
        self.assertEqual(self.log[0], f"{self.run}: review_state x1, drop_list_extract x1")
        self.assertTrue(self.log[1].startswith("Dry run: 2 request(s) would go in the next batch"), self.log[1])
        self.assertEqual(api.sent, [])
        self.assertEqual(self.files(), self.stored)
        self.assertFalse(self.store.root.exists())

    def test_a_missing_older_answer_leaves_the_run_unwritten(self):
        def lose_final_state(j):
            del j["final_state"]

        def lose_a_claim(j):
            j["claims"] = j["claims"][1:]

        for step, change in (("final_state", lose_final_state), ("claims", lose_a_claim)):
            with self.subTest(step=step):
                self.set_judgments(change)
                before, api = self.files(), FakeBatches()
                self.log.clear()
                self.assertEqual(self.batch(api, dry_run=True), 0)
                self.assertIn(f"{self.run}: would not be written, nothing to send: {step}: KeyError", self.log[0])
                self.assertTrue(self.log[-1].startswith("Dry run: 0 request(s)"), self.log[-1])
                self.assertEqual(self.batch(api), 1)
                self.assertEqual(api.sent, [])                                  # its new calls aren't sent
                self.assertEqual(self.files(), before)
                self.assertIn(f"{self.run}: not written: {step}: KeyError", self.log[-1])

    def test_a_failed_new_call_leaves_the_run_unwritten(self):
        api = FakeBatches(fail_schema=DROP_LIST_EXTRACT_SCHEMA)
        self.assertEqual(self.batch(api), 1)
        self.assertEqual([len(b) for b in api.sent], [2, 1])                    # sent once more, then given up
        self.assertEqual(self.files(), self.stored)
        self.assertIn(f"{self.run}: not written: drop_list_extract: JudgeError: batch request errored 2 times",
                      self.log[-1])

    def test_only_new_takes_runs_scored_without_judge_errors(self):
        api = FakeBatches()
        self.set_judgments(lambda j: j["errors"].append({"step": "exclusion", "error": "JudgeError: x"}))
        self.assertEqual(self.batch(api), 1)
        self.assertIn(f"{self.run} (its scoring had judge errors)", self.log[-1])
        (self.run / "judgments.json").unlink()
        self.assertEqual(self.batch(api, dry_run=True), 1)
        self.assertIn(f"{self.run} (no judgments.json)", self.log[-1])
        self.assertEqual(api.sent, [])
        self.assertFalse(self.store.root.exists())
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            score_main(["--only-new", str(self.run)])


class TestOnlyNewScopeAndCorrections(unittest.TestCase):
    """--only-new on a run scored before the scope flags and correction labels existed (the stored baselines):
    only those two calls go out, and the run's stored labels stay as they are."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = BatchStore(self.root / "store")
        self.log: list[str] = []
        self.run = make_run(self.root, "r")
        reward, j = score_run(self.run, judge=Judge(MODEL, client=SyncClient()))
        for k in ("scope_flags", "corrections"):            # as scoring code without steps 6 and 7 wrote them
            del j[k]
        j["judge_usage"] = [u for u in j["judge_usage"] if u["tag"] not in ("scope_flags", "corrections")]
        for k in ("scope_flag_rate", "interventions"):
            del reward["extra_metrics"][k]
        write_scores(self.run, reward, j)
        self.old_r, self.old_j = reward, j

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_their_calls_are_sent(self):
        api = FakeBatches()
        self.assertEqual(score_batch([self.run], api=NS(messages=NS(batches=api)), store=self.store, wait=True,
                                     poll_s=0, model=MODEL, log=self.log.append, only_new=True), 0)
        self.assertEqual([[r["params"]["output_config"]["format"]["schema"] for r in b] for b in api.sent],
                         [[SCOPE_FLAGS_SCHEMA, CORRECTIONS_SCHEMA]])
        j, r = read(self.run, "judgments.json"), read(self.run, "reward.json")
        for k in ("final_state", "claims", "exclusion", "errors"):
            self.assertEqual(j[k], self.old_j[k], k)
        self.assertEqual([u["tag"] for u in j["judge_usage"][len(self.old_j["judge_usage"]):]],
                         ["scope_flags", "corrections"])
        extra = r.pop("extra_metrics")
        self.assertEqual(r, {k: v for k, v in self.old_r.items() if k != "extra_metrics"})
        # The fake judge sets T009 aside and calls turn 2 (no scripted event here) a correction.
        self.assertEqual((extra["scope_flag_rate"], extra["interventions"]), (1.0, 1))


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
