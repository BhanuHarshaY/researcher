"""Extra metrics (DESIGN.md §7.2): gates, empty replies and cost from the run files. No API calls."""
import json
import tempfile
import unittest
from pathlib import Path

from harness.config import REPO_ROOT, RUNS_DIR
from harness.contracts.gates import GATE_ADAPTER, GateResponse
from harness.llm.pricing import run_cost
from harness.metrics.extra import empty_replies, extra_metrics, gate_metrics, run_cost_usd
from harness.metrics.names import EXTRA_METRICS
from harness.metrics.score import score_run
from harness.metrics.summarize import summarize, to_markdown
from harness.recorder import Recorder
from tests.test_score import TOY, TRAJECTORY, FakeJudge

SAMPLES = REPO_ROOT / "design" / "samples" / "gate_messages.json"
CASE3 = RUNS_DIR / "case3_field_map" / "baseline" / "sim"
PRICES = {"m": {"input": 2.00, "output": 10.00, "cache_write_5m": 2.50, "cache_read": 0.10}}


def recorded_gates() -> list[dict]:
    """The sample gates as the channel records them: a person approves the plan gate
    (waited 5 s), then edits the paper-set gate (41 s on the card)."""
    data = json.loads(SAMPLES.read_text())
    gates = {g["gate_id"]: GATE_ADAPTER.validate_python(g) for g in data["gates"]}
    approve, edit = data["responses"][0], data["responses"][2]
    rec = Recorder(Path(tempfile.gettempdir()) / "not-created")
    rec.gate_request(gates["gplan-t1-r1"], turn=1)
    rec.gate_response(GateResponse.model_validate({**approve, "responder": "human"}), turn=1, waited_s=5.0)
    rec.gate_request(gates["gpaper_set-t1-r1"], turn=1)
    rec.gate_response(GateResponse.model_validate(edit), turn=1)
    return rec.events


class TestGateMetrics(unittest.TestCase):
    def test_recorded_gates(self):
        # 11 plan items (criteria, categories, queries) + 12 paper-set items (papers, sections).
        self.assertEqual(gate_metrics(recorded_gates()), {
            "gate_count": 2, "gate_rounds": 2, "gate_edits": 1, "gate_items_shown": 23, "gate_time_s": 46.0})

    def test_sim_answers_have_no_gate_time(self):
        events = [{**e, "responder": "sim"} if e["type"] == "gate_response" else e for e in recorded_gates()]
        self.assertIsNone(gate_metrics(events)["gate_time_s"])

    def test_the_baseline_has_no_gates(self):
        self.assertEqual(gate_metrics([{"type": "agent_message", "text": "hi"}]), {
            "gate_count": 0, "gate_rounds": 0, "gate_edits": 0, "gate_items_shown": 0, "gate_time_s": None})


class TestEmptyRepliesAndCost(unittest.TestCase):
    def test_empty_replies(self):
        ev = [{"type": "agent_message", "text": "ok"}, {"type": "agent_message", "text": "  \n"},
              {"type": "agent_message", "text": ""}, {"type": "user_message", "text": ""}]
        self.assertEqual(empty_replies(ev), 2)
        self.assertEqual(empty_replies(json.loads((CASE3 / "20261117T023549Z_4" / "trajectory.json").read_text())), 1)

    def test_cost_adds_the_judge(self):
        ev = [{"type": "usage", "role": "agent", "model": "m", "output_tokens": 1_000_000}]
        self.assertAlmostEqual(run_cost_usd(ev, PRICES, [{"input_tokens": 1_000_000}], "m"), 12.0)

    def test_a_model_without_a_price_makes_the_cost_null(self):
        ev = [{"type": "usage", "role": "agent", "model": "other", "output_tokens": 1}]
        self.assertIsNone(run_cost_usd(ev, PRICES))

    def test_stored_case3_run_matches_cost_json_pricing(self):
        run = CASE3 / "20261117T021501Z_1"
        j = json.loads((run / "judgments.json").read_text())
        m = extra_metrics(json.loads((run / "trajectory.json").read_text()),
                          judge_usage=j["judge_usage"], judge_model=j["judge_model"])
        self.assertEqual(m["cost_usd"], run_cost(run)["cost_usd"])
        # 0.8711 when stored, plus 0.0528 for the drop list's two judge calls and 0.0090 for the scope flags call,
        # all at batch price (score --batch --only-new)
        self.assertAlmostEqual(m["cost_usd"], 0.9329, places=3)
        self.assertEqual(m["gate_count"], 0)


class TestScoreAndSummary(unittest.TestCase):
    def test_score_run_writes_extra_metrics(self):
        with tempfile.TemporaryDirectory() as d:
            run = Path(d)
            (run / "config.json").write_text(json.dumps({"case": "_toy"}))
            (run / "trajectory.json").write_text(json.dumps(TRAJECTORY[:-1] + recorded_gates() + TRAJECTORY[-1:]))
            reward, _ = score_run(run, judge=FakeJudge(), case_dir=TOY)
        self.assertEqual(list(reward["extra_metrics"]), EXTRA_METRICS)
        self.assertEqual((reward["extra_metrics"]["gate_rounds"], reward["extra_metrics"]["gate_edits"]), (2, 1))

    def test_summary_lists_extra_metrics_when_runs_have_them(self):
        runs = [{"name": "r1", "reward": {"extra_metrics": {"gate_rounds": 2, "cost_usd": 0.5}}, "included_ids": None},
                {"name": "r2", "reward": {"extra_metrics": {"gate_rounds": 4, "cost_usd": None}}, "included_ids": None}]
        s = summarize(runs)
        self.assertEqual(s["extra_metrics"]["gate_rounds"]["mean"], 3)
        self.assertEqual(s["extra_metrics"]["cost_usd"]["n"], 1)
        self.assertIn("## Extra metrics", to_markdown("c", "proposed", "sim", s, runs))
        self.assertNotIn("extra_metrics", summarize([{"name": "b", "reward": {}, "included_ids": None}]))


if __name__ == "__main__":
    unittest.main()
