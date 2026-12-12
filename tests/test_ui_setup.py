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


def page(study_session=None):
    """The session page as app.py renders it, preselecting the fake provider."""
    from harness.ui.chat import render_session_page
    render_session_page({"case": "_toy", "agent": "proposed", "provider": "fake",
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


class TestSetupPage(unittest.TestCase):
    def setUp(self):
        from harness.ui.chat import _shared
        _shared()["state"] = None                     # one session per process: start from the setup page
        _shared()["started"] = 0
        self.addCleanup(self._stop)

    def _stop(self):
        from harness.ui.chat import _shared
        state = _shared()["state"]
        if state is not None:
            state["session"].stop()
            state["session"]._thread.join(timeout=30)
            _shared()["state"] = None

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


if __name__ == "__main__":
    unittest.main()
