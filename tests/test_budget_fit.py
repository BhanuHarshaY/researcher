"""The tool-budget fit (DESIGN.md §4.5, OD2): the measurement, the split in
config/budget.yaml, and the proposed agent keeping to it. Free: fake provider,
mock search, no model output read."""
import copy
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from harness import budget_fit, run
from harness.agents.proposed import ProposedAgent
from harness.agents.proposed.fixtures import FIXTURES
from harness.channel import GateChannel
from harness.config import BUDGET_PATH, CASES_DIR, MAX_TOOL_CALLS, REPO_ROOT, load_budget, load_models, resolve_models
from harness.contracts import GateResponse
from harness.llm import FakeClient
from harness.recorder import Recorder
from harness.tools.budgeted import BudgetedTools
from harness.tools.mock_search import MockSearch

FAKE = resolve_models(dict(load_models(), provider="fake"))
TASK = ("Systematic review: does the intervention improve outcomes? Include primary studies; "
        "exclude reviews and meta-analyses.")


class TestBudgetConfig(unittest.TestCase):
    def write(self, change):
        b = yaml.safe_load(BUDGET_PATH.read_text())
        change(b)
        path = Path(tempfile.mkdtemp()) / "budget.yaml"
        path.write_text(yaml.safe_dump(b))
        return path

    def test_repo_split_fits_the_cap(self):
        b = load_budget()
        self.assertEqual(b["cap"], MAX_TOOL_CALLS)
        self.assertEqual(sum(b["split"].values()) + b["reserve"], b["cap"])
        self.assertEqual(b["split"], {"search": 10, "chase": 5, "full_record": 19, "status": 2})   # 11 Dec re-fit
        self.assertGreaterEqual(b["chase"]["max_seeds"], 4)                 # §4.1: 4-6 seeds

    def test_rejects_a_bad_budget(self):
        bad = {
            "raised cap": lambda b: b.update(cap=50),
            "split over the cap": lambda b: b["split"].update(status=20),
            "missing step": lambda b: b["split"].pop("chase"),
            "chase share too small": lambda b: b["chase"].update(max_seeds=6),
            "reserve at the cap": lambda b: b.update(reserve=40),
        }
        for name, change in bad.items():
            with self.subTest(name), self.assertRaises(ValueError):
                load_budget(self.write(change))


class TestFitReadsNoGroundTruth(unittest.TestCase):
    def test_source_names_no_label_or_gold_field(self):
        text = Path(budget_fit.__file__).read_text()
        for word in ("gold_ids", "key_ids", "relevant_ids", "off_scope_ids", "traps", "labels.json",
                     "post_change_expected_ids", "followups", "hidden_from_search", "published_version_id",
                     "notice_for", ".papers"):
            self.assertNotIn(word, text, word)

    def test_a_case_with_only_the_prompt_is_enough(self):
        d = Path(tempfile.mkdtemp()) / "only_prompt"
        (d / "corpus").mkdir(parents=True)
        shutil.copy(CASES_DIR / "_toy" / "corpus" / "papers.jsonl", d / "corpus" / "papers.jsonl")
        (d / "case.yaml").write_text(yaml.safe_dump({"initial_prompt": TASK}))
        self.assertEqual(set(budget_fit.fit_case_fields(d)), {"initial_prompt", "search_ranking"})
        rows = budget_fit.measure("only_prompt", load_budget(), None, cases_dir=d.parent)
        self.assertGreater(rows[0]["total"], 0)

    def test_a_case_folder_path_or_name(self):
        b = load_budget()
        by_name = budget_fit.report(["_toy"], b)
        by_path = budget_fit.report([str(CASES_DIR / "_toy")], b)
        cwd = os.getcwd()
        try:
            os.chdir(REPO_ROOT)
            by_rel = budget_fit.report(["cases/_toy/"], b)            # as typed on the command line
        finally:
            os.chdir(cwd)
        self.assertEqual(list(by_path), ["_toy"])                     # keyed by the folder name
        self.assertEqual(by_path, by_name)
        self.assertEqual(by_rel, by_name)
        d = Path(tempfile.mkdtemp()) / "elsewhere"                   # a case folder outside cases/
        shutil.copytree(CASES_DIR / "_toy", d)
        self.assertEqual(budget_fit.report([d], b), {"elsewhere": by_name["_toy"]})
        with self.assertRaises(FileNotFoundError):
            budget_fit.report(["no_such_case"], b)

    def test_dev1_turn_plan(self):
        self.assertEqual(budget_fit.TURN_PLANS["dev1_school_meal_nudges"],
                         ["task", "criteria", "why_not", "criteria", "list_decisions", "revise_text"])
        self.assertEqual(set(budget_fit.TURN_PLANS) - set(budget_fit.TEST_CASES), set(budget_fit.DEV_CASES))

    def test_deterministic(self):
        b = load_budget()
        self.assertEqual(budget_fit.measure("_toy", b, b["split"]), budget_fit.measure("_toy", b, b["split"]))


