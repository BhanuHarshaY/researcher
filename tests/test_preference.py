"""preference.py: report_preference, the blind pairwise judge on final reports, with a fake Batch API; and its
row in compare.py's case table."""
import json
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

import yaml
from anthropic.types import Message

from harness.config import CASES_DIR
from harness.metrics import compare, preference
from harness.metrics.batch import BatchStore
from harness.metrics.judge import PREFERENCE_SCHEMA, PREFERENCE_TASK, Judge
from harness.metrics.names import null_reward
from tests.test_batch_scoring import FakeBatches
from tests.test_compare import C3, PRICES, make_fixture

MODEL = "claude-sonnet-5-5"
JUDGE_PRICES = {MODEL: {"input": 2.0, "output": 10.0}}   # $ per MTok
SPECS = {c: yaml.safe_load((CASES_DIR / c / "case.yaml").read_text())
         for c in ("case1_systematic_review", "case2_related_work", C3)}


def judge_reply(params: dict) -> Message:
    """A fake judge: prefers the report that says STRONG (a tie when both or neither do), except that it always
    picks Report A when either report says BIASED, as a judge with a position bias would."""
    prompt = params["messages"][0]["content"]
    a = prompt.split("<report_a>", 1)[1].split("</report_a>", 1)[0]
    b = prompt.split("<report_b>", 1)[1].split("</report_b>", 1)[0]
    if "BIASED" in a + b:
        v = "A"
    else:
        v = "tie" if ("STRONG" in a) == ("STRONG" in b) else "A" if "STRONG" in a else "B"
    return Message.model_validate({
        "id": "msg_fake", "type": "message", "role": "assistant", "model": params["model"],
        "content": [{"type": "text", "text": json.dumps({"preference": v, "rationale": "r"})}],
        "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": 10_000, "output_tokens": 200}})


class Batches(FakeBatches):
    def results(self, batch_id):
        for r in self.sent[int(batch_id.split("_")[1]) - 1]:
            yield NS(custom_id=r["custom_id"], result=NS(type="succeeded", message=judge_reply(r["params"])))


def ev(type_, turn, **kw):
    return {"type": type_, "ts": "2026-12-10T10:00:00+00:00", "turn": turn, **kw}


def make_run(runs: Path, agent: str, name: str, replies: dict[int, str]):
    """A case 3 sim run whose agent replied replies[turn] to user turn `turn` (turn 3 is the drop question)."""
    d = runs / C3 / agent / "sim" / name
    d.mkdir(parents=True)
    events = []
    for turn in (1, 2, 3):
        events += [ev("user_message", turn, source="sim", text=f"message {turn}"),
                   ev("agent_message", turn, text=replies.get(turn, ""))]
    (d / "trajectory.json").write_text(json.dumps(events + [ev("run_end", None, ok=True)]))
    (d / "reward.json").write_text(json.dumps(null_reward()))
    (d / "config.json").write_text(json.dumps({"started_at": f"{name[:4]}-{name[4:6]}-{name[6:8]}T10:00:00+00:00"}))


class TestFinalReport(unittest.TestCase):
    def test_report_turns_and_requests_of_the_cases(self):
        c1, c2, c3 = SPECS.values()
        self.assertEqual(preference.report_turns(c1), {1, 2, 3})      # the opening request, two criteria reveals
        self.assertEqual(preference.report_turns(c2), {1, 2, 5})      # ... a reveal and the final version
        self.assertEqual(preference.report_turns(c3), {1, 2})         # ... the criteria change
        self.assertEqual(preference.requests(c3), [c3["initial_prompt"].strip(),
                                                   c3["script"]["followups"][0]["message"].strip()])
        self.assertEqual(len(preference.requests(c1)), 3)              # no why-question, no exclusion list
        self.assertFalse(any("{" in r for r in preference.requests(c1)))
        self.assertEqual(len(preference.requests(c2)), 4)              # the contrast paragraph is a request

    def test_last_non_empty_reply_to_a_report_request(self):
        events = [ev("user_message", 1, text="q"), ev("agent_message", 1, text="first map"),
                  ev("user_message", 2, text="narrow"), ev("agent_message", 2, text="narrowed map"),
                  ev("user_message", 3, text="which did you drop?"), ev("agent_message", 3, text="I dropped W1.")]
        self.assertEqual(preference.final_report(events, {1, 2}), {"turn": 2, "text": "narrowed map"})
        events[3]["text"] = "  "                                       # an empty reply: the first map stands
        self.assertEqual(preference.final_report(events, {1, 2}), {"turn": 1, "text": "first map"})
        events[1]["text"] = ""
        self.assertIsNone(preference.final_report(events, {1, 2}))     # the drop answer is not a report


