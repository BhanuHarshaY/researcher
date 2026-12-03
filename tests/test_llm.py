"""harness/llm: provider settings, the fake client, retries, request settings,
the Gemini schema normalizer and cost_usd.

No network and no API key: model calls use FakeClient, and the anthropic and
gemini clients are given stub SDK objects that record the request instead of
sending it.
"""
import copy
import json
import os
import random
import socket
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Literal, Optional
from unittest import mock

import anthropic
import httpx2
import jsonschema
from pydantic import BaseModel, Field

from harness import config as hconfig
from harness.config import AGENT_MAX_TOKENS, REPO_ROOT, load_models, resolve_models
from harness.contracts import ScreeningOutput, ScreenerVerdict
from harness.contracts.export_schemas import EXPORTS
from harness.llm import (
    FORBIDDEN_REQUEST_FIELDS, FakeClient, LLMRefusal, LLMSchemaError, RetryableError, RetryPolicy,
    make_client, request_hash,
)
from harness.llm.anthropic_client import AnthropicClient
from harness.llm.base import check_no_forbidden_fields
from harness.llm.fake import FakeFixtureMissing
from harness.llm.gemini_client import GeminiClient
from harness.llm.pricing import cost_usd, run_cost
from harness.llm.schema import SchemaNormalizeError, to_gemini_schema, walk_keys

SAMPLES = REPO_ROOT / "design" / "samples"
RUNS = REPO_ROOT / "runs"
MSG = [{"role": "user", "content": "Screen these papers."}]
CFG = {"agent_model": "claude-sonnet-5-5", "sim_user_model": "claude-sonnet-5-5",
       "judge_model": "claude-sonnet-5-5", "temperature": 1.0,
       "dev_models": {"gemini": {"agent_model": "g-agent", "judge_model": "g-judge", "sim_user_model": "g-sim",
                                 "thinking_level": "low"},
                      "fake": {"agent_model": "fake", "judge_model": "fake", "sim_user_model": "fake"}},
       "prices_usd_per_mtok": {"claude-sonnet-5-5": {"input": 2.0, "output": 10.0, "cache_write_5m": 2.5,
                                                     "cache_read": 0.1}}}
NO_SLEEP = dict(sleep=lambda s: None)


def sample(name):
    return json.loads((SAMPLES / name).read_text())


class Small(BaseModel):
    kind: Literal["a", "b"]
    count: int = Field(ge=1)
    note: Optional[str]
    tags: list[str]
    flag: bool


# ---------- provider settings ----------
class TestResolveModels(unittest.TestCase):
    def test_repo_config_is_anthropic_with_the_top_level_models(self):
        raw = load_models()
        m = resolve_models(raw)
        self.assertEqual(m["provider"], "anthropic")
        for k in ("agent_model", "sim_user_model", "judge_model", "temperature"):
            self.assertEqual(m[k], raw[k])
        self.assertIsNone(m["thinking_level"])

    def test_missing_provider_means_anthropic(self):
        m = resolve_models(CFG)
        self.assertEqual((m["provider"], m["agent_model"], m["thinking_level"]),
                         ("anthropic", "claude-sonnet-5-5", None))

    def test_gemini_uses_dev_models_and_thinking_low(self):
        m = resolve_models(dict(CFG, provider="gemini"))
        self.assertEqual((m["agent_model"], m["judge_model"], m["sim_user_model"], m["thinking_level"]),
                         ("g-agent", "g-judge", "g-sim", "low"))
        cfg = copy.deepcopy(CFG)
        del cfg["dev_models"]["gemini"]["thinking_level"]
        self.assertEqual(resolve_models(dict(cfg, provider="gemini"))["thinking_level"], "low")

    def test_repo_gemini_settings(self):
        m = resolve_models(dict(load_models(), provider="gemini"))
        self.assertEqual((m["agent_model"], m["judge_model"], m["sim_user_model"]),
                         ("gemini-3.8-flash", "gemini-3.8-flash", "gemini-3.1-flash-lite"))
        self.assertEqual(m["thinking_level"], "low")
        prices = load_models()["prices_usd_per_mtok"]
        self.assertEqual(prices["gemini-3.8-flash"], {"input": 0.75, "output": 3.75, "cache_read": 0.075})
        self.assertTrue(prices["gemini-3.1-flash-lite"]["verify"])

    def test_thinking_level_never_reaches_anthropic_or_fake(self):
        with self.assertRaisesRegex(ValueError, "development-only"):
            resolve_models(dict(CFG, thinking_level="low"))
        cfg = copy.deepcopy(CFG)
        cfg["dev_models"]["fake"]["thinking_level"] = "low"
        with self.assertRaisesRegex(ValueError, "isn't supported"):
            resolve_models(dict(cfg, provider="fake"))
        with self.assertRaises(TypeError):
            AnthropicClient("m", client=object(), thinking_level="low")

    def test_bad_settings(self):
        for cfg in [dict(CFG, provider="openai"), dict(CFG, provider="ollama")]:
            with self.subTest(cfg["provider"]), self.assertRaises(ValueError):
                resolve_models(cfg)
        cfg = copy.deepcopy(CFG)
        cfg["dev_models"]["gemini"]["thinking_level"] = "max"
        with self.assertRaisesRegex(ValueError, "thinking_level"):
            resolve_models(dict(cfg, provider="gemini"))

    def test_model_names_only_in_models_yaml(self):
        names = set()
        raw = load_models()
        names |= {raw[k] for k in ("agent_model", "sim_user_model", "judge_model")}
        for dev in raw["dev_models"].values():
            names |= {v for k, v in dev.items() if k.endswith("_model") and v != "fake"}
        for path in (REPO_ROOT / "harness" / "llm").glob("*.py"):
            text = path.read_text()
            for name in names:
                self.assertNotIn(name, text, f"{name} hard-coded in {path.name}")

    def test_ollama_client_not_built_yet(self):
        with self.assertRaises(NotImplementedError):
            make_client("agent", {"provider": "ollama", "agent_model": "x"})


