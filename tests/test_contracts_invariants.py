"""Invariants the contract models enforce (DESIGN.md §3.2, §3.3).

Each test starts from a valid sample and breaks one rule.
"""
import copy
import json
import unittest
from datetime import datetime, timezone

from pydantic import ValidationError

from harness.config import REPO_ROOT
from harness.contracts import (
    GATE_ADAPTER, PAPER_SET_EDIT_OPS, PLAN_EDIT_OPS, Claim, ClaimCheckOutput, CriteriaVersion,
    Decision, GateResponse, LogEntry, OutlineVersion, PaperSetVersion, PaperView, Query,
    StatusCheck, SynthesisInput, chain_errors, cited_in_sentence, cited_outside_set,
    gate_text_errors, line_sha256, log_errors, response_errors,
)
from harness.contracts.export_schemas import SCHEMA_DIR, stale_files
from harness.contracts.gates import EDIT_MODELS
from harness.contracts.modules import SteeringOutput

SAMPLES = REPO_ROOT / "design" / "samples"
GROUND_TRUTH = {
    "hidden_from_search", "published_version_id", "notice_for", "synthetic",
    "gold_ids", "key_ids", "relevant_ids", "off_scope_ids", "traps", "labels",
}


def sample(name):
    return json.loads((SAMPLES / name).read_text())


def gate_dict(kind):
    return copy.deepcopy(next(g for g in sample("gate_messages.json")["gates"] if g["kind"] == kind))


def item(gate, id_):
    key = {"paper": "paper_id", "section": "section_id"}
    return next(i for i in gate["items"] if i.get(key.get(i["type"], "id")) == id_)


OUTLINE = {
    "version": 1, "paper_set_version": 1, "source": "agent", "approved_by": None,
    "sections": [
        {"section_id": "S1", "title": "Randomized", "order": 1, "papers": ["T001", "T002"]},
        {"section_id": "S2", "title": "Other", "order": 2, "papers": ["T003"]},
    ],
    "not_discussed": ["T004"],
}
PAPER_SET = {"version": 1, "criteria_version": 1, "included": ["T001", "T002", "T003", "T004"],
             "unsure": [], "excluded_count": 6, "approved_by": "gpaper_set-t1-r1"}
DECISION = {"id": "D1", "paper_id": "T009", "criteria_version": 1, "actor": "combiner",
            "verdict": "exclude", "criterion_id": "C1", "quote": "Seventh- and eighth-grade science students",
            "basis": "snippet", "quote_verified": True, "category_id": "K2",
            "votes": {"A": "exclude", "B": "exclude", "C": "exclude"}}
CLAIM = {"id": "S1-c1", "section_id": "S1",
         "sentence": "Weekly quizzing raised final exam scores by 8.4 points [T001].",
         "cited_ids": ["T001"], "evidence": [{"paper_id": "T001", "pid": "T001#p2"}],
         "check": {"verdict": "supported", "correct_id": None, "compared_with": ["T006"], "rationale": ""},
         "revision": 0, "outcome": "kept"}


def with_(base, **changes):
    d = copy.deepcopy(base)
    d.update(changes)
    return d