class TestPreferenceBatch(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.runs, self.cases = root / "runs", root / "cases"
        (self.cases / C3).mkdir(parents=True)
        (self.cases / C3 / "case.yaml").write_text(yaml.safe_dump(SPECS[C3]))
        make_run(self.runs, "proposed", "20261210T100001Z_1", {1: "map", 2: "STRONG narrowed map"})
        make_run(self.runs, "proposed", "20261210T100002Z_2", {1: "map", 2: "narrowed map", 3: "STRONG drops"})
        make_run(self.runs, "baseline", "20261116T100001Z_1", {1: "map", 2: "another narrowed map"})
        make_run(self.runs, "baseline", "20261116T100002Z_2", {2: "BIASED narrowed map"})
        self.store = BatchStore(root / "store")
        self.log: list[str] = []
        self.path = self.runs / C3 / "report_preference_sim.json"

    def batch(self, api, **kw):
        return preference.preference_batch((C3,), runs_dir=self.runs, cases_dir=self.cases,
                                           api=NS(messages=NS(batches=api)), store=self.store, poll_s=0,
                                           model=MODEL, log=self.log.append, prices=JUDGE_PRICES, **kw)

    def test_all_pairs_in_both_orders(self):
        api = Batches()
        self.assertEqual(self.batch(api, wait=True), 0)
        self.assertEqual([len(b) for b in api.sent], [8])               # 2 x 2 pairs, each in both orders
        doc = json.loads(self.path.read_text())
        s = doc["summary"]
        # STRONG wins both orders (1); BIASED makes the order decide (0.5, a flip); plain against plain ties (0.5).
        self.assertEqual((s["report_preference"], s["n_scored"]), (0.625, 4))
        self.assertEqual((s["ours_preferred"], s["baseline_preferred"], s["even"], s["order_flips"]), (1, 0, 3, 2))
        self.assertEqual(s["run_scores"], {"proposed": {"20261210T100001Z_1": 0.75, "20261210T100002Z_2": 0.5},
                                           "baseline": {"20261116T100001Z_1": 0.25, "20261116T100002Z_2": 0.5}})
        # The report is the reply to the criteria change, not to the drop question (run 2's STRONG is in turn 3).
        self.assertEqual(doc["reports"]["proposed"]["20261210T100002Z_2"], {"turn": 2, "chars": 12})
        self.assertEqual(doc["report_turns"], [1, 2])
        self.assertEqual(doc["judge_usage"][0]["tag"], "report_preference")
        self.assertTrue(all(u["batch"] for u in doc["judge_usage"]))
        self.assertAlmostEqual(doc["cost_usd"], 8 * (10_000 * 2 + 200 * 10) / 2 / 1e6)   # Batch: half price

    def test_the_judge_is_blind_and_sees_the_requests(self):
        api = Batches()
        self.batch(api, wait=True)
        params = api.sent[0][0]["params"]
        prompt = params["messages"][0]["content"]
        self.assertEqual(params["output_config"]["format"]["schema"], PREFERENCE_SCHEMA)
        for part in (SPECS[C3]["initial_prompt"].strip(), SPECS[C3]["script"]["followups"][0]["message"].strip(),
                     PREFERENCE_TASK):
            self.assertIn(part, prompt)
        self.assertNotIn("Which papers from your first map", prompt)    # the drop question is a probe
        for word in ("proposed", "baseline", "2026121", "2026111"):     # no agent or run names
            self.assertNotIn(word, prompt)
        # Both orders: each report appears once as A and once as B.
        a_texts = {p["params"]["messages"][0]["content"].split("<report_a>\n", 1)[1].split("\n</report_a>")[0]
                   for p in api.sent[0]}
        self.assertIn("STRONG narrowed map", a_texts)
        self.assertIn("BIASED narrowed map", a_texts)

    def test_without_wait_it_submits_then_collects(self):
        api = Batches()
        self.assertEqual(self.batch(api), 2)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.batch(api), 0)
        self.assertEqual(len(api.sent), 1)                                # nothing sent twice
        self.assertTrue(self.path.exists())

    def test_dry_run_sends_and_writes_nothing(self):
        api = Batches()
        self.assertEqual(self.batch(api, dry_run=True), 0)
        self.assertIn("8 request(s) would go in the next batch", self.log[-1])
        self.assertEqual(api.sent, [])
        self.assertFalse(self.path.exists())

    def test_a_run_without_a_report_loses_without_a_call(self):
        make_run(self.runs, "proposed", "20261210T100003Z_3", {3: "I dropped nothing."})
        api = Batches()
        self.assertEqual(self.batch(api, wait=True), 0)
        self.assertEqual([len(b) for b in api.sent], [8])
        doc = json.loads(self.path.read_text())
        auto = [p for p in doc["comparisons"] if "auto" in p]
        self.assertEqual({(p["auto"], p["score"]) for p in auto}, {("only the baseline has a report", 0.0)})
        self.assertEqual(doc["summary"]["run_scores"]["proposed"]["20261210T100003Z_3"], 0.0)
        self.assertEqual(doc["summary"]["decided_without_judge"], 2)

    def test_matched_pairs(self):
        api = Batches()
        self.assertEqual(self.batch(api, wait=True, pairs="matched"), 0)
        self.assertEqual([len(b) for b in api.sent], [4])
        doc = json.loads(self.path.read_text())
        self.assertEqual([(p["ours"][-1], p["baseline"][-1]) for p in doc["comparisons"]], [("1", "1"), ("2", "2")])
        self.assertEqual(doc["pairs"], "matched")

    def test_nothing_to_compare(self):
        api = Batches()
        self.assertEqual(preference.preference_batch(("case2_related_work",), runs_dir=self.runs,
                                                     cases_dir=CASES_DIR, api=NS(messages=NS(batches=api)),
                                                     store=self.store, model=MODEL, log=self.log.append), 0)
        self.assertIn("nothing to compare", self.log[0])
        self.assertEqual(api.sent, [])


