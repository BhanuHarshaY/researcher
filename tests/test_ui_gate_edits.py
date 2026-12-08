"""Gate-card tables -> GateResponse edits (harness/ui/gate_edits.py)."""
import json
import unittest
from pathlib import Path

from harness.contracts import GATE_ADAPTER, GateResponse
from harness.ui import gate_edits as ge

SAMPLES = Path(__file__).resolve().parents[1] / "design" / "samples" / "gate_messages.json"


def load():
    data = json.loads(SAMPLES.read_text(encoding="utf-8"))
    gates = {g["kind"]: GATE_ADAPTER.validate_python(g) for g in data["gates"]}
    return gates, data["responses"]


def ops(result):
    return [(e["op"], e.get("target")) for e in result.edits]


class TestPlanCard(unittest.TestCase):
    def setUp(self):
        self.gate = load()[0]["plan"]
        self.crit = ge.criterion_rows(self.gate)
        self.cats = ge.category_rows(self.gate)
        self.queries = ge.query_rows(self.gate)

    def edits(self):
        return ge.plan_edits(self.gate, self.crit, self.cats, self.queries)

    def test_untouched_tables_approve_and_match_the_sim_sample(self):
        res = self.edits()
        self.assertEqual((res.edits, res.problems), ([], []))
        response, problems = ge.build_response(self.gate, res.edits, responder="sim")
        self.assertEqual(problems, [])
        sample = next(r for r in load()[1] if r["gate_id"] == self.gate.gate_id)
        self.assertEqual(response.model_dump(), GateResponse.model_validate(sample).model_dump())

    def test_rows_cover_every_item(self):
        self.assertEqual(len(self.crit) + len(self.cats) + len(self.queries), len(self.gate.items))

    def test_edit_add_remove_criteria(self):
        self.crit[0]["text"] = "Undergraduate students in STEM or health courses"
        del self.crit[3]  # C4
        self.crit.append({"id": None, "kind": "exclude", "field": "date", "text": "Before 2010",
                          "checkable_at": "snippet"})
        res = self.edits()
        self.assertEqual(res.problems, [])
        self.assertEqual(ops(res), [("edit_criterion", "C1"), ("add_criterion", None), ("remove_criterion", "C4")])
        self.assertEqual(res.edits[0]["value"], {"text": "Undergraduate students in STEM or health courses"})
        response, problems = ge.build_response(self.gate, res.edits, note="Broaden the population.")
        self.assertEqual(problems, [])
        self.assertEqual(response.action, "edit")

    def test_incomplete_new_criterion_is_a_problem(self):
        self.crit.append({"id": None, "kind": "include", "field": None, "text": "Something", "checkable_at": None})
        res = self.edits()
        self.assertEqual(res.edits, [])
        self.assertIn("field", res.problems[0])

    def test_scope_toggle_and_queries(self):
        self.cats[1]["in_scope"] = True  # K2 K-12 now in scope
        self.queries[0]["year_from"] = 2015
        del self.queries[2]
        self.queries.append({"id": None, "text": "flashcards exam undergraduates", "year_from": None,
                             "limit": None, "purpose": None})
        res = self.edits()
        self.assertEqual(res.problems, [])
        self.assertEqual(ops(res), [("set_scope", "K2"), ("edit_query", "Q1"), ("add_query", None),
                                    ("remove_query", "Q3")])
        self.assertEqual(res.edits[2]["value"]["purpose"], "re-search")
        self.assertEqual(res.edits[2]["value"]["limit"], 50)
        self.assertEqual(ge.build_response(self.gate, res.edits)[1], [])

    def test_nan_cells_count_as_empty(self):
        self.queries[0]["year_from"] = float("nan")
        self.assertEqual(self.edits().edits, [])

    def test_op_not_offered_by_the_gate(self):
        gate = self.gate.model_copy(update={"edit_ops": ["edit_query"]})
        self.crit[0]["text"] = "Changed"
        res = ge.plan_edits(gate, self.crit, self.cats, self.queries)
        self.assertEqual(res.edits, [])
        self.assertIn("edit_criterion", res.problems[0])


