"""Gates over the chat channel (DESIGN.md §3.1, §3.3, §3.5): answer_gate for
the sim user (fake client) and the terminal user (scripted input),
bind_user, gate events, the shared run function, and the sim user's port to
harness/llm.

No network and no API key: model calls use FakeClient, or a stub in place of
the Anthropic SDK where the test is about the exact request.
"""
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import anthropic

from harness import run
from harness.channel import Agent, GateChannel, User, run_conversation
from harness.config import REPO_ROOT, SIM_USER_MAX_TOKENS, load_models, resolve_models
from harness.contracts import GATE_ADAPTER, GateResponse, response_errors
from harness.llm import FakeClient
from harness.recorder import Recorder
from harness.users.human_user import HumanUser
from harness.users.sim_user import CARD, CARD_ANSWER, GATE_RULES_PATH, RESEARCHER, SimUser, sim_client

SAMPLES = REPO_ROOT / "design" / "samples"
_GATES = json.loads((SAMPLES / "gate_messages.json").read_text())
PLAN = GATE_ADAPTER.validate_python(_GATES["gates"][0])
PAPER_SET = GATE_ADAPTER.validate_python(_GATES["gates"][1])
CASE = {"goal": "Review retrieval practice studies.", "initial_prompt": "Please review the literature.",
        "script": {"followups": [{"after_turn": 1, "message": "Why did you leave out {title:T008}?"}]}}
PAPERS = {"T008": {"title": "The testing effect in college classrooms: a meta-analysis"}}
APPROVE = {"action": "approve", "edits": [], "note": ""}
FAKE_MODELS = resolve_models(dict(load_models(), provider="fake"))


def recorder():
    return Recorder(tempfile.mkdtemp())


def sim_user(rec, fixtures=None, rules="Approve every gate."):
    client = FakeClient(fixtures=fixtures or {}, sleep=lambda s: None)
    return SimUser(CASE, "A careful researcher.", PAPERS, "fake", rec, 6, client=client, gate_rules=rules), client


def events(rec, kind):
    return [e for e in rec.events if e["type"] == kind]


class GateAgent(Agent):
    """Asks one plan gate and one paper-set gate in every user turn."""

    def __init__(self, *a, **kw):
        self.answer_gate, self.answers = None, []

    def bind_user(self, answer_gate):
        self.answer_gate = answer_gate

    def respond(self, user_message, turn):
        for gate in (PLAN, PAPER_SET):
            g = gate.model_copy(update={"turn": turn, "gate_id": f"g{gate.kind}-t{turn}-r1"})
            self.answers.append(self.answer_gate(g))
        return f"Report for turn {turn} [T001]."


class TestChannel(unittest.TestCase):
    def test_gates_are_recorded_and_are_not_user_turns(self):
        rec = recorder()
        user, client = sim_user(rec, {"sim_gate": APPROVE, "sim_user": "/done"})
        agent = GateAgent()
        run_conversation(agent, user, rec, max_user_turns=6)
        reqs, resps = events(rec, "gate_request"), events(rec, "gate_response")
        self.assertEqual([e["gate_id"] for e in reqs], ["gplan-t1-r1", "gpaper_set-t1-r1",
                                                        "gplan-t2-r1", "gpaper_set-t2-r1"])
        self.assertEqual([e["turn"] for e in resps], [1, 1, 2, 2])
        self.assertTrue(all(e["responder"] == "sim" and e["action"] == "approve" for e in resps))
        self.assertEqual(reqs[0]["gate"]["kind"], "plan")
        # 2 user turns (initial prompt + scripted follow-up), then the sim user is done
        self.assertEqual([e["turn"] for e in events(rec, "user_message")], [1, 2])
        self.assertEqual(rec.user_turns, 2)

    def test_scripted_turns_still_fire_on_turn_numbers(self):
        rec = recorder()
        user, _ = sim_user(rec, {"sim_gate": APPROVE, "sim_user": "/done"})
        run_conversation(GateAgent(), user, rec, max_user_turns=6)
        msgs = [e["text"] for e in events(rec, "user_message")]
        self.assertEqual(msgs[1], "Why did you leave out The testing effect in college classrooms: a meta-analysis?")
        self.assertEqual(events(rec, "sim_scripted_followup")[0]["after_turn"], 1)

    def test_baseline_ignores_bind_user(self):
        from harness.agents.baseline import BaselineAgent
        self.assertIs(BaselineAgent.bind_user, Agent.bind_user)

    def test_answer_must_be_for_the_gate_asked(self):
        class WrongUser(User):
            def next_message(self, m):
                return None

            def answer_gate(self, gate):
                return GateResponse(gate_id="gplan-t9-r1", action="approve", responder="sim")
        with self.assertRaisesRegex(ValueError, "not gplan-t1-r1"):
            GateChannel(WrongUser(), recorder())(PLAN)

    def test_users_without_gates_say_so(self):
        class ChatOnly(User):
            def next_message(self, m):
                return None
        with self.assertRaises(NotImplementedError):
            ChatOnly().answer_gate(PLAN)


