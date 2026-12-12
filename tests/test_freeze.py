"""The freeze (DESIGN.md §6, F9) and run.py's guards: the manifest, the order that puts freeze.json in the
tagged commit, the check before a proposed run on a test case, freeze_tag in config.json, and the cost guard
(--max-cost-usd).

No network: git runs on temporary repositories, and runs use the fake provider.
"""
import copy
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness import freeze, run
from harness.config import TEST_CASES, load_models, resolve_models
from harness.cost_guard import CostGuard, CostLimitReached
from harness.recorder import Recorder

FAKE = resolve_models(dict(load_models(), provider="fake"))


def sh(root, *args):
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


class Repo:
    """A temporary git repository with every path the manifest hashes."""

    def __init__(self):
        self.root = Path(tempfile.mkdtemp())
        sh(self.root, "init", "-q")
        sh(self.root, "config", "user.email", "test@example.com")
        sh(self.root, "config", "user.name", "Test")
        for rel in freeze.FILES:
            self.write(rel, f"{rel}\n")
        for rel in freeze.CODE:
            self.write(rel if rel.endswith(".py") else f"{rel}/__init__.py", f"# {rel}\n")
        for case in TEST_CASES:
            for name in freeze.CASE_FILES:
                self.write(f"cases/{case}/{name}", f"{case} {name}\n")
        self.commit("base")

    def write(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def commit(self, msg, *paths):
        sh(self.root, "add", *(paths or ["-A"]))
        sh(self.root, "commit", "-q", "-m", msg)

    def freeze(self, tag="freeze-v1"):
        """The documented order: write freeze.json, commit it alone, tag that commit."""
        freeze.write(tag, self.root)
        self.commit(f"freeze: {tag}", freeze.MANIFEST)
        sh(self.root, "tag", "-a", tag, "-m", tag)


class TestManifest(unittest.TestCase):
    def test_what_is_hashed(self):
        h = freeze.manifest_hashes()                                    # the real repository
        for key in ("proposed_prompts", "shared/sim_gate_rules.md", "config/budget.yaml", "config/models.yaml",
                    "harness/agents/proposed", "harness/users", "requirements.txt",
                    *(f"cases/{c}/{f}" for c in TEST_CASES for f in freeze.CASE_FILES)):
            self.assertIn(key, h)
        self.assertEqual([k for k, v in h.items() if v is None], [])      # every path exists
        self.assertNotIn("harness/metrics", h)                           # scoring isn't agent behaviour

    def test_a_folder_hash_follows_its_files(self):
        repo = Repo()
        before = freeze.hash_path(repo.root, "harness/users")
        repo.write("harness/users/extra.py", "x = 1\n")
        self.assertNotEqual(freeze.hash_path(repo.root, "harness/users"), before)
        (repo.root / "harness/users/__pycache__").mkdir()
        (repo.root / "harness/users/__pycache__/x.pyc").write_bytes(b"\0")
        after = freeze.hash_path(repo.root, "harness/users")
        self.assertEqual(freeze.hash_path(repo.root, "harness/users"), after)


class TestFreezeOrder(unittest.TestCase):
    def test_the_tagged_commit_contains_the_manifest(self):
        repo = Repo()
        repo.freeze()
        tag_commit = freeze.tag_commit(repo.root, "freeze-v1")
        self.assertIn(freeze.MANIFEST, sh(repo.root, "show", "--name-only", "--format=", tag_commit).split())
        self.assertEqual(freeze.problems(repo.root), ("freeze-v1", []))
        self.assertEqual(freeze.require("anthropic", repo.root), "freeze-v1")
        self.assertEqual(freeze.current_tag(repo.root), "freeze-v1")
        m = json.loads((repo.root / freeze.MANIFEST).read_text())
        self.assertEqual(m["base_commit"], sh(repo.root, "rev-parse", "HEAD~1").strip())

    def test_run_output_under_runs_doesnt_make_the_tree_dirty(self):
        repo = Repo()
        repo.freeze()
        repo.write("runs/case1_systematic_review/proposed/sim/x_1/config.json", "{}")
        self.assertEqual(freeze.problems(repo.root)[1], [])

    def test_write_refuses_a_dirty_tree(self):
        repo = Repo()
        repo.write("config/models.yaml", "changed\n")
        with self.assertRaisesRegex(freeze.FreezeError, "(?s)isn't clean.*config/models.yaml"):
            freeze.write("freeze-v1", repo.root)
        repo.commit("models")
        repo.write("harness/new_module.py", "")                          # untracked outside runs/
        with self.assertRaisesRegex(freeze.FreezeError, "harness/new_module.py"):
            freeze.write("freeze-v1", repo.root)
        self.assertFalse((repo.root / freeze.MANIFEST).exists())

    def test_write_refuses_a_used_tag(self):
        repo = Repo()
        repo.freeze()
        with self.assertRaisesRegex(freeze.FreezeError, "already exists"):
            freeze.write("freeze-v1", repo.root)


class TestFreezeCheck(unittest.TestCase):
    def reasons(self, repo):
        return freeze.problems(repo.root)[1]

    def test_no_manifest(self):
        repo = Repo()
        self.assertEqual(self.reasons(repo), [f"no {freeze.MANIFEST} (python -m harness.freeze --tag <tag>)"])
        self.assertIsNone(freeze.current_tag(repo.root))

    def test_head_must_be_the_tagged_commit(self):
        repo = Repo()
        repo.freeze()
        repo.write("notes.txt", "later\n")
        repo.commit("later")
        self.assertTrue(any("isn't the commit tagged freeze-v1" in r for r in self.reasons(repo)))

    def test_the_tree_must_be_clean_and_hashes_match(self):
        repo = Repo()
        repo.freeze()
        repo.write("config/budget.yaml", "split: changed\n")
        reasons = self.reasons(repo)
        self.assertTrue(any(r.startswith("the tree isn't clean:") and "config/budget.yaml" in r for r in reasons))
        self.assertIn("hash mismatch: config/budget.yaml", reasons)

    def test_the_tagged_commit_changes_only_the_manifest(self):
        repo = Repo()
        freeze.write("freeze-v1", repo.root)
        repo.write("shared/sim_gate_rules.md", "edited after the freeze was computed\n")
        repo.commit("freeze and more")                                    # both files in the tagged commit
        sh(repo.root, "tag", "-a", "freeze-v1", "-m", "freeze-v1")
        reasons = self.reasons(repo)
        self.assertTrue(any("should change only freeze.json" in r and "shared/sim_gate_rules.md" in r
                            for r in reasons))
        self.assertIn("hash mismatch: shared/sim_gate_rules.md", reasons)

    def test_a_missing_tag(self):
        repo = Repo()
        freeze.write("freeze-v1", repo.root)
        repo.commit("freeze", freeze.MANIFEST)
        self.assertIn("tag freeze-v1 doesn't exist", self.reasons(repo))

    def test_require_needs_anthropic(self):
        repo = Repo()
        repo.freeze()
        with self.assertRaisesRegex(freeze.FreezeError, "provider is gemini; final runs use anthropic"):
            freeze.require("gemini", repo.root)


class TestRunRefusesWithoutTheFreeze(unittest.TestCase):
    def setUp(self):
        self.runs = Path(tempfile.mkdtemp())
        patcher = mock.patch.object(run, "RUNS_DIR", self.runs)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_proposed_on_each_test_case_is_refused(self):
        with mock.patch.object(freeze, "problems", return_value=("freeze-v1", [])):   # even a valid freeze
            for case in TEST_CASES:
                with self.subTest(case=case):
                    with self.assertRaisesRegex(freeze.FreezeError, "provider is fake"):
                        run.run_session(case, "sim", "proposed", models=FAKE, score=False)
        self.assertEqual(list(self.runs.rglob("config.json")), [])          # no folder was made

    def test_the_cli_exits_2(self):
        with mock.patch("sys.stderr"):
            code = run.main(["--case", "case2_related_work", "--mode", "sim", "--agent", "proposed",
                             "--provider", "fake", "--no-score"])
        self.assertEqual(code, 2)

    def test_anthropic_and_a_valid_freeze_pass_the_check(self):
        anthropic = {**FAKE, "provider": "anthropic"}
        with mock.patch.object(freeze, "problems", return_value=("freeze-v1", [])):
            self.assertEqual(run.check_freeze("case3_field_map", "proposed", anthropic), "freeze-v1")
        with mock.patch.object(freeze, "problems", return_value=("freeze-v1", ["hash mismatch: config/models.yaml"])):
            with self.assertRaisesRegex(freeze.FreezeError, "hash mismatch: config/models.yaml"):
                run.check_freeze("case3_field_map", "proposed", anthropic)

    def test_the_baseline_is_never_checked(self):
        with mock.patch.object(freeze, "problems") as p:
            self.assertIsNone(run.check_freeze("case1_systematic_review", "baseline", FAKE))
        p.assert_not_called()

    def test_dev_cases_are_unrestricted_and_record_freeze_tag(self):
        for case in ("_toy", "dev1_school_meal_nudges"):
            with self.subTest(case=case):
                result = run.run_session(case, "sim", "proposed", models=FAKE, score=False)
                self.assertTrue(result.ok)
                cfg = json.loads((result.run_dir / "config.json").read_text())
                self.assertIsNone(cfg["freeze_tag"])                    # this checkout has no freeze.json
                self.assertEqual((cfg["max_cost_usd"], cfg["stopped_by_cost"]), (None, False))
        with mock.patch.object(freeze, "problems", return_value=("freeze-v1", [])):
            result = run.run_session("_toy", "sim", "proposed", models=FAKE, score=False)
        self.assertEqual(json.loads((result.run_dir / "config.json").read_text())["freeze_tag"], "freeze-v1")


def priced(per_mtok=1000.0):
    models = copy.deepcopy(FAKE)
    models["prices_usd_per_mtok"] = {**models["prices_usd_per_mtok"], "fake": {"input": per_mtok,
                                                                               "output": per_mtok}}
    return models


class TestCostGuard(unittest.TestCase):
    def setUp(self):
        self.runs = Path(tempfile.mkdtemp())
        patcher = mock.patch.object(run, "RUNS_DIR", self.runs)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_run_stops_visibly_at_the_limit(self):
        result = run.run_session("_toy", "sim", "proposed", models=priced(), score=False, max_cost_usd=0.5)
        self.assertFalse(result.ok)
        cfg = json.loads((result.run_dir / "config.json").read_text())
        self.assertEqual((cfg["max_cost_usd"], cfg["stopped_by_cost"]), (0.5, True))
        events = json.loads((result.run_dir / "trajectory.json").read_text())
        stops = [i for i, e in enumerate(events) if e["type"] == "stopped_by_cost"]
        self.assertEqual(len(stops), 1)
        self.assertGreater(events[stops[0]]["cost_usd"], 0.5)
        after = events[stops[0] + 1:]
        self.assertFalse([e for e in after if e["type"] == "usage"])          # no model call after the stop
        replies = [e for e in after if e["type"] == "agent_message"]
        self.assertTrue(replies and replies[-1]["text"].strip())             # the turn ended with a reply ...
        self.assertIn("cost limit", replies[-1]["text"])                      # ... the code one
        self.assertFalse([e for e in events if e["type"] in ("agent_error", "error")])
        self.assertEqual([e["ok"] for e in events if e["type"] == "run_end"], [False])

    def test_off_by_default_and_a_high_limit_changes_nothing(self):
        plain = run.run_session("_toy", "sim", "proposed", models=priced(), score=False)
        high = run.run_session("_toy", "sim", "proposed", models=priced(), score=False, max_cost_usd=1e9)
        for r in (plain, high):
            self.assertTrue(r.ok)
            self.assertFalse(json.loads((r.run_dir / "config.json").read_text())["stopped_by_cost"])
        count = lambda r: sum(e["type"] == "usage" for e in json.loads((r.run_dir / "trajectory.json").read_text()))
        self.assertEqual(count(plain), count(high))

    def test_the_baseline_cant_be_guarded(self):
        with self.assertRaisesRegex(run.CostGuardUnsupported, "stays unchanged"):
            run.check_cost_guard("baseline", 1.0)
        with mock.patch("sys.stderr"):
            self.assertEqual(run.main(["--case", "_toy", "--mode", "sim", "--agent", "baseline",
                                       "--provider", "anthropic", "--max-cost-usd", "1"]), 2)

    def test_the_guard_counts_agent_and_sim_user_and_blocks_calls(self):
        rec = Recorder(tempfile.mkdtemp())
        guard = CostGuard(1.0, {"m": {"input": 1_000_000.0, "output": 0.0}}, rec, ["m"])
        calls = []

        class Client:
            def complete(self, *a, **k):
                calls.append(a)
                return "ok"
        client = Client()
        guard.guard(client)
        self.assertEqual(client.complete("node"), "ok")
        rec.event("usage", role="judge", model="m", input_tokens=5)          # the judge isn't counted
        rec.event("usage", role="sim_user", model="m", input_tokens=1)       # $1.00: not past the limit
        self.assertFalse(guard.tripped)
        rec.event("usage", role="agent", model="m", input_tokens=1)          # $2.00: past it
        self.assertTrue(guard.tripped)
        with self.assertRaises(CostLimitReached):
            client.complete("node")
        self.assertEqual(len(calls), 1)
        self.assertEqual([e["type"] for e in rec.events].count("stopped_by_cost"), 1)

    def test_a_model_without_a_price_is_refused(self):
        with self.assertRaisesRegex(ValueError, "needs a price for x"):
            CostGuard(1.0, {}, Recorder(tempfile.mkdtemp()), ["x"])


if __name__ == "__main__":
    unittest.main()
