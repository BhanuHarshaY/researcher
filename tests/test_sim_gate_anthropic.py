"""The sim user's gate answer on anthropic (no API schema; the reply text parsed with SimGateAnswer) and the
api_error fallback. Claude's structured output rejects SimGateAnswer's edit union with a 400 ("The compiled
grammar is too large"), found by the Claude smoke test before calibration.

No network: the clients are fakes that report a provider.
"""
import copy
import json
import tempfile
import unittest
from unittest import mock

import anthropic
import httpx

from harness import run
from harness.config import load_models, resolve_models
from harness.cost_guard import CostLimitReached
from harness.llm import FakeClient, RetryableError
from harness.recorder import Recorder
from harness.users import sim_user
from harness.users.sim_user import SimUser

from tests.test_sim_gate import APPROVE, CASE, PLAN, events

EDIT = {"action": "edit", "edits": [{"op": "remove_query", "target": "Q2", "value": None}], "note": ""}


class ProviderFake(FakeClient):
    def __init__(self, provider, **kw):
        super().__init__(sleep=lambda s: None, **kw)
        self.provider = provider


def bad_request():
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return anthropic.BadRequestError(
        "The compiled grammar is too large, which would cause performance issues.",
        response=httpx.Response(400, request=req), body=None)


class TestGateAnswerOnAnthropic(unittest.TestCase):
    def user(self, fixtures, provider="anthropic", client=None):
        rec = Recorder(tempfile.mkdtemp())
        client = client or ProviderFake(provider, fixtures={"sim_gate": fixtures, "sim_user": "/done"})
        u = SimUser(CASE, "You are a PhD student.", {}, "fake", rec, 6, client=client)
        u.next_message(None)
        return u, client, rec

    def test_no_schema_on_anthropic_and_the_text_is_parsed(self):
        reply = "```json\n" + json.dumps(EDIT) + "\n```"                       # fenced, as models sometimes do
        u, client, rec = self.user(reply)
        resp = u.answer_gate(PLAN)
        self.assertIsNone(client.calls[0]["schema"])
        self.assertEqual((resp.action, [e.target for e in resp.edits]), ("edit", ["Q2"]))
        self.assertEqual(events(rec, "sim_gate_fallback"), [])

    def test_gemini_and_fake_keep_the_schema(self):
        for provider in ("gemini", "fake"):
            with self.subTest(provider=provider):
                u, client, _ = self.user(APPROVE, provider=provider)
                u.answer_gate(PLAN)
                self.assertEqual(client.calls[0]["schema"], "SimGateAnswer")

    def test_a_reply_that_doesnt_parse_gets_the_retry(self):
        u, client, rec = self.user(["I approve the plan.", json.dumps(APPROVE)])
        resp = u.answer_gate(PLAN)
        self.assertEqual(len(client.calls), 2)
        self.assertIn("isn't a gate answer in the reply format", client.calls[1]["messages"][-1]["content"])
        self.assertEqual(resp.action, "approve")
        self.assertEqual(events(rec, "sim_gate_fallback"), [])

    def test_twice_unparsable_is_the_invalid_fallback(self):
        u, client, rec = self.user(["not json", '{"action": "approve", "edits": [], "extra": 1}'])
        resp = u.answer_gate(PLAN)
        self.assertEqual(len(client.calls), 2)
        (fb,) = events(rec, "sim_gate_fallback")
        self.assertEqual((fb["reason"], fb["attempts"], resp.action), ("invalid", 2, "approve"))

    def test_the_parsed_answer_still_goes_through_the_structural_checks(self):
        bad = {"action": "edit", "edits": [{"op": "remove_query", "target": "Q9", "value": None}], "note": ""}
        u, client, rec = self.user([json.dumps(bad), json.dumps(bad)])
        u.answer_gate(PLAN)
        self.assertEqual(len(client.calls), 2)
        (fb,) = events(rec, "sim_gate_fallback")
        self.assertEqual(fb["reason"], "invalid")


class TestApiErrorFallback(unittest.TestCase):
    def raising(self, exc, provider="anthropic"):
        client = ProviderFake(provider, fixtures={"sim_user": "/done"})
        client.complete = mock.Mock(side_effect=exc)
        rec = Recorder(tempfile.mkdtemp())
        u = SimUser(CASE, "You are a PhD student.", {}, "fake", rec, 6, client=client)
        u.next_message(None)
        return u, client, rec

    def test_a_400_becomes_a_visible_fallback(self):
        u, client, rec = self.raising(bad_request())
        resp = u.answer_gate(PLAN)
        self.assertEqual((resp.action, resp.gate_id), ("approve", PLAN.gate_id))
        self.assertEqual(client.complete.call_count, 1)                       # no retry on top of the policy
        (fb,) = events(rec, "sim_gate_fallback")
        self.assertEqual((fb["reason"], fb["attempts"]), ("api_error", 1))
        self.assertIn("BadRequestError", fb["errors"][0])
        self.assertIn("compiled grammar is too large", fb["errors"][0])

    def test_retries_used_up_and_connection_errors_too(self):
        for exc in (RetryableError("anthropic 529: overloaded"),
                    anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))):
            with self.subTest(exc=type(exc).__name__):
                u, _, rec = self.raising(exc)
                self.assertEqual(u.answer_gate(PLAN).action, "approve")
                self.assertEqual(events(rec, "sim_gate_fallback")[0]["reason"], "api_error")

    def test_a_cost_stop_is_not_swallowed(self):
        u, _, rec = self.raising(CostLimitReached("limit"))
        with self.assertRaises(CostLimitReached):
            u.answer_gate(PLAN)
        self.assertEqual(events(rec, "sim_gate_fallback"), [])

    def test_the_agents_turn_goes_on(self):
        """A full _toy run whose sim user gets a 400 on every gate call: the gates are approved by the
        fallback, and the agent's turns end normally (no agent_error)."""
        models = resolve_models(dict(load_models(), provider="fake"))
        real = sim_user.sim_client

        def client(models_):
            c = real(models_)
            orig = c.complete

            def complete(node, *a, **k):
                if node == "sim_gate":
                    raise bad_request()
                return orig(node, *a, **k)
            c.complete = complete
            return c
        with mock.patch.object(run, "RUNS_DIR", __import__("pathlib").Path(tempfile.mkdtemp())), \
                mock.patch.object(run, "sim_client", client):
            result = run.run_session("_toy", "sim", "proposed", models=models, score=False)
        self.assertTrue(result.ok)
        evs = json.loads((result.run_dir / "trajectory.json").read_text())
        fb = [e for e in evs if e["type"] == "sim_gate_fallback"]
        self.assertTrue(fb and all(e["reason"] == "api_error" for e in fb))
        self.assertEqual(len(fb), sum(e["type"] == "gate_response" for e in evs))
        self.assertFalse([e for e in evs if e["type"] in ("agent_error", "error")])


if __name__ == "__main__":
    unittest.main()
