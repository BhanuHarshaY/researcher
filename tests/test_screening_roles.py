"""Screening follow-up (DESIGN.md §4.2): each screener's role prompt, quotes stored as the seen text has
them, the order resolve opens full records in, and the category of a combined decision.

Everything runs on the fake provider and the mock search: no network, no API key.
"""
import json
import unittest

from harness.agents.proposed.fixtures import FIXTURES
from harness.agents.proposed.nodes import Pipeline, cited_by_included, combined_category, resolve_order
from harness.agents.proposed.prompts import PROMPTS
from harness.agents.proposed.quotes import find_quote, first_words, normalize
from harness.contracts import quote_in_seen_text
from harness.contracts.models import SeenText

from tests.test_agents_skeleton import TASK, events, log_entries, make_agent
from tests.test_retrieval import state


def payload(req):
    return json.loads(req["messages"][0]["content"].split("INPUT:\n", 1)[1])


def screening(change):
    """Screener fixture (screen and resolve): the default verdicts, changed by change(decision, screener)."""
    def fixture(req):
        out = FIXTURES["screen"](req)
        for d in out["decisions"]:
            change(d, payload(req)["screener"])
        return out
    return {"screen": fixture, "resolve": fixture}


class TestRolePrompts(unittest.TestCase):
    def test_each_screener_gets_its_role_prompt(self):
        agent, rec = make_agent()
        agent.respond(TASK, turn=1)
        seen = set()
        for call in agent.llm.calls:
            if call["node"] == "screen":
                who = payload(call)["screener"]
                seen.add(who)
                self.assertEqual(call["system"], PROMPTS["screen_recall" if who == "B" else "screen"], who)
            elif call["node"] == "resolve":
                seen.add("resolve")
                self.assertEqual(call["system"], PROMPTS["resolve"])
        self.assertEqual(seen, {"A", "B", "C", "resolve"})

    def test_the_prompts_differ_by_role_and_keep_the_shared_rules(self):
        self.assertIn("(strict)", PROMPTS["screen"])
        self.assertIn("exclude only on explicit evidence", PROMPTS["screen_recall"])
        self.assertIn("final screening call", PROMPTS["resolve"])
        for node in ("screen", "screen_recall"):
            self.assertIn("never included from the title alone", PROMPTS[node], node)
        for node in ("screen", "screen_recall", "resolve"):
            for part in ("at most 40 words", "in_scope false", "the venue is not quotable", "word for word"):
                self.assertIn(part, PROMPTS[node], (node, part))


SEEN = {"title": "Retrieval Practice and the “Testing Effect” in Café STEM",
        "snippet": "Students who took  weekly quizzes—low stakes—scored higher.\nFinal exams improved."}


