"""The setup page (harness/ui/chat.py, app.py): the user-study session must
be picked every time (no default), --study-session preselects it, and it is
not carried over to the next session. Runs Streamlit's AppTest headless with
the fake provider ($0)."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from streamlit.testing.v1 import AppTest

from harness import run
from harness.ui.app import parse_args
from harness.ui.survey_form import STUDY_SESSION_ARGS, STUDY_SESSIONS


def page(study_session=None, case="_toy", agent="proposed", provider="fake"):
    """The session page as app.py renders it, preselecting the fake provider."""
    from harness.ui.chat import render_session_page
    render_session_page({"case": case, "agent": agent, "provider": provider,
                         "study_session": study_session})


def study_radio(at):
    return next(r for r in at.radio if r.label.startswith("User study"))


def start_button(at):
    return next(b for b in at.button if b.label == "Start session")


def wait_for(at, check, timeout=30):
    """Rerun until check(at) holds (the session runs in a background thread)."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        at.run(timeout=30)
        if check(at):
            return
        time.sleep(0.3)
    raise AssertionError("timed out waiting for the page")


class _PageTest(unittest.TestCase):
    def setUp(self):
        from harness.ui.chat import _shared
        _shared()["state"] = None                     # one session per process: start from the setup page
        _shared()["started"] = 0
        from harness.ui.chat import _freeze_refusal
        _freeze_refusal.clear()
        self.addCleanup(self._stop)

    def _stop(self):
        from harness.ui.chat import _shared
        state = _shared()["state"]
        if state is not None:
            state["session"].stop()
            state["session"]._thread.join(timeout=30)
            _shared()["state"] = None


class TestSetupPage(_PageTest):
    def test_no_default_and_start_waits_for_a_choice(self):
        at = AppTest.from_function(page).run(timeout=30)
        self.assertFalse(at.exception)
        self.assertIsNone(study_radio(at).value)
        self.assertTrue(start_button(at).disabled)
        self.assertTrue(any(c.value.startswith("Pick the study session") for c in at.caption))
        study_radio(at).set_value("Study session 1").run(timeout=30)
        self.assertFalse(start_button(at).disabled)

    def test_flag_preselects(self):
        for arg, label in STUDY_SESSION_ARGS.items():
            at = AppTest.from_function(page, args=(arg,)).run(timeout=30)
            self.assertEqual(study_radio(at).value, label)
            self.assertFalse(start_button(at).disabled)
        self.assertEqual(parse_args(["--study-session", "2"]).study_session, "2")
        self.assertIsNone(parse_args([]).study_session)
        self.assertEqual(set(STUDY_SESSION_ARGS.values()), set(STUDY_SESSIONS))

    def test_choice_is_recorded_and_not_carried_over(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d, mock.patch.object(run, "RUNS_DIR", Path(d)):
            at = AppTest.from_function(page).run(timeout=30)
            study_radio(at).set_value("Study session 1").run(timeout=30)
            start_button(at).click().run(timeout=30)
            from harness.ui.chat import _shared
            session = _shared()["state"]["session"]
            self.assertEqual(session.study_session, 1)
            wait_for(at, lambda a: any(b.label == "End session now" for b in a.button))
            next(b for b in at.button if b.label == "End session now").click().run(timeout=30)
            wait_for(at, lambda a: any(b.label == "New session" for b in a.button))
            study = json.loads((session.run_dir / "study.json").read_text(encoding="utf-8"))
            self.assertEqual((study["study_session"], study["survey"]), (1, None))   # aborted: no survey
            next(b for b in at.button if b.label == "New session").click().run(timeout=30)
            self.assertIsNone(study_radio(at).value)                # the next participant picks again
            self.assertTrue(start_button(at).disabled)

    def test_flag_preselects_only_the_first_session(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d, mock.patch.object(run, "RUNS_DIR", Path(d)):
            at = AppTest.from_function(page, args=("2",)).run(timeout=30)
            self.assertEqual(study_radio(at).value, "Study session 2")
            start_button(at).click().run(timeout=30)
            wait_for(at, lambda a: any(b.label == "End session now" for b in a.button))
            next(b for b in at.button if b.label == "End session now").click().run(timeout=30)
            wait_for(at, lambda a: any(b.label == "New session" for b in a.button))
            next(b for b in at.button if b.label == "New session").click().run(timeout=30)
            self.assertIsNone(study_radio(at).value)                # not preselected again
            self.assertTrue(start_button(at).disabled)


class TestFreezeOnSetup(_PageTest):
    """A proposed session on a test case needs the frozen checkout (DESIGN.md §6). The setup page says so
    before Start, instead of the session failing after the participant has begun."""

    def test_unfrozen_checkout_is_refused_before_start(self):
        with mock.patch("harness.freeze.require",
                        side_effect=run.freeze.FreezeError("a proposed run on a test case needs the frozen "
                                                           "checkout (DESIGN.md §6):\n  tag freeze-v1 doesn't "
                                                           "exist\n  the tree isn't clean: ?? notes.txt")):
            at = AppTest.from_function(page, args=(None, "case1_systematic_review", "proposed", "anthropic"))
            at.run(timeout=30)
        self.assertFalse(at.exception)
        self.assertFalse([b for b in at.button if b.label == "Start session"])
        msg = at.error[0].value
        self.assertIn("can't start here", msg)
        self.assertIn("A proposed run on a test case needs the frozen checkout (DESIGN.md §6): tag freeze-v1 doesn't exist; "
                      "the tree isn't clean: ?? notes.txt", msg)

    def test_fake_provider_on_a_test_case_is_refused(self):
        at = AppTest.from_function(page, args=(None, "case2_related_work", "proposed", "fake")).run(timeout=30)
        self.assertFalse([b for b in at.button if b.label == "Start session"])
        self.assertIn("provider is fake", at.error[0].value)

    def test_frozen_checkout_baseline_and_dev_case_can_start(self):
        with mock.patch("harness.freeze.require", return_value="freeze-v1") as req:
            at = AppTest.from_function(page, args=(None, "case3_field_map", "proposed", "anthropic"))
            at.run(timeout=30)
            self.assertTrue(req.called)
        self.assertFalse(at.error)
        self.assertTrue([b for b in at.button if b.label == "Start session"])
        with mock.patch("harness.freeze.require", side_effect=AssertionError("not checked")):
            for args in ((None, "case1_systematic_review", "baseline", "anthropic"), (None, "_toy", "proposed", "fake")):
                at = AppTest.from_function(page, args=args).run(timeout=30)
                self.assertFalse(at.exception)
                self.assertTrue([b for b in at.button if b.label == "Start session"], args)


if __name__ == "__main__":
    unittest.main()
