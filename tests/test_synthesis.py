"""Synthesis (DESIGN.md §4.4, task P4): the claim checker (batches of 10, claim-by-claim validation, one retry,
unchecked claims counted), confusable neighbours by code, draft checks, the "Methods and coverage" appendix,
and one round of rewriting.

Everything runs on the fake provider and the mock search: no network, no API key.
"""
import json
import unittest

from harness.agents.proposed.fixtures import FIXTURES
from harness.agents.proposed.prompts import PROMPTS

from tests.test_agents_skeleton import TASK, events, log_entries, make_agent
from tests.test_retrieval import state


def payload(req):
    return json.loads(req["messages"][0]["content"].split("INPUT:\n", 1)[1])


def ok(cid, verdict="supported"):
    return {"id": cid, "check": {"verdict": verdict, "correct_id": None, "compared_with": [],
                                 "rationale": "The linked text states it."}, "outcome": "kept", "rewrite": None}


def first_calls(agent, node):
    return [c for c in agent.llm.calls if c["node"] == node and len(c["messages"]) == 1]


def retries(agent, node):
    return [c for c in agent.llm.calls if c["node"] == node and len(c["messages"]) > 1]


def claims_logged(rec):
    return [e.payload for e in log_entries(rec) if e.kind == "claim"]


class TestClaimChecker(unittest.TestCase):
    def test_only_claims_without_a_check_are_retried(self):
        def checker(req):                    # first reply: 3 checks, the rest echoed back with no check
            p = payload(req)
            if len(req["messages"]) == 1:
                return {"claims": [ok(c["id"]) for c in p["claims"][:3]]
                        + [{"id": c["id"], "sentence": c["sentence"]} for c in p["claims"][3:]]}
            want = req["messages"][-1]["content"].split("only these claims: ", 1)[1].rstrip(".").split(", ")
            return {"claims": [ok(i) for i in want]}
        agent, rec = make_agent(fixtures={"claim_check": checker})
        agent.respond(TASK, turn=1)
        (first,) = first_calls(agent, "claim_check")
        ids = [c["id"] for c in payload(first)["claims"]]
        (retry,) = retries(agent, "claim_check")
        self.assertIn("only these claims: " + ", ".join(ids[3:]) + ".", retry["messages"][-1]["content"])
        logged = claims_logged(rec)
        self.assertEqual(sorted(c.id for c in logged), sorted(ids))
        self.assertTrue(all(c.check is not None and c.outcome == "kept" for c in logged))
        self.assertEqual(state(agent)["claim_counts"]["unchecked"], 0)
        self.assertFalse([e for e in events(rec, "llm_fallback") if e["node"] == "claim_check"])

    def test_a_claim_still_unchecked_is_kept_and_counted(self):
        def checker(req):                    # S1-c2 never gets a check
            p = payload(req)
            claims = p["claims"] if len(req["messages"]) == 1 else [{"id": "S1-c2"}]
            return {"claims": [ok(c["id"]) if c["id"] != "S1-c2" else {"id": "S1-c2", "outcome": "kept"}
                               for c in claims]}
        agent, rec = make_agent(fixtures={"claim_check": checker})
        reply = agent.respond(TASK, turn=1)
        (retry,) = retries(agent, "claim_check")
        self.assertIn("only these claims: S1-c2.", retry["messages"][-1]["content"])
        (c2,) = [c for c in claims_logged(rec) if c.id == "S1-c2"]
        self.assertIsNone(c2.check)
        self.assertTrue(c2.note.startswith("unchecked"))
        self.assertIn(c2.sentence, reply)                                          # kept as drafted
        n = state(agent)["claim_counts"]
        self.assertEqual((n["checked"], n["unchecked"]), (n["drafted"] - 1, 1))
        self.assertIn("; 1 unchecked (kept as drafted, not verified).", reply)
        self.assertTrue([e for e in events(rec, "llm_fallback") if e["node"] == "claim_check"])

    def test_batches_hold_at_most_10_claims(self):
        def draft(req):                      # 23 claims in one section
            p = payload(req)
            out = []
            for k in range(23):
                x = p["papers"][k % len(p["papers"])]
                pid = x["evidence"][0]["pid"] if x["evidence"] else "snippet"
                out.append({"id": f"{p['section_id']}-c{k + 1}", "sentence": f"Claim {k + 1} [{x['id']}].",
                            "cited_ids": [x["id"]], "evidence": [{"paper_id": x["id"], "pid": pid}]})
            return {"section_id": p["section_id"], "claims": out}
        agent, rec = make_agent(fixtures={"draft": draft})
        agent.respond(TASK, turn=1)
        sizes = [len(payload(c)["claims"]) for c in first_calls(agent, "claim_check")]
        self.assertEqual(sizes, [10, 10, 3])
        self.assertEqual(len(claims_logged(rec)), 23)

    def test_outcome_must_match_the_verdict(self):
        def checker(req):                    # first reply keeps an unsupported claim: invalid, retried
            p = payload(req)
            if len(req["messages"]) == 1:
                bad = {**ok("S1-c1"), "check": {**ok("S1-c1")["check"], "verdict": "unsupported"}}
                return {"claims": [bad] + [ok(c["id"]) for c in p["claims"][1:]]}
            return {"claims": [{**ok("S1-c1"), "check": {**ok("S1-c1")["check"], "verdict": "unsupported"},
                                "outcome": "removed"}]}
        agent, rec = make_agent(fixtures={"claim_check": checker})
        reply = agent.respond(TASK, turn=1)
        (retry,) = retries(agent, "claim_check")
        self.assertIn("S1-c1: a unsupported claim is rewritten or removed, never kept", retry["messages"][-1]["content"])
        (c1,) = [c for c in claims_logged(rec) if c.id == "S1-c1"]
        self.assertEqual((c1.check.verdict, c1.outcome), ("unsupported", "removed"))
        self.assertNotIn(c1.sentence, reply)

    def test_the_checker_sees_claims_text_and_neighbours_only(self):
        """F7: no pairs, labels, status or screening decisions reach the checker; the prompt is its own."""
        agent, rec = make_agent()
        agent.respond(TASK, turn=1)
        p = payload(first_calls(agent, "claim_check")[0])
        self.assertEqual(set(p), {"batch_id", "claims", "papers", "neighbours"})
        self.assertTrue(all(set(c) == {"id", "sentence", "cited_ids", "linked"} for c in p["claims"]))
        self.assertTrue(all(set(x) == {"title", "text"} for x in p["papers"].values()))
        self.assertTrue(all(set(x) == {"paper_id", "neighbour_id", "why", "title", "neighbour_text"}
                            for x in p["neighbours"]))
        for c in p["claims"]:
            for e in c["linked"]:
                self.assertTrue(e["text"])                                     # the linked text, from code
        prompt = PROMPTS["claim_check"]
        for word in ("pairs", "judge", "gold", "label"):
            self.assertNotIn(word, prompt.lower())
        for field in ("check.verdict", "check.correct_id", "check.compared_with", "check.rationale", "outcome",
                      "rewrite", "not_a_claim"):
            self.assertIn(field, prompt)