class TestSimUserGates(unittest.TestCase):
    def test_approve(self):
        rec = recorder()
        user, client = sim_user(rec, {"sim_gate": APPROVE})
        resp = user.answer_gate(PAPER_SET)
        self.assertEqual((resp.gate_id, resp.action, resp.responder), ("gpaper_set-t1-r1", "approve", "sim"))
        self.assertEqual(user.turn, 0)                                   # SG8: no turn, no script step
        self.assertEqual([w for w, _ in user.transcript], [CARD, CARD_ANSWER])
        self.assertIn("Approve every gate.", client.calls[0]["system"])  # the rules are in the prompt
        self.assertEqual(len(client.calls), 1)

    def test_valid_edit(self):
        user, _ = sim_user(recorder(), {"sim_gate": {"action": "edit", "note": "",
                                                     "edits": [{"op": "rename_section", "target": "S2",
                                                                "value": {"title": "Non-randomized studies"}}]}})
        user.transcript.append((RESEARCHER, "Please group the non-randomized studies together."))  # SG9
        resp = user.answer_gate(PAPER_SET)
        self.assertEqual(resp.edits[0].op, "rename_section")
        self.assertEqual(response_errors(resp, PAPER_SET), [])

    def test_invalid_answer_gets_one_retry(self):
        bad = {"action": "edit", "edits": [{"op": "remove_query", "target": "Q1"}], "note": ""}
        rec = recorder()
        user, client = sim_user(rec, {"sim_gate": [bad, APPROVE]})
        resp = user.answer_gate(PAPER_SET)
        self.assertEqual(resp.action, "approve")
        self.assertEqual(len(client.calls), 2)
        self.assertIn("isn't valid", client.calls[1]["messages"][-1]["content"])
        self.assertEqual(events(rec, "sim_gate_fallback"), [])

    def test_two_invalid_answers_fall_back_to_approve_and_are_logged(self):
        bad_ops = {"action": "edit", "edits": [{"op": "move", "target": "T999", "value": {"to": "include"}}],
                   "note": ""}
        for name, fixture in [("bad ids", bad_ops), ("not json", "I approve."),
                              ("approve with edits", {"action": "approve", "note": "",
                                                      "edits": [{"op": "remove_section", "target": "S1"}]})]:
            with self.subTest(name):
                rec = recorder()
                user, client = sim_user(rec, {"sim_gate": fixture})
                resp = user.answer_gate(PAPER_SET)
                self.assertEqual((resp.action, resp.edits, len(client.calls)), ("approve", [], 2))
                (fb,) = events(rec, "sim_gate_fallback")
                self.assertEqual((fb["gate_id"], fb["attempts"]), ("gpaper_set-t1-r1", 2))
                self.assertTrue(fb["errors"])

    def test_gate_calls_are_recorded_as_sim_user_usage(self):
        rec = recorder()
        user, _ = sim_user(rec, {"sim_gate": APPROVE})
        user.answer_gate(PLAN)
        (u,) = events(rec, "usage")
        self.assertEqual((u["role"], u["node"], u["provider"]), ("sim_user", "sim_gate", "fake"))

    def test_rules_file_block_is_the_default_prompt(self):
        text = GATE_RULES_PATH.read_text()
        self.assertNotIn("PLACEHOLDER", text)
        rec = recorder()
        client = FakeClient(fixtures={"sim_gate": APPROVE}, sleep=lambda s: None)
        SimUser(CASE, "p", PAPERS, "fake", rec, 6, client=client).answer_gate(PLAN)
        system = client.calls[0]["system"]
        self.assertIn("**SG1.**", system)
        self.assertIn("**SG9 (paper-set card, outline).**", system)
        self.assertNotIn("sim-rules:start", system)
        self.assertNotIn("Changes from DESIGN.md", system)


class TestSimUserChatPort(unittest.TestCase):
    def test_fake_provider(self):
        rec = recorder()
        user, _ = sim_user(rec, {"sim_user": ["Can you also cover transfer tests?", "/done"]})
        user.followups = {}
        self.assertEqual(user.next_message(None), "Please review the literature.")
        self.assertEqual(user.next_message("Here is a review."), "Can you also cover transfer tests?")
        self.assertIsNone(user.next_message("Updated review."))
        self.assertEqual([e["provider"] for e in events(rec, "usage")], ["fake", "fake"])
        self.assertEqual(user.turn, 2)

    def test_sim_client_by_provider(self):
        self.assertIsInstance(sim_client(FAKE_MODELS), FakeClient)
        c = sim_client(resolve_models(load_models()))
        self.assertEqual((c.provider, c.cache, c.max_tokens), ("anthropic", False, SIM_USER_MAX_TOKENS))