class TestVerbatimQuotes(unittest.TestCase):
    def test_a_quote_is_found_and_returned_as_the_text_has_it(self):
        cases = [  # (quote, basis, span the decision stores)
            ('retrieval practice and the "testing effect"', "title",
             "Retrieval Practice and the “Testing Effect”"),
            ("took weekly quizzes-low stakes-scored", "snippet", "took  weekly quizzes—low stakes—scored"),
            ("higher. final exams", "snippet", "higher.\nFinal exams"),
            ("cafe stem", "title", "Café STEM"),                       # accents
            ('"scored higher"', "snippet", "scored higher"),                 # quote marks the text doesn't have
            ("RETRIEVAL PRACTICE", "full", "Retrieval Practice"),            # the title is seen at every basis
        ]
        for quote, basis, span in cases:
            with self.subTest(quote):
                self.assertEqual(find_quote(quote, SEEN, basis), span)
                self.assertTrue(quote_in_seen_text(span, SeenText(**SEEN), basis))   # the contract's plain check

    def test_a_quote_not_in_one_text_at_its_basis_is_not_found(self):
        self.assertIsNone(find_quote("weekly quizzes", SEEN, "title"))       # the snippet isn't title-level text
        self.assertIsNone(find_quote("in Cafe STEM Students who", SEEN, "snippet"))   # runs from title to snippet
        self.assertIsNone(find_quote("monthly quizzes", SEEN, "snippet"))
        self.assertIsNone(find_quote('"..."', SEEN, "snippet"))

    def test_normalize(self):
        self.assertEqual(normalize("  The “Testing”  Effect—ﬁnal café "),
                         'the "testing" effect-final cafe')

    def test_verbatim_quote_checks_the_seen_level_and_the_length(self):
        paper = {"seen_level": "title", "seen_text": {"title": SEEN["title"]}}
        self.assertEqual(Pipeline.verbatim_quote("retrieval practice", paper, "title"), "Retrieval Practice")
        self.assertIsNone(Pipeline.verbatim_quote("retrieval practice", paper, "snippet"))   # above what was seen
        long = {"seen_level": "snippet", "seen_text": {"title": "T", "snippet": " ".join(["word"] * 45)}}
        self.assertIsNone(Pipeline.verbatim_quote(" ".join(["word"] * 41), long, "snippet"))
        self.assertEqual(Pipeline.verbatim_quote(" ".join(["word"] * 40), long, "snippet"), " ".join(["word"] * 40))

    def test_title_quotes_keep_the_titles_own_spacing(self):
        title = "Spaced  retrieval\npractice in large   lecture courses"
        self.assertEqual(first_words(title, 3), "Spaced  retrieval\npractice")
        self.assertEqual(first_words("  " + title, 40), title)
        d = Pipeline(None).unsure_by_title("P1", {"title": title}, 1, "screener:A", "Left unsure.")
        self.assertEqual(d["quote"], title)

    def test_every_verified_quote_in_a_run_is_verbatim(self):
        # The screeners quote in capitals: the quote check passes, and the decision stores the text's own span.
        agent, rec = make_agent(fixtures=screening(lambda d, who: d.update(quote=d["quote"].upper())))
        agent.respond(TASK, turn=1)
        self.assertFalse(events(rec, "llm_fallback"))
        papers = state(agent)["papers"]
        verified = [e.payload for e in log_entries(rec) if e.kind == "decision" and e.payload.quote_verified]
        self.assertTrue({"screener:A", "screener:B", "combiner", "resolver"} <= {d.actor for d in verified})
        for d in verified:
            self.assertTrue(quote_in_seen_text(d.quote, SeenText(**papers[d.paper_id]["seen_text"]), d.basis),
                            (d.id, d.quote))
        self.assertTrue(any(d.quote != d.quote.upper() for d in verified))


class TestResolveOrder(unittest.TestCase):
    def test_splits_then_unsures_then_titles_most_cited_first(self):
        votes = {"split": {"A": "include", "B": "unsure", "C": "include"}, "unsure": {w: "unsure" for w in "ABC"}}
        papers = {p: {"seen_level": lvl} for p, lvl in
                  {"T1": "title", "S1": "snippet", "T2": "title", "S3": "snippet", "S2": "snippet",
                   "T3": "title"}.items()}
        latest = {"T1": {"votes": votes["unsure"]}, "S1": {"votes": votes["unsure"]},
                  "T2": {"votes": {"A": "exclude", "B": "unsure", "C": "unsure"}},   # a split on a title alone
                  "S3": {"actor": "carried"}, "S2": {"votes": votes["split"]}, "T3": {"votes": votes["unsure"]}}
        cited = {"T1": 1, "T2": 3}
        order = resolve_order(["T1", "S1", "T2", "S3", "S2", "T3"], latest, papers, cited)
        self.assertEqual(order, ["S2", "S1", "S3", "T2", "T1", "T3"])

    def test_cited_by_included_counts_each_included_paper_once(self):
        chased = {"I1": ["T1", "T2"], "I2": ["T2", "T2"], "X": ["T1"]}
        self.assertEqual(cited_by_included(chased, ["I1", "I2"]), {"T1": 1, "T2": 2})

    def test_resolve_opens_records_in_that_order(self):
        def change(d, who):
            if d["paper_id"] in ("T002", "T005") and who == "B":          # split votes
                d.update(verdict="unsure", criterion_id=None)
            if d["paper_id"] == "T006":                                      # a unanimous unsure on a snippet
                d.update(verdict="unsure", criterion_id=None)
        agent, rec = make_agent(fixtures={"screen": screening(change)["screen"]})
        agent.respond(TASK, turn=1)
        opened = [e.payload.input["id"] for e in log_entries(rec) if e.kind == "tool_call"
                  and e.actor == "code:resolve"]
        # T006 comes before T005 in the paper list; T004 was seen only by title (from reference lists).
        self.assertEqual(set(opened[:2]), {"T002", "T005"})
        self.assertEqual(opened[2:], ["T006", "T004"])