class TestOutline(unittest.TestCase):
    def test_valid(self):
        o = OutlineVersion.model_validate(OUTLINE)
        self.assertEqual(o.errors_against(PaperSetVersion.model_validate(PAPER_SET)), [])

    def test_paper_in_two_sections(self):
        bad = copy.deepcopy(OUTLINE)
        bad["sections"][1]["papers"].append("T001")
        with self.assertRaisesRegex(ValidationError, "T001 is placed more than once"):
            OutlineVersion.model_validate(bad)

    def test_paper_in_a_section_and_not_discussed(self):
        bad = with_(OUTLINE, not_discussed=["T004", "T003"])
        with self.assertRaisesRegex(ValidationError, "T003 is placed more than once"):
            OutlineVersion.model_validate(bad)

    def test_included_paper_left_unplaced(self):
        o = OutlineVersion.model_validate(with_(OUTLINE, not_discussed=[]))
        errs = o.errors_against(PaperSetVersion.model_validate(PAPER_SET))
        self.assertTrue(any("not placed" in e and "T004" in e for e in errs), errs)

    def test_paper_outside_the_set(self):
        o = OutlineVersion.model_validate(with_(OUTLINE, not_discussed=["T004", "T009"]))
        errs = o.errors_against(PaperSetVersion.model_validate(PAPER_SET))
        self.assertTrue(any("outside the approved set" in e for e in errs), errs)

    def test_wrong_paper_set_version(self):
        o = OutlineVersion.model_validate(with_(OUTLINE, paper_set_version=2))
        self.assertTrue(o.errors_against(PaperSetVersion.model_validate(PAPER_SET)))

    def test_section_order_is_1_to_n(self):
        bad = copy.deepcopy(OUTLINE)
        bad["sections"][1]["order"] = 3
        with self.assertRaisesRegex(ValidationError, "order"):
            OutlineVersion.model_validate(bad)

    def test_approval_matches_source(self):
        OutlineVersion.model_validate(with_(OUTLINE, source="chat", approved_by=88))
        OutlineVersion.model_validate(with_(OUTLINE, source="gate", approved_by="gpaper_set-t2-r1"))
        for source, by in [("chat", "gpaper_set-t1-r1"), ("gate", None), ("gate", 88),
                           ("agent", "gplan-t1-r1")]:
            with self.subTest(source=source, approved_by=by), self.assertRaises(ValidationError):
                OutlineVersion.model_validate(with_(OUTLINE, source=source, approved_by=by))

    def test_synthesis_input_covers_the_set(self):
        d = sample("synthesis_input.json")
        d["outline"][1]["papers"] = []  # T003 now unplaced
        with self.assertRaisesRegex(ValidationError, "not placed"):
            SynthesisInput.model_validate(d)
        d = sample("synthesis_input.json")
        d["evidence"]["T009"] = [{"pid": "T009#p1", "text": "x"}]
        with self.assertRaisesRegex(ValidationError, "outside the approved set"):
            SynthesisInput.model_validate(d)


class TestPaperSetGate(unittest.TestCase):
    def test_section_id_must_match_the_outline(self):
        g = gate_dict("paper_set")
        item(g, "T001")["section_id"] = "S2"
        with self.assertRaisesRegex(ValidationError, "T001: section_id"):
            GATE_ADAPTER.validate_python(g)

    def test_every_included_paper_is_placed(self):
        g = gate_dict("paper_set")
        item(g, "S2")["papers"].remove("T007")
        item(g, "T007")["section_id"] = None
        with self.assertRaisesRegex(ValidationError, "not placed"):
            GATE_ADAPTER.validate_python(g)
        g["not_discussed"] = ["T007"]  # placing it in not_discussed fixes it
        GATE_ADAPTER.validate_python(g)

    def test_section_cannot_hold_an_excluded_paper(self):
        g = gate_dict("paper_set")
        item(g, "S2")["papers"].append("T008")
        with self.assertRaisesRegex(ValidationError, "outside the approved set"):
            GATE_ADAPTER.validate_python(g)

    def test_only_included_papers_get_a_section(self):
        g = gate_dict("paper_set")
        item(g, "T009")["section_id"] = "S1"
        with self.assertRaisesRegex(ValidationError, "only included papers"):
            GATE_ADAPTER.validate_python(g)

    def test_group_and_verdict_agree(self):
        g = gate_dict("paper_set")
        item(g, "T008")["verdict"] = "include"
        with self.assertRaises(ValidationError):
            GATE_ADAPTER.validate_python(g)

    def test_paper_set_gate_has_no_plan_items(self):
        g = gate_dict("paper_set")
        g["items"].append(dict(gate_dict("plan")["items"][0], n=len(g["items"]) + 1))
        with self.assertRaises(ValidationError):
            GATE_ADAPTER.validate_python(g)

    def test_outline_version_and_coverage_required(self):
        for field in ("outline_version", "coverage"):
            g = gate_dict("paper_set")
            del g[field]
            with self.subTest(field), self.assertRaises(ValidationError):
                GATE_ADAPTER.validate_python(g)


