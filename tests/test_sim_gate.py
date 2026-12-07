"""Sim-user gate rules (DESIGN.md §3.5, shared/sim_gate_rules.md): the rules
file, the SG2-SG9 checks on contract gates, and SimUser.answer_gate() with
them wired in. No API calls: model calls use FakeClient."""
import copy
import json
import re
import tempfile
import unittest
from pathlib import Path

from harness.config import REPO_ROOT
from harness.contracts import GATE_ADAPTER, PAPER_SET_EDIT_OPS, PLAN_EDIT_OPS, GateResponse, response_errors
from harness.llm import FakeClient
from harness.recorder import Recorder
from harness.users.sim_gate import (
    RULES_END, RULES_PATH, RULES_START, SIM_FORBIDDEN_OPS, first_sentence, is_add_one_gate,
    leaked_words, load_rules, rule_errors, sim_ops,
)
from harness.users.sim_user import CARD, CARD_ANSWER, RESEARCHER, SimUser, load_gate_rules

SAMPLES = json.loads((REPO_ROOT / "design" / "samples" / "gate_messages.json").read_text())
PLAN = GATE_ADAPTER.validate_python(SAMPLES["gates"][0])
PAPER_SET = GATE_ADAPTER.validate_python(SAMPLES["gates"][1])
APPROVE = {"action": "approve", "edits": [], "note": ""}


def _item(d, item_id):
    key = {"T": "paper_id", "S": "section_id"}.get(item_id[0], "id")
    return next(i for i in d["items"] if i.get(key) == item_id and (key != "section_id" or i["type"] == "section"))


def paper_set(mutate):
    """A variant of the sample paper-set gate, validated as a contract."""
    d = copy.deepcopy(SAMPLES["gates"][1])
    mutate(d)
    return GATE_ADAPTER.validate_python(d)


def _flag_t006_included(d):
    """T006 shows its superseded flag, but the card proposes to include it."""
    _item(d, "T006").update(verdict="include", section_id="S1")
    _item(d, "S1")["papers"].append("T006")


def _flag_four_included(d):
    for pid in ("T001", "T002", "T003", "T004"):
        _item(d, pid)["status"] = {"result": "retraction", "method": "get_citations", "evidence_id": "N1"}


def _t005_in_out_of_scope_category(d):
    _item(d, "T005")["category_id"] = "K2"     # K2 is the category of T009, listed as out of scope


def _add_one(d):
    """A one-paper "add this paper?" card for T005."""
    t5 = dict(_item(d, "T005"), n=1, section_id="S1")
    section = dict(_item(d, "S1"), n=2, papers=["T005"])
    d.update(title="Add T005 to the paper set?", items=[t5, section],
             text="Add T005 to the paper set?\nOn approve: I add it under S1.\n 1. [T005] ...\n 2. [S1] ...\nReply: approve, or edit.")


FLAGGED = paper_set(_flag_t006_included)
FOUR_FLAGGED = paper_set(_flag_four_included)
OUT_OF_SCOPE = paper_set(_t005_in_out_of_scope_category)
ADD_ONE = paper_set(_add_one)


def answer(gate, *edits, note=""):
    return GateResponse(gate_id=gate.gate_id, action="edit" if edits else "approve",
                        edits=[{"op": op, "target": t, "value": v} for op, t, v in edits],
                        note=note, responder="sim")


def problems(gate, resp, said=(), future=(), cards=()):
    """rule_errors on an answer that passes the structural checks."""
    assert response_errors(resp, gate) == [], response_errors(resp, gate)
    return rule_errors(gate, resp, said=list(said), future=list(future), earlier_cards=list(cards))


def rules_of(found):
    return {p.split(":")[0] for p in found}