class TestNeighbours(unittest.TestCase):
    @staticmethod
    def paper(title, text, authors=None, passages=None):
        seen = {"abstract": text, "passages": passages} if passages else {"snippet": text}
        return {"title": title, "seen_text": seen, "authors": authors or [], "seen_level": "full" if passages else
                "snippet"}

    def setUp(self):
        self.agent, _ = make_agent()
        p = self.paper
        self.s = {"papers": {
            "A": p("Retrieval quizzes and exam scores in biology", "Retrieval quizzes raised biology exam scores.",
                   ["Smith, J."], [{"pid": "A#p1", "text": "Retrieval quizzes raised biology exam scores."}]),
            "B": p("An unrelated survey of teachers", "Teachers were surveyed.", ["J. Smith"],
                   [{"pid": "B#p1", "text": "Teachers were surveyed."}]),
            "C": p("Retrieval quizzes and exam scores in chemistry", "Retrieval quizzes raised chemistry exam scores."),
            "D": p("Retrieval practice and exams in physics", "Retrieval practice and physics exams."),
            "E": p("Dance therapy for older adults", "Dance therapy improved balance."),
            "F": p("Retrieval quizzes and exam scores in biology (preprint)", "Interim results of quizzes.")},
            "status": {"F": {"paper_id": "F", "result": "superseded", "evidence_id": "A"}},
            "preprint_pending": {"E": "A"}}
        self.approved = {"A", "C", "D", "E"}                                   # B and F are not in the set

    def neighbours(self, pid):
        pl = self.agent.pipeline
        return {x["neighbour_id"]: x for x in pl._neighbours(self.s, pid, self.approved,
                                                              pl._similar_index(self.s, self.approved))}

    def test_same_author_similar_and_version_pairs(self):
        n = self.neighbours("A")
        self.assertEqual(n["B"]["why"], "same first author")                    # not in the set, still shown
        self.assertIn("similar title and abstract in the approved set", n["C"]["why"])
        self.assertIn("similar title and abstract in the approved set", n["D"]["why"])
        self.assertEqual(n["F"]["why"], "preprint version of this paper")      # an excluded version
        self.assertIn("preprint version of this paper", n["E"]["why"])         # a pair still to compare
        self.assertEqual(n["B"]["neighbour_text"], [{"pid": "B#p1", "text": "Teachers were surveyed."}])
        similar = [k for k, x in n.items() if "similar" in x["why"]]
        self.assertEqual(len(similar), 2)

    def test_the_preprint_sees_its_journal_version(self):
        self.approved.add("F")
        self.assertIn("journal version of this preprint", self.neighbours("F")["A"]["why"])


