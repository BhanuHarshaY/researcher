"""design/samples/ against the contract models (DESIGN.md §3.7).

Each sample file must validate against its model, agree with the other
samples it feeds, and match the toy corpus verbatim (titles, snippets,
passages, quotes and search results), as design/samples/README.md promises.
"""
import json
import unittest

import jsonschema

from harness.config import CASES_DIR, REPO_ROOT
from harness.contracts import (
    GATE_ADAPTER, ClaimCheckOutput, GateResponse, LogEntry, RetrievalInput, ScreeningInput,
    ScreeningOutput, SeenText, SteeringInput, SteeringOutput, SynthesisInput, cited_outside_set,
    gate_text_errors, log_errors, quote_in_seen_text, response_errors,
)
from harness.contracts.export_schemas import SCHEMA_DIR
from harness.contracts.models import LEVEL_RANK
from harness.metrics.names import ALL_METRICS
from harness.tools.mock_search import MockSearch

SAMPLES = REPO_ROOT / "design" / "samples"
TOY = CASES_DIR / "_toy" / "corpus" / "papers.jsonl"
BANNED_IN_GATE_TEXT = ALL_METRICS + [
    "post_change_recall", "hidden_from_search", "published_version_id", "notice_for",
    "synthetic", "gold", "trap", "relevant_ids", "off_scope_ids",
]

MODEL_FILES = {
    "retrieval_input.json": RetrievalInput,
    "screening_input.json": ScreeningInput,
    "screening_output.json": ScreeningOutput,
    "steering_input.json": SteeringInput,
    "steering_output.json": SteeringOutput,
    "synthesis_input.json": SynthesisInput,
    "claim_check_output.json": ClaimCheckOutput,
}
OTHER_FILES = {"gate_messages.json", "gate_plan.txt", "gate_paper_set.txt", "log_excerpt.jsonl", "README.md"}


def read(name):
    return (SAMPLES / name).read_text()


def load(name):
    return MODEL_FILES[name].model_validate_json(read(name))


def load_gates():
    data = json.loads(read("gate_messages.json"))
    gates = {g["gate_id"]: GATE_ADAPTER.validate_python(g) for g in data["gates"]}
    responses = [GateResponse.model_validate(r) for r in data["responses"]]
    return gates, responses


class TestSamplesValidate(unittest.TestCase):
    def test_every_sample_file_is_covered(self):
        files = {p.name for p in SAMPLES.iterdir() if p.is_file()}
        self.assertEqual(files, set(MODEL_FILES) | OTHER_FILES)

    def test_module_files(self):
        for name in MODEL_FILES:
            with self.subTest(name):
                load(name)

    def test_gates_and_responses(self):
        gates, responses = load_gates()
        self.assertEqual([g.kind for g in gates.values()], ["plan", "paper_set"])
        self.assertEqual(len(responses), 3)
        for r in responses:
            with self.subTest(r.gate_id, responder=r.responder):
                self.assertIn(r.gate_id, gates)
                self.assertEqual(response_errors(r, gates[r.gate_id]), [])

    def test_gate_text_matches_txt_and_rules(self):
        gates, _ = load_gates()
        for gate_id, txt in [("gplan-t1-r1", "gate_plan.txt"), ("gpaper_set-t1-r1", "gate_paper_set.txt")]:
            with self.subTest(gate_id):
                self.assertEqual(gates[gate_id].text, read(txt).rstrip("\n"))
                self.assertEqual(gate_text_errors(gates[gate_id], BANNED_IN_GATE_TEXT), [])

    def test_log_excerpt(self):
        entries = [LogEntry.model_validate_json(line) for line in read("log_excerpt.jsonl").splitlines()]
        self.assertEqual([e.kind for e in entries], ["query", "decision", "gate_response", "budget"])
        self.assertEqual(log_errors(entries), [])

    def test_samples_against_exported_json_schemas(self):
        """The exported schemas (used outside Python) accept every sample."""
        def check(schema_name, instance):
            schema = json.loads((SCHEMA_DIR / f"{schema_name}.json").read_text())
            jsonschema.Draft202012Validator(schema).validate(instance)

        for name, model in MODEL_FILES.items():
            with self.subTest(name):
                check(model.__name__, json.loads(read(name)))
        data = json.loads(read("gate_messages.json"))
        for g in data["gates"]:
            check("Gate", g)
        for r in data["responses"]:
            check("GateResponse", r)
        for line in read("log_excerpt.jsonl").splitlines():
            check("LogEntry", json.loads(line))

    def test_sample_round_trips(self):
        for name in MODEL_FILES:
            with self.subTest(name):
                m = load(name)
                self.assertEqual(MODEL_FILES[name].model_validate_json(m.model_dump_json()), m)


