"""The baseline is unchanged under provider: anthropic (the default).

A stub stands in for the Anthropic SDK and records the request the baseline
would send; nothing goes over the network.
"""
import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from harness.agents import baseline
from harness.config import AGENT_MAX_TOKENS, CASES_DIR, RUNS_DIR, load_models, resolve_models
from harness.llm.base import check_no_forbidden_fields
from harness.recorder import Recorder, sha256_file
from harness.tools.mock_search import MockSearch

FINAL_RUNS = sorted(p for case in ("case1_systematic_review", "case2_related_work", "case3_field_map")
                    for p in (RUNS_DIR / case / "baseline" / "sim").glob("*_*/"))


class StubAnthropic:
    def __init__(self, *a, **kw):
        self.init_kwargs = kw
        self.requests = []
        self.messages = SimpleNamespace(create=self.create)

    def create(self, **kw):
        self.requests.append(kw)
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text="A report [T001].")], stop_reason="end_turn",
            model=kw["model"], usage=SimpleNamespace(input_tokens=1, output_tokens=1, cache_read_input_tokens=0,
                                                     cache_creation_input_tokens=0))


class TestBaselineRequest(unittest.TestCase):
    def test_request_under_the_default_provider(self):
        models = resolve_models(load_models())
        self.assertEqual(models["provider"], "anthropic")
        self.assertEqual(models["agent_model"], load_models()["agent_model"])
        tools = MockSearch(CASES_DIR / "_toy" / "corpus" / "papers.jsonl")
        with tempfile.TemporaryDirectory() as d, mock.patch.object(baseline.anthropic, "Anthropic", StubAnthropic):
            agent = baseline.BaselineAgent(models["agent_model"], tools, Recorder(d))
            agent.respond("Review the literature.", turn=1)
        self.assertEqual(agent.client.init_kwargs, {"max_retries": 5})
        (req,) = agent.client.requests
        self.assertEqual(set(req), {"model", "max_tokens", "system", "tools", "messages", "cache_control"})
        self.assertEqual(req["model"], load_models()["agent_model"])
        self.assertEqual(req["max_tokens"], AGENT_MAX_TOKENS)
        self.assertEqual(req["system"], baseline.PROMPT_PATH.read_text().strip())
        self.assertEqual(req["tools"], tools.tool_defs)
        check_no_forbidden_fields(req)

    def test_stored_runs_used_this_prompt_and_corpus(self):
        self.assertEqual(len(FINAL_RUNS), 15)
        prompt_sha = sha256_file(baseline.PROMPT_PATH)
        for run in FINAL_RUNS:
            cfg = json.loads((run / "config.json").read_text())
            with self.subTest(run.name, case=cfg["case"]):
                self.assertEqual(cfg["baseline_prompt_sha256"], prompt_sha)
                tools = MockSearch(CASES_DIR / cfg["case"] / "corpus" / "papers.jsonl")
                self.assertEqual(cfg["corpus_sha256"], tools.corpus_sha256)
                self.assertNotIn("provider", cfg)      # stored runs predate the setting: anthropic


if __name__ == "__main__":
    unittest.main()