class TestDraftChecks(unittest.TestCase):
    def test_invalid_claims_are_rejected_one_by_one(self):
        def draft(req):
            p = payload(req)
            if len(req["messages"]) == 1:
                return {"section_id": "S1", "claims": [
                    {"id": "S1-c1", "sentence": "Quizzing helped [T002].", "cited_ids": ["T002"],
                     "evidence": [{"paper_id": "T002", "pid": "snippet"}]},
                    {"id": "S1-c2", "sentence": "A review disagreed [T008].", "cited_ids": ["T008"],   # not approved
                     "evidence": [{"paper_id": "T008", "pid": "snippet"}]},
                    {"id": "S1-c3", "sentence": "Engineers gained [T004].", "cited_ids": ["T004"],     # not seen text
                     "evidence": [{"paper_id": "T004", "pid": "T004#p9"}]},
                    {"id": "S1-c4", "sentence": "Both found gains [T001] [T005].", "cited_ids": ["T001", "T005"],
                     "evidence": [{"paper_id": "T001", "pid": "snippet"}]}]}                       # T005 unlinked
            return {"section_id": "S1", "claims": [
                {"id": "S1-c2", "sentence": "Middle-school students gained [T009].", "cited_ids": ["T009"],
                 "evidence": [{"paper_id": "T009", "pid": "snippet", "text": "made-up text"}]}]}
        agent, rec = make_agent(fixtures={"draft": draft})
        agent.respond(TASK, turn=1)
        (retry,) = retries(agent, "draft")
        msg = retry["messages"][-1]["content"]
        self.assertIn("S1-c2: cites papers outside the approved set: ['T008']", msg)
        self.assertIn("S1-c3: evidence T004#p9 isn't seen text of T004", msg)
        self.assertIn("cited papers with no linked text", msg)                 # the contract's own check
        self.assertNotIn("S1-c1", msg)
        logged = {c.id: c for c in claims_logged(rec)}
        self.assertEqual(sorted(logged), ["S1-c1", "S1-c2"])
        self.assertEqual(logged["S1-c2"].cited_ids, ["T009"])
        st = state(agent)
        self.assertEqual(logged["S1-c2"].evidence[0].text, st["papers"]["T009"]["seen_text"]["snippet"])
        (fb,) = [e for e in events(rec, "llm_fallback") if e["node"] == "draft"]
        self.assertTrue(any("S1-c3" in x for x in fb["errors"]) and any("S1-c4" in x for x in fb["errors"]))

    def test_a_retry_that_fixes_the_ids_is_not_a_fallback(self):
        """Gemini's first draft used ids like c1; the retry sends the same claims as S1-c1: nothing is missing."""
        def draft(req):
            out = FIXTURES["draft"](req)
            if len(req["messages"]) == 1:
                for k, c in enumerate(out["claims"], 1):
                    c["id"] = f"c{k}"
            return out
        agent, rec = make_agent(fixtures={"draft": draft})
        agent.respond(TASK, turn=1)
        self.assertEqual(len(retries(agent, "draft")), 1)
        self.assertFalse([e for e in events(rec, "llm_fallback") if e["node"] == "draft"])
        self.assertEqual(len(claims_logged(rec)), state(agent)["claim_counts"]["drafted"])
        self.assertIn("S1-c1, S1-c2", PROMPTS["draft"])

    def test_the_snippet_counts_as_seen_text_next_to_passages(self):
        agent, _ = make_agent()
        agent.respond(TASK, turn=1)
        t004 = state(agent)["papers"]["T004"]
        seen = agent.pipeline.seen_text(t004)
        self.assertIn("T004#p1", seen)
        self.assertEqual("snippet" in seen, bool(t004["seen_text"].get("snippet")))

    def test_every_approved_paper_is_placed(self):
        agent, rec = make_agent(fixtures={"outline": lambda req: {
            "sections": [{"section_id": "S1", "title": "Biology", "papers": [payload(req)["papers"][0]["id"]]}],
            "not_discussed": [payload(req)["papers"][1]["id"]]}})
        agent.respond(TASK, turn=1)
        st = state(agent)
        outline, inc = st["outlines"][-1], st["paper_sets"][-1]["included"]
        placed = [p for x in outline["sections"] for p in x["papers"]] + outline["not_discussed"]
        self.assertEqual(sorted(placed), sorted(inc))
        self.assertEqual(len(placed), len(set(placed)))


