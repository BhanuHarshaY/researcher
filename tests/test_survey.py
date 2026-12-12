"""survey.py: answers, validation, skip/EOF handling, scores, and sync with shared/survey_interview.md."""
import io
import json
import tempfile
import unittest
from pathlib import Path

from harness.config import REPO_ROOT
from harness.survey import survey


class TestSurvey(unittest.TestCase):
    def run_with(self, text):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        result = survey.run_survey(tmp.name, inp=io.StringIO(text), out=io.StringIO())
        saved = json.loads((Path(tmp.name) / "survey.json").read_text())
        self.assertEqual(saved["scores"], result["scores"])
        return result

    def test_full_survey_with_invalid_and_skipped_answers(self):
        # TLX: 50, 40, (abc, 101 rejected) 30, 20, 10 ; Likert: 7, 6, skip, 5, 4, 3, 2, (0 rejected) 1
        r = self.run_with("P01\n50\n40\nabc\n101\n30\n20\n10\n7\n6\ns\n5\n4\n3\n2\n0\n1\n")
        self.assertTrue(r["completed"])
        self.assertEqual(r["participant_id"], "P01")
        self.assertEqual(r["nasa_tlx"], {"mental_demand": 50, "temporal_demand": 40, "performance": 30,
                                         "effort": 20, "frustration": 10})
        self.assertEqual([i["response"] for i in r["likert"]], [7, 6, None, 5, 4, 3, 2, 1])
        self.assertEqual(r["scores"], {"raw_tlx": 30.0, "controllability": 6.0, "trust": 3.0,
                                       "over_reliance": 3, "item6_reversed": 5, "engagement": 1})
        self.assertTrue(r["likert"][5]["reverse_coded"])
        self.assertEqual(r["skipped"], ["likert_3"])

    def test_participant_id_is_required_and_normalised(self):
        r = self.run_with("\n   \n p 01 \n" + "50\n" * 5 + "4\n" * 8)
        self.assertEqual((r["participant_id"], r["completed"]), ("P01", True))
        self.assertIsNone(r["study_session"])                           # the terminal survey isn't a study session
        self.assertEqual(survey.normalize_participant_id("  "), None)

    def test_study_session_is_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = survey.save_survey(tmp, "p3", {}, {}, True, study_session=1)
            self.assertEqual((r["participant_id"], r["study_session"]), ("P3", 1))
            with self.assertRaises(ValueError):
                survey.save_survey(tmp, "P3", {}, {}, True, study_session=3)

    def test_eof_saves_partial(self):
        r = self.run_with("P02\n50\n")
        self.assertFalse(r["completed"])
        self.assertEqual(r["nasa_tlx"]["mental_demand"], 50)
        self.assertIsNone(r["nasa_tlx"]["temporal_demand"])
        self.assertIsNone(r["scores"]["controllability"])
        self.assertEqual(r["skipped"], [])                                # not reached is not skipped

    def test_interview_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = survey.write_interview_template(tmp, {"case": "c", "agent": "baseline"}, "P01")
            text = p.read_text()
        self.assertIn("Participant ID: P01", text)
        for q in survey.INTERVIEW:
            self.assertIn(q, text)

    def test_questions_match_shared_doc(self):
        doc = (REPO_ROOT / "shared" / "survey_interview.md").read_text()
        for _k, label, q, lo, hi in survey.NASA_TLX:
            self.assertIn(f"| {label} | {q} | {lo} | {hi} |", doc)
        for n, _c, text, _r in survey.LIKERT:
            self.assertIn(f"{n}. {text}", doc)
        for i, q in enumerate(survey.INTERVIEW, 1):
            self.assertIn(f"{i}. {q}", doc)


class TestAddendum(unittest.TestCase):
    def test_preferred_agent_and_file(self):
        from harness.survey import addendum
        with tempfile.TemporaryDirectory() as tmp:
            r = addendum.save_addendum(tmp, "P02", {"case": "case2_related_work", "agent": "baseline"},
                                       "session_1", "  ", ["reason"])
            saved = json.loads((Path(tmp) / "addendum.json").read_text(encoding="utf-8"))
        self.assertEqual(saved, r)
        self.assertEqual((r["preferred_agent"], r["reason"], r["skipped"]), ("proposed", None, ["reason"]))
        self.assertEqual(addendum.preferred_agent("session_2", "baseline"), "baseline")
        self.assertIsNone(addendum.preferred_agent("no_preference", "proposed"))
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(ValueError):
            addendum.save_addendum(tmp, "P02", {}, "first", None)

    def test_session_1_is_found_and_checked(self):
        from harness.survey import addendum

        def make_run(runs, case, agent, name, pid, session):
            d = Path(runs) / case / agent / "human" / name
            d.mkdir(parents=True)
            survey.save_survey(d, pid, {}, {}, True, study_session=session)
            (d / "config.json").write_text(json.dumps({"case": case, "agent": agent}), encoding="utf-8")
            return d

        with tempfile.TemporaryDirectory() as runs:
            make_run(runs, "case1_systematic_review", "baseline", "20261212T100000Z_1", "p1", 1)
            make_run(runs, "case3_field_map", "baseline", "20261212T110000Z_1", "P2", 1)   # someone else
            make_run(runs, "case2_related_work", "proposed", "20261212T120000Z_1", "P1", 2)  # not session 1
            here = make_run(runs, "case2_related_work", "proposed", "20261212T130000Z_1", "P1", 2)
            found = addendum.find_session_1(runs, " P 1")
            self.assertEqual(found, [{"run": "case1_systematic_review/baseline/human/20261212T100000Z_1",
                                      "case": "case1_systematic_review", "agent": "baseline"}])
            config = {"case": "case2_related_work", "agent": "proposed"}
            r = addendum.save_addendum(here, "P1", config, "session_1", "ok", runs_dir=runs)
            self.assertEqual((r["preferred_agent"], r["session_1_problems"]), ("baseline", []))

            make_run(runs, "case2_related_work", "proposed", "20261212T090000Z_9", "P1", 1)  # wrong setup
            r = addendum.save_addendum(here, "P1", config, "session_1", "ok", runs_dir=runs)
            self.assertEqual(r["session_1"]["run"], "case1_systematic_review/baseline/human/20261212T100000Z_1")
            self.assertEqual(r["session_1_problems"], ["2 study session 1 runs found for this participant"])
            r = addendum.save_addendum(here, "P9", config, "session_1", "ok", runs_dir=runs)
            self.assertEqual((r["session_1"], r["preferred_agent"]), (None, "baseline"))
            self.assertEqual(addendum.session_1_problems(
                [{"run": "x", "case": "case2_related_work", "agent": "proposed"}], config),
                ["session 1 used the same agent (proposed)", "session 1 used the same case (case2_related_work)"])

    def test_run_files_are_documented(self):
        for doc in ("README.md", "CLAUDE.md"):
            self.assertIn("addendum.json", (REPO_ROOT / doc).read_text(encoding="utf-8"), doc)
        text = (REPO_ROOT / "shared" / "study_addendum.md").read_text(encoding="utf-8")
        for name in ("study.json", "study_session", "session_1_problems", "--study-session"):
            self.assertIn(name, text)

    def test_question_matches_study_addendum_doc(self):
        from harness.survey import addendum
        doc = (REPO_ROOT / "shared" / "study_addendum.md").read_text(encoding="utf-8")
        self.assertIn(f"> {addendum.QUESTION}", doc)
        self.assertIn(f"> {addendum.REASON}", doc)
        for _v, label in addendum.CHOICES:
            self.assertIn(f"- {label}", doc)


if __name__ == "__main__":
    unittest.main()