class TestPlanGate(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(GATE_ADAPTER.validate_python(gate_dict("plan")).kind, "plan")

    def test_gate_id_matches_kind_turn_round(self):
        g = with_(gate_dict("plan"), round=2)
        with self.assertRaisesRegex(ValidationError, "gate_id must be gplan-t1-r2"):
            GATE_ADAPTER.validate_python(g)

    def test_no_paper_items_or_outline_ops(self):
        g = gate_dict("plan")
        g["items"].append(dict(gate_dict("paper_set")["items"][0], n=12))
        with self.assertRaises(ValidationError):
            GATE_ADAPTER.validate_python(g)
        g = gate_dict("plan")
        g["edit_ops"].append("rename_section")
        with self.assertRaisesRegex(ValidationError, "not allowed on a plan gate"):
            GATE_ADAPTER.validate_python(g)

    def test_items_numbered_in_order(self):
        g = gate_dict("plan")
        g["items"][3]["n"] = 9
        with self.assertRaisesRegex(ValidationError, "numbered"):
            GATE_ADAPTER.validate_python(g)

    def test_budget_split_adds_up(self):
        g = gate_dict("plan")
        g["budget"]["split"]["chase"] += 1
        with self.assertRaisesRegex(ValidationError, "add up"):
            GATE_ADAPTER.validate_python(g)
        g = gate_dict("plan")
        del g["budget"]["split"]
        with self.assertRaisesRegex(ValidationError, "split"):
            GATE_ADAPTER.validate_python(g)

    def test_query_limit_at_most_50(self):
        g = gate_dict("plan")
        item(g, "Q1")["limit"] = 51
        with self.assertRaises(ValidationError):
            GATE_ADAPTER.validate_python(g)

    def test_text_rules(self):
        gate = GATE_ADAPTER.validate_python(gate_dict("plan"))
        self.assertEqual(gate_text_errors(gate), [])
        long = gate.model_copy(update={"text": gate.text + "\nx" * 60})
        self.assertTrue(any("limit is 60" in e for e in gate_text_errors(long)))
        missing = gate.model_copy(update={"text": gate.text.replace("[Q2]", "[Q9]")})
        self.assertTrue(any("[Q2]" in e for e in gate_text_errors(missing)))
        leaky = gate.model_copy(update={"text": gate.text.replace("Searches", "Searches (recall_gold)")})
        self.assertEqual(gate_text_errors(leaky, ["recall_gold"]), ["text mentions 'recall_gold'"])


class TestGateResponse(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.paper_gate = GATE_ADAPTER.validate_python(gate_dict("paper_set"))
        cls.plan_gate = GATE_ADAPTER.validate_python(gate_dict("plan"))

    def resp(self, edits, gate_id="gpaper_set-t1-r1", **kw):
        return GateResponse.model_validate(
            {"gate_id": gate_id, "action": "edit" if edits else "approve", "edits": edits,
             "responder": "human", **kw})

    def test_edit_models_cover_every_op(self):
        ops = {m.model_fields["op"].annotation.__args__[0] for m in EDIT_MODELS}
        self.assertEqual(ops, set(PLAN_EDIT_OPS) | set(PAPER_SET_EDIT_OPS))

    def test_action_and_edits_agree(self):
        with self.assertRaisesRegex(ValidationError, "approve carries no edits"):
            GateResponse.model_validate({"gate_id": "gplan-t1-r1", "action": "approve", "responder": "sim",
                                         "edits": [{"op": "remove_query", "target": "Q3"}]})
        with self.assertRaisesRegex(ValidationError, "at least one edit"):
            GateResponse.model_validate({"gate_id": "gplan-t1-r1", "action": "edit", "responder": "sim"})

    def test_note_is_one_sentence(self):
        self.resp([], note="Looks right.")
        with self.assertRaisesRegex(ValidationError, "one sentence"):
            self.resp([], note="Looks right. Go ahead.")

    def test_edit_values_are_typed(self):
        for bad in [{"op": "move", "target": "T005", "value": {"to": "exclude"}},
                    {"op": "rename_section", "target": "S2", "value": {}},
                    {"op": "assign_section", "target": "T001", "value": {"section_id": "Methods"}},
                    {"op": "edit_criterion", "target": "C1", "value": {}},
                    {"op": "launch", "target": "T001", "value": None}]:
            with self.subTest(bad["op"]), self.assertRaises(ValidationError):
                self.resp([bad])

    def test_ops_must_be_allowed_on_the_gate(self):
        r = self.resp([{"op": "remove_query", "target": "Q1"}])
        self.assertTrue(any("isn't allowed" in e for e in response_errors(r, self.paper_gate)))
        r = self.resp([{"op": "rename_section", "target": "S1", "value": {"title": "x"}}], gate_id="gplan-t1-r1")
        self.assertTrue(any("isn't allowed" in e for e in response_errors(r, self.plan_gate)))

    def test_targets_must_exist(self):
        for edit in [{"op": "move", "target": "T999", "value": {"to": "include"}},
                     {"op": "rename_section", "target": "S7", "value": {"title": "x"}},
                     {"op": "assign_section", "target": "T001", "value": {"section_id": "S7"}},
                     {"op": "assign_section", "target": "T008", "value": {"section_id": "S1"}},
                     {"op": "set_scope", "target": "K9", "value": {"in_scope": True}},
                     {"op": "reorder_sections", "value": {"order": ["S2"]}}]:
            with self.subTest(edit["op"], target=edit.get("target")):
                self.assertTrue(response_errors(self.resp([edit]), self.paper_gate))

    def test_new_section_and_moved_paper_can_be_used_in_the_same_response(self):
        r = self.resp([
            {"op": "add_section", "target": "S3", "value": {"title": "Reviews"}},
            {"op": "move", "target": "T008", "value": {"to": "include"}},
            {"op": "assign_section", "target": "T008", "value": {"section_id": "S3"}},
            {"op": "reorder_sections", "value": {"order": ["S3", "S1", "S2"]}},
            {"op": "assign_section", "target": "T007", "value": {"section_id": "not_discussed"}},
        ])
        self.assertEqual(response_errors(r, self.paper_gate), [])

    def test_set_scope_on_the_paper_set_gate_uses_the_papers_categories(self):
        ok = self.resp([{"op": "set_scope", "target": "K2", "value": {"in_scope": True}}])
        self.assertEqual(response_errors(ok, self.paper_gate), [])
        bad = self.resp([{"op": "set_scope", "target": "K7", "value": {"in_scope": True}}])
        self.assertTrue(response_errors(bad, self.paper_gate))

    def test_wrong_gate(self):
        r = self.resp([], gate_id="gpaper_set-t2-r1")
        self.assertTrue(response_errors(r, self.paper_gate))


class TestDecisionAndStatus(unittest.TestCase):
    def test_valid(self):
        Decision.model_validate(DECISION)

    def test_exclude_needs_criterion(self):
        with self.assertRaisesRegex(ValidationError, "criterion_id"):
            Decision.model_validate(with_(DECISION, criterion_id=None))

    def test_quote_at_most_40_words(self):
        with self.assertRaisesRegex(ValidationError, "40"):
            Decision.model_validate(with_(DECISION, quote=" ".join(["word"] * 41)))

    def test_rationale_at_most_25_words(self):
        with self.assertRaisesRegex(ValidationError, "25"):
            Decision.model_validate(with_(DECISION, rationale=" ".join(["word"] * 26)))

    def test_votes_only_on_combiner(self):
        with self.assertRaisesRegex(ValidationError, "votes"):
            Decision.model_validate(with_(DECISION, actor="screener:A"))
        with self.assertRaisesRegex(ValidationError, "votes"):
            Decision.model_validate(with_(DECISION, votes=None))

    def test_unanimous_vote_is_final(self):
        with self.assertRaisesRegex(ValidationError, "unanimous"):
            Decision.model_validate(with_(DECISION, verdict="unsure"))

    def test_carried_needs_its_source(self):
        carried = with_(DECISION, id="D40", actor="carried", votes=None)
        with self.assertRaisesRegex(ValidationError, "carried_from"):
            Decision.model_validate(carried)
        Decision.model_validate(with_(carried, carried_from="D1"))

    def test_only_a_user_move_has_no_quote(self):
        Decision.model_validate(with_(DECISION, id="D50", actor="user", votes=None, quote=None,
                                      basis=None, quote_verified=False, supersedes="D1"))
        with self.assertRaises(ValidationError):
            Decision.model_validate(with_(DECISION, quote=None, basis=None, quote_verified=False))

    def test_paper_left_unscreened_when_the_budget_ran_out(self):
        unscreened = {"id": "D61", "paper_id": "T004", "criteria_version": 1, "actor": "combiner",
                      "verdict": "unsure", "quote": None, "basis": None, "quote_verified": False,
                      "reason": "budget_exhausted"}
        Decision.model_validate(unscreened)  # no screener ran: no quote, no votes
        Decision.model_validate(with_(unscreened, votes={"A": "unsure", "B": "unsure", "C": "unsure"}))
        Decision.model_validate(with_(unscreened, quote="The testing effect in undergraduate engineering statics",
                                      basis="title"))
        for bad in [{"reason": None},                      # no quote and no reason
                    {"actor": "screener:A"},               # only code (the combiner) sets it
                    {"actor": "resolver"},
                    {"verdict": "include"},                # it can only leave the paper unsure
                    {"verdict": "exclude", "criterion_id": "C1"},
                    {"verdict": "unchecked"},              # a status result, not a verdict
                    {"reason": "timeout"}]:
            with self.subTest(bad), self.assertRaises(ValidationError):
                Decision.model_validate(with_(unscreened, **bad))

    def test_status_results(self):
        StatusCheck.model_validate({"paper_id": "T006", "checked_turn": 1, "result": "superseded",
                                    "method": "title_search", "evidence_id": "T001"})
        for bad in [{"result": "no_notice_found", "method": "notice_sweep"},
                    {"result": "sweep_only", "method": "get_citations"},
                    {"result": "retraction", "method": "get_citations"},
                    {"result": "unchecked", "method": "notice_sweep"},
                    {"result": "superseded", "method": "title_search", "evidence_id": "T006"}]:
            with self.subTest(bad), self.assertRaises(ValidationError):
                StatusCheck.model_validate({"paper_id": "T006", "checked_turn": 1, **bad})


class TestQueryAndCriteria(unittest.TestCase):
    Q = {"id": "Q1", "text": "retrieval practice", "limit": 50, "purpose": "facet:intervention",
         "state": "run", "result": {"ids": ["T001", "T002"], "total_matches": 9, "returned": 2, "truncated": True}}

    def test_valid(self):
        Query.model_validate(self.Q)

    def test_limit_and_purpose(self):
        for bad in [{"limit": 51}, {"limit": 0}, {"purpose": "facet:colour"}, {"purpose": "browse"}]:
            with self.subTest(bad), self.assertRaises(ValidationError):
                Query.model_validate(with_(self.Q, **bad))

    def test_truncation_flag_is_computed_from_counts(self):
        res = dict(self.Q["result"], truncated=False)
        with self.assertRaisesRegex(ValidationError, "truncated"):
            Query.model_validate(with_(self.Q, result=res))

    def test_result_only_when_run(self):
        with self.assertRaises(ValidationError):
            Query.model_validate(with_(self.Q, state="approved"))
        with self.assertRaises(ValidationError):
            Query.model_validate(with_(self.Q, result=None))

    def test_criteria_version_lineage_and_diff(self):
        base = sample("screening_input.json")["criteria"]
        v1 = dict(base, parent=None, created_turn=1, source_seq=3, approved_by="gplan-t1-r1")
        CriteriaVersion.model_validate(v1)
        v2 = dict(base, version=2, parent=1, created_turn=2, source_seq=60,
                  diff={"added": [], "removed": ["C5"], "changed": []})
        v2["criteria"] = [c for c in base["criteria"] if c["id"] != "C5"]
        CriteriaVersion.model_validate(v2)
        for bad in [dict(v1, parent=1), dict(v2, parent=None), dict(v2, parent=3),
                    dict(v2, diff={"added": ["C5"]}), dict(v2, diff={"removed": ["C1"]}),
                    dict(v1, approved_by="gpaper_set-t1-r1"),
                    dict(v1, criteria=base["criteria"] + [base["criteria"][0]])]:
            with self.assertRaises(ValidationError):
                CriteriaVersion.model_validate(bad)


class TestClaims(unittest.TestCase):
    def test_valid(self):
        Claim.model_validate(CLAIM)

    def test_cited_ids_must_be_in_the_approved_set(self):
        claims = [Claim.model_validate(CLAIM),
                  Claim.model_validate(with_(CLAIM, id="S1-c2", sentence="Quizzing helped [T001; T008].",
                                             cited_ids=["T001", "T008"],
                                             evidence=[{"paper_id": "T001", "pid": "T001#p2"},
                                                       {"paper_id": "T008", "pid": "snippet"}]))]
        self.assertEqual(cited_outside_set(claims, ["T001", "T002"]), ["T008"])
        self.assertEqual(cited_outside_set(claims, ["T001", "T008"]), [])

    def test_inline_citations_match_cited_ids(self):
        self.assertEqual(cited_in_sentence("A [T001] and B [T002, T003]."), ["T001", "T002", "T003"])
        with self.assertRaisesRegex(ValidationError, "inline"):
            Claim.model_validate(with_(CLAIM, sentence="Quizzing helped [T001] [T006]."))

    def test_every_cited_paper_has_linked_text(self):
        with self.assertRaisesRegex(ValidationError, "no linked text"):
            Claim.model_validate(with_(CLAIM, evidence=[]))
        with self.assertRaisesRegex(ValidationError, "doesn't cite"):
            Claim.model_validate(with_(CLAIM, evidence=CLAIM["evidence"] + [{"paper_id": "T006", "pid": "T006#p1"}]))
        with self.assertRaisesRegex(ValidationError, "belong"):
            Claim.model_validate(with_(CLAIM, evidence=[{"paper_id": "T001", "pid": "T006#p1"}]))

    def test_misattribution_needs_the_right_paper(self):
        check = {"verdict": "misattributed", "correct_id": None, "compared_with": ["T006"], "rationale": ""}
        with self.assertRaisesRegex(ValidationError, "correct_id"):
            Claim.model_validate(with_(CLAIM, check=check, outcome="removed"))
        check["correct_id"] = "T001"
        with self.assertRaisesRegex(ValidationError, "doesn't already cite"):
            Claim.model_validate(with_(CLAIM, check=check, outcome="removed"))

    def test_a_failed_claim_is_not_kept(self):
        check = {"verdict": "unsupported", "correct_id": None, "compared_with": [], "rationale": ""}
        with self.assertRaisesRegex(ValidationError, "can't be kept"):
            Claim.model_validate(with_(CLAIM, check=check, outcome="kept"))

    def test_claim_check_output_fills_and_checks_sections(self):
        out = ClaimCheckOutput.model_validate(sample("claim_check_output.json"))
        self.assertEqual({c.section_id for c in out.full_claims()}, {"S1"})
        d = sample("claim_check_output.json")
        d["claims"][0]["section_id"] = "S2"
        with self.assertRaises(ValidationError):
            ClaimCheckOutput.model_validate(d)


class TestSteering(unittest.TestCase):
    def test_outcomes_split_the_rescreen_set(self):
        d = sample("steering_output.json")
        d["kept"].remove("T004")
        with self.assertRaisesRegex(ValidationError, "split the re-screen set"):
            SteeringOutput.model_validate(d)
        d = sample("steering_output.json")
        d["carried"].append("T001")
        with self.assertRaisesRegex(ValidationError, "carried"):
            SteeringOutput.model_validate(d)


class TestNoGroundTruth(unittest.TestCase):
    def test_paper_view_rejects_corpus_only_fields(self):
        base = {"id": "T007", "title": "Daily retrieval practice", "seen_level": "title",
                "seen_text": {"title": "Daily retrieval practice"}}
        PaperView.model_validate(base)
        self.assertNotIn("status", PaperView.model_fields)
        for field, value in [("status", "retracted"), ("hidden_from_search", True),
                             ("published_version_id", "T001"), ("synthetic", True)]:
            with self.subTest(field), self.assertRaises(ValidationError):
                PaperView.model_validate(dict(base, **{field: value}))

    def test_seen_text_matches_seen_level(self):
        base = {"id": "T001", "title": "A", "seen_level": "title", "seen_text": {"title": "A"}}
        for level, seen in [("title", {"title": "A", "snippet": "x"}), ("snippet", {"title": "A"}),
                            ("full", {"title": "A", "snippet": "x"}), ("title", {"title": "B"})]:
            with self.subTest(level=level, seen=seen), self.assertRaises(ValidationError):
                PaperView.model_validate(dict(base, seen_level=level, seen_text=seen))

    def test_no_schema_has_a_ground_truth_field(self):
        def keys(node):
            if isinstance(node, dict):
                for k, v in node.items():
                    if k == "properties":
                        yield from v
                    yield from keys(v)
            elif isinstance(node, list):
                for v in node:
                    yield from keys(v)

        for path in SCHEMA_DIR.glob("*.json"):
            with self.subTest(path.name):
                self.assertFalse(GROUND_TRUTH & set(keys(json.loads(path.read_text()))))


class TestLog(unittest.TestCase):
    def entry(self, seq, kind="budget", payload=None, **kw):
        return {"seq": seq, "ts": f"2026-12-01T10:00:{seq:02d}Z", "turn": 1, "kind": kind,
                "actor": kw.pop("actor", "code:budget"),
                "payload": payload or {"cap": 40, "used": seq, "reserve": 4, "event": "tick"}, **kw}

    def test_payload_must_match_kind(self):
        with self.assertRaises(ValidationError):
            LogEntry.model_validate(self.entry(1, kind="decision"))
        with self.assertRaises(ValidationError):
            LogEntry.model_validate(self.entry(1, kind="outline"))
        ok = LogEntry.model_validate(self.entry(1, kind="decision", payload=DECISION, actor="node:screen"))
        self.assertIsInstance(ok.payload, Decision)
        with self.assertRaisesRegex(ValidationError, "can't carry"):
            LogEntry(seq=1, ts=datetime.now(timezone.utc), turn=1, kind="decision", actor="node:screen",
                     payload=OutlineVersion.model_validate(OUTLINE))

    def test_gate_payloads(self):
        e = LogEntry.model_validate(self.entry(5, kind="gate_request", payload=gate_dict("paper_set"),
                                               actor="node:gate_paper_set"))
        self.assertEqual(e.payload.kind, "paper_set")

    def test_responder_matches_actor(self):
        resp = {"gate_id": "gplan-t1-r1", "action": "approve", "responder": "sim"}
        LogEntry.model_validate(self.entry(1, kind="gate_response", payload=resp, actor="sim_user"))
        with self.assertRaisesRegex(ValidationError, "responder"):
            LogEntry.model_validate(self.entry(1, kind="gate_response", payload=resp, actor="user"))
        auto = dict(resp, responder="auto")
        LogEntry.model_validate(self.entry(1, kind="gate_response", payload=auto, actor="code:gate"))

    def test_usage_only_on_llm_entries(self):
        usage = {"model": "m", "input_tokens": 10, "output_tokens": 5}
        LogEntry.model_validate(self.entry(1, kind="decision", payload=DECISION, actor="node:screen", usage=usage))
        with self.assertRaisesRegex(ValidationError, "usage"):
            LogEntry.model_validate(self.entry(1, usage=usage))

    def test_seq_increases(self):
        es = [LogEntry.model_validate(self.entry(s)) for s in (1, 2, 2)]
        self.assertEqual(log_errors(es), ["seq 2 doesn't increase after 2"])

    def test_hash_chain(self):
        lines, prev = [], None
        for s in range(1, 4):
            line = json.dumps(self.entry(s, prev_sha256=prev))
            lines.append(line)
            prev = line_sha256(line)
        self.assertEqual(chain_errors(lines), [])
        lines[1] = lines[1].replace('"tick"', '"edited"')
        self.assertEqual(chain_errors(lines), ["line 3: prev_sha256 doesn't match line 2"])


class TestSchemasExported(unittest.TestCase):
    def test_committed_schemas_are_current(self):
        self.assertEqual(stale_files(), [], "run: python -m harness.contracts.export_schemas")


if __name__ == "__main__":
    unittest.main()