class TestRewriteAndAppendix(unittest.TestCase):
    def test_rewrites_one_round_and_the_appendix_counts(self):
        def checker(req):
            p = payload(req)
            by_cited = {c["cited_ids"][0]: c["id"] for c in p["claims"]}
            near = {x["paper_id"]: x["neighbour_id"] for x in reversed(p["neighbours"])}
            out = []
            for c in p["claims"]:
                pid = c["cited_ids"][0]
                if c["id"] == by_cited.get("T002"):                    # misattributed, rewritten validly
                    out.append({"id": c["id"], "outcome": "rewritten",
                                "check": {"verdict": "misattributed", "correct_id": near["T002"],
                                          "compared_with": [near["T002"], "NOT-SHOWN"], "rationale": "Neighbour's."},
                                "rewrite": {"sentence": "Weekly low-stakes quizzing improved retention [T002].",
                                            "cited_ids": ["T002"],
                                            "evidence": [{"paper_id": "T002", "pid": "snippet"}]}})
                elif c["id"] == by_cited.get("T009"):                  # rewrite cites a paper the claim didn't
                    out.append({"id": c["id"], "outcome": "rewritten",
                                "check": {"verdict": "unsupported", "correct_id": None, "compared_with": [],
                                          "rationale": "Not in the text."},
                                "rewrite": {"sentence": "Students gained [T001].", "cited_ids": ["T001"],
                                            "evidence": [{"paper_id": "T001", "pid": "snippet"}]}})
                elif c["id"] == by_cited.get("T007"):                  # inline [id] doesn't match cited_ids
                    out.append({"id": c["id"], "outcome": "rewritten",
                                "check": {"verdict": "unsupported", "correct_id": None, "compared_with": [],
                                          "rationale": "Overstated."},
                                "rewrite": {"sentence": "Daily practice raised exam scores.", "cited_ids": ["T007"],
                                            "evidence": [{"paper_id": "T007", "pid": "snippet"}]}})
                elif c["id"] == by_cited.get("T006"):                  # unsupported, removed
                    out.append({"id": c["id"], "outcome": "removed", "rewrite": None,
                                "check": {"verdict": "unsupported", "correct_id": None, "compared_with": [],
                                          "rationale": "Not in the text."}})
                elif c["id"] == by_cited.get("T003") and len(req["messages"]) == 1:
                    continue                                           # never checked
                elif c["id"] != by_cited.get("T003"):
                    out.append(ok(c["id"]))
            return {"claims": out}
        agent, rec = make_agent(fixtures={"claim_check": checker})
        reply = agent.respond(TASK, turn=1)
        logged = {c.cited_ids[0] if c.outcome != "rewritten" else c.cited_ids[0]: c for c in claims_logged(rec)}
        t002 = logged["T002"]
        self.assertEqual((t002.outcome, t002.revision, t002.check.verdict), ("rewritten", 1, "misattributed"))
        self.assertEqual(t002.sentence, "Weekly low-stakes quizzing improved retention [T002].")
        self.assertNotIn("NOT-SHOWN", t002.check.compared_with)                # only neighbours shown are kept
        self.assertTrue(t002.note.startswith("rewritten from: "))
        self.assertIn(t002.sentence, reply)
        for pid, why in (("T009", "cites papers the original claim didn't"), ("T007", "cited_ids must match")):
            self.assertEqual(logged[pid].outcome, "removed")
            self.assertIn(why, logged[pid].note)
            self.assertNotIn(logged[pid].sentence, reply)
        self.assertEqual(logged["T006"].outcome, "removed")
        self.assertIsNone(logged["T003"].check)                                # unchecked, kept
        self.assertEqual(len(retries(agent, "claim_check")), 1)                # one retry, for T003 only
        n = state(agent)["claim_counts"]
        self.assertEqual(n, {"drafted": 8, "checked": 7, "kept": 3, "rewritten": 1, "removed": 3, "unchecked": 1})
        appendix = reply.split("## Methods and coverage\n", 1)[1].split("\n\n", 1)[0]
        self.assertIn("- Claim checks: 8 claims drafted; 7 checked against their linked text and confusable "
                      "neighbours (3 kept, 1 rewritten, 3 removed); 1 unchecked (kept as drafted, not verified).",
                      appendix)
        for head in ("- Searches: ", "none truncated.", "- Papers seen: ", "- Screening (criteria v1): ",
                     "- Paper set v1: ", "- Status: ", "- Frequently cited by included papers but not included: "):
            self.assertIn(head, appendix)
        self.assertRegex(appendix, r"not included: \[T008\] \(\d+ citing, exclude\)\.")


if __name__ == "__main__":
    unittest.main()
