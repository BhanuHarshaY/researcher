"""The cost dashboard (harness/metrics/cost_dashboard.py, DESIGN.md §9, OD22): spending per budget and item,
the calibration runs, and the projection with §9's cut order. Synthetic runs use round prices: on Claude
1M input tokens cost $2 and 1M output tokens $10; on Gemini $1 each."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from harness.config import RUNS_DIR
from harness.llm.pricing import run_cost
from harness.metrics import cost_dashboard as cd

PRICES = {"claude-sonnet-5-5": {"input": 2.0, "output": 10.0}, "gemini-3.8-flash": {"input": 1.0, "output": 1.0},
          "fake": {"input": 0.0, "output": 0.0}}
CLAUDE, GEMINI = "claude-sonnet-5-5", "gemini-3.8-flash"
AGENT_2 = ("agent", CLAUDE, 500_000, 100_000)       # $2.00
SIM_007 = ("sim_user", CLAUDE, 10_000, 5_000)       # $0.07
CLAIMS = ("claims", 100_000, 20_000)                # $0.40, $0.20 through Batch
STATE = ("review_state", 50_000, 10_000)            # $0.20, $0.10 through Batch


def make_run(root: Path, rel: str, *, case, agent, mode, model, started, usage=(), judge=(), batch=True,
             ok=True, events=(), cfg=None, judge_model=CLAUDE) -> Path:
    d = root / rel
    d.mkdir(parents=True)
    (d / "config.json").write_text(json.dumps({"case": case, "agent": agent, "mode": mode, "agent_model": model,
                                               "started_at": started, **(cfg or {})}))
    ev = [{"type": "usage", "ts": started, "role": r, "model": m, "input_tokens": i, "output_tokens": o}
          for r, m, i, o in usage]
    (d / "trajectory.json").write_text(json.dumps(ev + list(events) + [{"type": "run_end", "ok": ok, "ts": started}]))
    if judge:
        rows = [{"tag": t, "input_tokens": i, "output_tokens": o, **({"batch": True} if b else {})}
                for t, i, o, b in [(*j, batch) if len(j) == 3 else j for j in judge]]
        (d / "judgments.json").write_text(json.dumps({"judge_model": judge_model, "judge_usage": rows}))
    return d


def make_runs(root: Path) -> None:
    dev = "dev1_school_meal_nudges"
    # a stored baseline: its run and first scoring came before the budget, a Batch judge addition after
    make_run(root, "case3_field_map/baseline/sim/r1", case="case3_field_map", agent="baseline", mode="sim",
             model=CLAUDE, started="2026-11-17T02:15:01+00:00", usage=[AGENT_2],
             judge=[(*CLAIMS, False), ("drop_list_extract", 50_000, 10_000, True)])         # 2.40 before; 0.10 after
    # a dev run on Gemini, scored by the Claude judge through Batch
    make_run(root, f"{dev}/proposed/sim/g1", case=dev, agent="proposed", mode="sim", model=GEMINI,
             started="2026-12-05T00:00:00+00:00", usage=[("agent", GEMINI, 1_000_000, 0)],
             judge=[CLAIMS, STATE])                                                         # gemini 1.00; claude 0.30
    # calibration: one complete run with gate fallbacks, one stopped by the cost guard before scoring
    make_run(root, f"{dev}/proposed/sim/c1", case=dev, agent="proposed", mode="sim", model=CLAUDE,
             started="2026-12-12T01:00:00+00:00", usage=[AGENT_2, SIM_007], judge=[CLAIMS, STATE],
             events=[{"type": "sim_gate_fallback", "reason": "api_error"}] * 2 + [{"type": "llm_fallback"}])
    make_run(root, f"{dev}/proposed/sim/c2", case=dev, agent="proposed", mode="sim", model=CLAUDE,
             started="2026-12-12T02:00:00+00:00", usage=[("agent", CLAUDE, 1_000_000, 100_000)], ok=False,
             events=[{"type": "stopped_by_cost", "cost_usd": 3.0, "max_cost_usd": 2.5}],
             cfg={"stopped_by_cost": True})                                                 # 3.00
    # a final run on case 3, not scored yet
    make_run(root, "case3_field_map/proposed/sim/f1", case="case3_field_map", agent="proposed", mode="sim",
             model=CLAUDE, started="2026-12-13T00:00:00+00:00", usage=[AGENT_2, SIM_007],
             cfg={"freeze_tag": "freeze-v1"})                                               # 2.07
    # a user-study session; a human session on the dev case on Claude; the interface pilot on Gemini
    make_run(root, "case1_systematic_review/baseline/human/h1", case="case1_systematic_review", agent="baseline",
             mode="human", model=CLAUDE, started="2026-12-13T01:00:00+00:00",
             usage=[("agent", CLAUDE, 500_000, 0)])                                         # 1.00
    make_run(root, f"{dev}/baseline/human/h2", case=dev, agent="baseline", mode="human", model=CLAUDE,
             started="2026-12-06T00:00:00+00:00", usage=[("agent", CLAUDE, 100_000, 0)])   # 0.20, other
    make_run(root, f"{dev}/proposed/human/p1", case=dev, agent="proposed", mode="human", model=GEMINI,
             started="2026-12-07T00:00:00+00:00", usage=[("agent", GEMINI, 500_000, 0)])   # gemini 0.50
    # a fake _toy run costs nothing
    make_run(root, "_toy/proposed/sim/t1", case="_toy", agent="proposed", mode="sim", model="fake",
             started="2026-12-12T00:00:00+00:00", usage=[("agent", "fake", 1000, 1000)], judge=[CLAIMS],
             judge_model="fake")


class TestDashboard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        make_runs(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, **kw):
        return cd.build([self.root], prices=PRICES, **kw)

    def test_spending_by_budget_and_item(self):
        d = self.build()
        claude = {k: (round(v["usd"], 6), v["runs"]) for k, v in d["claude"]["items"].items()}
        self.assertEqual(claude, {"calibration": (5.37, 2), "final": (2.07, 1), "judge_additions": (0.1, 1),
                                  "sensitivity": (0.0, 0), "user_study": (1.0, 1), "other": (0.5, 2)})
        self.assertAlmostEqual(d["claude"]["spent"], 9.04)
        self.assertAlmostEqual(d["claude"]["left"], 45.96)
        self.assertAlmostEqual(d["claude"]["before_budget"]["usd"], 2.40)
        gemini = {k: (round(v["usd"], 6), v["runs"]) for k, v in d["gemini"]["items"].items()}
        self.assertEqual(gemini, {"development": (1.0, 1), "interface_pilot": (0.5, 1)})
        self.assertAlmostEqual(d["gemini"]["left"], 38.5)
        self.assertEqual(d["runs"], 9)

    def test_calibration_runs(self):
        d = self.build()
        runs = {Path(r["path"]).name: r for r in d["calibration"]}
        self.assertEqual(set(runs), {"c1", "c2"})
        self.assertEqual(runs["c1"]["status"], "done")
        self.assertEqual(runs["c1"]["flags"], {"sim_gate_fallbacks": {"api_error": 2}, "llm_fallbacks": 1,
                                               "errors": 0})
        self.assertAlmostEqual(runs["c1"]["total_batch"], 2.37)
        self.assertEqual(runs["c2"]["status"], "stopped by cost")
        self.assertFalse(runs["c2"]["scored"])
        text = cd.render(d)
        self.assertIn("gate fallbacks: api_error 2; LLM fallbacks: 1", text)
        self.assertIn("| stopped by cost | 3.00 | 0.00 | not scored |", text)

    def test_projection_measures_and_applies_the_cut_order(self):
        p = self.build()["projection"]
        b = p["basis"]
        # agent and sim user from the complete calibration and final runs; the judge from the two judged runs
        self.assertAlmostEqual(b["agent_sim"], 2.07)
        self.assertAlmostEqual(b["judge"], 0.30)
        self.assertAlmostEqual(b["sensitivity_per_run"], 0.10)     # review_state only: the claims aren't re-judged
        self.assertAlmostEqual(b["per_run"], 2.37)
        self.assertAlmostEqual(p["session_usd"], 1.0)
        lines = {line["item"]: (line["units"], round(line["usd"], 6)) for line in p["lines"]}
        self.assertEqual(lines, {"calibration": (4, 9.48), "final": (14, 33.18), "sensitivity": (15, 1.5),
                                 "judge_additions": (None, 1.9), "user_study": (5, 5.0)})
        self.assertFalse(p["fits"])
        self.assertAlmostEqual(p["short"], 51.06 - 45.96)
        self.assertAlmostEqual(p["calibration_cut"], 2.37)          # 4 calibration runs instead of 5
        self.assertAlmostEqual(p["short_after_cuts"], 48.69 - 45.96)
        self.assertEqual(p["final_affordable"], 12)                 # (45.96 - 15.51) // 2.37
        text = cd.render(self.build())
        self.assertIn("**Short by $5.10.**", text)
        self.assertIn("3. Use 4 calibration runs instead of 5: saves $2.37.", text)
        self.assertIn("the money left buys 12 of the 14 final runs still to do.", text)

    def test_console_figure_and_what_if(self):
        p = self.build(claude_spent=1.0)["projection"]
        self.assertTrue(p["fits"])
        self.assertAlmostEqual(p["spare"], 54.0 - 51.06)
        self.assertEqual(p["extra_participants"], 1)                # $2.00 per extra participant
        d = self.build(claude_spent=12.0)
        self.assertIn("Spent: $12.00 by the console ($9.04 of it is on this disk, $2.96 isn't).", cd.render(d))
        p = self.build(per_run_usd=1.0)["projection"]
        self.assertEqual(p["basis"]["per_run"], 1.0)
        self.assertAlmostEqual(p["need"], 4 + 14 + 1.5 + 1.9 + 5.0)
        self.assertEqual(self.build(per_run_usd=1.0, calibration_runs=1)["projection"]["lines"][0]["units"], 0)

    def test_design_estimates_stand_in_when_nothing_is_measured(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_run(Path(tmp), "case1_systematic_review/baseline/sim/r1", case="case1_systematic_review",
                     agent="baseline", mode="sim", model=CLAUDE, started="2026-11-16T00:00:00+00:00",
                     usage=[AGENT_2], judge=[(*CLAIMS, False)])
            p = cd.build([tmp], prices=PRICES)["projection"]
        b = p["basis"]
        self.assertAlmostEqual(b["per_run"], 1.55 + 0.07 + 0.15)
        self.assertEqual(b["agent_sim_source"], "§9's estimate: no complete proposed run on Claude here yet")
        self.assertEqual(b["judge_source"], "§9's estimate")
        self.assertAlmostEqual(p["need"], 5 * 1.77 + 15 * 1.77 + 2.5 + 2.0 + 6 * 1.15)
        self.assertTrue(p["fits"])

    def test_cli_writes_both_files_and_checks_its_arguments(self):
        with tempfile.TemporaryDirectory() as out, contextlib.redirect_stdout(io.StringIO()) as stdout, \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cd.main([str(self.root), "--out", out, "--claude-spent", "9.04"]), 0)
            self.assertTrue(stdout.getvalue().startswith("# Cost dashboard"))
            self.assertEqual((Path(out) / "dashboard.md").read_text(), stdout.getvalue())
            data = json.loads((Path(out) / "dashboard.json").read_text())
            self.assertEqual(data["claude"]["console"], 9.04)
            for bad in (["--per-run-usd", "-1"], [str(self.root / "nowhere")]):
                with self.assertRaises(SystemExit) as e:
                    cd.main(bad)
                self.assertEqual(e.exception.code, 2)


class TestStoredRuns(unittest.TestCase):
    def test_case3_baselines_cost_what_pricing_says(self):
        """The stored case 3 baseline runs started before the budget: each costs what pricing.run_cost
        says, and only their Batch judge calls count against the Claude budget."""
        root = RUNS_DIR / "case3_field_map" / "baseline" / "sim"
        d = cd.build([root])
        runs = sorted(p for p in root.iterdir() if (p / "trajectory.json").is_file())
        expected = [run_cost(r)["cost_usd"] for r in runs]
        self.assertEqual(d["runs"], len(runs))
        # run_cost rounds each role to 6 decimals; the dashboard sums the calls unrounded
        self.assertAlmostEqual(d["run_sets"][0]["per_run"], sum(expected) / len(expected), places=5)
        self.assertEqual(d["calibration"], [])
        self.assertEqual(d["claude"]["items"]["judge_additions"]["runs"], len(runs))
        self.assertAlmostEqual(d["claude"]["spent"], d["claude"]["items"]["judge_additions"]["usd"])
        self.assertAlmostEqual(d["claude"]["spent"] + d["claude"]["before_budget"]["usd"], sum(expected), places=5)


if __name__ == "__main__":
    unittest.main()