class TestCombinedCategory(unittest.TestCase):
    def test_the_category_two_screeners_chose_else_the_first_in_scope(self):
        out = {"K2", "K4"}
        cases = [({"A": "K2", "B": "K1", "C": "K1"}, "K1"),       # A alone can't put a paper out of scope
                 ({"A": "K1", "B": "K2", "C": "K2"}, "K2"),       # two can
                 ({"A": "K2", "B": "K3", "C": "K1"}, "K3"),       # all differ: the first in scope (A, B, C)
                 ({"A": "K4", "B": "K2", "C": "K4"}, "K4"),
                 ({"A": "K2", "B": "K4", "C": None}, "K2"),       # none in scope: A's
                 ({"A": None, "B": "K2", "C": None}, None),
                 ({"A": "K1", "B": "K1", "C": "K1"}, "K1")]
        for cats, want in cases:
            with self.subTest(cats):
                self.assertEqual(combined_category(cats, out), want)

    def test_an_exclude_keeps_its_deciders_category(self):
        agent, rec = make_agent()
        agent.respond(TASK, turn=1)
        v = {"A": {"verdict": "exclude", "criterion_id": "C4", "quote": "Retrieval practice", "basis": "title",
                   "category_id": "K2"},
             **{w: {"verdict": "exclude", "criterion_id": "C3", "quote": "Retrieval practice", "basis": "title",
                    "category_id": "K1"} for w in "BC"}}
        decisions = []
        agent.pipeline._combine({"turn": 1}, decisions, "T004", v, 1, {"K2"})
        self.assertEqual((decisions[-1]["criterion_id"], decisions[-1]["category_id"]), ("C4", "K2"))
        for w in "ABC":
            v[w]["verdict"], v[w]["criterion_id"] = "include", None
        agent.pipeline._combine({"turn": 1}, decisions, "T004", v, 1, {"K2"})
        self.assertEqual((decisions[-1]["verdict"], decisions[-1]["category_id"]), ("include", "K1"))

    def test_one_screener_alone_doesnt_put_a_paper_out_of_scope(self):
        def change(d, who):
            if who == "A":
                d["category_id"] = "K2"                                     # K2 is out of scope in the fixtures
        agent, rec = make_agent(fixtures={"screen": screening(change)["screen"]})   # screening, not resolve
        agent.respond(TASK, turn=1)
        log = log_entries(rec)
        scoped = {e.payload.paper_id for e in log if e.kind == "decision" and e.payload.actor == "user"}
        self.assertEqual(scoped, {"T010"})        # medical residents: the one paper B and C also filed under K2
        included = next(e.payload for e in reversed(log) if e.kind == "paper_set").included
        self.assertTrue(included)
        combined = {e.payload.paper_id: e.payload.category_id for e in log
                    if e.kind == "decision" and e.payload.actor == "combiner" and e.payload.votes}
        self.assertTrue(all(combined[p] == "K1" for p in included if p in combined))


if __name__ == "__main__":
    unittest.main()