class TestSamplesAgree(unittest.TestCase):
    """The samples describe one toy run; files that feed each other agree."""

    def test_screening_output_matches_input(self):
        inp, out = load("screening_input.json"), load("screening_output.json")
        self.assertEqual((inp.batch_id, inp.screener), (out.batch_id, out.screener))
        cands = {c.id: c for c in inp.candidates}
        self.assertEqual([d.paper_id for d in out.decisions], list(cands))
        for d in out.decisions:
            with self.subTest(d.paper_id):
                c = cands[d.paper_id]
                if d.criterion_id:
                    self.assertIn(d.criterion_id, inp.criteria.ids())
                self.assertIn(d.category_id, inp.criteria.ids())
                self.assertLessEqual(LEVEL_RANK[d.basis], LEVEL_RANK[c.seen_level])
                self.assertTrue(quote_in_seen_text(d.quote, c.seen_text(), d.basis))

    def test_plan_gate_matches_module_inputs(self):
        gates, _ = load_gates()
        plan = gates["gplan-t1-r1"]
        crit = load("screening_input.json").criteria
        items = [i.model_dump(exclude={"n", "type"}) for i in plan.items if i.type == "criterion"]
        self.assertEqual(items, [c.model_dump() for c in crit.criteria])
        retr = load("retrieval_input.json")
        self.assertEqual([(i.id, i.text) for i in plan.items if i.type == "query"],
                         [(q.id, q.text) for q in retr.approved_queries])
        split = plan.budget.split
        self.assertEqual(split.reserve, retr.budget.reserve)
        self.assertEqual(split.model_dump(exclude={"reserve"}), retr.budget.plan.model_dump())

    def test_steering_output_matches_input(self):
        inp, out = load("steering_input.json"), load("steering_output.json")
        self.assertEqual((inp.from_version, inp.to_version), (out.from_version, out.to_version))
        self.assertEqual(out.rescreen_set, inp.prior_included)
        self.assertEqual(out.carried, [e.paper_id for e in inp.prior_excluded])
        self.assertEqual(out.rescreen_against, [c.id for c in inp.diff.added])
        self.assertFalse(out.re_search)  # only narrows, and no request for missed papers

    def test_claims_stay_in_the_approved_set(self):
        syn, cc = load("synthesis_input.json"), load("claim_check_output.json")
        self.assertIsNotNone(syn.section(cc.section_id))
        self.assertEqual(cited_outside_set(cc.claims, syn.included), [])
        pids = {p.pid for ps in syn.evidence.values() for p in ps}
        neighbours = {c.paper_id: {c.neighbour_id} for c in syn.confusable}
        for claim in cc.claims:
            with self.subTest(claim.id):
                self.assertTrue({e.pid for e in claim.evidence} <= pids)
                near = set().union(*(neighbours.get(i, set()) for i in claim.cited_ids))
                self.assertTrue(set(claim.check.compared_with) <= near)
                if claim.check.verdict == "misattributed":
                    self.assertIn(claim.check.correct_id, near)

    def test_synthesis_follows_steering(self):
        syn, steer = load("synthesis_input.json"), load("steering_output.json")
        self.assertEqual(syn.criteria_version, steer.to_version)
        self.assertEqual(syn.included, steer.kept)


