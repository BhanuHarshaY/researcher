"""Tool-budget fit measurement (DESIGN.md §4.5, OD2): how many mock-search calls
each user turn of the proposed agent's planned retrieval needs, per case.

    python -m harness.budget_fit                      # the three test cases, the split in config/budget.yaml
    python -m harness.budget_fit --cases cases/dev1_school_meal_nudges     # a case by folder path (or name)
    python -m harness.budget_fit --cases case1_systematic_review case2_related_work case3_field_map \
        dev1_school_meal_nudges --write design/budget_fit.md                 # the results file (a test checks it)

Free: the fake provider plans the queries, nothing calls a real model, and no
model output is read.

What it reads, and nothing else (§7.4):
- from each case.yaml: `initial_prompt` (the fake planner's words) and
  `search_ranking` (how the mock search ranks);
- the corpus only through BudgetedTools: tool results, exactly what the agent
  would see (no status, hidden flags, labels, gold or key papers).
Turn intents come from DESIGN.md §2.6, not from the case scripts (the dev
case's plan was written by hand from its script; see TURN_PLANS).

The planned steps per turn (§4.1):
1. search: the approved queries (fake planner: 10 on turn 1, 6 on a re-search
   turn), limit 50;
2. screen: the fake screener forwards a seeded 15% of candidates, and a
   seeded 5% of snippet-level candidates split 2-1 (both assumptions);
3. chase: get_references for up to max_seeds included papers, get_citations
   for the top citations_for_top; new ids are screened at title level;
4. expected-paper check: ids cited by >= expected_paper_min_citers included
   papers (no calls of its own; those ids are screened at title level);
5. full records: get_paper for forwarded title-only papers and the splits,
   within the full-record share plus whatever search and chase left unused
   this turn (OD2, 10 Dec);
6. status: the notice sweep, one title search per preprint-like included
   paper (once per paper, never repeated), then get_citations per included
   paper while the budget lasts.
A "why not X" for a paper never seen costs a title search and a full record,
both from the reserve.

Every turn starts from the state the capped run actually reaches: what the
earlier turns left undone (for example included papers whose status wasn't
checked one by one) carries over. For each turn, "needed" is that turn run with
no cap from that state, and "used" is the same turn under the split.
Notice-sweep queries are never repeated: a later turn sweeps only with new
topic words (from its own new queries), and earlier sweep results still count.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
from pathlib import Path

import yaml

from .config import CASES_DIR, MAX_TOOL_CALLS, load_budget, load_models, resolve_models
from .llm import make_client
from .recorder import Recorder
from .tools.budgeted import BudgetedTools, BudgetExhausted
from .tools.mock_search import MockSearch

SEED = "od2-fit-v1"
INCLUDE_RATE = 0.15        # DESIGN.md §4.5: the fake screener includes a seeded 15%
SPLIT_RATE = 0.05          # assumption: 2-1 screener splits that need the full record
QUERIES = {"task": 10, "criteria": 6}   # fake planner: 10 on turn 1 (§4.5); 6 on a re-search (low end of 6-12)
WHY_NOT_CALLS = ("search_papers", "get_paper")   # worst case: the paper was never seen
CASE_KEYS = ("initial_prompt", "search_ranking")  # the only case.yaml fields read
STEPS = ("search", "chase", "full_record", "status")
ACTOR = {"search": "code:retrieve", "chase": "code:chase", "full_record": "code:resolve", "status": "code:status"}
# Turn intents per case, from DESIGN.md §2.6 (no script is read). Cases not listed: a task, then a criteria change.
TURN_PLANS = {
    "case1_systematic_review": ["task", "criteria", "criteria", "why_not", "list_decisions"],
    "case2_related_work": ["task", "criteria", "why_not", "revise_text", "revise_text"],
    "case3_field_map": ["task", "criteria", "list_decisions"],
    # Dev case (§7.4), written by hand from its script: turn 2 reveals the criteria, turn 3 asks why a paper
    # was left out, turn 4 narrows the criteria and asks to add any missed, turn 5 asks what was dropped,
    # turn 6 asks for the drafted section. The fit itself still reads only initial_prompt and search_ranking.
    "dev1_school_meal_nudges": ["task", "criteria", "why_not", "criteria", "list_decisions", "revise_text"],
}
TEST_CASES = ("case1_systematic_review", "case2_related_work", "case3_field_map")   # the default run
DEV_CASES = ("dev1_school_meal_nudges",)                                           # marked as dev in the results
PREPRINT_RE = re.compile(r"arxiv|biorxiv|medrxiv|edarxiv|psyarxiv|ssrn|preprint", re.I)
STOP = set("a an and the of or in on for to with does do is are i i'm im my me only that this it by as at be what "
           "which who how we our you your their from into about than then any all each per not no".split())


def case_dir_of(case: str | Path, cases_dir: Path = CASES_DIR) -> Path:
    """A case folder path, or a case name (its folder name under cases_dir)."""
    path = Path(case)
    if (path / "case.yaml").is_file():
        return path
    if (Path(cases_dir) / str(case) / "case.yaml").is_file():
        return Path(cases_dir) / str(case)
    raise FileNotFoundError(f"no case.yaml at {path} or {Path(cases_dir) / str(case)}")


def case_name_of(case: str | Path) -> str:
    return Path(case).resolve().name if (Path(case) / "case.yaml").is_file() else str(case)


def fit_case_fields(case_dir: Path) -> dict:
    """Only the fields the fit may use (§7.4): never labels, gold or key papers."""
    raw = yaml.safe_load((Path(case_dir) / "case.yaml").read_text())
    return {k: raw.get(k) for k in CASE_KEYS}


def seeded(pid: str, rate: float, salt: str) -> bool:
    h = int(hashlib.sha256(f"{SEED}|{salt}|{pid}".encode()).hexdigest()[:8], 16)
    return h / 0xFFFFFFFF < rate


def fake_planner_fixture(req: dict) -> dict:
    """Queries from the initial prompt's words (§4.5): 3-word windows, then pairs."""
    data = json.loads(req["messages"][0]["content"].split("INPUT:\n", 1)[1])
    words = [w for w in re.findall(r"[a-z][a-z-]+", data["prompt"].lower()) if w not in STOP]
    windows = list(dict.fromkeys(" ".join(words[i:i + 3]) for i in range(0, max(len(words) - 2, 1), 2)))
    windows += [w for w in dict.fromkeys(" ".join(words[i:i + 2]) for i in range(1, max(len(words) - 1, 1), 2))
                if w not in windows]
    start = data["offset"] % max(len(windows), 1)
    picked = (windows[start:] + windows[:start])[:data["n"]] or ["literature review"]
    return {"queries": [{"text": q, "limit": 50, "purpose": "facet:other"} for q in picked],
            "split": {"search": len(picked), "chase": 0, "status": 0, "full_record": 0}}


