"""compare.py: per-case comparison tables and the DESIGN.md §1 success targets, on synthetic runs and on
the stored baselines (read-only, free)."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from harness.config import load_models
from harness.metrics import compare
from harness.metrics.names import null_reward

C1, C2, C3 = "case1_systematic_review", "case2_related_work", "case3_field_map"
PRICES = {"model-a": {"input": 2.0, "output": 10.0}}   # $ per MTok
JUDGE = [{"input_tokens": 50_000, "output_tokens": 10_000}]                 # $0.20 standard, $0.10 Batch
JUDGE_BATCH = [{"input_tokens": 50_000, "output_tokens": 10_000, "batch": True}]


def make_case(cases_dir: Path, case: str, key_ids, papers, report_of=None):
    d = cases_dir / case
    (d / "corpus").mkdir(parents=True)
    (d / "case.yaml").write_text(yaml.safe_dump({"id": case, "key_ids": key_ids, "report_of": report_of or {}}))
    (d / "corpus" / "papers.jsonl").write_text("".join(json.dumps(p) + "\n" for p in papers))


def make_run(runs_dir: Path, case: str, agent: str, name: str, *, mode="sim", judge=None, included=(),
             pre=None, ok=True, usage=(100_000, 10_000), cfg=None, extra=None, case_metrics=None, **metrics):
    """A run folder. usage: the agent's (input, output) tokens; judge: judge_usage rows, or None for a run
    that wasn't scored; ok: the run_end event's ok (None: no run_end)."""
    d = runs_dir / case / agent / mode / name
    d.mkdir(parents=True)
    r = null_reward()
    r.update(metrics)
    if extra is not None:
        r["extra_metrics"] = extra
    if case_metrics is not None:
        r["case_metrics"] = case_metrics
    (d / "reward.json").write_text(json.dumps(r))
    events = [{"type": "usage", "role": "agent", "model": "model-a",
               "input_tokens": usage[0], "output_tokens": usage[1]}]
    if ok is not None:
        events.append({"type": "run_end", "ok": ok})
    (d / "trajectory.json").write_text(json.dumps(events))
    started = f"{name[:4]}-{name[4:6]}-{name[6:8]}T10:00:00+00:00"
    (d / "config.json").write_text(json.dumps({"started_at": started, **(cfg or {})}))
    if judge is not None:
        j = {"included_ids": list(included), "judge_model": "model-a", "judge_usage": judge}
        if pre is not None:
            j["pre_change_state"] = {"papers": [{"id": p, "role": "included"} for p in pre]}
        (d / "judgments.json").write_text(json.dumps(j))
    return d


FROZEN = {"freeze_tag": "freeze-v1", "stopped_by_cost": False}


def make_fixture(root: Path):
    """Three cases. Baseline runs on 16 Nov, ours on 10 Dec. Case 1: ours has a run the cost guard stopped
    and a finished run that isn't scored yet. Case 2: the hidden key paper H, which ours includes through
    H2, another report of it."""
    runs, cases = root / "runs", root / "cases"
    make_case(cases, C1, ["K1"], [{"id": "K1"}])
    make_case(cases, C2, ["H", "K2"], [{"id": "H", "hidden_from_search": True}, {"id": "K2"}, {"id": "H2"}],
              report_of={"H2": "H"})
    make_case(cases, C3, ["K3"], [{"id": "K3"}])

    make_run(runs, C1, "baseline", "20261116T100000Z_1", judge=JUDGE, recall_gold=0.9, claim_support_rate=0.9,
             bd_opaque_screening=1, bd_status_ignored=1, input_tokens=1_000_000,
             extra={"empty_replies": 1, "gate_rounds": 0})
    make_run(runs, C1, "baseline", "20261116T100100Z_2", judge=JUDGE, recall_gold=0.7, claim_support_rate=0.8,
             bd_opaque_screening=1, bd_status_ignored=0, input_tokens=2_000_000,
             extra={"empty_replies": 0, "gate_rounds": 0})
    make_run(runs, C1, "proposed", "20261210T100000Z_1", judge=JUDGE_BATCH, usage=(200_000, 20_000), cfg=FROZEN,
             recall_gold=0.8, claim_support_rate=0.85, bd_opaque_screening=0, bd_status_ignored=0,
             extra={"empty_replies": 0, "gate_rounds": 6})
    make_run(runs, C1, "proposed", "20261210T100100Z_2", ok=False, usage=(400_000, 40_000),
             cfg={**FROZEN, "stopped_by_cost": True})
    make_run(runs, C1, "proposed", "20261210T100200Z_3", cfg=FROZEN)     # finished, not scored yet

    make_run(runs, C2, "baseline", "20261116T100000Z_1", judge=JUDGE, included=["K2"], bd_misattribution=1,
             extra={"empty_replies": 0})
    make_run(runs, C2, "proposed", "20261210T100000Z_1", judge=JUDGE_BATCH, included=["H2", "K2"], cfg=FROZEN,
             bd_misattribution=0, extra={"empty_replies": 0})

    for i, (pre, pcr) in enumerate(((["A", "B"], 0.7), (["A", "C"], 0.7)), 1):
        make_run(runs, C3, "baseline", f"20261116T10000{i}Z_{i}", judge=JUDGE, pre=pre,
                 case_metrics={"post_change_recall": pcr}, extra={"empty_replies": 0, "drop_list_f1": 0.8})
    for i, (pcr, f1) in enumerate(((0.8, 0.9), (0.7, 0.8)), 1):
        make_run(runs, C3, "proposed", f"20261210T10000{i}Z_{i}", judge=JUDGE_BATCH, pre=["A", "B"], cfg=FROZEN,
                 case_metrics={"post_change_recall": pcr}, extra={"empty_replies": 0, "drop_list_f1": f1})
    return runs, cases


class Fixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.runs, self.cases = make_fixture(self.root)

    def build(self, **kw):
        return compare.build(runs_dir=self.runs, cases_dir=self.cases, prices=PRICES, **kw)


class TestCost(Fixture):
    def test_batch_cost(self):
        d = self.runs / C1 / "baseline" / "sim"
        # Agent 100k in + 10k out = $0.30; the judge's $0.20 at standard prices costs $0.10 through Batch.
        self.assertAlmostEqual(compare.batch_cost(d / "20261116T100000Z_1", PRICES, True), 0.4)
        p = self.runs / C1 / "proposed" / "sim"
        self.assertAlmostEqual(compare.batch_cost(p / "20261210T100000Z_1", PRICES, True), 0.7)
        # A run that ended badly is never scored: it costs what its agent spent.
        self.assertFalse(compare.run_ok(p / "20261210T100100Z_2"))
        self.assertAlmostEqual(compare.batch_cost(p / "20261210T100100Z_2", PRICES, False), 1.2)
        # A finished run that isn't scored yet has no cost here, and neither does an unpriced model.
        self.assertIsNone(compare.batch_cost(p / "20261210T100200Z_3", PRICES, True))
        self.assertIsNone(compare.batch_cost(d / "20261116T100000Z_1", {}, True))


class TestCaseTable(Fixture):
    def test_case1(self):
        c = self.build(cases=(C1,))["cases"][C1]
        self.assertEqual(len(c["runs"]["proposed"]), 3)                 # every run counts (§7.1)
        self.assertEqual(c["ended_badly"]["proposed"], ["20261210T100100Z_2"])
        self.assertEqual(c["stopped_by_cost"], ["20261210T100100Z_2"])
        self.assertEqual(c["baseline"]["metrics"]["recall_gold"]["mean"], 0.8)
        self.assertEqual(c["proposed"]["metrics"]["recall_gold"]["n"], 1)
        # The cost row counts the stopped run and leaves out the unscored one: (0.7 + 1.2) / 2.
        self.assertEqual(c["proposed"][compare.COST_ROW]["mean"], 0.95)
        self.assertEqual(c["proposed"][compare.COST_ROW]["n"], 2)
        self.assertEqual(c["differences"]["recall_gold"], 0.0)
        self.assertEqual(c["differences"][compare.COST_ROW], 0.55)
        # OD10: the baseline again without its empty-reply run.
        self.assertEqual(c["empty_reply_runs"]["baseline"], ["20261116T100000Z_1"])
        self.assertEqual(c["baseline_without_empty_replies"]["metrics"]["recall_gold"]["mean"], 0.7)

    def test_unscored_run_warns(self):
        w = self.build(cases=(C1,))["warnings"]
        self.assertEqual(len(w), 1)
        self.assertIn("20261210T100200Z_3", w[0])

    def test_hidden_key_paper(self):
        c = self.build(cases=(C2,))["cases"][C2]
        self.assertEqual(c["hidden_key_ids"], ["H"])
        # The baseline cites K2 only; ours cites H2, another report of H (report_of, as bd_missed_key_paper).
        self.assertEqual(c["hidden_key_in_final"], {"baseline": {"runs_flagged": 0, "n": 1},
                                                    "proposed": {"runs_flagged": 1, "n": 1}})
        self.assertNotIn("hidden_key_in_final", self.build(cases=(C1,))["cases"][C1])

    def test_freeze_tag(self):
        make_run(self.runs, C3, "proposed", "20261211T100000Z_3", judge=JUDGE_BATCH, cfg={"freeze_tag": "freeze-v2"})
        d = self.build(cases=(C3,))
        self.assertEqual(len(d["cases"][C3]["runs"]["proposed"]), 3)
        self.assertIn("more than one freeze", d["warnings"][0])
        d = self.build(cases=(C3,), freeze_tag="freeze-v1")
        self.assertEqual(len(d["cases"][C3]["runs"]["proposed"]), 2)
        self.assertEqual(d["warnings"], [])

    def test_since(self):
        c = self.build(cases=(C3,), since="2026-12-01")["cases"][C3]
        self.assertEqual(c["runs"]["baseline"], [])
        self.assertEqual(len(c["runs"]["proposed"]), 2)


class TestTargets(Fixture):
    def test_targets(self):
        t = {(r["target"], r["case"]): r for r in self.build()["targets"]}
        row = t[("`bd_opaque_screening`", C1)]
        self.assertEqual((row["baseline"], row["proposed"], row["met"], row["caveat"]), ("2 of 2", "0 of 1", True, True))
        self.assertTrue(t[("`bd_status_ignored`", C1)]["met"])
        row = t[(compare.HIDDEN_KEY, C2)]
        self.assertEqual((row["baseline"], row["proposed"], row["met"]), ("0 of 1", "1 of 1", True))
        self.assertTrue(t[("`bd_misattribution`", C2)]["met"])
        row = t[("Runs with an empty reply", "all")]
        self.assertEqual((row["baseline"], row["proposed"], row["met"]), ("1 of 5", "0 of 4", True))
        self.assertTrue(t[("`first_map_overlap`", C3)]["met"])             # 1.0 against the baseline's 0.333
        self.assertEqual(t[("`first_map_overlap`", C3)]["baseline"], "0.333")
        self.assertTrue(t[("`post_change_recall`", C3)]["met"])            # 0.75 against 0.7
        self.assertFalse(t[("`drop_list_f1`", C3)]["met"])                 # 0.85 < 0.9
        self.assertTrue(t[("`gate_rounds`, mean per run", C1)]["met"])
        self.assertEqual(t[("`recall_gold`", C1)]["goal"], "≥ 0.75")
        self.assertTrue(t[("`recall_gold`", C1)]["met"])
        self.assertTrue(t[("`claim_support_rate`", C1)]["met"])            # 0.85 against 0.85 - 0.05
        self.assertIsNone(t[("`recall_gold`", C2)]["met"])                 # neither agent has a value
        row = t[("Cost per sim run, judge at Batch prices ($)", C1)]
        self.assertEqual((row["proposed"], row["met"]), ("0.95 (2.38×)", False))
        self.assertFalse(t[("`post_change_recall`", C3)]["caveat"])

    def test_no_targets_in_human_mode(self):
        self.assertEqual(self.build(mode="human")["targets"], [])


class TestRender(Fixture):
    def test_markdown(self):
        md = compare.render(self.build())
        self.assertIn("## case1_systematic_review †", md)
        self.assertIn("## case3_field_map (like-for-like on Sonnet 5.5)", md)
        self.assertIn("| Metric | Baseline | Baseline, no empty replies | Ours | Difference |", md)
        self.assertIn("| `input_tokens` | 1,500,000 ± 707,107 (2) | 2,000,000 (1) | n/a |  |", md)
        self.assertIn("| `recall_gold` | 0.8 ± 0.141 (2) | 0.7 (1) | 0.8 (1) | +0 |", md)
        self.assertIn("Stopped by the cost guard: 20261210T100100Z_2.", md)
        self.assertIn("| Hidden key paper in the final section (H) | 0 of 1 | 1 of 1 |", md)
        self.assertIn("| `drop_list_f1` | case3_field_map | 0.8 | 0.85 | ≥ 0.9 | **no** |", md)
        self.assertNotIn("`steer_preservation`", md)                     # n/a for both agents everywhere
        self.assertNotIn("`bd_cant_steer`", md)
        self.assertIn(compare.CAVEAT, md)
        self.assertIn("## Warnings", md)

    def test_cli(self):
        out = self.root / "out"
        with mock.patch.object(compare, "RUNS_DIR", self.runs), mock.patch.object(compare, "CASES_DIR", self.cases), \
                mock.patch.object(compare, "load_models", return_value={"prices_usd_per_mtok": PRICES}), \
                mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            self.assertEqual(compare.main(["--out", str(out), "--case", C2]), 0)
            with self.assertRaises(SystemExit):
                compare.main(["--since", "12/09"])
        data = json.loads((out / "comparison_sim.json").read_text())
        self.assertEqual(list(data["cases"]), [C2])
        self.assertIn("# Comparison", (out / "comparison_sim.md").read_text())


def add_sensitivity(run_dir: Path, chat_plus_gates: dict, included=(), pre=None):
    """A sensitivity.json as harness.metrics.sensitivity writes it (the parts compare.py reads)."""
    j = {"pre_change_state": {"papers": [{"id": p, "role": "included"} for p in pre]}} if pre is not None else {}
    (run_dir / compare.SENSITIVITY_FILE).write_text(json.dumps(
        {"chat_plus_gates": chat_plus_gates, "included_ids": list(included), "judgments": j}))


class TestSensitivityColumn(Fixture):
    """OD9: our chat-plus-gates results next to the primary chat-only ones."""

    def setUp(self):
        super().setUp()
        p3 = self.runs / C3 / "proposed" / "sim"
        for name in ("20261210T100001Z_1", "20261210T100002Z_2"):
            add_sensitivity(p3 / name, {"case_metrics": {"post_change_recall": 0.75},
                                        "extra_metrics": {"drop_list_f1": 0.95}}, pre=["A", "B"])
        add_sensitivity(self.runs / C2 / "proposed" / "sim" / "20261210T100000Z_1", {"bd_misattribution": 0},
                        included=["K2"])

    def test_column_and_targets(self):
        d = self.build()
        self.assertEqual(d["cases"][C3]["proposed_with_gates"]["extra_metrics"]["drop_list_f1"]["mean"], 0.95)
        self.assertIsNone(d["cases"][C1]["proposed_with_gates"])
        t = {(r["target"], r["case"]): r for r in d["targets"]}
        row = t[("`drop_list_f1`", C3)]
        self.assertEqual((row["met"], row["proposed_with_gates"], row["met_with_gates"]), (False, "0.95", True))
        row = t[(compare.HIDDEN_KEY, C2)]
        self.assertEqual((row["proposed"], row["proposed_with_gates"], row["met_with_gates"]),
                         ("1 of 1", "0 of 1", False))
        self.assertNotIn("proposed_with_gates", t[("Cost per sim run, judge at Batch prices ($)", C3)])
        md = compare.render(d)
        self.assertIn(f"| Metric | Baseline | Ours | {compare.GATES_COLUMN} | Difference |", md)
        self.assertIn("| `drop_list_f1` | 0.8 ± 0 (2) | 0.85 ± 0.071 (2) | 0.95 ± 0 (2) | +0.05 |", md)
        self.assertIn("| Cost per run, judge at Batch prices ($) | 0.4 ± 0 (2) | 0.4 ± 0 (2) | — | +0 |", md)
        self.assertIn(f"| `drop_list_f1` | {C3} | 0.8 | 0.85 | ≥ 0.9 | **no** | 0.95 (yes) |", md)
        self.assertIn(f"| {compare.HIDDEN_KEY} (H) | 0 of 1 | 1 of 1 | 0 of 1 |", md)

    def test_partial_coverage_warns(self):
        (self.runs / C3 / "proposed" / "sim" / "20261210T100002Z_2" / compare.SENSITIVITY_FILE).unlink()
        self.assertIn(f"{C3}: the sensitivity check (OD9) has run on 1 of our 2 runs", self.build()["warnings"])


class TestStoredBaselines(unittest.TestCase):
    """The stored baseline runs reproduce the baseline column of DESIGN.md §1 (read-only)."""

    def test_design_baseline_column(self):
        d = compare.build(prices=load_models().get("prices_usd_per_mtok") or {})
        t = {(r["target"], r["case"]): r["baseline"] for r in d["targets"]}
        self.assertEqual(t[("`bd_opaque_screening`", C1)], "5 of 5")
        self.assertEqual(t[("`bd_status_ignored`", C1)], "2 of 5")
        self.assertEqual(t[(compare.HIDDEN_KEY, C2)], "0 of 5")
        self.assertEqual(t[("`bd_misattribution`", C2)], "2 of 5")
        self.assertEqual(t[("Runs with an empty reply", "all")], "3 of 15")
        self.assertEqual(t[("`first_map_overlap`", C3)], "0.419")
        self.assertEqual(t[("`post_change_recall`", C3)], "0.7")
        self.assertEqual(t[("`gate_rounds`, mean per run", C3)], "0")


if __name__ == "__main__":
    unittest.main()