# ---------- fake client ----------
class TestFakeClient(unittest.TestCase):
    def test_fixture_returns_a_validated_object(self):
        c = FakeClient(fixtures={"screen": sample("screening_output.json")})
        r = c.complete("screen", "system", MSG, schema=ScreeningOutput)
        self.assertIsInstance(r.parsed, ScreeningOutput)
        self.assertEqual(r.parsed.decisions[1].paper_id, "T009")
        self.assertGreater(r.usage.input_tokens, 0)
        self.assertEqual((r.usage.provider, r.attempts), ("fake", 1))

    def test_deterministic(self):
        a = FakeClient(fixtures={"screen": sample("screening_output.json")})
        b = FakeClient(fixtures={"screen": sample("screening_output.json")})
        ra, rb = (x.complete("screen", "s", MSG, ScreeningOutput) for x in (a, b))
        self.assertEqual((ra.text, ra.usage, ra.request_hash), (rb.text, rb.usage, rb.request_hash))
        t1, t2 = (FakeClient().complete("respond", "s", MSG).text for _ in range(2))
        self.assertEqual(t1, t2)
        self.assertIn("respond", t1)

    def test_canned_output_for_a_simple_schema(self):
        r = FakeClient().complete("n", "s", MSG, schema=Small)
        self.assertEqual(r.parsed, Small(kind="a", count=1, note=None, tags=[], flag=False))

    def test_schema_it_cannot_fill_needs_a_fixture(self):
        with self.assertRaisesRegex(FakeFixtureMissing, "no fixture for node 'screen'"):
            FakeClient().complete("screen", "s", MSG, schema=ScreenerVerdict)

    def test_invalid_fixture_fails_like_a_bad_model_reply(self):
        bad = dict(sample("screening_output.json"), batch_id="batch one")
        with self.assertRaises(LLMSchemaError) as cm:
            FakeClient(fixtures={"screen": bad}).complete("screen", "s", MSG, ScreeningOutput)
        self.assertIn("batch one", cm.exception.raw_text)

    def test_fixture_lists_and_callables(self):
        c = FakeClient(fixtures={"r": ["one", "two"], "q": lambda req: f"node={req['node']}"})
        self.assertEqual([c.complete("r", "s", MSG).text for _ in range(3)], ["one", "two", "two"])
        self.assertEqual(c.complete("q", "s", MSG).text, "node=q")

    def test_recorded_replies_by_node_and_request_hash(self):
        h = request_hash("s", MSG, None)
        c = FakeClient(recorded={("respond", h): "recorded reply"})
        self.assertEqual(c.complete("respond", "s", MSG).text, "recorded reply")
        self.assertNotEqual(c.complete("respond", "other system", MSG).text, "recorded reply")

    def test_no_api_key_and_no_network(self):
        def no_network(*a, **k):
            raise AssertionError("the fake client opened a socket")

        env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY")}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(socket, "socket", no_network):
            client = make_client("agent", resolve_models(dict(CFG, provider="fake")))
            self.assertIsInstance(client, FakeClient)
            self.assertEqual(client.complete("respond", "s", MSG).usage.model, "fake")

    def test_messages_must_end_with_the_user(self):
        with self.assertRaises(ValueError):
            FakeClient().complete("n", "s", [{"role": "assistant", "content": "hi"}])