class StubSDK:
    def __init__(self, replies, **kw):
        self.init_kwargs, self.replies, self.requests = kw, list(replies), []
        self.messages = SimpleNamespace(create=self.create)

    def create(self, **kw):
        self.requests.append(kw)
        return self.replies.pop(0)


def claude(text, stop="end_turn"):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason=stop, stop_details=None,
                           model="claude-sonnet-5-5", _request_id="req_1",
                           usage=SimpleNamespace(input_tokens=10, output_tokens=3, cache_read_input_tokens=0,
                                                 cache_creation_input_tokens=0))


class TestSimUserUnderAnthropic(unittest.TestCase):
    def user(self, replies):
        stub = {}

        def make(**kw):
            stub["sdk"] = StubSDK(replies, **kw)
            return stub["sdk"]
        rec = recorder()
        with mock.patch.object(anthropic, "Anthropic", make):
            u = SimUser(CASE, "p", PAPERS, "claude-sonnet-5-5", rec, 6)
        u.followups = {}
        u.next_message(None)
        return u, stub["sdk"], rec

    def test_request_and_usage_event_are_unchanged(self):
        u, sdk, rec = self.user([claude('"Thanks, one more question."')])
        self.assertEqual(u.next_message("A review."), "Thanks, one more question.")
        self.assertEqual(sdk.init_kwargs, {"max_retries": 5})
        (req,) = sdk.requests
        self.assertEqual(set(req), {"model", "max_tokens", "system", "messages"})
        self.assertEqual((req["model"], req["max_tokens"]), ("claude-sonnet-5-5", SIM_USER_MAX_TOKENS))
        (usage,) = events(rec, "usage")
        self.assertEqual(set(usage), {"type", "ts", "role", "turn", "model", "response_model", "request_id",
                                      "stop_reason", "input_tokens", "cache_read_input_tokens",
                                      "cache_creation_input_tokens", "output_tokens"})

    def test_refusal_ends_the_session(self):
        u, _, rec = self.user([claude("", stop="refusal")])
        self.assertIsNone(u.next_message("A review."))
        self.assertEqual(events(rec, "sim_user_decision")[0]["stop_reason"], "refusal")
        self.assertEqual(len(events(rec, "usage")), 1)

    def test_max_tokens_fails_the_run(self):
        u, _, rec = self.user([claude("half a sent", stop="max_tokens")])
        with self.assertRaisesRegex(RuntimeError, "max_tokens"):
            u.next_message("A review.")
        self.assertEqual(events(rec, "sim_user_error")[0]["stop_reason"], "max_tokens")