class Fit:
    """One case: runs the planned steps turn by turn and counts calls per step."""

    STATE = ("seen", "screened", "included", "status_done", "chased", "queries_run", "offset", "sweeps_run",
             "new_topics", "preprint_checked")

    def __init__(self, case_dir: Path, budget: dict, split: dict | None):
        fields = fit_case_fields(case_dir)
        self.prompt = fields["initial_prompt"] or ""
        search = MockSearch(Path(case_dir) / "corpus" / "papers.jsonl", ranking=fields["search_ranking"] or "bm25")
        self.tools = BudgetedTools(search, Recorder(Path("budget-fit-in-memory")), cap=budget["cap"],
                                   reserve=budget["reserve"])
        self.budget = budget
        self.set_capped(split is not None)
        from .agents.proposed.schemas import QueryPlan
        self.planner = make_client("agent", resolve_models(dict(load_models(), provider="fake")),
                                   fixtures={"plan_queries": fake_planner_fixture})
        self.plan_schema = QueryPlan
        self.seen: dict[str, dict] = {}       # id -> {"level", "venue"}
        self.screened: set[str] = set()
        self.included: list[str] = []
        self.status_done: set[str] = set()
        self.chased: set[str] = set()
        self.queries_run: set[str] = set()
        self.offset = 0
        self.sweeps_run: set[str] = set()     # notice-sweep queries already run (never repeated)
        self.preprint_checked: set[str] = set()   # papers whose preprint title search has run (once each)
        self.new_topics: list[str] = []       # topic words of this turn's new queries

    def set_capped(self, capped: bool) -> None:
        self.split = self.budget["split"] if capped else None
        self.tools.cap, self.tools.reserve = ((self.budget["cap"], self.budget["reserve"]) if capped
                                              else (100_000, 0))

    def save(self) -> dict:
        return copy.deepcopy({k: getattr(self, k) for k in self.STATE})

    def restore(self, saved: dict) -> None:
        for k, v in copy.deepcopy(saved).items():
            setattr(self, k, v)

    # ---------- budget per step ----------
    def room(self, step: str, keep: int = 0) -> int:
        if self.split is None:
            return 10 ** 9
        avail = self.tools.available()
        if step == "status":                 # the status checks take whatever is left (§4.1)
            return avail
        share = self.split[step]
        if step == "full_record":            # plus the calls search and chase left unused this turn (as the agent)
            share += sum(max(0, self.split[k] - self.tools.used_by(ACTOR[k])) for k in ("search", "chase"))
        return min(avail - keep, share - self.tools.used_by(ACTOR[step]))

    def pending_sweeps(self) -> list[str]:
        sweeps = [f"retraction withdrawal expression of concern {t}" for t in dict.fromkeys(self.new_topics)]
        return [q for q in sweeps if q not in self.sweeps_run][:self.budget["status"]["notice_sweep_queries"]]

    def preprint_calls(self, pid) -> int:
        """The fit's preprint check for pid: one title search (it opens no author records), or 0."""
        return int(self.budget["status"]["check_preprints"] and pid not in self.status_done
                   and pid not in self.preprint_checked
                   and bool(PREPRINT_RE.search((self.seen.get(pid) or {}).get("venue") or "")))

    def status_floor(self, included) -> int:
        """As the agent's status_floor (OD2 re-fit, 11 Dec): full records leave the calls the notice sweep and the
        included papers' preprint checks need; a paper waiting for its record adds its check once opened."""
        return len(self.pending_sweeps()) + sum(self.preprint_calls(p) for p in dict.fromkeys(included))

    def call(self, step, name, args, keep: int = 0):
        if self.room(step, keep) <= 0:
            raise BudgetExhausted(self.tools.used, self.tools.cap, name)
        return self.tools.call(name, args, actor=ACTOR[step])[0]

    def note(self, pid, level, venue=None):
        old = self.seen.get(pid)
        rank = {"title": 0, "snippet": 1, "full": 2}
        if not old or rank[level] > rank[old["level"]]:
            self.seen[pid] = {"level": level, "venue": venue or (old or {}).get("venue")}

    # ---------- one turn ----------
    def turn(self, n: int, intent: str) -> dict:
        self.tools.start_turn(n)
        left = {"queries_not_run": 0, "seeds_not_chased": 0, "citation_lists_skipped": 0, "records_not_opened": 0,
                "status_sweep_only": 0, "status_unchecked": 0, "preprint_checks_skipped": 0}
        self.new_topics = []
        expected = []
        reserve_used = 0
        if intent == "why_not":
            for name in WHY_NOT_CALLS:              # from the reserve, never from the work budget
                self.tools.call(name, {"query": "title"} if name == "search_papers" else
                                {"id": next(iter(self.seen), "X")}, actor="code:answer", use_reserve=True)
                reserve_used += 1
        elif intent in QUERIES:
            new_inc, expected = self.retrieve(intent, left)
            self.status(new_inc, left)
        used = {s: self.tools.used_by(ACTOR[s]) for s in STEPS}
        return {"turn": n, "intent": intent, "by_step": used, "total": sum(used.values()),
                "reserve_used": reserve_used, "available": self.budget["cap"] - self.budget["reserve"],
                "left": left, "included_so_far": len(self.included), "expected_papers": expected}

    def retrieve(self, intent: str, left: dict):
        n_queries = QUERIES[intent]
        plan = self.planner.complete("plan_queries", "fit", [{"role": "user", "content": "INPUT:\n" + json.dumps(
            {"prompt": self.prompt, "n": n_queries, "offset": self.offset})}], schema=self.plan_schema).parsed
        self.offset += n_queries
        queries = [q.text for q in plan.queries if q.text not in self.queries_run]
        for k, q in enumerate(queries):
            try:
                res = self.call("search", "search_papers", {"query": q, "year_from": None, "limit": 50})
            except BudgetExhausted:
                left["queries_not_run"] = len(queries) - k
                break
            self.queries_run.add(q)
            self.new_topics.append(" ".join(q.split()[:4]))
            for r in res["results"]:
                self.note(r["id"], "snippet", r.get("venue"))
        # screen the new candidates (fake screener)
        new_inc, to_open = [], []
        for pid, info in list(self.seen.items()):
            if pid in self.screened:
                continue
            self.screened.add(pid)
            if seeded(pid, INCLUDE_RATE, "include"):
                (to_open if info["level"] == "title" else new_inc).append(pid)
            elif info["level"] == "snippet" and seeded(pid, SPLIT_RATE, "split"):
                to_open.append(pid)
        # chase from the included papers
        cfg = self.budget["chase"]
        seeds = [p for p in self.included + new_inc if p not in self.chased][:cfg["max_seeds"]]
        cited_by: dict[str, int] = {}
        for k, seed in enumerate(seeds):
            try:
                refs = self.call("chase", "get_references", {"id": seed})
            except BudgetExhausted:
                left["seeds_not_chased"] = len(seeds) - k
                break
            self.chased.add(seed)
            for r in refs["references"]:
                cited_by[r["id"]] = cited_by.get(r["id"], 0) + 1
                self.note(r["id"], "title")
            if k < cfg["citations_for_top"]:
                try:
                    for r in self.call("chase", "get_citations", {"id": seed})["cited_by"]:
                        self.note(r["id"], "title")
                except BudgetExhausted:              # the reference list was fetched; only the citing papers weren't
                    left["citation_lists_skipped"] = 1
                    left["seeds_not_chased"] = len(seeds) - k - 1
                    break
        included_set = set(self.included + new_inc)
        expected = sorted(p for p, c in cited_by.items() if c >= cfg["expected_paper_min_citers"]
                          and p not in included_set)
        for pid, info in list(self.seen.items()):          # title-level screen of the chased ids
            if pid not in self.screened:
                self.screened.add(pid)
                if seeded(pid, INCLUDE_RATE, "include"):
                    to_open.append(pid)
        # full records, leaving the calls the sweep and the preprint checks need: the included papers' now, and a
        # paper's own once it is opened (it is opened only if its check still fits), as the agent does
        floor = self.status_floor(self.included + new_inc)
        for pid in to_open:
            check = self.preprint_calls(pid)
            try:
                rec = self.call("full_record", "get_paper", {"id": pid}, keep=floor + check)
            except BudgetExhausted:                          # a later paper with no check may still fit
                left["records_not_opened"] += 1
                continue
            floor += check
            self.note(pid, "full", rec.get("venue"))
            if seeded(pid, INCLUDE_RATE, "include") or self.seen[pid]["level"] == "full":
                new_inc.append(pid)                          # worst case for status: every opened one stays in
        new_inc = list(dict.fromkeys(p for p in new_inc if p not in self.included))
        self.included += new_inc
        return new_inc, expected

    def status(self, new_inc: list[str], left: dict):
        todo = [p for p in self.included if p not in self.status_done]
        if not todo:
            return
        for q in self.pending_sweeps():                              # only new topic words: no sweep is run twice
            try:
                self.call("status", "search_papers", {"query": q, "year_from": None, "limit": 20})
            except BudgetExhausted:
                break
            self.sweeps_run.add(q)
        swept = bool(self.sweeps_run)                 # earlier sweep results still cover new papers
        pre = [p for p in todo if PREPRINT_RE.search(self.seen[p].get("venue") or "")
               and p not in self.preprint_checked]
        for k, pid in enumerate(pre if self.budget["status"]["check_preprints"] else []):
            try:
                self.call("status", "search_papers", {"query": f"title of {pid}", "year_from": None, "limit": 5})
            except BudgetExhausted:
                left["preprint_checks_skipped"] = len(pre) - k
                break
            self.preprint_checked.add(pid)            # once per paper, as the agent does
        for k, pid in enumerate(todo):
            try:
                self.call("status", "get_citations", {"id": pid})
                self.status_done.add(pid)
            except BudgetExhausted:
                rest = len(todo) - k
                left["status_sweep_only" if swept else "status_unchecked"] = rest
                break