# ---------- retries ----------
class TestRetries(unittest.TestCase):
    def test_rate_limits_are_retried_with_backoff(self):
        delays, notes = [], []
        c = FakeClient(fail_first=3, retry=RetryPolicy(base_delay_s=2, max_delay_s=60, jitter=0),
                       sleep=delays.append, on_retry=notes.append)
        r = c.complete("n", "s", MSG)
        self.assertEqual(r.attempts, 4)
        self.assertEqual(delays, [2, 4, 8])
        self.assertEqual([n["attempt"] for n in notes], [1, 2, 3])

    def test_backoff_is_capped_and_gives_up(self):
        delays = []
        c = FakeClient(fail_first=99, retry=RetryPolicy(max_attempts=5, base_delay_s=10, max_delay_s=25, jitter=0),
                       sleep=delays.append)
        with self.assertRaises(RetryableError):
            c.complete("n", "s", MSG)
        self.assertEqual(delays, [10, 20, 25, 25])
        self.assertEqual(len(c.calls), 5)

    def test_jitter_stays_within_bounds(self):
        from harness.llm.base import with_retries
        state, delays = {"n": 0}, []

        def flaky():
            state["n"] += 1
            if state["n"] < 3:
                raise RetryableError("429")
            return "ok"

        out, attempts = with_retries(flaky, RetryPolicy(base_delay_s=4, jitter=0.25), delays.append,
                                     rng=random.Random(0))
        self.assertEqual((out, attempts), ("ok", 3))
        self.assertTrue(4 <= delays[0] <= 5 and 8 <= delays[1] <= 10, delays)

    def test_schema_errors_are_not_retried(self):
        c = FakeClient(fixtures={"n": "not json"}, **NO_SLEEP)
        with self.assertRaises(LLMSchemaError):
            c.complete("n", "s", MSG, schema=Small)
        self.assertEqual(len(c.calls), 1)


# ---------- request settings: anthropic ----------
def anthropic_error(cls, status, headers=None):
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls("busy", response=httpx2.Response(status, request=req, headers=headers or {}), body=None)


class StubMessages:
    def __init__(self, replies):
        self.replies, self.requests = list(replies), []

    def create(self, **kw):
        self.requests.append(kw)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def claude_reply(text, stop="end_turn"):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason=stop, stop_details=None,
                           usage=SimpleNamespace(input_tokens=100, output_tokens=20, cache_read_input_tokens=30,
                                                 cache_creation_input_tokens=0))