class TestHumanGateMenus(unittest.TestCase):
    def answer(self, gate, typed: str):
        out = io.StringIO()
        resp = HumanUser({"goal": "g", "initial_prompt": "p"}, inp=io.StringIO(typed), out=out).answer_gate(gate)
        self.assertEqual(response_errors(resp, gate), [])
        return resp, out.getvalue()

    def ops(self, resp):
        return [e.model_dump(mode="json", exclude_none=True) for e in resp.edits]

    def test_approve(self):
        resp, out = self.answer(PLAN, "1\n")
        self.assertEqual((resp.action, resp.responder), ("approve", "human"))
        self.assertIsNotNone(resp.latency_s)
        self.assertIn("[C1] include · population", out)                # the card is shown
        self.assertIn("Change a criterion's wording", out)

    def test_plan_edits(self):
        resp, _ = self.answer(PLAN, "2\nC1\nUndergraduates in STEM courses\n8\n11\ns\n")
        self.assertEqual(self.ops(resp), [
            {"op": "edit_criterion", "target": "C1", "value": {"text": "Undergraduates in STEM courses"}},
            {"op": "remove_query", "target": "Q3"}])
        resp, _ = self.answer(PLAN, "5\n7\nin\n7\nretrieval practice flashcards\ns\n")
        self.assertEqual(self.ops(resp), [
            {"op": "set_scope", "target": "K2", "value": {"in_scope": True}},
            {"op": "add_query", "value": {"text": "retrieval practice flashcards", "limit": 50,
                                          "purpose": "re-search"}}])

    def test_menu_numbers_for_g2(self):
        _, out = self.answer(PAPER_SET, "1\n")
        for line in [" 2. Move a paper", " 5. Outline: rename a section", " 6. Outline: add a section",
                     " 7. Outline: merge two sections", " 8. Outline: move a section", " 9. Outline: move a paper",
                     "10. Outline: remove a section", "11. Show every excluded paper"]:
            self.assertIn(line, out)

    def test_outline_rename_and_reorder(self):
        resp, _ = self.answer(PAPER_SET, "5\nS2\nNon-randomized studies\n8\nS2\n1\ns\n")
        self.assertEqual(self.ops(resp), [
            {"op": "rename_section", "target": "S2", "value": {"title": "Non-randomized studies"}},
            {"op": "reorder_sections", "value": {"order": ["S2", "S1"]}}])

    def test_outline_merge(self):
        resp, _ = self.answer(PAPER_SET, "7\nS2\nS1\ns\n")
        self.assertEqual(self.ops(resp), [
            {"op": "assign_section", "target": p, "value": {"section_id": "S1"}} for p in ("T003", "T005", "T007")
        ] + [{"op": "remove_section", "target": "S2"}])

    def test_move_papers_between_sections_and_to_not_discussed(self):
        resp, _ = self.answer(PAPER_SET, "9\nT003\nS1\n9\n6\nnd\ns\n")
        self.assertEqual(self.ops(resp), [
            {"op": "assign_section", "target": "T003", "value": {"section_id": "S1"}},
            {"op": "assign_section", "target": "T007", "value": {"section_id": "not_discussed"}}])

    def test_new_section_then_a_paper_into_it(self):
        resp, _ = self.answer(PAPER_SET, "6\nComputer-based practice\n9\nT005\nS3\ns\n")
        self.assertEqual([e.op for e in resp.edits], ["add_section", "assign_section"])
        self.assertEqual(resp.edits[1].value.section_id, "S3")

    def test_move_a_paper_out_matches_the_sample_human_answer(self):
        resp, _ = self.answer(PAPER_SET, "2\nT005\nexclude\nC2\n5\nS2\nNon-randomized studies\n"
                                         "n\nOptional flashcard use isn't an assigned intervention.\ns\n")
        sample = GateResponse.model_validate(_GATES["responses"][2])
        self.assertEqual(resp.edits, sample.edits)
        self.assertEqual(resp.note, sample.note)

    def test_refused_edit_isnt_kept(self):
        resp, out = self.answer(PAPER_SET, "9\nT008\n1\n")                 # T008 is excluded
        self.assertIn("isn't in the included set", out)
        self.assertEqual(resp.action, "approve")

    def test_set_scope_on_g2(self):
        resp, _ = self.answer(PAPER_SET, "4\nK2\nin\ns\n")
        self.assertEqual(self.ops(resp), [{"op": "set_scope", "target": "K2", "value": {"in_scope": True}}])

    def test_undo_show_and_end_of_input(self):
        resp, out = self.answer(PAPER_SET, "11\n5\nS1\nX\nu\nv\n")      # input ends: approve
        self.assertIn("[T008] The testing effect in college classrooms", out)
        self.assertIn("Removed: rename_section", out)
        self.assertEqual((resp.action, resp.edits), ("approve", []))

    def test_only_allowed_ops_are_offered(self):
        gate = PAPER_SET.model_copy(update={"edit_ops": ["move"]})
        _, out = self.answer(gate, "1\n")
        self.assertIn("Move a paper", out)
        self.assertNotIn("Outline:", out)


class TestSharedRun(unittest.TestCase):
    def test_run_session_with_gates_on_the_fake_provider(self):
        def users(mode, case, tools, models, rec):
            client = FakeClient(fixtures={"sim_gate": APPROVE, "sim_user": "/done"})
            return SimUser(case["spec"], case["persona"], tools.papers, "fake", rec, 6,
                           find_ids=tools.find_ids, client=client)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(run, "RUNS_DIR", Path(d)), \
                mock.patch.dict(run.AGENTS, {"gates": GateAgent}):
            result = run.run_session("_toy", "sim", "gates", models=FAKE_MODELS, user_factory=users)
            files = {p.name for p in result.run_dir.iterdir()}
            events_ = json.loads((result.run_dir / "trajectory.json").read_text())
        self.assertTrue(result.ok)
        self.assertEqual(files, {"config.json", "trajectory.json", "reward.json", "cost.json"})
        self.assertEqual(result.config["provider"], "fake")
        self.assertEqual(result.config["sim_gate_rules_sha256"],
                         hashlib.sha256(GATE_RULES_PATH.read_bytes()).hexdigest())
        self.assertEqual(sum(e["type"] == "gate_response" for e in events_), 2 * result.reward["user_turns"])
        self.assertEqual(result.cost["cost_usd"], 0.0)

    def test_baseline_needs_anthropic(self):
        with self.assertRaises(run.UnsupportedProvider):
            run.run_session("_toy", "sim", "baseline", models=FAKE_MODELS)


if __name__ == "__main__":
    unittest.main()