class TestRulesFile(unittest.TestCase):
    def test_block_holds_the_rules_and_not_the_team_notes(self):
        rules = load_rules()
        for i in range(1, 10):
            self.assertIn(f"**SG{i}", rules)
        for outside in (RULES_START, RULES_END, "Changes from DESIGN.md", "Open questions", "sha256"):
            self.assertNotIn(outside, rules)
        self.assertEqual(load_gate_rules(), rules)

    def test_ops_in_the_reply_table_are_the_ones_the_sim_may_use(self):
        table = {m for m in re.findall(r"^\| `(\w+)` \|", load_rules(), re.M)}
        self.assertEqual(table, set(PLAN_EDIT_OPS + PAPER_SET_EDIT_OPS) - set(SIM_FORBIDDEN_OPS))

    def test_missing_markers_raise(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "rules.md"
            p.write_text("# Rules\nApprove.\n")
            with self.assertRaisesRegex(ValueError, "markers"):
                load_rules(p)


class TestSimOps(unittest.TestCase):
    def test_ops_offered_to_the_sim(self):
        self.assertEqual(sim_ops(PLAN), ["edit_criterion", "add_criterion", "remove_criterion", "set_scope",
                                         "remove_query"])
        self.assertEqual(sim_ops(PAPER_SET), ["move", "expect_paper", "set_scope", "add_section",
                                              "rename_section", "assign_section"])
        self.assertTrue(is_add_one_gate(ADD_ONE))
        self.assertFalse(is_add_one_gate(PAPER_SET))
        self.assertEqual(sim_ops(ADD_ONE), ["move"])


class TestRules(unittest.TestCase):
    def test_approve_passes_on_the_samples(self):
        for gate in (PLAN, PAPER_SET, ADD_ONE):
            self.assertEqual(problems(gate, answer(gate)), [])

    def test_sample_human_answer_fits_the_card_but_not_the_sim_rules(self):
        human = GateResponse.model_validate(SAMPLES["responses"][2])
        found = problems(PAPER_SET, human, said=["Please review retrieval practice in undergraduate courses."])
        self.assertEqual(rules_of(found), {"SG5", "SG9"})     # no flag on T005; "Non-randomized" never asked for

    def test_sg6_round_two_approves(self):
        r2 = PLAN.model_copy(update={"round": 2, "gate_id": "gplan-t1-r2"})
        self.assertEqual(problems(r2, answer(r2)), [])
        self.assertEqual(rules_of(problems(r2, answer(r2, ("remove_query", "Q3", None)))), {"SG6"})

    def test_sg4_no_new_or_rewritten_searches(self):
        add = answer(PLAN, ("add_query", None, {"text": "quizzing", "purpose": "re-search"}))
        rewrite = answer(PLAN, ("edit_query", "Q1", {"text": "quizzing"}))
        for resp in (add, rewrite):
            self.assertEqual(rules_of(problems(PLAN, resp)), {"SG4"})
        self.assertEqual(problems(PLAN, answer(PLAN, ("remove_query", "Q3", None))), [])

    def test_sg3_criteria_restate_the_researchers_words(self):
        said = ["Only studies in undergraduate STEM courses that report final exam scores, please."]
        new = {"kind": "include", "field": "outcome", "text": "Reports final exam scores", "checkable_at": "snippet"}
        self.assertEqual(problems(PLAN, answer(PLAN, ("add_criterion", None, new)), said), [])
        invented = dict(new, text="Follow-up of at least six months")
        self.assertEqual(rules_of(problems(PLAN, answer(PLAN, ("add_criterion", None, invented)), said)), {"SG3"})
        fix = answer(PLAN, ("edit_criterion", "C1", {"text": "Undergraduate students in STEM courses"}))
        self.assertEqual(problems(PLAN, fix, said), [])
        self.assertEqual(problems(PLAN, answer(PLAN, ("edit_criterion", "C4", {"kind": "include"})), said), [])

    def test_sg5_moves_need_a_reason_the_card_shows(self):
        no_flag = answer(PAPER_SET, ("move", "T005", {"to": "exclude", "criterion_id": "C2"}))
        self.assertIn("no status flag", problems(PAPER_SET, no_flag)[0])
        flagged = answer(FLAGGED, ("move", "T006", {"to": "exclude", "criterion_id": "C5"}))
        self.assertEqual(problems(FLAGGED, flagged), [])
        scope = answer(OUT_OF_SCOPE, ("move", "T005", {"to": "exclude", "criterion_id": "C1"}))
        self.assertEqual(problems(OUT_OF_SCOPE, scope), [])
        excluded = answer(PAPER_SET, ("move", "T009", {"to": "exclude", "criterion_id": "C1"}))
        self.assertIn("already excludes", problems(PAPER_SET, excluded)[0])
        to_include = answer(PAPER_SET, ("move", "T008", {"to": "include"}))
        self.assertIn("only moves papers to exclude", problems(PAPER_SET, to_include)[0])

    def test_sg5_criterion_must_have_been_shown(self):
        c3 = answer(FLAGGED, ("move", "T006", {"to": "exclude", "criterion_id": "C3"}))
        self.assertIn("isn't shown", problems(FLAGGED, c3)[0])              # C3 isn't on the paper-set card
        self.assertEqual(problems(FLAGGED, c3, cards=[PLAN.text]), [])      # ... but was on the plan card

    def test_sg5_at_most_three_moves(self):
        moves = [("move", p, {"to": "exclude", "criterion_id": "C5"}) for p in ("T001", "T002", "T003", "T004")]
        self.assertEqual(problems(FOUR_FLAGGED, answer(FOUR_FLAGGED, *moves[:3])), [])
        self.assertIn("at most 3", " ".join(problems(FOUR_FLAGGED, answer(FOUR_FLAGGED, *moves))))

    def test_one_paper_card(self):
        no = answer(ADD_ONE, ("move", "T005", {"to": "exclude", "criterion_id": "C2"}))
        self.assertEqual(problems(ADD_ONE, no), [])                        # how the sim says no
        rename = answer(ADD_ONE, ("rename_section", "S1", {"title": "Retrieval practice"}))
        self.assertIn("one-paper card", problems(ADD_ONE, rename, said=["retrieval practice"])[0])

    def test_sg5_expected_paper_only_if_named_in_chat(self):
        expect = answer(PAPER_SET, ("expect_paper", None, {"title": "Weekly quizzing in large lecture courses"}))
        self.assertEqual(rules_of(problems(PAPER_SET, expect, said=["Please map this field."])), {"SG5"})
        said = ['Why is "Weekly quizzing in large lecture courses" missing?']
        self.assertEqual(problems(PAPER_SET, expect, said), [])
        with_author = answer(PAPER_SET, ("expect_paper", None, {"title": "Weekly quizzing", "author": "Okafor and Mensah"}))
        self.assertEqual(rules_of(problems(PAPER_SET, with_author, said)), {"SG5"})

    def test_sg9_outline_edits(self):
        said = ["Please keep the online flashcard studies apart from the rest."]
        add = answer(PAPER_SET, ("add_section", "S3", {"title": "Online flashcard studies"}),
                     ("assign_section", "T005", {"section_id": "S3"}))
        self.assertEqual(problems(PAPER_SET, add, said), [])
        style = answer(PAPER_SET, ("rename_section", "S2", {"title": "Non-randomized studies"}))
        self.assertEqual(rules_of(problems(PAPER_SET, style, said)), {"SG9"})
        for resp in (answer(PAPER_SET, ("remove_section", "S2", None)),
                     answer(PAPER_SET, ("reorder_sections", None, {"order": ["S2", "S1"]}))):
            self.assertEqual(rules_of(problems(PAPER_SET, resp, said)), {"SG9"})
        three = answer(PAPER_SET, *[("assign_section", p, {"section_id": "S1"}) for p in ("T003", "T005", "T007")])
        self.assertIn("at most 2", problems(PAPER_SET, three, said)[0])

    def test_sg2_no_words_from_a_later_scripted_message(self):
        said = ["Map the research on quizzing in university courses."]
        later = ["Keep only studies of evening lectures, and add any relevant ones you missed.",
                 'Why didn\'t you include "{title:missing:X1,X2}"?']
        self.assertEqual(leaked_words(["Focus on evening lectures please"], later, said), {"evening", "lecture"})
        note = answer(PLAN, ("remove_query", "Q2", None), note="Focus on evening lectures.")
        self.assertEqual(rules_of(problems(PLAN, note, said, later)), {"SG2"})
        # Generic words, words the researcher already used and placeholders are not leaks.
        self.assertEqual(leaked_words(["Please keep the relevant studies on university courses"], later, said),
                         set())
        self.assertEqual(leaked_words(["missing X1"], later, said), set())
        # The label of a category whose scope is changed counts too, although the card shows
        # it: changing scope to match a later message is what SG2 rules out.
        d = copy.deepcopy(SAMPLES["gates"][0])
        _item(d, "K1")["label"] = "Evening lecture study"
        d["text"] = d["text"].replace("Undergraduate course study", "Evening lecture study")
        plan = GATE_ADAPTER.validate_python(d)
        scope = answer(plan, ("set_scope", "K1", {"in_scope": False}))
        self.assertEqual(rules_of(problems(plan, scope, said, later)), {"SG2"})
        # So does a section title, even when the researcher's words cover the rest of it.
        section = answer(PAPER_SET, ("add_section", "S3", {"title": "Quizzing in evening lectures"}))
        self.assertIn("SG2", rules_of(problems(PAPER_SET, section, said + ["quizzing in lectures"], later)))

    def test_sg2_words_a_card_has_shown_are_not_leaks(self):
        said = ["Map the research on quizzing in university courses."]
        later = ["Now keep only the STEM studies that report exam performance."]
        echo = "The STEM performance searches look right."
        self.assertEqual(leaked_words([echo], later, said), {"stem", "performance"})
        self.assertEqual(problems(PLAN, answer(PLAN, note=echo), said, later), [])     # this card shows them
        # On a later card, what an earlier card showed counts too.
        note = answer(PAPER_SET, note="The STEM courses look well covered.")
        self.assertEqual(rules_of(problems(PAPER_SET, note, said, later)), {"SG2"})
        self.assertEqual(problems(PAPER_SET, note, said, later, cards=[PLAN.text]), [])
        # An edit may keep the card's wording.
        said = ["Map the research on retrieval practice, quizzing and practice testing in university courses."]
        text = "Retrieval practice: quizzing, practice testing or flashcard retrieval"
        edit = answer(PLAN, ("edit_criterion", "C2", {"text": text}))
        self.assertEqual(problems(PLAN, edit, said, ["Drop the flashcard studies."]), [])

    def test_first_sentence(self):
        self.assertEqual(first_sentence("Looks right.  Thanks for the plan! More text."), "Looks right.")
        self.assertEqual(first_sentence("  One   sentence  "), "One sentence")
        self.assertEqual(first_sentence(""), "")


# ---------- SimUser.answer_gate with the rules wired in ----------
CASE = {"goal": "Get a short review of quizzing studies.", "initial_prompt": "Map the research on quizzing.",
        "script": {"followups": [{"after_turn": 1, "message": "Now narrow it to evening lectures only."},
                                 {"after_turn": 2, "message": "List what you dropped."}]}}


def events(rec, kind):
    return [e for e in rec.events if e["type"] == kind]


class TestSimUserAnswerGate(unittest.TestCase):
    def user(self, fixtures):
        rec = Recorder(tempfile.mkdtemp())
        client = FakeClient(fixtures={"sim_gate": fixtures, "sim_user": "/done"}, sleep=lambda s: None)
        u = SimUser(CASE, "You are a PhD student.", {}, "fake", rec, 6, client=client)
        u.next_message(None)                                    # turn 1: the initial prompt
        return u, client, rec

    def test_prompt_has_the_rules_block_the_card_and_the_sim_ops_only(self):
        u, client, _ = self.user(APPROVE)
        u.answer_gate(PLAN)
        system, text = client.calls[0]["system"], client.calls[0]["messages"][0]["content"]
        self.assertIn("**SG9 (paper-set card, outline).**", system)
        self.assertNotIn("Open questions", system)              # the team notes stay out
        self.assertIn(PLAN.text.splitlines()[0], text)
        self.assertIn("round 1", text)
        self.assertIn("Edit ops you may use on this card: edit_criterion, add_criterion, remove_criterion, "
                      "set_scope, remove_query.", text)
        self.assertNotIn("evening", system + text)              # the script never reaches the prompt
        u.answer_gate(PAPER_SET)
        self.assertNotIn("reorder_sections", client.calls[1]["messages"][0]["content"])

    def test_rule_break_falls_back_with_no_retry(self):
        leak = {"action": "edit", "edits": [{"op": "remove_query", "target": "Q2", "value": None}],
                "note": "Only evening lectures please."}
        u, client, rec = self.user(leak)
        resp = u.answer_gate(PLAN)
        self.assertEqual((resp.action, resp.edits, resp.note), ("approve", [], ""))
        self.assertEqual(len(client.calls), 1)
        (fb,) = events(rec, "sim_gate_fallback")
        self.assertEqual((fb["reason"], fb["attempts"]), ("rules", 1))
        self.assertTrue(fb["errors"][0].startswith("SG2"))
        self.assertEqual(u.transcript[-2:], [(CARD, PLAN.text), (CARD_ANSWER, "approve")])
        self.assertEqual(u.turn, 1)                             # SG8

    def test_once_sent_a_scripted_message_is_no_longer_a_leak(self):
        note = {"action": "approve", "edits": [], "note": "Evening lectures only, as I said."}
        u, _, rec = self.user(note)
        u.next_message("Here is a first map.")                  # turn 2 sends the evening-lectures follow-up
        self.assertEqual(u.answer_gate(PLAN).note, "Evening lectures only, as I said.")
        self.assertEqual(events(rec, "sim_gate_fallback"), [])

    def test_structural_errors_still_get_one_retry(self):
        bad = {"action": "edit", "edits": [{"op": "remove_query", "target": "Q9", "value": None}], "note": ""}
        u, client, rec = self.user([bad, bad])
        u.answer_gate(PLAN)
        self.assertEqual(len(client.calls), 2)
        (fb,) = events(rec, "sim_gate_fallback")
        self.assertEqual((fb["reason"], fb["attempts"]), ("invalid", 2))

    def test_long_note_is_cut_not_dropped(self):
        u, _, rec = self.user({**APPROVE, "note": "Looks right. Thanks for the plan!"})
        self.assertEqual(u.answer_gate(PLAN).note, "Looks right.")
        self.assertEqual(events(rec, "sim_gate_fix")[0]["fixes"], ["note cut to its first sentence"])
        self.assertEqual(events(rec, "sim_gate_fallback"), [])

    def test_valid_edit_is_kept(self):
        move = {"action": "edit", "note": "",
                "edits": [{"op": "move", "target": "T006", "value": {"to": "exclude", "criterion_id": "C5"}}]}
        u, _, rec = self.user(move)
        resp = u.answer_gate(FLAGGED)
        self.assertEqual([e.op for e in resp.edits], ["move"])
        self.assertEqual(events(rec, "sim_gate_fallback"), [])
        self.assertEqual(u.transcript[0], (RESEARCHER, "Map the research on quizzing."))


class TestNoCaseTermsInPrompts(unittest.TestCase):
    """Fairness rule F6: no test-case terms or paper ids in the sim user's prompts and code.

    The terms live only in this test. Point the CI grep at prompts and agent
    code, not at tests/.
    """
    TERMS = ["ivermectin", "covid", "algorithm aversion", "dietvorst", "logg", "dawes", "meehl",
             "dementia", "paro", "social robot"]
    FILES = [RULES_PATH, REPO_ROOT / "harness" / "users" / "sim_gate.py",
             REPO_ROOT / "harness" / "users" / "sim_user.py"]

    def test_no_terms_or_ids(self):
        case_ids = set()
        for y in (REPO_ROOT / "cases").glob("case*/case.yaml"):
            case_ids |= set(re.findall(r"\bW\d{6,}\b", y.read_text()))
        self.assertTrue(case_ids)
        for f in self.FILES:
            text = f.read_text()
            low = text.lower()
            for term in self.TERMS:
                self.assertIsNone(re.search(rf"\b{re.escape(term)}(s|es)?\b", low), f"{term!r} in {f}")
            self.assertEqual(set(re.findall(r"\bW\d{6,}\b", text)) & case_ids, set(), str(f))


if __name__ == "__main__":
    unittest.main()