class TestPaperSetCard(unittest.TestCase):
    def setUp(self):
        self.gate = load()[0]["paper_set"]
        self.papers = ge.paper_rows(self.gate)
        self.sections = ge.section_rows(self.gate)

    def row(self, pid):
        return next(r for r in self.papers if r["paper_id"] == pid)

    def edits(self, scopes=None, expected=None):
        return ge.paper_set_edits(self.gate, self.papers, self.sections, scopes, expected)

    def test_untouched_tables_approve(self):
        res = self.edits(ge.scope_rows(self.gate), [])
        self.assertEqual((res.edits, res.problems), ([], []))
        response, problems = ge.build_response(self.gate, res.edits)
        self.assertEqual((response.action, problems), ("approve", []))

    def test_reproduces_the_human_sample_response(self):
        sample = next(r for r in load()[1] if r["responder"] == "human")
        self.row("T005").update(verdict="exclude", criterion_id="C2")  # its old section S2 is ignored
        self.sections[1]["title"] = "Non-randomized studies"
        res = self.edits()
        self.assertEqual(res.problems, [])
        response, problems = ge.build_response(self.gate, res.edits, note=sample["note"], latency_s=41.0)
        self.assertEqual(problems, [])
        expected = GateResponse.model_validate(sample)
        self.assertEqual(sorted(e.model_dump_json() for e in response.edits),
                         sorted(e.model_dump_json() for e in expected.edits))
        self.assertEqual((response.action, response.latency_s), ("edit", 41.0))

    def test_new_section_then_assign_in_valid_order(self):
        self.sections.append({"section_id": None, "title": "Spaced practice", "order": 3})
        self.row("T003")["section_id"] = "S3"
        self.row("T007")["section_id"] = "not_discussed"
        res = self.edits()
        self.assertEqual(res.problems, [])
        self.assertEqual(ops(res), [("add_section", "S3"), ("assign_section", "T003"), ("assign_section", "T007")])
        self.assertEqual(ge.build_response(self.gate, res.edits)[1], [])

    def test_reorder_and_remove(self):
        self.sections[0]["order"], self.sections[1]["order"] = 2, 1
        res = self.edits()
        self.assertEqual(ops(res), [("reorder_sections", None)])
        self.assertEqual(res.edits[0]["value"], {"order": ["S2", "S1"]})
        del self.sections[0]
        res = self.edits()
        self.assertEqual(ops(res), [("remove_section", "S1")])  # the survivor's order is unchanged
        self.assertEqual(res.problems, [])  # S1's papers go to "Other included studies" (§3.3)
        self.assertEqual(ge.build_response(self.gate, res.edits)[1], [])

    def test_removing_a_section_with_papers_needs_no_paper_edits(self):
        in_s1 = [r["paper_id"] for r in self.papers if r["section_id"] == "S1"]
        self.assertTrue(in_s1, "the sample needs papers in S1")
        self.sections[:] = [s for s in self.sections if s["section_id"] != "S1"]
        res = self.edits()
        self.assertEqual((ops(res), res.problems), ([("remove_section", "S1")], []))
        self.assertEqual(ge.build_response(self.gate, res.edits)[1], [])
        # moving one of them to the other section still works in the same response
        self.row(in_s1[0])["section_id"] = "S2"
        res = self.edits()
        self.assertEqual(ops(res), [("remove_section", "S1"), ("assign_section", in_s1[0])])
        self.assertEqual(ge.build_response(self.gate, res.edits)[1], [])

    def test_move_in_with_a_section(self):
        self.row("T009").update(verdict="include", section_id="S2")
        res = self.edits()
        self.assertEqual(res.edits, [{"op": "move", "target": "T009", "value": {"to": "include", "section_id": "S2"}}])
        self.assertEqual(ge.build_response(self.gate, res.edits)[1], [])

    def test_exclude_without_criterion_is_a_problem(self):
        self.row("T002").update(verdict="exclude", criterion_id=None, section_id=None)
        res = self.edits()
        self.assertEqual(res.edits, [])
        self.assertIn("criterion", res.problems[0])

    def test_unknown_section_is_a_problem(self):
        self.row("T001")["section_id"] = "S9"
        self.assertIn("no section S9", self.edits().problems[0])

    def test_expected_papers(self):
        res = self.edits(None, ["Roediger & Karpicke 2006", "  "])
        self.assertEqual(res.edits, [{"op": "expect_paper", "value": {"title": "Roediger & Karpicke 2006"}}])
        self.assertEqual(ge.build_response(self.gate, res.edits)[1], [])

    def test_scope_toggles_come_from_the_papers(self):
        scopes = ge.scope_rows(self.gate)
        self.assertEqual(scopes, [{"id": "K1", "in_scope": True}, {"id": "K2", "in_scope": False},
                                  {"id": "K3", "in_scope": False}])
        scopes[2]["in_scope"] = True
        res = self.edits(scopes, None)
        self.assertEqual(res.edits, [{"op": "set_scope", "target": "K3", "value": {"in_scope": True}}])
        self.assertEqual(ge.build_response(self.gate, res.edits)[1], [])

    def test_two_sentence_note_is_refused(self):
        response, problems = ge.build_response(self.gate, [], note="One. Two.")
        self.assertIsNone(response)
        self.assertTrue(problems)


if __name__ == "__main__":
    unittest.main()