class TestJudgeRequest(unittest.TestCase):
    def test_request(self):
        sent = {}

        def create(**kw):
            sent.update(kw)
            return NS(content=[NS(type="text", text=json.dumps({"preference": "tie", "rationale": "r"}))],
                      stop_reason="end_turn", usage=NS(input_tokens=1, output_tokens=1, cache_read_input_tokens=0,
                                                       cache_creation_input_tokens=0))

        judge = Judge("judge-model", client=NS(messages=NS(create=create)))
        out = judge.report_preference(["Map the field.", "Keep only dementia."], "# Map\nA text", "# Map\nB text")
        self.assertEqual(out, {"preference": "tie", "rationale": "r"})
        prompt = sent["messages"][0]["content"]
        self.assertIn("1. Map the field.\n\n2. Keep only dementia.", prompt)
        self.assertIn("<report_a>\n# Map\nA text\n</report_a>", prompt)
        self.assertIn("<report_b>\n# Map\nB text\n</report_b>", prompt)
        self.assertEqual(judge.usage[0]["tag"], "report_preference")


class TestCompareRow(unittest.TestCase):
    """compare.py adds report_preference to the case table when the file covers the runs it compares."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.runs, self.cases = make_fixture(Path(self._tmp.name))

    def write(self, ours=("20261210T100001Z_1", "20261210T100002Z_2")):
        base = ("20261116T100001Z_1", "20261116T100002Z_2")
        scores = {"proposed": dict(zip(ours, (0.75, 0.5))), "baseline": dict(zip(base, (0.25, 0.5)))}
        (self.runs / C3 / "report_preference_sim.json").write_text(json.dumps({
            "runs": {"proposed": list(ours), "baseline": list(base)}, "pairs": "all",
            "summary": {"run_scores": scores, "n_scored": 4, "ours_preferred": 1, "baseline_preferred": 0,
                        "even": 3, "order_flips": 2}}))

    def test_row_and_note(self):
        self.write()
        d = compare.build(runs_dir=self.runs, cases_dir=self.cases, prices=PRICES)
        c = d["cases"][C3]
        self.assertEqual((c["baseline"]["report_preference"]["mean"], c["proposed"]["report_preference"]["mean"]),
                         (0.375, 0.625))
        self.assertEqual(c["differences"]["report_preference"], 0.25)
        md = compare.render(d)
        self.assertIn("| `report_preference` | 0.375 ± 0.177 (2) | 0.625 ± 0.177 (2) | +0.25 |", md)
        self.assertIn("Over 4 pairs (all), ours was preferred in 1, the baseline in 0 and neither in 3, 2 of them "
                      "because the order decided the verdict.", md)
        case1 = "\n".join(compare.render_case("case1_systematic_review", d["cases"]["case1_systematic_review"]))
        self.assertNotIn("report_preference", case1)                   # no file for case 1

    def test_other_runs_are_left_out_with_a_warning(self):
        self.write(ours=("20261210T100001Z_1", "20261210T999999Z_9"))
        d = compare.build(runs_dir=self.runs, cases_dir=self.cases, prices=PRICES)
        self.assertNotIn("report_preference", d["cases"][C3]["proposed"])
        self.assertTrue(any("report_preference was judged on other runs" in w for w in d["warnings"]))


if __name__ == "__main__":
    unittest.main()