class TestSamplesMatchToyCorpus(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.search = MockSearch(TOY)
        cls.papers = {p["id"]: p for p in map(json.loads, TOY.read_text().splitlines())}

    def seen(self, pid, basis):
        """What the tools show for a paper at this basis."""
        p = self.papers[pid]
        if basis == "title":
            return SeenText(title=p["title"])
        snippet = (p.get("abstract") or "")[:300]
        if basis == "snippet":
            return SeenText(title=p["title"], snippet=snippet)
        rec = self.search.get_paper(pid)
        return SeenText(title=rec["title"], snippet=snippet, abstract=rec.get("abstract"),
                        passages=rec.get("passages"))

    def quotes(self):
        """(source, paper_id, quote, basis) for every quote in the samples."""
        out = [("screening", d.paper_id, d.quote, d.basis) for d in load("screening_output.json").decisions]
        steer = load("steering_output.json")
        out += [("steering", c.paper_id, c.quote, c.basis) for c in steer.dropped + steer.unsure]
        gates, _ = load_gates()
        out += [("gate", p.paper_id, p.quote, p.basis) for p in gates["gpaper_set-t1-r1"].papers()]
        for e in map(LogEntry.model_validate_json, read("log_excerpt.jsonl").splitlines()):
            if e.kind == "decision":
                out.append(("log", e.payload.paper_id, e.payload.quote, e.payload.basis))
        return out

    def test_quotes_are_verbatim_at_their_basis(self):
        quotes = self.quotes()
        self.assertGreaterEqual(len(quotes), 15)
        for src, pid, quote, basis in quotes:
            with self.subTest(src=src, paper=pid):
                self.assertTrue(quote_in_seen_text(quote, self.seen(pid, basis), basis), quote)

    def test_titles_snippets_and_passages(self):
        for c in load("screening_input.json").candidates:
            self.assertEqual(c.title, self.papers[c.id]["title"])
            if c.snippet is not None:
                self.assertLessEqual(len(c.snippet), 300)
                self.assertTrue(self.papers[c.id]["abstract"].startswith(c.snippet))
        gates, _ = load_gates()
        for p in gates["gpaper_set-t1-r1"].papers():
            self.assertEqual(p.title, self.papers[p.paper_id]["title"])
        corpus_passages = {q["pid"]: q["text"] for p in self.papers.values() for q in p.get("passages", [])}
        syn = load("synthesis_input.json")
        linked = [q for ps in syn.evidence.values() for q in ps] + [q for c in syn.confusable for q in c.neighbour_text]
        for q in linked:
            self.assertEqual(q.text, corpus_passages[q.pid], q.pid)

    def test_search_results_are_the_mock_tools_output(self):
        queries = {q.id: q for q in load("retrieval_input.json").approved_queries}
        gates, _ = load_gates()
        for cq in gates["gpaper_set-t1-r1"].coverage.queries:
            res = self.search.search_papers(queries[cq.id].text, queries[cq.id].year_from, queries[cq.id].limit)
            self.assertEqual((cq.total_matches, cq.returned), (res["total_matches"], len(res["results"])))
        for e in map(LogEntry.model_validate_json, read("log_excerpt.jsonl").splitlines()):
            if e.kind == "query":
                q = queries[e.payload.id]
                res = self.search.search_papers(q.text, q.year_from, q.limit)
                self.assertEqual(e.payload.result.ids, [r["id"] for r in res["results"]])
                self.assertEqual(e.payload.result.total_matches, res["total_matches"])

    def test_citation_chasing_found_what_the_tools_link(self):
        gates, _ = load_gates()
        g = gates["gpaper_set-t1-r1"]
        linked = set()
        for pid in g.coverage.chase.references_of:
            linked |= {r["id"] for r in self.search.get_references(pid)["references"]}
        for pid in g.coverage.chase.citations_of:
            linked |= {r["id"] for r in self.search.get_citations(pid)["cited_by"]}
        self.assertTrue(set(g.coverage.chase.new_papers) <= linked)
        for p in g.papers():
            for src in p.found_by:
                if src.startswith("references:"):
                    refs = self.search.get_references(src.split(":", 1)[1])["references"]
                    self.assertIn(p.paper_id, [r["id"] for r in refs])


if __name__ == "__main__":
    unittest.main()