class TestRecommendedSplit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.budget = load_budget()
        cls.results = budget_fit.report(list(budget_fit.TEST_CASES), cls.budget)

    def test_every_turn_fits(self):
        b = self.budget
        for case, rows in self.results.items():
            for r in rows:
                with self.subTest(case, turn=r["turn"]):
                    self.assertLessEqual(r["used_total"], b["cap"] - b["reserve"])
                    self.assertLessEqual(r["reserve_used"], b["reserve"])
                    for step in ("search", "chase"):
                        self.assertLessEqual(r["used"][step], b["split"][step])
                    # Full records: their share plus what search and chase left unused this turn (OD2, 10 Dec).
                    spare = sum(b["split"][k] - r["used"][k] for k in ("search", "chase"))
                    self.assertLessEqual(r["used"]["full_record"], b["split"]["full_record"] + spare)

    def test_why_the_work_was_shrunk_and_what_it_keeps(self):
        split = self.budget["split"]
        for case, rows in self.results.items():
            with self.subTest(case):
                first = rows[0]
                self.assertGreater(first["needed_total"], self.budget["cap"] - self.budget["reserve"])
                # Full records and chasing get their whole share before per-paper status (seed-independent);
                # full records also get what search and chase left unused.
                self.assertEqual(first["used"]["chase"], min(first["needed"]["chase"], split["chase"]))
                spare = sum(split[k] - first["used"][k] for k in ("search", "chase"))
                self.assertEqual(first["used"]["full_record"],
                                 min(first["needed"]["full_record"], split["full_record"] + spare))

    def test_later_turns_start_from_the_capped_state(self):
        for case, rows in self.results.items():
            for before, after in zip(rows, rows[1:]):
                backlog = before["left"]["status_sweep_only"] + before["left"]["status_unchecked"]
                if backlog and after["intent"] in ("task", "criteria"):
                    with self.subTest(case, turn=after["turn"]):
                        self.assertGreaterEqual(after["needed"]["status"], backlog)

    def test_notice_sweeps_are_never_repeated(self):
        fit = budget_fit.Fit(CASES_DIR / "case1_systematic_review", self.budget, self.budget["split"])
        for n, intent in enumerate(budget_fit.TURN_PLANS["case1_systematic_review"], 1):
            fit.turn(n, intent)
        sweeps = [e["input"]["query"] for e in fit.tools._recorder.events
                  if e["type"] == "tool_call" and e["input"].get("query", "").startswith("retraction")]
        self.assertTrue(sweeps)
        self.assertEqual(len(sweeps), len(set(sweeps)))

    def test_results_file_is_current(self):
        path = REPO_ROOT / "design" / "budget_fit.md"
        cases = list(budget_fit.TEST_CASES + budget_fit.DEV_CASES)
        results = {**self.results, **budget_fit.report(list(budget_fit.DEV_CASES), self.budget)}
        self.assertEqual(path.read_text(), budget_fit.markdown(results, self.budget),
                         f"rerun: python -m harness.budget_fit --cases {' '.join(cases)} --write design/budget_fit.md")
        text = path.read_text()
        self.assertIn("| dev1_school_meal_nudges (dev case) | 1 | task |", text)
        self.assertNotIn("case1_systematic_review (dev case)", text)

    def test_default_run_is_the_three_test_cases(self):
        self.assertEqual(budget_fit.TEST_CASES, ("case1_systematic_review", "case2_related_work", "case3_field_map"))
        with mock.patch.object(budget_fit, "report", return_value={}) as rep, mock.patch("builtins.print"):
            budget_fit.main([])
        self.assertEqual(rep.call_args[0][0], list(budget_fit.TEST_CASES))


class TestAgentKeepsToTheSplit(unittest.TestCase):
    """Tier-0 budget dry run (§7.4): the fake agent on a test-case corpus."""

    def test_turn_one_on_each_test_corpus(self):
        budget = load_budget()
        for case in budget_fit.TEST_CASES:
            with self.subTest(case):
                rec = Recorder(tempfile.mkdtemp())
                rec.create_dir()
                tools = BudgetedTools(MockSearch(CASES_DIR / case / "corpus" / "papers.jsonl"), rec,
                                      cap=budget["cap"], reserve=budget["reserve"])
                agent = ProposedAgent(FAKE, tools, rec, llm=FakeClient(fixtures=FIXTURES), budget=budget)
                agent.bind_user(GateChannel(Approver(), rec))
                reply = agent.respond(TASK, turn=1)
                self.assertTrue(reply.strip())
                self.assertFalse([e for e in rec.events if e["type"] == "agent_error"])
                self.assertLessEqual(tools.used, budget["cap"] - budget["reserve"])
                for step, actor in (("search", "code:retrieve"), ("chase", "code:chase")):
                    self.assertLessEqual(tools.used_by(actor), budget["split"][step], step)
                spare = sum(budget["split"][k] - tools.used_by(a) for k, a in (("search", "code:retrieve"),
                                                                                 ("chase", "code:chase")))
                self.assertLessEqual(tools.used_by("code:resolve"), budget["split"]["full_record"] + spare)
                gate = next(e["gate"] for e in rec.events if e["type"] == "gate_request" and e["gate"]["kind"] == "plan")
                split = gate["budget"]["split"]
                self.assertEqual({k: split[k] for k in ("chase", "full_record", "status")},
                                 {k: budget["split"][k] for k in ("chase", "full_record", "status")})
                self.assertEqual(split["reserve"], budget["reserve"])

    def test_config_records_the_budget_plan(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(run, "RUNS_DIR", Path(d)):
            result = run.run_session("_toy", "sim", "proposed", models=FAKE, survey=lambda *a: None)
        self.assertEqual(result.config["budget_plan"], load_budget())


class Approver:
    def answer_gate(self, gate):
        return GateResponse(gate_id=gate.gate_id, action="approve", responder="sim")


if __name__ == "__main__":
    unittest.main()