class TestAnthropicClient(unittest.TestCase):
    def client(self, replies):
        stub = SimpleNamespace(messages=StubMessages(replies))
        return AnthropicClient("claude-sonnet-5-5", client=stub, **NO_SLEEP), stub.messages

    def test_request_matches_the_baseline_settings(self):
        c, _ = self.client([])
        req = c.request("sys", MSG)
        self.assertEqual(set(req), {"model", "max_tokens", "system", "messages", "cache_control"})
        self.assertEqual((req["max_tokens"], req["cache_control"]), (AGENT_MAX_TOKENS, {"type": "ephemeral"}))
        req = c.request("sys", MSG, ScreeningOutput)
        self.assertEqual(set(req) - {"output_config"}, {"model", "max_tokens", "system", "messages", "cache_control"})
        self.assertEqual(set(req["output_config"]), {"format"})          # no effort
        self.assertEqual(req["output_config"]["format"]["type"], "json_schema")
        self.assertFalse(FORBIDDEN_REQUEST_FIELDS & set(req))

    def test_parsed_output_and_usage(self):
        c, msgs = self.client([claude_reply(json.dumps(sample("screening_output.json")))])
        r = c.complete("screen", "sys", MSG, ScreeningOutput)
        self.assertIsInstance(r.parsed, ScreeningOutput)
        self.assertEqual((r.usage.input_tokens, r.usage.cache_read_input_tokens, r.usage.output_tokens),
                         (100, 30, 20))
        self.assertNotIn("temperature", msgs.requests[0])

    def test_rate_limit_and_overload_are_retried(self):
        c, msgs = self.client([anthropic_error(anthropic.RateLimitError, 429, {"retry-after": "7"}),
                               anthropic_error(anthropic.InternalServerError, 529),
                               claude_reply("done")])
        delays = []
        c.sleep = delays.append
        r = c.complete("respond", "sys", MSG)
        self.assertEqual((r.text, r.attempts, len(msgs.requests)), ("done", 3, 3))
        self.assertGreaterEqual(delays[0], 7)                            # retry-after honoured

    def test_other_errors_are_not_retried(self):
        c, msgs = self.client([anthropic_error(anthropic.BadRequestError, 400)])
        with self.assertRaises(anthropic.BadRequestError):
            c.complete("respond", "sys", MSG)
        self.assertEqual(len(msgs.requests), 1)

    def test_refusal(self):
        c, _ = self.client([claude_reply("", stop="refusal")])
        with self.assertRaises(LLMRefusal):
            c.complete("respond", "sys", MSG)

    def test_forbidden_field_check(self):
        for bad in [{"temperature": 1.0}, {"top_p": 0.9}, {"output_config": {"effort": "low"}},
                    {"thinking": {"type": "adaptive"}}]:
            with self.subTest(bad), self.assertRaises(AssertionError):
                check_no_forbidden_fields({"model": "m", **bad})
        check_no_forbidden_fields({"output_config": {"format": {"schema": {"properties": {"seed": {}}}}}})


# ---------- request settings: gemini ----------
class StubModels:
    def __init__(self, replies):
        self.replies, self.requests = list(replies), []

    def generate_content(self, **kw):
        self.requests.append(kw)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def gemini_reply(text, finish="STOP"):
    return SimpleNamespace(
        text=text, prompt_feedback=None, candidates=[SimpleNamespace(finish_reason=f"FinishReason.{finish}")],
        usage_metadata=SimpleNamespace(prompt_token_count=1000, cached_content_token_count=400,
                                       candidates_token_count=50, thoughts_token_count=30))


class TestGeminiClient(unittest.TestCase):
    def client(self, replies, **kw):
        stub = SimpleNamespace(models=StubModels(replies))
        return GeminiClient("gemini-model", client=stub, **NO_SLEEP, **kw), stub.models

    def test_config_has_thinking_low_and_no_sampling(self):
        from google.genai import types
        c, _ = self.client([])
        cfg = c.config("sys", ScreeningOutput)
        self.assertEqual(cfg.thinking_config.thinking_level, types.ThinkingLevel.LOW)
        self.assertEqual(cfg.response_mime_type, "application/json")
        self.assertEqual(cfg.max_output_tokens, AGENT_MAX_TOKENS)
        for f in ("temperature", "top_p", "top_k", "seed", "presence_penalty", "frequency_penalty"):
            self.assertIsNone(getattr(cfg, f))
        self.assertNotIn("$defs", json.dumps(cfg.response_json_schema))
        c, _ = self.client([], thinking_level=None)
        self.assertIsNone(c.config("sys").thinking_config)

    def test_parsed_output_and_usage(self):
        c, models = self.client([gemini_reply(json.dumps(sample("screening_output.json")))])
        r = c.complete("screen", "sys", MSG + [{"role": "assistant", "content": "ok"}, MSG[0]], ScreeningOutput)
        self.assertIsInstance(r.parsed, ScreeningOutput)
        u = r.usage
        self.assertEqual((u.input_tokens, u.cache_read_input_tokens, u.output_tokens, u.thinking_tokens),
                         (600, 400, 80, 30))
        roles = [x.role for x in models.requests[0]["contents"]]
        self.assertEqual(roles, ["user", "model", "user"])

    def test_rate_limit_is_retried(self):
        from google.genai import errors
        err = errors.ClientError(429, {"error": {"code": 429, "message": "quota", "status": "RESOURCE_EXHAUSTED"}})
        c, models = self.client([err, gemini_reply("done")])
        self.assertEqual(c.complete("respond", "sys", MSG).attempts, 2)
        bad = errors.ClientError(400, {"error": {"code": 400, "message": "bad", "status": "INVALID_ARGUMENT"}})
        c, models = self.client([bad])
        with self.assertRaises(errors.ClientError):
            c.complete("respond", "sys", MSG)
        self.assertEqual(len(models.requests), 1)

    def test_needs_an_api_key(self):
        with mock.patch("harness.llm.gemini_client.read_secret", return_value=None):
            with self.assertRaisesRegex(Exception, "GEMINI_API_KEY"):
                GeminiClient("gemini-model")

    def test_safety_block(self):
        c, _ = self.client([gemini_reply("", finish="SAFETY")])
        with self.assertRaises(LLMRefusal):
            c.complete("respond", "sys", MSG)


