"""replay.py: stored judge answers replayed through score_run reproduce the stored scores."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness.metrics.replay import replay_run
from harness.metrics.score import score_run, write_scores
from tests.test_score import TOY, TRAJECTORY, FakeJudge


class TestReplay(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run = Path(self.tmp.name)
        (self.run / "config.json").write_text(json.dumps({"case": "_toy"}))
        (self.run / "trajectory.json").write_text(json.dumps(TRAJECTORY))
        reward, j = score_run(self.run, judge=FakeJudge(), case_dir=TOY)
        write_scores(self.run, reward, j)

    def tearDown(self):
        self.tmp.cleanup()

    def test_replay_matches_stored_scores(self):
        reward, _, reward_diff, judgments_diff = replay_run(self.run)
        self.assertEqual(reward_diff, [])
        self.assertEqual(judgments_diff, [])
        self.assertEqual(reward["bd_misattribution"], 1)

    def test_replay_reports_changes(self):
        j = json.loads((self.run / "judgments.json").read_text())
        j["claims"][0].pop("counted")          # as if scored by older code that didn't write it
        (self.run / "judgments.json").write_text(json.dumps(j))
        _, _, reward_diff, judgments_diff = replay_run(self.run)
        self.assertEqual(reward_diff, [])
        self.assertEqual(judgments_diff, [".claims[0].counted: added by current code"])


class CaveatJudge(FakeJudge):
    """Reports a completeness caveat, as the judge did on four stored case 3 runs."""

    def review_state(self, transcript, candidates):
        res = super().review_state(transcript, candidates)
        return {**res, "completeness_caveat": True, "caveat_quote": "This is not an exhaustive search."}


class TestReplayPreChangeState(unittest.TestCase):
    """The pre-change state keeps its completeness caveat through a replay."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.run, self.case = root / "run", root / "case"
        self.run.mkdir()
        (self.case / "corpus").mkdir(parents=True)
        (self.case / "corpus" / "papers.jsonl").write_text((TOY / "corpus" / "papers.jsonl").read_text())
        spec = (TOY / "case.yaml").read_text().replace(
            "post_change_expected_ids: []",
            "    - {after_turn: 2, kind: criteria_change, message: \"Please keep only randomized studies.\"}\n"
            "post_change_expected_ids: [T001]")
        (self.case / "case.yaml").write_text(spec)
        end = TRAJECTORY[-1]
        traj = TRAJECTORY[:-1] + [
            {**TRAJECTORY[0], "turn": 3, "text": "Please keep only randomized studies."},
            {**TRAJECTORY[4], "turn": 3, "text": "Kept: T001 (randomized). Dropped T002 and T006."}, end]
        (self.run / "config.json").write_text(json.dumps({"case": "case"}))
        (self.run / "trajectory.json").write_text(json.dumps(traj))
        reward, j = score_run(self.run, judge=CaveatJudge(), case_dir=self.case)
        write_scores(self.run, reward, j)

    def tearDown(self):
        self.tmp.cleanup()

    def test_stored_pre_change_caveat_is_reproduced(self):
        stored = json.loads((self.run / "judgments.json").read_text())["pre_change_state"]
        self.assertEqual((stored["completeness_caveat"], stored["caveat_quote"]),
                         (True, "This is not an exhaustive search."))
        with mock.patch("harness.metrics.score.CASES_DIR", self.case.parent):
            _, j, reward_diff, judgments_diff = replay_run(self.run)
        self.assertEqual((reward_diff, judgments_diff), ([], []))
        self.assertTrue(j["pre_change_state"]["completeness_caveat"])


if __name__ == "__main__":
    unittest.main()