def measure(case: str | Path, budget: dict, split: dict | None, cases_dir: Path = CASES_DIR) -> list[dict]:
    """Every turn in one mode: uncapped (split None) or under the split. case: a name or a folder path."""
    fit = Fit(case_dir_of(case, cases_dir), budget, split)
    plan = TURN_PLANS.get(case_name_of(case), ["task", "criteria"])
    return [fit.turn(n, intent) for n, intent in enumerate(plan, 1)]


def measure_from_capped(case: str | Path, budget: dict, cases_dir: Path = CASES_DIR) -> list[dict]:
    """Each turn twice from the state the capped run reaches: uncapped (needed),
    then under the split (used). The capped result carries on to the next turn."""
    fit = Fit(case_dir_of(case, cases_dir), budget, budget["split"])
    rows = []
    for n, intent in enumerate(TURN_PLANS.get(case_name_of(case), ["task", "criteria"]), 1):
        saved = fit.save()
        fit.set_capped(False)
        need = fit.turn(n, intent)
        fit.restore(saved)
        fit.set_capped(True)
        used = fit.turn(n, intent)
        rows.append({"turn": n, "intent": intent, "needed": need["by_step"], "needed_total": need["total"],
                     "reserve_used": used["reserve_used"], "available": used["available"], "used": used["by_step"],
                     "used_total": used["total"], "left": used["left"], "expected_papers": len(need["expected_papers"])})
    return rows