# ---------- Gemini schema subset ----------
BANNED = {"$ref", "$defs", "pattern", "default", "title", "discriminator", "const",
          "oneOf", "minLength", "maxLength", "$schema", "patternProperties", "propertyNames"}


def additional_properties(node):
    """Every additionalProperties value in a schema."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "additionalProperties":
                yield v
            if k == "properties":
                for sub in v.values():
                    yield from additional_properties(sub)
            else:
                yield from additional_properties(v)
    elif isinstance(node, list):
        for v in node:
            yield from additional_properties(v)


class TestGeminiSchema(unittest.TestCase):
    def test_every_contract_schema(self):
        from pydantic import TypeAdapter
        for name, tp in EXPORTS.items():
            with self.subTest(name):
                original = TypeAdapter(tp).json_schema()
                before = copy.deepcopy(original)
                out = to_gemini_schema(original)
                self.assertEqual(original, before, "the contract schema was modified")
                self.assertFalse(BANNED & set(walk_keys(out)))
                for v in additional_properties(out):     # booleans or value schemas, as in the contract
                    self.assertIsInstance(v, (bool, dict))
                if original.get("additionalProperties") is False:
                    self.assertIs(out.get("additionalProperties"), False)

    def test_dictionary_fields_keep_their_value_schema(self):
        from harness.contracts import SynthesisInput
        out = to_gemini_schema(SynthesisInput.model_json_schema())
        self.assertIs(out["additionalProperties"], False)                # the closed object itself
        evidence = out["properties"]["evidence"]
        self.assertEqual(evidence["type"], "object")
        passage = evidence["additionalProperties"]["items"]              # dict[PaperId, list[Passage]]
        self.assertEqual(set(passage["properties"]), {"pid", "section", "text"})
        self.assertIs(passage["additionalProperties"], False)

    def test_normalized_schemas_still_accept_the_samples(self):
        from harness.contracts.export_schemas import SCHEMA_DIR
        checks = [("RetrievalInput", sample("retrieval_input.json")),
                  ("SynthesisInput", sample("synthesis_input.json")),
                  ("SteeringOutput", sample("steering_output.json")),
                  ("ScreeningOutput", sample("screening_output.json"))]
        checks += [("Gate", g) for g in sample("gate_messages.json")["gates"]]
        checks += [("GateResponse", r) for r in sample("gate_messages.json")["responses"]]
        for name, instance in checks:
            with self.subTest(name):
                schema = to_gemini_schema(json.loads((SCHEMA_DIR / f"{name}.json").read_text()))
                jsonschema.Draft202012Validator(schema).validate(instance)

    def test_rewrites(self):
        schema = {"$defs": {"V": {"type": "string", "enum": ["a", "b"], "title": "V"}},
                  "type": "object", "additionalProperties": False, "title": "X",
                  "properties": {"v": {"$ref": "#/$defs/V", "description": "kept"},
                                 "k": {"const": "x"},
                                 "u": {"oneOf": [{"type": "integer", "minimum": 1}, {"type": "null"}],
                                       "discriminator": {"propertyName": "t"}},
                                 "s": {"type": "string", "pattern": "^S", "format": "uri", "default": "S1"}},
                  "required": ["v"]}
        out = to_gemini_schema(schema)
        self.assertEqual(out["properties"]["v"], {"type": "string", "enum": ["a", "b"], "description": "kept"})
        self.assertEqual(out["properties"]["k"], {"enum": ["x"]})
        self.assertEqual(out["properties"]["u"], {"anyOf": [{"type": "integer", "minimum": 1}, {"type": "null"}]})
        self.assertEqual(out["properties"]["s"], {"type": "string"})
        self.assertEqual(out["required"], ["v"])
        self.assertIs(out["additionalProperties"], False)
        open_map = to_gemini_schema({"type": "object", "additionalProperties": {"$ref": "#/$defs/V"},
                                     "$defs": {"V": {"type": "integer", "title": "V"}}})
        self.assertEqual(open_map, {"type": "object", "additionalProperties": {"type": "integer"}})
        self.assertEqual(to_gemini_schema({"type": "object", "additionalProperties": True}),
                         {"type": "object", "additionalProperties": True})

    def test_recursive_schema_is_rejected(self):
        class Node(BaseModel):
            children: list["Node"]
        with self.assertRaises(SchemaNormalizeError):
            to_gemini_schema(Node.model_json_schema())


# ---------- cost_usd ----------
class TestPricing(unittest.TestCase):
    PRICES = {"claude-sonnet-5-5": {"input": 2.0, "output": 10.0, "cache_write_5m": 2.5, "cache_read": 0.1},
              "lite": {"input": 0.25, "output": 1.5, "cache_read": 0.025, "verify": True}}

    def test_cost_by_role(self):
        rows = [{"role": "agent", "model": "claude-sonnet-5-5", "input_tokens": 1_000_000, "output_tokens": 100_000,
                 "cache_read_input_tokens": 2_000_000, "cache_creation_input_tokens": 400_000},
                {"role": "sim_user", "model": "lite", "input_tokens": 1_000_000, "output_tokens": 0}]
        c = cost_usd(rows, self.PRICES)
        self.assertAlmostEqual(c["by_role"]["agent"], 2.0 + 1.0 + 0.2 + 1.0)
        self.assertAlmostEqual(c["by_role"]["sim_user"], 0.25)
        self.assertAlmostEqual(c["cost_usd"], 4.45)
        self.assertEqual(c["unverified_prices"], ["lite"])

    def test_missing_price_makes_the_total_unknown(self):
        c = cost_usd([{"role": "agent", "model": "claude-haiku-5-5", "input_tokens": 10, "output_tokens": 1}],
                     self.PRICES)
        self.assertIsNone(c["cost_usd"])
        self.assertIsNone(c["by_role"]["agent"])            # not $0
        self.assertEqual(c["missing_prices"], ["claude-haiku-5-5"])

    def test_run_cost_reads_trajectory_and_judgments(self):
        with tempfile.TemporaryDirectory() as d:
            run = Path(d)
            (run / "trajectory.json").write_text(json.dumps([
                {"type": "usage", "role": "agent", "model": "claude-sonnet-5-5", "input_tokens": 500_000,
                 "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
                {"type": "tool_call", "name": "search_papers"}]))
            (run / "judgments.json").write_text(json.dumps({
                "judge_model": "claude-sonnet-5-5",
                "judge_usage": [{"tag": "claims", "input_tokens": 0, "output_tokens": 100_000}]}))
            c = run_cost(run, self.PRICES)
        self.assertEqual(c["by_role"], {"agent": 1.0, "sim_user": 0.0, "judge": 1.0})

    def test_stored_baseline_runs_are_priced(self):
        runs = sorted(p for case in ("case1_systematic_review", "case2_related_work", "case3_field_map")
                      for p in (RUNS / case / "baseline" / "sim").glob("*_*/"))
        self.assertEqual(len(runs), 15)
        opus = load_models()["prices_usd_per_mtok"]["claude-opus-5-5"]
        self.assertEqual(opus, {"input": 4.0, "output": 20.0, "cache_write_5m": 5.0, "cache_read": 0.2})
        for run in runs:
            c = run_cost(run, load_models()["prices_usd_per_mtok"])
            self.assertIsNotNone(c["cost_usd"], c)
            self.assertGreater(c["by_role"]["judge"], 0)


# ---------- run.py ----------
class TestRunConfig(unittest.TestCase):
    def test_config_fields(self):
        from harness.run import provider_config
        self.assertEqual(provider_config(resolve_models(load_models())),
                         {"provider": "anthropic", "effort": "api_default", "thinking_level": None})
        g = provider_config(resolve_models(dict(CFG, provider="gemini")))
        self.assertEqual((g["provider"], g["thinking_level"]), ("gemini", "low"))
        self.assertIn("google_genai_version", g)

    def test_baseline_refuses_other_providers(self):
        from harness import run
        with mock.patch.object(run, "load_models", return_value=dict(CFG, provider="gemini")), \
                mock.patch.object(run, "run_session", side_effect=AssertionError("must not start a run")):
            self.assertEqual(run.main(["--case", "_toy", "--mode", "sim", "--agent", "baseline"]), 2)


if __name__ == "__main__":
    unittest.main()