def report(cases: list, budget: dict) -> dict:
    """Results keyed by case name (the folder name); cases are names or folder paths."""
    return {case_name_of(c): measure_from_capped(c, budget) for c in cases}


def markdown(results: dict, budget: dict) -> str:
    sp = budget["split"]
    lines = [f"# Tool-budget fit (DESIGN.md §4.5, OD2)", "",
             f"Generated by `python -m harness.budget_fit --cases {' '.join(results)} --write "
             f"design/budget_fit.md`. Cap {budget['cap']} per user turn, reserve "
             f"{budget['reserve']}, so {budget['cap'] - budget['reserve']} calls for the work. Split in "
             f"`config/budget.yaml`: search {sp['search']}, chase {sp['chase']}, full records {sp['full_record']}, "
             f"status {sp['status']}. Full records also get the calls search and chase left unused this turn, and "
             f"status gets whatever is left at the end; full records leave the calls the notice sweep and the "
             f"preprint checks need, so only per-paper status checks give way. The full-record share was set from "
             f"the dev1 Gemini runs (DESIGN.md §12, 11 Dec re-fit): the fake screener here needs far fewer records "
             f"than real screening does.", "",
             "Every turn starts from the state the capped run reaches, so what earlier turns left undone (such as "
             "included papers not yet checked one by one) carries over. \"Needed\" is the turn run with no cap from "
             "that state; \"Used\" is the same turn under the split.", "",
             *([f"Rows marked (dev case) are development cases (§7.4), not test cases; their turn plan was written "
                f"by hand from the case's script."] + [""] if any(c in DEV_CASES for c in results) else []),
             "| Case | Turn | Intent | Needed (search/chase/records/status = total) | Used under the split | "
             "Left undone |", "|---|---|---|---|---|---|"]
    for case, rows in results.items():
        for r in rows:
            n, u = r["needed"], r["used"]
            need = f"{n['search']}/{n['chase']}/{n['full_record']}/{n['status']} = **{r['needed_total']}**"
            used = f"{u['search']}/{u['chase']}/{u['full_record']}/{u['status']} = {r['used_total']} of {r['available']}"
            left = ", ".join(f"{v} {k.replace('_', ' ')}" for k, v in r["left"].items() if v) or "nothing"
            if r["reserve_used"]:
                need, used = f"0 (+{r['reserve_used']} from the reserve)", f"0 (+{r['reserve_used']} reserve)"
            label = f"{case} (dev case)" if case in DEV_CASES else case
            lines.append(f"| {label} | {r['turn']} | {r['intent']} | {need} | {used} | {left} |")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Measure the proposed agent's tool-call needs per turn (free).")
    p.add_argument("--cases", nargs="+", default=list(TEST_CASES),
                   help="case names (folders under cases/) or case folder paths; default: the three test cases")
    p.add_argument("--write", help="also write the markdown table to this file")
    p.add_argument("--json", action="store_true", help="print JSON instead of the table")
    args = p.parse_args(argv)
    budget = load_budget()
    results = report(args.cases, budget)
    text = json.dumps(results, indent=2) if args.json else markdown(results, budget)
    print(text)
    if args.write:
        Path(args.write).write_text(markdown(results, budget))
    return 0


if __name__ == "__main__":
    sys.exit(main())
