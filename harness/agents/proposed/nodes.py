"""The graph's nodes (DESIGN.md §2.2), as placeholders in the v1 order:

intake → criteria → steer → plan_queries → G1 → retrieve → screen → chase
→ resolve → status → coverage → outline → G2 → draft → claim_check → respond,
plus answer_from_log. Turn routing (§2.6) is in graph.py. Chasing follows the
first screening pass (§4.1): its seeds are the included papers.

LLM nodes call the harness/llm client with their real output schema
(ask()); code checks follow each reply. An invalid reply gets one retry with
the problems listed, then a fallback (an unsure decision, or a minimal valid
output), logged as an error entry and an llm_fallback event. Code nodes call
the mock-search tools only through BudgetedTools; when the budget runs out,
expansion stops and the rest is listed as not done.

Placeholder logic is marked "skeleton:"; Phase 1 replaces it.
"""
from __future__ import annotations

import json
import random
import re
import unicodedata

from langgraph.types import interrupt
from pydantic import ValidationError

from harness.contracts import (
    ClaimCheckOutput, CriteriaVersion, Decision, GateResponse, OutlineVersion, PaperSetVersion, PaperView,
    Query, QueryUpdate, StatusCheck, response_errors,
)
from harness.contracts.gates import CoverageReport
from harness.contracts.base import STATUS_FLAGS
from harness.contracts.log import BudgetEvent, ErrorInfo, Message
from harness.contracts.base import word_count
from harness.contracts.models import (
    LEVEL_RANK, QUOTE_MAX_WORDS, RATIONALE_MAX_WORDS, Claim, ClaimCheckResult, ScreenerVerdict, SectionClaim,
)
from harness.contracts.modules import ScreeningOutput
from harness.llm import LLMSchemaError, LLMStopped
from harness.tools.budgeted import BudgetExhausted
from harness.tools.mock_search import BM25

from .gates import (
    CRITERION_OPS, MAX_GATES_PER_TURN, MAX_ROUNDS, OUTLINE_OPS, add_paper_gate,
    apply_outline_edits, apply_plan_edits, found_by, included_ids, latest_decisions, paper_set_gate, plan_gate, words,
)
from .prompts import PROMPTS
from .quotes import find_quote, first_words
from .schemas import (
    AnswerText, CheckedClaim, ClaimCheckReply, CriteriaDraft, IntakeOutput, OutlineDraft, QueryDraft, QueryPlan,
)

BATCH_SIZE = 25
SAMPLE_EXCLUDES = 0.2
CLAIM_BATCH = 10           # §4.4: claims per claim-check call
SIMILAR_NEIGHBOURS = 2     # §4.4: the most similar papers in the approved set (BM25 over title and abstract)
SAME_AUTHOR_NEIGHBOURS = 3 # papers with the same first author shown per cited paper (nearest ids first)
NEIGHBOUR_PASSAGES = 4     # seen-text passages shown per neighbour
STEP_ACTOR = {"search": "code:retrieve", "chase": "code:chase", "full_record": "code:resolve",
              "status": "code:status"}
NOTICE_RE = re.compile(r"\b(retraction|retracted|withdrawal|withdrawn|expression of concern)\b", re.I)
PREPRINT_RE = re.compile(r"arxiv|biorxiv|medrxiv|edarxiv|psyarxiv|ssrn|preprint", re.I)
INTENT_ORDER = ["criteria", "task", "why_not", "list_decisions", "revise_text", "other"]
MAIN_ROUTES = ("criteria", "task", "revise_text")          # routes that run the pipeline; the rest answer from the log
LOG_INTENTS = ("why_not", "list_decisions")                # answered from the log before respond, whatever the route
FACET_FIELDS = ("design", "population", "intervention", "comparator", "outcome", "date")   # a re-search facet (§4.3)
SCOPE_TEXT = "Papers on topics outside the categories marked in scope"
SCOPE_MARK = "Outside your scope:"                         # starts the rationale of a scope exclusion
RESTORE_MARK = "Back in scope:"                            # starts the rationale of a scope restoration
NOT_SEEN_RE = re.compile(r"\b(hadn't|had not|haven't|have not|never|not)\b[^.]{0,40}\b(seen|found|come across)\b|"
                         r"\bfirst time\b|\bnew to (me|the review)\b", re.I)
BASIS_NAME = {"title": "title", "snippet": "search snippet", "full": "full record"}
OWN_ID_RE = re.compile(r"[CKSQ]\d+")       # our own criterion, category, section and query ids: never paper ids
# The drop answer's groups (left_set_errors): wording that puts a paper in "still to decide" or in "dropped".
PENDING_CUE = re.compile(r"still to decide|to be decided|undecided|not (?:yet )?decided|no decision|(?:not|n.t) dropped|"
                         r"unsure|pending|awaiting|no verdict|before a verdict|budget ran out|full record before|"
                         r"not (?:yet )?screened", re.I)
DROP_CUE = re.compile(r"\b(?:dropped|excluded|removed|ruled out|left out)\b", re.I)
OTHER_CUE = re.compile(r"\b(?:added|kept)\b", re.I)
RESPONDER_ACTOR = {"sim": "sim_user", "human": "user", "auto": "code:gate"}
MIN_QUERIES = 6            # §4.1 asks for 6-12 per plan; the search share (10) caps it, so the prompt asks for 6-10
TITLE_MATCH = 0.6          # §4.1: title token Jaccard for a journal version (preprint check)
NAMED_MATCH = 0.8          # a paper named at G2: share of its words found in a seen title
TITLE_STOP = {"a", "an", "the", "of", "in", "on", "for", "and", "or", "to", "with", "at", "by", "from", "is", "are"}


def norm(text: str) -> str:
    return " ".join((text or "").lower().split())


# Which status criterion an exclusion cites depends on what was found (status_criterion).
NOTICE_CRITERION_RE = re.compile(r"retract|withdraw|concern", re.I)
VERSION_CRITERION_RE = re.compile(r"preprint|peer[- ]?review|journal|published", re.I)


def status_criterion(crit: dict, result: str) -> str | None:
    """The criterion a status exclusion cites, chosen by what was found: for a notice (retraction, withdrawal,
    expression of concern) a status criterion whose text mentions retraction, withdrawal or concern; for a
    superseded preprint one that mentions preprints, peer review, or journal or published versions. Exclude
    criteria come first, then include ones (an exclusion may cite a criterion the paper fails, as screeners'
    exclusions do). None when nothing matches: the paper is kept with its visible flag, as with no status
    criterion at all (§4.1), because an unrelated criterion would be a wrong reason."""
    if result not in STATUS_FLAGS:
        return None
    pattern = VERSION_CRITERION_RE if result == "superseded" else NOTICE_CRITERION_RE
    found = [c for c in crit["criteria"] if c["field"] == "status" and pattern.search(c["text"])]
    found.sort(key=lambda c: c["kind"] != "exclude")           # stable: exclude criteria first, in order
    return found[0]["id"] if found else None


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def title_match(name: str, titles: dict[str, str]) -> str | None:
    """The paper whose title matches a title the researcher typed: the exact title (case and spacing ignored),
    else a title containing the name or contained in it, else the title holding the most of the name's words
    (at least 80%, common words ignored; ties by title-word Jaccard). None if nothing matches."""
    want_txt = norm(name)
    if not want_txt:
        return None
    pid = next((p for p, t in titles.items() if norm(t) == want_txt), None)
    pid = pid or next((p for p, t in sorted(titles.items()) if want_txt in norm(t) or norm(t) in want_txt), None)
    want = tokens(want_txt) - TITLE_STOP
    if pid is None and want:
        scored = sorted((-len(want & tokens(t)) / len(want), -jaccard(want, tokens(t) - TITLE_STOP), p)
                        for p, t in titles.items())
        pid = scored[0][2] if scored and -scored[0][0] >= NAMED_MATCH else None
    return pid


def first_author_key(authors) -> str | None:
    """The first author's surname, normalized: "Wansink, B.", "Brian Wansink" and "Wansink BC" all give
    "wansink"."""
    if not authors:
        return None
    raw = unicodedata.normalize("NFKD", str(authors[0])).encode("ascii", "ignore").decode()
    if "," in raw:
        raw = raw.split(",")[0]
    else:
        toks = raw.split()
        if len(toks) > 1 and re.fullmatch(r"[A-Z]{1,3}\.?", toks[-1]):     # "Wansink BC": initials last
            toks = toks[:-1]
        raw = " ".join(toks)
    parts = re.findall(r"[a-z]+", raw.lower())
    return parts[-1] if parts else None


def plain(text: str) -> str:
    """Text safe to put in a claim sentence (square brackets are citations)."""
    return (text or "").replace("[", "(").replace("]", ")")


def left_set_errors(text: str, dropped: list[str], unsure: list[str], titles: dict[str, str]) -> list[str]:
    """Check a drop answer names every paper that left the set, in its group: each dropped id where the answer
    speaks of dropping or excluding, each still-to-decide id where it speaks of a paper still to decide, and
    never the other way round. Text is read a line or sentence at a time; a segment with no such wording takes
    the group of the nearest one above it (a heading followed by a list). Titles and quotes are blanked first,
    so their words don't count."""
    ids = set(dropped) | set(unsure)
    for p in ids:
        if titles.get(p):
            text = re.sub(re.escape(plain(titles[p])), " ", text, flags=re.I)
            text = re.sub(re.escape(titles[p]), " ", text, flags=re.I)
    text = re.sub(r"\"[^\"\n]*\"|“[^”\n]*”|'[^'\n]{15,}'",
                  lambda m: m.group(0) if any(p in m.group(0) for p in ids) else " ", text)
    mentions: dict[str, set[str]] = {p: set() for p in ids}
    above = None
    for seg in re.split(r"\n+|(?<=[.!?])\s+(?=[A-Z0-9\[(\"“])", text):
        pending = bool(PENDING_CUE.search(seg))
        drop = bool(DROP_CUE.search(PENDING_CUE.sub(" ", seg)))
        kind = ("mixed" if pending and drop else "unsure" if pending else "dropped" if drop
                else "other" if OTHER_CUE.search(seg) else None)
        for p in ids:
            if p in seg:
                mentions[p].add(kind or above or "none")
        above = kind or above
    missing = [f"{p} (dropped)" for p in dropped if not mentions[p]] + \
              [f"{p} (still to decide)" for p in unsure if not mentions[p]]
    errs = [f"the answer must name every paper that left the set; missing: {', '.join(missing)}"] if missing else []
    errs += [f"[{p}] was dropped: name it among the dropped papers, not as still to decide" for p in dropped
             if mentions[p] and ("unsure" in mentions[p] or not mentions[p] & {"dropped", "mixed"})]
    errs += [f"[{p}] left the set but was not dropped: name it separately, as still to decide, never as dropped"
             for p in unsure if mentions[p] and ("dropped" in mentions[p] or not mentions[p] & {"unsure", "mixed"})]
    return errs


def tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", (text or "").lower()))


def cited_by_included(chased: dict[str, list[str]], inc) -> dict[str, int]:
    """Paper id -> how many included papers cite it, from the reference lists chasing fetched."""
    inc = set(inc)
    cited: dict[str, int] = {}
    for seed, refs in chased.items():
        if seed in inc:
            for r in set(refs):
                cited[r] = cited.get(r, 0) + 1
    return cited


def resolve_order(todo: list[str], latest: dict[str, dict], papers: dict, cited: dict[str, int]) -> list[str]:
    """The order resolve opens full records in, which matters once the full-record share runs out: papers the
    screeners split on, then unanimous, single or carried unsures, then papers seen only by title (a split on
    a title alone included), the most cited by included papers first. Ties keep todo's order."""
    def rank(pid):
        if papers[pid]["seen_level"] == "title":
            return 2, -cited.get(pid, 0)
        votes = latest[pid].get("votes") or {}
        return (0 if len(set(votes.values())) > 1 else 1), 0
    return sorted(todo, key=rank)


def combined_category(categories: dict[str, str | None], out_of_scope: set[str]) -> str | None:
    """The category of a combined decision, from the screeners' categories (A, B, C): the one at least two
    of them chose; if they all differ, the first in-scope one in the order A, B, C, else A's. One screener
    alone never puts a paper out of scope: apply_scope would exclude it as the researcher's scope decision."""
    chosen = [categories[w] for w in "ABC" if categories.get(w)]
    agreed = next((k for k in chosen if chosen.count(k) >= 2), None)
    return agreed or next((k for k in chosen if k not in out_of_scope), categories.get("A"))


class Pipeline:
    def __init__(self, agent):
        self.agent = agent

    # ---------- shared helpers ----------
    @property
    def llm(self):
        return self.agent.llm

    @property
    def tools(self):
        return self.agent.tools

    @property
    def recorder(self):
        return self.agent.recorder

    @property
    def log(self):
        return self.agent.log

    @property
    def budget(self) -> dict:
        return self.agent.budget

    def spare(self) -> int:
        """Calls the search and chase shares left unused this turn (both run before full records)."""
        split = self.budget["split"]
        return sum(max(0, split[k] - self.tools.used_by(STEP_ACTOR[k])) for k in ("search", "chase"))

    def room(self, step: str, keep: int = 0) -> int:
        """Calls this step may still make this turn: its share of the split
        (config/budget.yaml), within what the turn has left minus keep. Full
        records also take what search and chase left unused (OD2, 10 Dec), and
        resolve passes keep = status_floor(): they stop short of the calls the
        notice sweep and the preprint checks need (OD2 re-fit, 11 Dec). Status
        takes whatever is left at the end."""
        avail = self.tools.available()
        if step == "status":
            return avail
        share = self.budget["split"][step] + (self.spare() if step == "full_record" else 0)
        return min(avail - keep, share - self.tools.used_by(STEP_ACTOR[step]))

    def pending_sweeps(self, s) -> list[str]:
        """The notice-sweep queries status will run this turn: topic words from the queries run this turn, never
        a query already run, at most notice_sweep_queries of them."""
        ran_now = set(s.get("ran_this_turn") or [])
        topics = [words(q["text"], 4) for q in reversed(s["queries"]) if q["id"] in ran_now]
        run = set(s.get("sweeps_run") or [])
        return [q for q in dict.fromkeys(f"retraction withdrawal expression of concern {t}".strip() for t in topics)
                if q not in run][:self.budget["status"]["notice_sweep_queries"]]

    def preprint_calls(self, s, pid: str, papers: dict, opened: bool = False) -> int:
        """The calls pid's preprint check still needs this turn: for a preprint-like paper not yet checked, a title
        search and up to two author records (its own, unless open or opened=True, and a possible journal
        version's); for a pair waiting from an earlier turn, its records still unopened; else 0. A paper whose
        status was settled on an earlier turn gets no check, as in status."""
        p = papers.get(pid)
        if not p or not self.budget["status"]["check_preprints"] or \
                (s["status"].get(pid) or {}).get("result") in set(STATUS_FLAGS) | {"no_notice_found"}:
            return 0
        own_open = opened or p["seen_level"] == "full"
        pending = s.get("preprint_pending") or {}
        if pid in pending:
            return (not own_open) + ((papers.get(pending[pid]) or {}).get("seen_level") != "full")
        if p.get("preprint_like") and pid not in set(s.get("preprint_checked") or []):
            return 1 + (not own_open) + 1
        return 0

    def status_floor(self, s, included, papers: dict) -> int:
        """The calls status needs this turn before any per-paper check, which full records leave free (OD2 re-fit,
        11 Dec: every included paper keeps the notice sweep and the preprint check): the sweep queries still to
        run, plus the preprint checks of the papers included now (preprint_calls). A paper in resolve's queue
        adds its check only once resolve opens it (resolve, below)."""
        return len(self.pending_sweeps(s)) + sum(self.preprint_calls(s, p, papers) for p in dict.fromkeys(included))

    def blocked(self, step: str) -> str | None:
        """None if the step may make a call; "budget" if the turn's budget is
        used up (to the reserve); "share" if only this step's share is used."""
        if self.room(step) > 0:
            return None
        return "budget" if self.tools.available() <= 0 else "share"

    def L(self, s, kind, actor, payload):
        return self.log.append(kind, actor, payload, turn=s["turn"])

    def active(self, s) -> dict | None:
        v = s.get("active_version")
        return next((c for c in s["criteria"] if c["version"] == v), None)

    def fallback_logged(self, s, node: str, errors: list[str]) -> None:
        msg = f"{node}: invalid output twice; used the fallback ({'; '.join(errors[:3])})"[:1000]
        self.L(s, "error", f"node:{node}", ErrorInfo(message=msg, node=node))
        self.recorder.event("llm_fallback", turn=s["turn"], node=node, errors=errors[:5])

    def _complete(self, s, node, messages, schema, prompt: str | None = None):
        """One LLM call: (parsed or None, reply text, errors). Usage is always recorded. The system prompt is
        PROMPTS[prompt or node]: screener B keeps the node name screen but has its own prompt."""
        try:
            res = self.llm.complete(node, PROMPTS[prompt or node], messages, schema)
        except (LLMSchemaError, LLMStopped) as e:
            result = getattr(e, "result", None)
            if result is not None:
                self.recorder.llm_usage("agent", result, turn=s["turn"])
            return None, getattr(e, "raw_text", "") or (result.text if result else ""), [f"{type(e).__name__}: {e}"]
        self.recorder.llm_usage("agent", res, turn=s["turn"])
        return res.parsed if schema is not None else res.text, res.text, []

    @staticmethod
    def first_message(data: dict) -> list[dict]:
        return [{"role": "user", "content": "INPUT:\n" + json.dumps(data, ensure_ascii=False, sort_keys=True,
                                                                    default=str)}]

    @staticmethod
    def retry_messages(messages, last_text, errors):
        return messages + [{"role": "assistant", "content": last_text or "(no valid output)"},
                           {"role": "user", "content": "That output isn't valid: " + "; ".join(errors[:6])
                            + ". Reply again with output that fixes this."}]

    def ask(self, s, node, data, schema, check=None, fallback=None):
        """Call an LLM node; retry once on an invalid reply, then fall back (logged)."""
        messages = self.first_message(data)
        errors = []
        for attempt in (1, 2):
            parsed, text, errors = self._complete(s, node, messages, schema)
            if parsed is not None and not errors:
                errors = check(parsed) if check else []
                if not errors:
                    return parsed
            if attempt == 1:
                messages = self.retry_messages(messages, text, errors)
        self.fallback_logged(s, node, errors)
        return fallback() if fallback else None

    def spent(self, s, notes: list[str], what: str) -> None:
        if what not in notes:
            notes.append(what)
        if not s.get("budget_exhausted"):
            self.L(s, "budget", "code:budget", BudgetEvent(**self.tools.state(), event="reserve_reached"))
            self.recorder.event("budget_exhausted", turn=s["turn"], **self.tools.state())

    def add_decision(self, s, decisions: list[dict], actor_log: str, **fields) -> dict:
        d = Decision(id=f"D{len(decisions) + 1}", **fields)
        self.L(s, "decision", actor_log, d)
        out = d.model_dump(mode="json")
        decisions.append(out)
        return out

    @staticmethod
    def upsert(papers: dict, pid: str, level: str, title: str, year=None, venue=None, snippet=None,
               record: dict | None = None, seq: int | None = None) -> None:
        old = papers.get(pid)
        if old and LEVEL_RANK[old["seen_level"]] > LEVEL_RANK[level]:
            if seq is not None and seq not in old["found_by"]:
                old["found_by"] = old["found_by"] + [seq]
            return
        seen = {"title": title or "(untitled)"}
        snip = snippet if snippet is not None else (old or {}).get("seen_text", {}).get("snippet")
        if level in ("snippet", "full") and snip is not None:
            seen["snippet"] = snip
        if level == "full":
            seen["abstract"] = (record or {}).get("abstract") or ""
            seen["passages"] = (record or {}).get("passages") or []
        view = PaperView(
            id=pid, title=seen["title"], year=year if year is not None else (old or {}).get("year"),
            venue=venue if venue is not None else (old or {}).get("venue"),
            authors=(record or {}).get("authors") or (old or {}).get("authors") or [],
            doi=(record or {}).get("doi") or (old or {}).get("doi"), seen_level=level, seen_text=seen,
            found_by=((old or {}).get("found_by") or []) + ([seq] if seq is not None else []),
            n_citations=(record or {}).get("n_citations", (old or {}).get("n_citations")),
            preprint_like=bool(PREPRINT_RE.search(venue or (old or {}).get("venue") or "")))
        papers[pid] = view.model_dump(mode="json")

    @staticmethod
    def verbatim_quote(quote: str, paper: dict, basis: str) -> str | None:
        """The quote as the text seen at its basis has it (quotes.find_quote: case, spacing, accents, curly
        quotes and dashes may differ), or None: not found, a basis above what was seen, or over 40 words. A
        decision stores this span, so its quote is verbatim (the contract's quote_in_seen_text)."""
        if LEVEL_RANK[basis] > LEVEL_RANK[paper["seen_level"]]:
            return None
        span = find_quote(quote, paper["seen_text"], basis)
        return span if span and word_count(span) <= QUOTE_MAX_WORDS else None

    def unsure_by_title(self, pid, paper, version, actor, rationale) -> dict:
        """A minimal valid decision: unsure, quoting the title (always verbatim)."""
        return {"paper_id": pid, "criteria_version": version, "actor": actor, "verdict": "unsure",
                "criterion_id": None, "quote": first_words(paper["title"], QUOTE_MAX_WORDS), "basis": "title",
                "quote_verified": True, "category_id": None, "rationale": rationale}

    # ---------- intake ----------
    def intake(self, s):
        turn, msg = s["turn"], s["user_message"]
        entry = self.L(s, "user_message", "user", Message(text=msg))
        out = self.ask(s, "intake", {"turn": turn, "message": msg, "has_criteria": bool(s["criteria"])},
                       IntakeOutput, fallback=lambda: IntakeOutput(intents=["task"] if turn == 1 else ["other"]))
        intents = list(dict.fromkeys(out.intents))
        if turn == 1 or not s["criteria"]:          # every turn 1 is a task (§2.6)
            intents = ["task"] + [i for i in intents if i not in ("task", "criteria")]
        refs = [r for r in out.paper_refs if r.strip()]
        if "why_not" in intents and not refs:       # "why did you drop studies?" names no paper: a decisions question
            intents = [i for i in intents if i != "why_not"] + ["list_decisions"]
        intents = list(dict.fromkeys(intents))
        if len(intents) > 1:
            intents = [i for i in intents if i != "other"]
        intents.sort(key=INTENT_ORDER.index)
        # One pass handles every intent (§2.6): criteria first; a task next to criteria is a re-search in the same
        # pass (steer); why_not and list_decisions next to another route are answered from the log before respond.
        route = next((i for i in MAIN_ROUTES if i in intents), intents[0])
        self.recorder.event("route", turn=turn, intents=intents, route=route, paper_refs=refs)
        return {"intents": intents, "route": route, "paper_refs": refs, "user_seq": entry.seq,
                "messages": s["messages"] + [{"role": "user", "content": msg}]}

    # ---------- criteria ----------
    def _version(self, s, draft: dict, parent: dict | None) -> dict:
        number = s["pending_criteria"]["version"] if s.get("pending_criteria") else len(s["criteria"]) + 1
        def sig(x):
            return json.dumps(x, sort_keys=True)
        old = {x["id"]: sig(x) for x in (parent["criteria"] + parent["categories"])} if parent else {}
        new = {x["id"]: sig(x) for x in draft["criteria"] + draft["categories"]}
        diff = {"added": [i for i in new if i not in old] if parent else [],
                "removed": [i for i in old if i not in new],
                "changed": [i for i in new if i in old and new[i] != old[i]]}
        cv = {"version": number, "parent": parent["version"] if parent else None, "created_turn": s["turn"],
              "source_seq": s["user_seq"], "criteria": draft["criteria"], "categories": draft["categories"],
              "diff": diff, "approved_by": None}
        return CriteriaVersion(**cv).model_dump(mode="json")

    def criteria(self, s):
        parent = self.active(s)
        if s["g1_round"] == 2 and s.get("pending_criteria"):      # G1 edits were applied by code
            draft = {k: s["pending_criteria"][k] for k in ("criteria", "categories")}
        else:
            def check(d):
                try:
                    self._version(s, d.model_dump(mode="json"), parent)
                    return []
                except ValueError as e:
                    return [str(e)[:300]]
            # The parent as it stands now: each category with its scope by the shared rule (a G2 set_scope after
            # the parent's approval counts), so the next version keeps the researcher's scope choices.
            scope = self.scope_now()
            current = {"criteria": parent["criteria"],
                       "categories": [dict(k, in_scope=scope.get(k["id"], k["in_scope"])) for k in parent["categories"]]
                       } if parent else None
            default = (CriteriaDraft(**current) if parent else
                       CriteriaDraft(criteria=[{"id": "C1", "kind": "include", "field": "other",
                                                "text": "Matches the researcher's request", "checkable_at": "snippet"}],
                                     categories=[{"id": "K1", "label": "In scope", "in_scope": True}]))
            out = self.ask(s, "criteria", {"message": s["user_message"], "parent": current},
                           CriteriaDraft, check=check, fallback=lambda: default)
            draft = self.with_scope_criterion(out.model_dump(mode="json"), parent)
        cv = self._version(s, draft, parent)
        self.L(s, "criteria_version", "node:criteria", CriteriaVersion(**cv))
        return {"pending_criteria": cv}

    @staticmethod
    def scope_criterion(crit: dict | None) -> str | None:
        """The version's scope criterion: its first exclude criterion with field scope."""
        return next((c["id"] for c in (crit or {}).get("criteria", []) if c["kind"] == "exclude"
                     and c["field"] == "scope"), None)

    def with_scope_criterion(self, draft: dict, parent: dict | None) -> dict:
        """A version with categories gets one exclude criterion with field scope, so papers in out-of-scope
        categories can be excluded under it (the contract: out-of-scope items are excludes, and an exclude names
        a criterion). It keeps the parent's id and text when the parent had one; otherwise it is numbered after
        the highest id. Approved at G1 like any other criterion."""
        if not draft["categories"] or self.scope_criterion(draft):
            return draft
        old = next((c for c in (parent or {}).get("criteria", []) if c["id"] == self.scope_criterion(parent)), None)
        taken = {c["id"] for c in draft["criteria"]}
        if old is None or old["id"] in taken:
            n = max([int(c["id"][1:]) for c in draft["criteria"] + (parent or {}).get("criteria", [])] + [0]) + 1
            old = {"id": f"C{n}", "kind": "exclude", "field": "scope", "text": SCOPE_TEXT, "checkable_at": "snippet"}
        return {**draft, "criteria": draft["criteria"] + [old]}

    def scope_now(self) -> dict[str, bool]:
        """Category id -> in scope, by the rule shared with the interface (harness/scope.py, over the log)."""
        return {k: v["in_scope"] for k, v in self.log.scope().items()}

    @staticmethod
    def is_scope_exclusion(d: dict) -> bool:
        return d["actor"] == "user" and (d.get("rationale") or "").startswith(SCOPE_MARK)

    def apply_scope(self, s, decisions: list[dict], crit: dict, notes: list[str] | None = None) -> list[dict]:
        """Papers in out-of-scope categories never enter the paper set (§2.5, §4.2). Their latest include or unsure
        is superseded by an exclusion under the scope criterion, actor user, naming the gate that set the scope
        (the combiner never overrides a unanimous vote). A paper whose category is back in scope returns to the
        decision the scope exclusion superseded. The researcher's own moves stand. Appends to decisions."""
        version, scope = crit["version"], self.log.scope()
        scope_crit, by_id = self.scope_criterion(crit), {d["id"]: d for d in decisions}
        missing = []
        for pid, d in latest_decisions(decisions, version).items():
            info = scope.get(d.get("category_id") or "")
            if self.is_scope_exclusion(d):
                orig = by_id.get(d.get("supersedes") or "")
                if orig and (info is None or info["in_scope"]):
                    self.add_decision(s, decisions, "code:scope", paper_id=pid, criteria_version=version, actor="user",
                                      verdict=orig["verdict"], criterion_id=orig.get("criterion_id"),
                                      quote=orig.get("quote"), basis=orig.get("basis"),
                                      quote_verified=bool(orig.get("quote_verified")), category_id=orig.get("category_id"),
                                      rationale=f"{RESTORE_MARK} {orig.get('category_id')} set in scope at "
                                                f"{info['set_by'] if info else 'a later version'}; screening verdict restored.",
                                      supersedes=d["id"])
                continue
            moved = d["actor"] == "user" and not (d.get("rationale") or "").startswith(RESTORE_MARK)
            if info is None or info["in_scope"] or d["verdict"] == "exclude" or moved:   # the researcher's move stands
                continue
            if scope_crit is None:
                missing.append(pid)
                continue
            self.add_decision(s, decisions, "code:scope", paper_id=pid, criteria_version=version, actor="user",
                              verdict="exclude", criterion_id=scope_crit, category_id=d["category_id"],
                              rationale=f"{SCOPE_MARK} {d['category_id']} set out of scope at {info['set_by']}.",
                              supersedes=d["id"])
        if missing and notes is not None:
            notes.append(f"Out-of-scope categories, but criteria v{version} has no scope criterion, so these weren't "
                         "excluded: " + ", ".join(missing))
        return decisions

    # ---------- steer ----------
    @staticmethod
    def facet_changed(new: dict, ids) -> bool:
        """Whether any of these criterion ids is a facet criterion (population, intervention, ...) in new."""
        fields = {c["id"]: c["field"] for c in new["criteria"]}
        return any(fields.get(i) in FACET_FIELDS for i in ids)

    def facet_edit(self, edits: list[dict], crit: dict | None) -> bool:
        """Whether G1 edits touched a facet criterion (so round 2 re-plans the searches)."""
        fields = {c["id"]: c["field"] for c in (crit or {}).get("criteria", [])}
        for e in edits:
            if e["op"] == "add_criterion" and (e.get("value") or {}).get("field") in FACET_FIELDS:
                return True
            if e["op"] in ("edit_criterion", "remove_criterion") and (
                    fields.get(e.get("target")) in FACET_FIELDS or (e.get("value") or {}).get("field") in FACET_FIELDS):
                return True
        return False

    def steer(self, s):
        """Decides whether this criteria change needs a re-search (§4.3): a facet criterion added or changed, or the
        researcher asked for missed papers (a task intent). In G1's round 2 it re-plans when the G1 edits touched a
        facet criterion, or when re-search is needed and round 1 planned none. Which papers are carried forward,
        re-screened in part or in full is decided when G1 approves the version (rescreen_plan)."""
        parent, pending = self.active(s), s["pending_criteria"]
        diff = pending["diff"]
        needs = parent is None or "task" in s["intents"] or self.facet_changed(pending, diff["added"] + diff["changed"])
        if s["g1_round"] > 1:
            planned = any(q["id"] in s["new_query_ids"] and q["state"] == "proposed" for q in s["queries"])
            needs = bool(s.get("g1_replan")) or (needs and not planned)
        return {"carry": [], "needs_search": needs}

    @staticmethod
    def researcher_decision(d: dict) -> bool:
        """A decision the researcher made: a move at G2 or a no at the add-paper gate (not a scope exclusion or a
        scope restoration, which follow the category's scope)."""
        return d["actor"] == "user" and not (d.get("rationale") or "").startswith((SCOPE_MARK, RESTORE_MARK))

    def rescreen_plan(self, s, parent: dict, new: dict):
        """The partial re-screen (§4.3), picked by code when G1 approves version new. Returns (carry, stand,
        partial, partial_criteria):
        - stand: the researcher's own decisions, kept unless the change directly contradicts them (a move to
          exclude whose cited criterion was removed is re-screened in full);
        - partial: papers included under the parent, to be checked only against partial_criteria, the added or
          changed criteria (none added or changed: they are carried forward);
        - carry: excludes whose deciding criterion is untouched, and unsures with a screening quote. An exclude whose
          criterion was removed or changed is re-screened in full: code can't tell a relaxed wording from a narrowed
          one. A scope exclusion follows the decision it superseded (scope is applied again under new), and a paper
          the budget left unsure carries its last screening decision."""
        diff = new["diff"]
        touched = set(diff["removed"]) | set(diff["changed"])
        changed = set(diff["added"]) | set(diff["changed"])
        partial_criteria = [c["id"] for c in new["criteria"] if c["id"] in changed]
        by_id = {d["id"]: d for d in s["decisions"]}
        scope = self.scope_now()                       # new is already logged as approved: its scope applies
        carry, stand, partial = [], [], []
        for pid, d in latest_decisions(s["decisions"], parent["version"]).items():
            if self.researcher_decision(d):
                if not (d["verdict"] == "exclude" and d.get("criterion_id") in diff["removed"]):
                    stand.append(d)
                continue
            if self.is_scope_exclusion(d):
                d = by_id.get(d.get("supersedes") or "") or {}
                if scope.get(d.get("category_id") or "") is False and d.get("quote"):
                    carry.append(d)                    # still out of scope: scope excludes it again, no screening
                    continue
            if d.get("reason") == "budget_exhausted":
                d = next((x for x in reversed(s["decisions"]) if x["paper_id"] == pid and x["quote"] and
                          x["criteria_version"] == parent["version"] and not x.get("reason")), {})
            verdict = d.get("verdict")
            if verdict == "include" and partial_criteria:
                partial.append(pid)
            elif verdict == "include" and d.get("quote"):
                carry.append(d)
            elif verdict == "exclude" and d.get("criterion_id") not in touched and d.get("quote"):
                carry.append(d)
            elif verdict == "unsure" and d.get("quote"):
                carry.append(d)
        return carry, stand, partial, partial_criteria

    # ---------- plan_queries ----------
    def plan_queries(self, s):
        crit = s.get("pending_criteria") or self.active(s)
        # Round 2 of G1 re-plans: queries already proposed this turn count as taken (no duplicates, same share).
        earlier = [q["id"] for q in s["queries"] if q["id"] in s["new_query_ids"] and q["state"] == "proposed"]
        done = {norm(q["text"]) for q in s["queries"] if q["state"] == "run" or q["id"] in earlier}

        def check(plan):
            fresh = [q for q in plan.queries if norm(q.text) not in done]
            return [] if fresh or earlier else ["every proposed query was already run"]
        msg_words = words(re.sub(r"[^\w\s-]", " ", s["user_message"]), 8) or "literature review"
        plan = self.ask(s, "plan_queries", {"message": s["user_message"], "criteria": crit["criteria"],
                                            "already_run": sorted(done)}, QueryPlan, check=check,
                        fallback=lambda: QueryPlan(queries=[QueryDraft(text=msg_words, purpose="re-search"
                                                                       if crit["version"] > 1 else "facet:other")],
                                                   split=self.budget["split"]))
        queries, new_ids, seen = list(s["queries"]), list(earlier), set(done)
        fresh = [q for q in plan.queries if norm(q.text) not in done]
        notes = list(s["notes"])
        n_fresh = len({norm(q.text) for q in fresh}) + len(earlier)
        if n_fresh < MIN_QUERIES and (fresh or not earlier):     # kept as it is: a check() failure would fall back to a one-query plan
            notes.append(f"The search plan has {n_fresh} new {'query' if n_fresh == 1 else 'queries'}, fewer than "
                         f"the {MIN_QUERIES} asked for.")
        if len(fresh) > self.budget["split"]["search"]:
            notes.append(f"Proposed {len(fresh)} searches; ran the first {self.budget['split']['search']}, the "
                         "search share of this turn's tool budget.")
        for q in plan.queries:
            if norm(q.text) in seen or len(new_ids) >= self.budget["split"]["search"]:
                continue
            seen.add(norm(q.text))
            query = Query(id=f"Q{len(queries) + 1}", text=q.text, year_from=q.year_from, limit=q.limit,
                          purpose=q.purpose, criteria_version=crit["version"], proposed_by="agent", state="proposed")
            self.L(s, "query", "node:plan_queries", query)
            queries.append(query.model_dump(mode="json"))
            new_ids.append(query.id)
        # skeleton: the plan uses the measured split (config/budget.yaml), not the LLM's proposal
        split = {**self.budget["split"], "search": len(new_ids)}
        room = self.tools.cap - self.tools.reserve
        for key in ("status", "chase", "full_record", "search"):   # a smaller cap: shrink, status first (OD2)
            while sum(split.values()) > room and split[key] > 0:
                split[key] -= 1
        if split["search"] < len(new_ids):
            notes.append(f"Only {split['search']} of {len(new_ids)} searches fit this turn's tool budget.")
        return {"queries": queries, "new_query_ids": new_ids, "split": split, "notes": notes}

    # ---------- G1 ----------
    def _gate_response(self, s, gate, round_: int):
        """Ask the gate through the interrupt; returns a validated GateResponse.
        Nothing above the interrupt has side effects (the node re-runs on resume)."""
        if round_ == 1 and s["gates_this_turn"] >= MAX_GATES_PER_TURN:
            return GateResponse(gate_id=gate.gate_id, action="approve", responder="auto",
                                note="Gate limit for this turn reached."), "limit"
        raw = interrupt(gate.model_dump(mode="json"))
        resp = GateResponse.model_validate(raw)
        errors = response_errors(resp, gate)
        if errors:
            return GateResponse(gate_id=gate.gate_id, action="approve", responder=resp.responder), errors
        return resp, None

    def _log_gate(self, s, gate, resp, problem):
        if problem != "limit":
            self.L(s, "gate_request", f"node:gate_{gate.kind}", gate)
        self.L(s, "gate_response", RESPONDER_ACTOR[resp.responder], resp)
        if isinstance(problem, list):
            self.L(s, "error", f"node:gate_{gate.kind}",
                   ErrorInfo(message=f"invalid gate answer, approved instead: {'; '.join(problem[:3])}"[:1000]))
        elif problem == "limit":
            self.recorder.event("gate_skipped", turn=s["turn"], gate_id=gate.gate_id, reason="gate limit per turn")

    def _auto_after_rounds(self, s, gate_id):
        self.L(s, "gate_response", "code:gate",
               GateResponse(gate_id=gate_id, action="approve", responder="auto", note="auto_after_rounds"))
        self.recorder.event("gate_auto_after_rounds", turn=s["turn"], gate_id=gate_id)

    def gate_plan(self, s):
        crit = s.get("pending_criteria")
        version = crit["version"] if crit else s["active_version"]
        new_q = [q for q in s["queries"] if q["id"] in s["new_query_ids"] and q["state"] == "proposed"]
        if not crit and not new_q:
            return {"g1_next": "retrieve"}
        split = {**(s.get("split") or self.budget["split"]), "reserve": self.tools.reserve}
        gate = plan_gate(s["turn"], s["g1_round"], crit, version, new_q, self.tools.state(), split)
        resp, problem = self._gate_response(s, gate, s["g1_round"])
        self._log_gate(s, gate, resp, problem)
        edits = [e.model_dump(mode="json") for e in resp.edits]
        crit2, queries, changed = apply_plan_edits(crit, s["queries"], edits, len(s["queries"]) + 1)
        gates = s["gates_this_turn"] + (1 if s["g1_round"] == 1 else 0)
        if changed and s["g1_round"] < MAX_ROUNDS:                # criteria edited: round 2, through criteria and steer
            return {"pending_criteria": crit2, "queries": queries, "g1_round": s["g1_round"] + 1,
                    "gates_this_turn": gates, "g1_next": "criteria", "g1_replan": self.facet_edit(edits, crit)}
        if changed:
            self._auto_after_rounds(s, gate.gate_id)
        out = {"queries": queries, "gates_this_turn": gates, "g1_next": "retrieve"}
        for q in queries:                                          # proposed searches are now approved
            if q["id"] in s["new_query_ids"] and q["state"] == "proposed":
                q["state"] = "approved"
            if q["id"] in s["new_query_ids"]:
                self.L(s, "query", "code:gate", QueryUpdate(id=q["id"], state=q["state"]))
            elif q["id"] not in {x["id"] for x in s["queries"]}:            # added by the user at G1
                self.L(s, "query", "code:gate", Query(**q))
        if crit2:
            parent = self.active(s)
            approved = dict(self._version({**s, "pending_criteria": crit2},
                                          {k: crit2[k] for k in ("criteria", "categories")}, parent),
                            approved_by=gate.gate_id)
            self.L(s, "criteria_version", "code:gate", CriteriaVersion(**approved))
            decisions = list(s["decisions"])
            partial, partial_criteria = [], []
            if parent:
                carry, stand, partial, partial_criteria = self.rescreen_plan(s, parent, approved)
                for d in carry:
                    self.add_decision(s, decisions, "node:steer", paper_id=d["paper_id"],
                                      criteria_version=approved["version"], actor="carried", verdict=d["verdict"],
                                      criterion_id=d.get("criterion_id"), quote=d["quote"], basis=d["basis"],
                                      quote_verified=d.get("quote_verified", False), category_id=d.get("category_id"),
                                      rationale=d.get("rationale"), carried_from=d["id"])
                for d in stand:                                    # the researcher's own decision stands
                    self.add_decision(s, decisions, "node:steer", paper_id=d["paper_id"],
                                      criteria_version=approved["version"], actor="user", verdict=d["verdict"],
                                      criterion_id=d.get("criterion_id"), quote=d.get("quote"), basis=d.get("basis"),
                                      quote_verified=bool(d.get("quote_verified")), category_id=d.get("category_id"),
                                      rationale=words(f"Your decision stands from v{parent['version']}: "
                                                      f"{d.get('rationale') or ''}", 25), carried_from=d["id"])
            out.update({"criteria": s["criteria"] + [approved], "active_version": approved["version"],
                        "pending_criteria": None, "decisions": decisions, "partial": partial,
                        "partial_criteria": partial_criteria})
        return out

    # ---------- retrieve ----------
    def retrieve(self, s):
        """The approved queries, in order (limit as approved). Chasing comes after screening (chase)."""
        queries, papers = [dict(q) for q in s["queries"]], dict(s["papers"])
        notes, exhausted = list(s["notes"]), s["budget_exhausted"]
        todo = [q for q in queries if q["state"] in ("approved", "edited")]
        for k, q in enumerate(todo):
            if exhausted:
                break
            why = self.blocked("search")
            if why == "budget":
                self.spent(s, notes, "Searches not run: " + ", ".join(x["id"] for x in todo[k:]))
                exhausted = True
                break
            if why == "share":
                notes.append("Searches not run (the search share of the budget is used): "
                             + ", ".join(x["id"] for x in todo[k:]))
                break
            try:
                res = self.tools.search_papers(q["text"], q.get("year_from"), q["limit"], actor="code:retrieve")
            except BudgetExhausted:
                self.spent(s, notes, "Searches not run: " + ", ".join(x["id"] for x in todo[k:]))
                exhausted = True
                break
            ids = [r["id"] for r in res["results"]]
            q["state"], q["result"] = "run", {"ids": ids, "total_matches": res["total_matches"], "returned": len(ids),
                                              "truncated": res["total_matches"] > len(ids)}
            entry = self.L(s, "query", "code:retrieve", QueryUpdate(id=q["id"], state="run", result=q["result"]))
            for r in res["results"]:
                self.upsert(papers, r["id"], "snippet", r.get("title"), r.get("year"), r.get("venue"),
                            r.get("snippet") or "", seq=entry.seq)
        ran = [q["id"] for q in todo if q["state"] == "run"]
        return {"queries": queries, "papers": papers, "notes": notes, "budget_exhausted": exhausted,
                "ran_this_turn": list(s.get("ran_this_turn") or []) + ran}

    # ---------- chase ----------
    def seed_order(self, s, inc: list[str]) -> list[str]:
        """Included papers not chased yet, best first, from what was already fetched (no calls; §4.1):
        (a) how many included papers cite them in the reference lists already fetched, then (b) n_citations
        where a full record gave it, then (c) how many of this turn's queries returned them, then (d) their
        best search rank, then the id. On turn 1 no reference list is fetched yet, so (a) is 0 for all."""
        cited = cited_by_included(s["chased"], inc)
        now = set(s.get("ran_this_turn") or [])
        hits: dict[str, int] = {}
        best: dict[str, int] = {}
        for q in s["queries"]:
            if q["state"] != "run" or not q.get("result"):
                continue
            for k, pid in enumerate(q["result"]["ids"]):
                if q["id"] in now:
                    hits[pid] = hits.get(pid, 0) + 1
                best[pid] = min(best.get(pid, k), k)

        def key(pid):
            n = s["papers"][pid].get("n_citations")
            return (-cited.get(pid, 0), -(n if n is not None else -1), -hits.get(pid, 0), best.get(pid, 10 ** 6), pid)
        return sorted((p for p in inc if p not in s["chased"]), key=key)

    def chase(self, s):
        """Citation chasing after the first screening pass (§4.1): get_references for the top max_seeds included
        papers, get_citations for the top citations_for_top (config/budget.yaml), then the new ids (title only)
        are screened like every other paper. Includes and unsures go on to resolve. Once per turn, and only on
        a turn that ran searches."""
        crit, version = self.active(s), s["active_version"]
        if crit is None or not s.get("ran_this_turn"):
            return {}
        papers, chased, citing = dict(s["papers"]), dict(s["chased"]), dict(s.get("citing") or {})
        notes, exhausted = list(s["notes"]), s["budget_exhausted"]
        cfg = self.budget["chase"]
        seeds = self.seed_order(s, included_ids(s["decisions"], version))[:cfg["max_seeds"]]

        def stop(why: str, what: str) -> None:
            if why == "budget":
                self.spent(s, notes, what)
            else:
                notes.append(f"{what} (the chase share of the budget is used)")

        for k, seed in enumerate(seeds):
            why = "budget" if exhausted else self.blocked("chase")
            if why is None:
                try:
                    refs = self.tools.get_references(seed, actor="code:chase")
                except BudgetExhausted:
                    why = "budget"
            if why is not None:
                stop(why, "Reference lists not fetched for: " + ", ".join(seeds[k:]))
                exhausted = exhausted or why == "budget"
                break
            chased[seed] = [r["id"] for r in refs["references"]]
            seq = self.log.seq                                         # the tool_result entry just logged
            for r in refs["references"]:
                self.upsert(papers, r["id"], "title", r.get("title"), r.get("year"), seq=seq)
            if k >= cfg["citations_for_top"]:                         # citing papers only for the top seeds
                continue
            why = self.blocked("chase")
            if why is None:
                try:
                    cited_by = self.tools.get_citations(seed, actor="code:chase")["cited_by"]
                except BudgetExhausted:
                    why = "budget"
                else:
                    citing[seed] = [r["id"] for r in cited_by]
                    seq = self.log.seq
                    for r in cited_by:
                        self.upsert(papers, r["id"], "title", r.get("title"), r.get("year"), seq=seq)
            if why is not None:                                        # its reference list was fetched
                stop(why, f"Citing papers not fetched for {seed} (its reference list was fetched)"
                     + ("; reference lists not fetched for: " + ", ".join(seeds[k + 1:]) if seeds[k + 1:] else ""))
                exhausted = exhausted or why == "budget"
                break
        # The new ids arrive title-only and are screened through the same entry point as every other paper.
        decided = latest_decisions(s["decisions"], version)
        new = [p for p in papers if p not in decided]
        decisions = list(s["decisions"])
        if new:
            decisions = self._screen_ids({**s, "papers": papers}, new, crit, decisions, papers, batch_prefix=50)
        return {"papers": papers, "chased": chased, "citing": citing, "decisions": decisions, "notes": notes,
                "budget_exhausted": exhausted}

    # ---------- screen ----------
    def out_of_scope(self, crit: dict) -> set[str]:
        """Category ids out of scope now: the version's in_scope, overridden by the log's rule (scope_now)."""
        return {k for k, v in {**{k["id"]: k["in_scope"] for k in crit["categories"]},
                               **self.scope_now()}.items() if not v}

    def _screener(self, s, node, who, ids, crit, batch_id, papers):
        """One screener on a batch; returns {paper_id: verdict dict}. Invalid
        verdicts get one retry; still-invalid ones become unsure (by title).
        Roles (§4.2, OD5): A and C get the strict prompt (C sees the papers in
        a seeded order), B the recall-oriented one, resolve its own. A kept
        verdict carries its quote as the seen text has it (verbatim_quote)."""
        order = list(ids)
        if who == "C":
            random.Random(f"{batch_id}-C").shuffle(order)
        prompt = "screen_recall" if (node, who) == ("screen", "B") else node
        cands = [self.candidate(p, papers[p]) for p in order]
        ids_c = {c["id"] for c in crit["criteria"]} | {k["id"] for k in crit["categories"]}
        scope_crit = self.scope_criterion(crit)
        out_of_scope = self.out_of_scope(crit)
        data = {"batch_id": batch_id, "screener": who, "criteria": {k: crit[k] for k in ("version", "criteria", "categories")},
                "candidates": cands}

        def check(verdicts, want):
            """Code checks per verdict; returns {paper_id: problem} (a paper with no verdict counts too)."""
            errs = {}
            for v in verdicts:
                pid = v.paper_id
                if pid not in want:
                    errs[pid] = f"{pid} isn't one of the papers asked for"
                elif v.criterion_id and v.criterion_id not in ids_c or v.category_id and v.category_id not in ids_c:
                    errs[pid] = f"{pid}: unknown criterion or category id"
                elif self.verbatim_quote(v.quote, papers[pid], v.basis) is None:
                    errs[pid] = f"{pid}: the quote isn't in the text seen at basis {v.basis}"
                elif scope_crit and v.verdict == "exclude" and v.criterion_id == scope_crit \
                        and v.category_id not in out_of_scope:
                    # The scope criterion excludes a paper only when its category is marked out of scope.
                    errs[pid] = (f"{pid}: excluded under the scope criterion {scope_crit}, but its category "
                                 f"{v.category_id} isn't marked out of scope; give the criterion it fails, or put it "
                                 "in the out-of-scope category it belongs to")
                elif v.verdict == "include" and papers[pid]["seen_level"] == "title":
                    # Title-level rule (§4.1 vs §4.2): a title can justify an exclude, never an include.
                    errs[pid] = f"{pid} was seen only at title level: exclude it or leave it unsure, never include"
            for pid in want:
                if pid not in {v.paper_id for v in verdicts}:
                    errs[pid] = f"{pid}: no verdict"
            return errs

        # Paper by paper (P3): a reply that fails the schema is salvaged verdict by verdict; valid verdicts are kept
        # and only the failed papers get the one retry, then become unsure.
        messages, good, last_errs, want = self.first_message(data), {}, {}, list(ids)
        for attempt in (1, 2):
            verdicts, text, schema_errs = self._screen_reply(s, node, messages, who, batch_id, prompt)
            last_errs = {**check(verdicts, want), **schema_errs}
            for v in verdicts:
                if v.paper_id in want and v.paper_id not in last_errs and v.paper_id not in good:
                    good[v.paper_id] = {**v.model_dump(mode="json"),
                                        "quote": self.verbatim_quote(v.quote, papers[v.paper_id], v.basis)}
            want = [p for p in want if p not in good]
            if not want:
                return good
            if attempt == 1:
                problems = [e for k, e in last_errs.items() if k in want or k == "*"]
                messages = messages + [
                    {"role": "assistant", "content": text or "(no valid output)"},
                    {"role": "user", "content": "These verdicts aren't valid: " + "; ".join(problems[:8])
                     + f". Give verdicts again only for these papers, in the same format (batch_id {batch_id}, "
                     f"screener {who}): " + ", ".join(want) + "."}]
        missing = [p for p in ids if p not in good]
        self.fallback_logged(s, node, [f"screener {who}: " + e for e in last_errs.values()] or ["no valid verdicts"])
        for pid in missing:
            good[pid] = {**self.unsure_by_title(pid, papers[pid], crit["version"], f"screener:{who}",
                                                "Screener reply failed the checks twice; left unsure."),
                         "fallback": True}
        return good

    def _screen_reply(self, s, node, messages, who, batch_id, prompt=None):
        """One screener call: (verdicts, reply text, {paper_id or "*": schema problem}). A reply that fails the
        schema is parsed as plain JSON and each verdict validated on its own, after trimming a quote over 40 words
        and a rationale over 25 to their first words (a prefix of a verbatim quote is still verbatim, so the quote
        check still applies). Each trim is logged as a screener_fix event."""
        parsed, text, errors = self._complete(s, node, messages, ScreeningOutput, prompt)
        if parsed is not None and not errors:
            batch = {} if (parsed.batch_id, parsed.screener) == (batch_id, who) else {"*": "wrong batch_id or screener"}
            return list(parsed.decisions), text, batch
        try:
            raw = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip()))
            decisions = raw["decisions"] if isinstance(raw, dict) and isinstance(raw.get("decisions"), list) else None
        except (ValueError, TypeError):
            decisions = None
        if decisions is None:
            return [], text, {"*": errors[0] if errors else "the reply isn't valid JSON"}
        out, errs = [], {}
        if (raw.get("batch_id"), raw.get("screener")) != (batch_id, who):
            errs["*"] = "wrong batch_id or screener"
        for d in decisions:
            if not isinstance(d, dict):
                continue
            d, trimmed = dict(d), []
            for field, limit in (("quote", QUOTE_MAX_WORDS), ("rationale", RATIONALE_MAX_WORDS)):
                if isinstance(d.get(field), str) and word_count(d[field]) > limit:
                    d[field] = " ".join(d[field].split()[:limit])
                    trimmed.append(field)
            pid = str(d.get("paper_id"))
            if trimmed:
                self.recorder.event("screener_fix", turn=s["turn"], node=node, screener=who, batch_id=batch_id,
                                    paper_id=pid, fix="trimmed " + " and ".join(trimmed))
            try:
                out.append(ScreenerVerdict.model_validate(d))
            except ValidationError as e:
                errs[pid] = f"{pid}: {e.errors()[0]['msg']}"
        return out, text, errs

    @staticmethod
    def candidate(pid: str, paper: dict) -> dict:
        """What a screener sees of one paper: the text at its seen level, plus the venue (search results and full
        records give it), and the authors and DOI when a full record gave them. The venue lets publication-type
        criteria be judged; it isn't seen text, so a quote never comes from it."""
        c = {"id": pid, "seen_level": paper["seen_level"], "title": paper["title"], "year": paper.get("year"),
             "venue": paper.get("venue"), "snippet": paper["seen_text"].get("snippet"),
             "abstract": paper["seen_text"].get("abstract")}
        if paper["seen_level"] == "full":
            c.update(authors=paper.get("authors") or [], doi=paper.get("doi"))
        return c

    def _screen_ids(self, s, ids, crit, decisions, papers, batch_prefix, node="screen", was_included=()):
        """Screen ids in batches (A, then B and C under OD6's adaptive rule) and combine. An exclude by A goes to
        B outside the 20% sample too when A made it from a title alone, or when the paper is in was_included
        (the partial re-screen: papers the previous version included, which the researcher saw in the set)."""
        version, out_of_scope = crit["version"], self.out_of_scope(crit)
        was_included = set(was_included)
        for b in range(0, len(ids), BATCH_SIZE):
            batch = ids[b:b + BATCH_SIZE]
            batch_id = f"t{s['turn']}-b{batch_prefix + b // BATCH_SIZE:02d}"
            votes = {"A": self._screener(s, node, "A", batch, crit, batch_id, papers)}
            for pid, v in votes["A"].items():
                self._log_verdict(s, decisions, pid, v, version, "A")
            # adaptive sampling (OD6): B and C see A's includes and unsures plus a seeded 20% of its excludes.
            # Every other exclude A made from a title alone (titles are the weakest evidence and cheap to screen),
            # or of a paper the previous version included (dropping a paper the researcher saw in the set
            # shouldn't rest on one screener), also goes to B; C sees it too only when B doesn't also exclude
            # it, and then the three combine.
            excl = [p for p in batch if votes["A"][p]["verdict"] == "exclude"]
            sample = random.Random(batch_id).sample(excl, round(len(excl) * SAMPLE_EXCLUDES)) if excl else []
            second = [p for p in batch if votes["A"][p]["verdict"] != "exclude"] + sample
            to_b = [p for p in excl if p not in sample and (papers[p]["seen_level"] == "title" or p in was_included)]
            votes["B"] = self._screener(s, node, "B", second + to_b, crit, batch_id, papers) \
                if second or to_b else {}
            to_c = second + [p for p in to_b if votes["B"][p]["verdict"] != "exclude"]
            votes["C"] = self._screener(s, node, "C", to_c, crit, batch_id, papers) if to_c else {}
            if any(votes[w][p]["verdict"] != "exclude" for w in ("B", "C") for p in sample):
                rest = [p for p in excl if p not in sample]
                for who in ("B", "C"):
                    more = [p for p in rest if p not in votes[who]]
                    if more:
                        votes[who].update(self._screener(s, node, who, more, crit, batch_id, papers))
            for pid in batch:
                if pid in votes["B"] and pid in votes["C"]:
                    for who in ("B", "C"):
                        self._log_verdict(s, decisions, pid, votes[who][pid], version, who)
                    self._combine(s, decisions, pid, {w: votes[w][pid] for w in ("A", "B", "C")}, version,
                                  out_of_scope)
                elif pid in votes["B"]:                 # an exclude B also made (title-only or was included)
                    self._log_verdict(s, decisions, pid, votes["B"][pid], version, "B")
        return decisions

    def _log_verdict(self, s, decisions, pid, v, version, who):
        fields = {k: v[k] for k in ("verdict", "criterion_id", "quote", "basis", "category_id", "rationale")}
        self.add_decision(s, decisions, "node:screen", paper_id=pid, criteria_version=version,
                          actor=f"screener:{who}", quote_verified=True, **fields)

    def _combine(self, s, decisions, pid, v, version, out_of_scope: set[str] | None = None):
        """A unanimous vote is final (the contract rule); any split is unsure and goes to resolve. The combiner
        never overrides a unanimous vote. A title-only paper can't arrive here as an include: the screener
        check rejects that (one retry, then unsure), so a unanimous exclude from the title stands. A unanimous
        include in an out-of-scope category is recorded as it is; apply_scope then excludes it. An include or
        unsure takes the category at least two screeners chose (combined_category), so one screener alone
        can't put it out of scope; an exclude keeps its decider's category, which goes with its criterion (the
        scope criterion needs an out-of-scope one). out_of_scope defaults to what _screen_ids passes: the
        version's categories, overridden by the log's rule (out_of_scope)."""
        verdicts = {w: v[w]["verdict"] for w in "ABC"}
        final = verdicts["A"] if len(set(verdicts.values())) == 1 else "unsure"
        a = v["A"]
        rationale = f"Votes A/B/C: {'/'.join(verdicts[w] for w in 'ABC')}."
        decider = next((v[w] for w in "ABC" if v[w]["verdict"] == final), a)
        if final == "exclude":
            category = decider.get("category_id")
        else:
            if out_of_scope is None:                   # as _screen_ids builds it: the version, then the log's rule
                crit = next((c for c in s.get("criteria") or [] if c["version"] == version), None)
                out_of_scope = self.out_of_scope(crit) if crit else {k for k, ok in self.scope_now().items()
                                                                     if not ok}
            category = combined_category({w: v[w].get("category_id") for w in "ABC"}, out_of_scope)
        self.add_decision(s, decisions, "node:screen", paper_id=pid, criteria_version=version, actor="combiner",
                          verdict=final, criterion_id=decider.get("criterion_id") if final == "exclude" else None,
                          quote=decider["quote"], basis=decider["basis"], quote_verified=True,
                          category_id=category, rationale=rationale, votes=verdicts)

    def screen(self, s):
        """Papers included under the previous version are checked only against the added or changed criteria (the
        same screeners and rules, shown only those criteria); then every paper not yet decided under this version
        (new candidates, and those re-screened in full) is screened against all of them."""
        crit = self.active(s)
        decisions = list(s["decisions"])
        decided = latest_decisions(decisions, crit["version"])
        partial = [p for p in s.get("partial") or [] if p not in decided and p in s["papers"]]
        if partial and s.get("partial_criteria"):
            only = {**crit, "criteria": [c for c in crit["criteria"] if c["id"] in s["partial_criteria"]]}
            decisions = self._screen_ids(s, partial, only, decisions, s["papers"], batch_prefix=30,
                                         was_included=partial)
        decided = latest_decisions(decisions, crit["version"])
        todo = [p for p in s["papers"] if p not in decided]
        decisions = self._screen_ids(s, todo, crit, decisions, s["papers"], batch_prefix=1)
        return {"decisions": decisions}

    # ---------- resolve ----------
    def resolver_limits(self, s, crit: dict, prior: dict, decisions: list[dict], seen_before: dict,
                        v: dict) -> dict:
        """What code changes in a resolver verdict (§4.2, PR #16 review). The verdict's own fields come back
        changed, or {} if nothing changes.
        - Category: resolve keeps the screeners' category (the decision it resolves); with none, its own unless
          that is out of scope. One resolver can't move a paper out of scope (the two-screener rule).
        - A scope exclusion: topic scope was the screeners' call, so a resolver exclusion under the scope
          criterion of a paper the screeners placed in scope is held as unsure.
        - Two screeners: when at least two voted include (or exclude), resolve may overrule them only on new
          explicit evidence: a quote from the full record (basis full) that isn't in the text the screeners saw.
          Otherwise it's a judgement call, held as unsure, and the researcher decides it at G2 with the votes."""
        out_of_scope = self.out_of_scope(crit)
        category = prior.get("category_id")
        if category is None and v.get("category_id") not in out_of_scope:
            category = v.get("category_id")
        out = {"category_id": category} if category != v.get("category_id") else {}
        votes = prior.get("votes") or next((d.get("votes") for d in decisions if d["id"] == prior.get("carried_from")),
                                           None) or {}
        tally = list(votes.values())
        majority = next((x for x in ("include", "exclude") if tally.count(x) >= 2), None)
        held = None
        if v["verdict"] == "exclude" and v.get("criterion_id") == self.scope_criterion(crit) \
                and category not in out_of_scope:
            held = f"Left for you: resolve would set it out of scope, but the screeners placed it in {category}."
        elif majority and v["verdict"] not in ("unsure", majority):
            seen_it = self.verbatim_quote(v["quote"], seen_before, seen_before["seen_level"]) is not None
            if v["basis"] != "full" or seen_it:
                held = (f"Left for you: resolve would {v['verdict']}, but two screeners voted {majority} and the "
                        "full record adds no new evidence.")
        if held:
            out.update(verdict="unsure", rationale=held)
        return out

    def resolve(self, s):
        crit, version = self.active(s), s["active_version"]
        papers, decisions, notes = dict(s["papers"]), list(s["decisions"]), list(s["notes"])
        exhausted = s["budget_exhausted"]
        decisions = self.apply_scope(s, decisions, crit, notes)     # no record is opened for an out-of-scope paper
        latest = latest_decisions(decisions, version)
        todo = [p for p, d in latest.items()
                if d["verdict"] == "unsure" and d["actor"] in ("combiner", "screener:A", "carried") and not d.get("reason")]
        todo = resolve_order(todo, latest, papers, cited_by_included(s["chased"], included_ids(decisions, version)))
        # The status floor: the sweep and the included papers' preprint checks. A queued paper's own check joins
        # it only when the paper is opened, and the paper is opened only if its check still fits after it.
        floor = self.status_floor(s, included_ids(decisions, version), papers)
        opened, left = [], []
        for pid in todo:
            check = self.preprint_calls(s, pid, papers, opened=True)
            if exhausted or self.room("full_record", keep=floor + check) <= 0:
                left.append(pid)
                continue
            try:
                rec = self.tools.get_paper(pid, actor="code:resolve")
            except BudgetExhausted:
                left.append(pid)
                exhausted = True
                continue
            self.upsert(papers, pid, "full", rec.get("title"), rec.get("year"), rec.get("venue"), record=rec)
            opened.append(pid)
            floor += check
        if left:
            if exhausted or self.tools.available() <= 0:
                self.spent(s, notes, "Full records not opened (left unsure): " + ", ".join(left))
                exhausted = True
            else:
                notes.append("Full records not opened (the full-record share of the budget is used; left "
                             "unsure): " + ", ".join(left))
            for pid in left:
                self.add_decision(s, decisions, "code:resolve", paper_id=pid, criteria_version=version,
                                  actor="combiner", verdict="unsure", reason="budget_exhausted",
                                  rationale="Budget ran out before the full record was opened.")
        if opened:
            batch_id = f"t{s['turn']}-b{90:02d}"
            verdicts = self._screener(s, "resolve", "A", opened, crit, batch_id, papers)
            for pid, v in verdicts.items():
                fields = {k: v[k] for k in ("verdict", "criterion_id", "quote", "basis", "category_id", "rationale")}
                fields.update(self.resolver_limits(s, crit, latest[pid], decisions, s["papers"][pid], fields))
                self.add_decision(s, decisions, "node:resolve", paper_id=pid, criteria_version=version,
                                  actor="resolver", quote_verified=True, **fields)
            decisions = self.apply_scope(s, decisions, crit, notes)
        return {"papers": papers, "decisions": decisions, "notes": notes, "budget_exhausted": exhausted}

    # ---------- status ----------
    def status(self, s):
        crit, version = self.active(s), s["active_version"]
        inc = included_ids(s["decisions"], version)
        if not inc:
            return {}
        status, decisions, notes = dict(s["status"]), list(s["decisions"]), list(s["notes"])
        exhausted, flagged, per_paper, sweep_done = s["budget_exhausted"], {}, set(), False
        superseded = {}
        # Notice sweep: only with topic words from the queries run this turn, and never the same query twice.
        # A turn that ran no new queries makes no sweep call; notices found by earlier sweeps are kept and
        # matched against every included paper.
        sweeps_run, notices = list(s.get("sweeps_run") or []), list(s.get("notices") or [])
        new = self.pending_sweeps(s)
        for query in new:
            if exhausted or self.room("status") <= 0:
                break
            try:
                res = self.tools.search_papers(query, None, 20, actor="code:status")
            except BudgetExhausted:
                exhausted = True
                break
            sweeps_run.append(query)
            known = {n["id"] for n in notices}
            notices += [{"id": r["id"], "title": r["title"]} for r in res["results"]
                        if NOTICE_RE.search(r.get("title") or "") and r["id"] not in known]
        sweep_done = bool(sweeps_run)
        for n in notices:
            notice = tokens(NOTICE_RE.sub(" ", n["title"]))
            for pid in inc:
                t = tokens(s["papers"][pid]["title"])
                if t and len(t & notice) / len(t) >= 0.6:
                    flagged.setdefault(pid, (n["id"], n["title"], "notice_sweep"))
        # Results settled on an earlier turn carry forward: no new calls, no new entry. A flagged paper stays
        # flagged; a paper checked one by one stays checked unless a newly found notice matches it.
        carried = {p for p in inc if (status.get(p) or {}).get("result") in STATUS_FLAGS
                   or ((status.get(p) or {}).get("result") == "no_notice_found" and p not in flagged)}
        papers = dict(s["papers"])
        preprint_checked = list(s.get("preprint_checked") or [])
        pending = dict(s.get("preprint_pending") or {})
        if self.budget["status"]["check_preprints"]:
            superseded, exhausted = self._preprint_check(inc, papers, flagged, carried, preprint_checked, pending,
                                                         notes, exhausted)
        carried -= set(superseded)                     # a journal version confirmed now overrides an earlier check
        citing = s.get("citing") or {}
        for pid in inc:
            if pid in flagged or pid in superseded or pid in carried:
                continue
            if pid in citing:                          # the chase already fetched its citing papers: no new call
                cited_by = [{"id": c, "title": papers.get(c, {}).get("title")} for c in citing[pid]]
            elif exhausted or self.room("status") <= 0:
                continue
            else:
                try:
                    cited_by = self.tools.get_citations(pid, actor="code:status")["cited_by"]
                except BudgetExhausted:
                    exhausted = True
                    continue
            per_paper.add(pid)
            for c in cited_by:
                if NOTICE_RE.search(c.get("title") or ""):
                    flagged[pid] = (c["id"], c["title"], "get_citations")
        unchecked = []
        latest_now = latest_decisions(decisions, version)
        for pid in inc:
            if pid in carried:
                # No new calls and no new status entry, but a status exclusion added since (a new criteria
                # version) still applies to the carried-forward result.
                prior = status[pid]
                status_crit = status_criterion(crit, prior["result"])
                if status_crit and (latest_now.get(pid) or {}).get("verdict") != "exclude":
                    found = ("Journal version found" if prior["result"] == "superseded" else "Notice found")
                    self.add_decision(s, decisions, "code:status", paper_id=pid, criteria_version=version,
                                      actor="status", verdict="exclude", criterion_id=status_crit,
                                      quote=first_words(s["papers"][pid]["title"], QUOTE_MAX_WORDS), basis="title",
                                      quote_verified=True,
                                      category_id=None, rationale=f"{found}: {prior['evidence_id']} "
                                                                  f"(status checked on turn {prior['checked_turn']}).")
                continue
            if pid in superseded:
                check = StatusCheck(paper_id=pid, checked_turn=s["turn"], result="superseded", method="title_search",
                                    evidence_id=superseded[pid])
                status_crit = status_criterion(crit, "superseded")
                if status_crit:
                    self.add_decision(s, decisions, "code:status", paper_id=pid, criteria_version=version,
                                      actor="status", verdict="exclude", criterion_id=status_crit,
                                      quote=first_words(s["papers"][pid]["title"], QUOTE_MAX_WORDS), basis="title",
                                      quote_verified=True,
                                      category_id=None, rationale=f"Journal version found: {superseded[pid]}.")
            elif pid in flagged:
                nid, ntitle, method = flagged[pid]
                low = ntitle.lower()
                kind = ("expression_of_concern" if "concern" in low else "withdrawal" if "withdraw" in low
                        else "retraction")
                check = StatusCheck(paper_id=pid, checked_turn=s["turn"], result=kind, method=method, evidence_id=nid)
                status_crit = status_criterion(crit, kind)
                if status_crit:
                    self.add_decision(s, decisions, "code:status", paper_id=pid, criteria_version=version,
                                      actor="status", verdict="exclude", criterion_id=status_crit,
                                      quote=first_words(s["papers"][pid]["title"], QUOTE_MAX_WORDS), basis="title",
                                      quote_verified=True,
                                      category_id=None, rationale=f"Notice found: {nid}.")
            elif pid in per_paper:
                check = StatusCheck(paper_id=pid, checked_turn=s["turn"], result="no_notice_found", method="get_citations")
            elif sweep_done:
                check = StatusCheck(paper_id=pid, checked_turn=s["turn"], result="sweep_only", method="notice_sweep")
            else:
                check = StatusCheck(paper_id=pid, checked_turn=s["turn"], result="unchecked")
                unchecked.append(pid)
            self.L(s, "status_check", "code:status", check)
            status[pid] = check.model_dump(mode="json")
        short = [p for p in inc if status[p]["result"] in ("sweep_only", "unchecked")]
        if short and (unchecked or exhausted):
            self.spent(s, notes, "Status not checked one by one for: " + ", ".join(short))
        elif short:
            notes.append("Status covered only by the notice sweep (the budget ran short) for: " + ", ".join(short))
        return {"status": status, "decisions": decisions, "notes": notes, "budget_exhausted": exhausted,
                "sweeps_run": sweeps_run, "notices": notices, "preprint_checked": preprint_checked,
                "preprint_pending": pending, "papers": papers}

    def _first_author(self, pid, papers) -> str | None:
        """The first author's key, from the full record: opened from the status share when the agent hasn't
        opened it yet. Raises BudgetExhausted when no call is left."""
        known = papers.get(pid)
        if known and known["seen_level"] == "full":
            return first_author_key(known.get("authors"))
        if self.room("status") <= 0:
            raise BudgetExhausted(self.tools.used, self.tools.cap - self.tools.reserve, "get_paper")
        rec = self.tools.get_paper(pid, actor="code:status")
        if pid in papers:                              # a paper the agent already has: keep the record it opened
            self.upsert(papers, pid, "full", rec.get("title"), rec.get("year"), rec.get("venue"), record=rec)
        return first_author_key(rec.get("authors"))

    def _preprint_check(self, inc, papers, flagged, carried, preprint_checked, pending, notes, exhausted):
        """§4.1: one title search per preprint-like included paper (never repeated). A result with title token
        Jaccard >= 0.6 that isn't itself a preprint is its journal version only if the two share a first author,
        compared from the full records (opened from the status share). With no call left for them, the paper
        isn't marked superseded: the pair waits in preprint_pending and is listed as what's left."""
        superseded = {}
        todo = [p for p in inc if p in pending and p not in flagged] + [
            p for p in inc if papers[p]["preprint_like"] and p not in flagged and p not in carried
            and p not in preprint_checked and p not in pending]
        for pid in todo:
            if pid in pending:                         # title search done on an earlier turn; authors still to compare
                matches = [pending[pid]]
            else:
                if exhausted or self.room("status") <= 0:
                    break
                try:
                    res = self.tools.search_papers(papers[pid]["title"], None, 5, actor="code:status")
                except BudgetExhausted:
                    exhausted = True
                    break
                preprint_checked.append(pid)           # never the same title search twice
                mine = tokens(papers[pid]["title"])
                matches = [r["id"] for r in res["results"] if r["id"] != pid
                           and not PREPRINT_RE.search(r.get("venue") or "")
                           and jaccard(mine, tokens(r.get("title"))) >= TITLE_MATCH]
            for cand in matches:
                try:
                    a = self._first_author(pid, papers)
                    b = self._first_author(cand, papers)
                except BudgetExhausted:
                    pending[pid] = cand
                    exhausted = exhausted or self.tools.available() <= 0
                    break
                pending.pop(pid, None)
                if a is None or b is None:             # a record without authors: can't be confirmed
                    notes.append(f"possible journal version of {pid}: {cand} (authors not compared)")
                    break
                if a == b:
                    superseded[pid] = cand
                    break
        for pid, cand in pending.items():
            if pid in inc:
                note = f"possible journal version of {pid}: {cand} (authors not compared)"
                if note not in notes:
                    notes.append(note)
        return superseded, exhausted

    # ---------- coverage ----------
    def expected_papers(self, s) -> list[dict]:
        """Papers the user named at G2 (expect_paper), matched by title against the papers already seen (no
        search; looking them up is a §4.1 stretch item): the exact title, else a title containing the name or
        contained in it, else the title containing the most of the name's words (at least 80%, ties by title
        token Jaccard). Verdict: the latest decision under the active version, not_screened if seen but
        undecided, not_found if nothing matches."""
        latest = latest_decisions(s["decisions"], s["active_version"])
        out = []
        titles = {p: v["title"] for p, v in s["papers"].items()}
        for named in s.get("expected_named") or []:
            pid = title_match(named["title"], titles)
            verdict = "not_found" if pid is None else latest[pid]["verdict"] if pid in latest else "not_screened"
            out.append({"named": named["title"], "paper_id": pid, "verdict": verdict})
        return out

    def coverage_report(self, s) -> CoverageReport:
        version = s["active_version"]
        latest = latest_decisions(s["decisions"], version)
        inc = {p for p, d in latest.items() if d["verdict"] == "include"}
        run_q = [q for q in s["queries"] if q["state"] == "run" and q.get("criteria_version") in (version, None)]
        seen = {"full": 0, "snippet": 0, "title": 0}
        for p in s["papers"].values():
            seen[p["seen_level"]] += 1
        cited = {}                                     # expected-paper check: included papers citing each id
        for seed, refs in s["chased"].items():
            if seed in inc:
                for r in set(refs):
                    cited[r] = cited.get(r, 0) + 1
        min_citers = self.budget["chase"]["expected_paper_min_citers"]
        freq = [{"paper_id": p, "cited_by_included": n,
                 "verdict": latest[p]["verdict"] if p in latest else "not_screened",
                 "criterion_id": latest[p].get("criterion_id") if p in latest else None}
                for p, n in sorted(cited.items()) if n >= min_citers and p not in inc]
        freq = [f for f in freq if f["verdict"] != "include"]
        citing = s.get("citing") or {}
        st = {"checked": [], "sweep_only": [], "flags": [], "unchecked": []}
        for p in sorted(inc):
            r = (s["status"].get(p) or {"result": "unchecked"})["result"]
            st["checked" if r == "no_notice_found" else "sweep_only" if r == "sweep_only"
               else "unchecked" if r == "unchecked" else "flags"].append(p)
        by_v, by_b = {}, {}
        for d in latest.values():
            by_v[d["verdict"]] = by_v.get(d["verdict"], 0) + 1
            if d.get("basis"):
                by_b[d["basis"]] = by_b.get(d["basis"], 0) + 1
        searched = {i for q in s["queries"] if q["state"] == "run" and q.get("result") for i in q["result"]["ids"]}
        return CoverageReport(
            queries=[{"id": q["id"], **{k: q["result"][k] for k in ("total_matches", "returned", "truncated")}}
                     for q in run_q],
            seen=seen, screening={"by_verdict": by_v, "by_basis": by_b},
            chase={"references_of": sorted(s["chased"]), "citations_of": sorted(citing),
                   "new_papers": sorted({r for refs in [*s["chased"].values(), *citing.values()] for r in refs}
                                        - searched)},
            frequently_cited_not_included=freq, status=st, expected_papers=self.expected_papers(s),
            left_undone=list(dict.fromkeys(s["notes"])))

    def coverage(self, s):
        report = self.coverage_report(s)
        self.L(s, "coverage_report", "code:coverage", report)
        return {"coverage": report.model_dump(mode="json")}

    # ---------- outline ----------
    def outline(self, s):
        version = s["active_version"]
        inc = included_ids(s["decisions"], version)
        if s["g2_round"] == 2 and s.get("outline_draft"):          # keep the round-1 outline and its edits
            outline = apply_outline_edits(s["outline_draft"], [], set(inc))
        else:
            def check(d):
                placed = [p for sec in d.sections for p in sec.papers] + d.not_discussed
                bad = sorted(set(placed) - set(inc))
                dup = sorted({p for p in placed if placed.count(p) > 1})
                return ([f"papers not in the approved set: {bad}"] if bad else []) + (
                    [f"papers placed twice: {dup}"] if dup else [])
            papers = [{"id": p, "title": s["papers"][p]["title"], "year": s["papers"][p].get("year"),
                       "snippet": s["papers"][p]["seen_text"].get("snippet")} for p in inc]
            if inc:
                draft = self.ask(s, "outline", {"papers": papers}, OutlineDraft, check=check,
                                 fallback=lambda: OutlineDraft(sections=[{"section_id": "S1", "title": "Included studies",
                                                                          "papers": inc}]))
                draft = draft.model_dump(mode="json")
            else:
                draft = {"sections": [], "not_discussed": []}
            outline = apply_outline_edits({"version": len(s["outlines"]) + 1, "paper_set_version": len(s["paper_sets"]) + 1,
                                           "sections": draft["sections"], "not_discussed": draft["not_discussed"],
                                           "source": "agent", "approved_by": None}, [], set(inc))
        self.L(s, "outline", "node:outline", OutlineVersion(**outline))
        return {"outline_draft": outline}

    # ---------- G2 ----------
    def gate_paper_set(self, s):
        crit, version = self.active(s), s["active_version"]
        outline = s["outline_draft"]
        gate = paper_set_gate(s["turn"], s["g2_round"], version, crit, s["papers"], s["decisions"], s["status"],
                              outline, s["coverage"], self.tools.state(), s["queries"], s["chased"], self.scope_now(),
                              citing=s.get("citing") or {})
        resp, problem = self._gate_response(s, gate, s["g2_round"])
        self._log_gate(s, gate, resp, problem)
        edits = [e.model_dump(mode="json") for e in resp.edits]
        decisions, queries, notes = list(s["decisions"]), list(s["queries"]), list(s["notes"])
        latest = latest_decisions(decisions, version)
        for e in edits:
            if e["op"] == "move":
                old, v = latest[e["target"]], e["value"]
                self.add_decision(s, decisions, "code:gate", paper_id=e["target"], criteria_version=version, actor="user",
                                  verdict=v["to"], criterion_id=v.get("criterion_id"), category_id=old.get("category_id"),
                                  rationale="Moved by the researcher at the paper-set gate.", supersedes=old["id"])
        # set_scope edits are in the logged gate response; the shared rule reads them from the log.
        decisions = self.apply_scope(s, decisions, crit, notes)
        scope = self.scope_now()
        inc = included_ids(decisions, version)
        outline = apply_outline_edits(outline, [e for e in edits if e["op"] in OUTLINE_OPS or e["op"] == "move"], set(inc))
        if any(e["op"] in OUTLINE_OPS or e["op"] == "move" for e in edits):
            outline["source"] = "gate"
        gates = s["gates_this_turn"] + (1 if s["g2_round"] == 1 else 0)
        expected = [e for e in edits if e["op"] == "expect_paper"]
        # A named paper is matched against the papers already seen (coverage.expected_papers); no search is run.
        named = list(s.get("expected_named") or [])
        for e in expected:
            value = {"title": e["value"]["title"], "author": e["value"].get("author")}
            if norm(value["title"]) not in {norm(x["title"]) for x in named}:
                named.append(value)
        if expected and s["g2_round"] < MAX_ROUNDS:                # an expected paper named: round 2 shows the match
            return {"decisions": decisions, "scope": scope, "queries": queries, "outline_draft": outline,
                    "expected_named": named, "g2_round": s["g2_round"] + 1, "gates_this_turn": gates,
                    "g2_next": "coverage"}
        coverage = s["coverage"]
        if expected:
            report = self.coverage_report({**s, "decisions": decisions, "expected_named": named})
            self.L(s, "coverage_report", "code:gate", report)
            coverage = report.model_dump(mode="json")
            now = {norm(e["value"]["title"]) for e in expected}
            notes.append("Papers named at the last paper-set round (matched, not shown again): " + "; ".join(
                f"\"{x['named']}\": " + (f"{x['paper_id']} ({x['verdict']})" if x["paper_id"]
                                         else "not found among the papers seen")
                for x in coverage["expected_papers"] if norm(x["named"]) in now))
            self._auto_after_rounds(s, gate.gate_id)
        latest = latest_decisions(decisions, version)
        ps = PaperSetVersion(version=len(s["paper_sets"]) + 1, criteria_version=version, included=inc,
                             unsure=[p for p, d in latest.items() if d["verdict"] == "unsure"],
                             excluded_count=sum(d["verdict"] == "exclude" for d in latest.values()),
                             approved_by=gate.gate_id)
        self.L(s, "paper_set", "code:gate", ps)
        outline = {**outline, "paper_set_version": ps.version, "approved_by": gate.gate_id}
        self.L(s, "outline", "code:gate", OutlineVersion(**outline))
        return {"decisions": decisions, "scope": scope, "queries": queries, "notes": notes, "gates_this_turn": gates,
                "paper_sets": s["paper_sets"] + [ps.model_dump(mode="json")], "outlines": s["outlines"] + [outline],
                "outline_draft": None, "expected_named": named, "coverage": coverage,
                "g2_next": "revise_outline" if "revise_text" in s["intents"] else "draft"}

    # ---------- draft ----------
    def _evidence(self, paper: dict) -> list[dict]:
        passages = paper["seen_text"].get("passages") or []
        if passages:
            return [{"pid": p["pid"], "text": p["text"]} for p in passages]
        snip = paper["seen_text"].get("snippet")
        return [{"pid": "snippet", "text": snip}] if snip else []

    @staticmethod
    def seen_text(paper: dict | None) -> dict[str, str]:
        """The paper's seen text by evidence id: its passages, and its search snippet as 'snippet'."""
        if not paper:
            return {}
        out = {p["pid"]: p["text"] for p in paper["seen_text"].get("passages") or []}
        if paper["seen_text"].get("snippet"):
            out["snippet"] = paper["seen_text"]["snippet"]
        return out

    def claim_problems(self, c: Claim, approved: set[str], papers: dict) -> list[str]:
        """Draft checks the Claim contract doesn't make (it already requires inline [id] citations to match
        cited_ids, linked evidence for every cited paper, and each passage to belong to its paper): cited ids
        must be in the approved set, and every evidence id must be that paper's seen text."""
        errs = []
        outside = sorted(set(c.cited_ids) - approved)
        if outside:
            errs.append(f"{c.id}: cites papers outside the approved set: {outside}")
        for ev in c.evidence:
            if ev.pid not in self.seen_text(papers.get(ev.paper_id)):
                errs.append(f"{c.id}: evidence {ev.pid} isn't seen text of {ev.paper_id}")
        return errs

    def with_linked_text(self, c: dict, papers: dict) -> dict:
        """The claim with each evidence item's text filled from the paper's seen text (code, not the model)."""
        return {**c, "evidence": [{**e, "text": self.seen_text(papers.get(e["paper_id"])).get(e["pid"])}
                                  for e in c["evidence"]]}

    def _reply_items(self, s, node, messages, schema, item_model):
        """One call whose reply holds a list "claims": (valid items, reply text, {item id or "*": problem}). A
        reply that fails the schema is read as plain JSON and each item validated on its own, so the valid ones
        are kept (as the screeners' verdicts are)."""
        parsed, text, errors = self._complete(s, node, messages, schema)
        if parsed is not None and not errors:
            return list(parsed.claims), text, {}
        try:
            raw = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip()))
            items = raw["claims"] if isinstance(raw, dict) and isinstance(raw.get("claims"), list) else None
        except (ValueError, TypeError):
            items = None
        if items is None:
            return [], text, {"*": errors[0] if errors else "the reply isn't valid JSON"}
        out, errs = [], {}
        for d in items:
            if not isinstance(d, dict):
                continue
            try:
                out.append(item_model.model_validate(d))
            except ValidationError as e:
                errs[str(d.get("id"))] = f"{d.get('id')}: {e.errors()[0]['msg']}"
        return out, text, errs

    def draft(self, s):
        """Each section from its papers' seen text. Claim by claim: a claim that fails the contract or the code
        checks (claim_problems) is rejected; the valid ones are kept and only the rejected ones are asked for
        again, once. A section with no valid claim after that gets the minimal fallback."""
        if not s["paper_sets"] or not s["outlines"]:
            return {"claims_draft": []}
        outline, approved = s["outlines"][-1], set(s["paper_sets"][-1]["included"])
        claims = []
        for sec in outline["sections"]:
            ids = [p for p in sec["papers"] if p in approved]
            if not ids:
                continue
            sid = sec["section_id"]
            papers = [{"id": p, "title": s["papers"][p]["title"], "year": s["papers"][p].get("year"),
                       "evidence": [e for e in self._evidence(s["papers"][p]) if e["pid"] != "snippet"],
                       "snippet": s["papers"][p]["seen_text"].get("snippet")} for p in ids]
            messages = self.first_message({"section_id": sid, "title": sec["title"], "papers": papers})
            good: dict[str, dict] = {}
            rejected: dict[str, str] = {}
            for attempt in (1, 2):
                items, text, errs = self._reply_items(s, "draft", messages, ClaimCheckOutput, SectionClaim)
                for it in items:
                    if it.section_id not in (None, sid) or not it.id.startswith(f"{sid}-"):
                        errs[it.id] = f"{it.id}: not a claim id of section {sid}"
                        continue
                    if it.id in good:
                        errs[it.id] = f"{it.id}: duplicate claim id"
                        continue
                    try:
                        c = Claim.model_validate({**it.model_dump(), "section_id": sid, "check": None,
                                                  "outcome": None, "revision": 0, "note": None})
                    except ValidationError as e:
                        errs[it.id] = f"{it.id}: {e.errors()[0]['msg']}"
                        continue
                    problems = self.claim_problems(c, approved, s["papers"])
                    if problems:
                        errs[it.id] = "; ".join(problems)
                    else:
                        good[it.id] = self.with_linked_text(c.model_dump(mode="json"), s["papers"])
                if attempt == 1:
                    rejected = {k: e for k, e in errs.items() if k not in good}
                else:   # what's still missing: the retry's own rejects, and first-try claims of this section it
                    # didn't send (a first-try id outside the section's format, such as "c1", can't be missing)
                    rejected = {k: e for k, e in {**rejected, **errs}.items() if k not in good
                                and (k in errs or re.fullmatch(rf"{sid}-c\d+", k))}
                if not rejected:
                    break
                if attempt == 1:
                    messages = messages + [
                        {"role": "assistant", "content": text or "(no valid output)"},
                        {"role": "user", "content": "These claims aren't valid: " + "; ".join(list(rejected.values())[:8])
                         + f". Reply with section_id {sid} and only corrected versions of these claims (or none); "
                         "the valid claims are kept."}]
            if rejected:
                self.fallback_logged(s, "draft", [f"{sid}: rejected: " + e for e in rejected.values()])
            if not good:
                for k, p in enumerate(ids, 1):
                    ev = self._evidence(s["papers"][p])
                    good[f"{sid}-c{k}"] = self.with_linked_text(Claim(
                        id=f"{sid}-c{k}", section_id=sid,
                        sentence=f"{plain(s['papers'][p]['title'])} ({s['papers'][p].get('year')}) [{p}].",
                        cited_ids=[p], evidence=[{"paper_id": p, "pid": ev[0]["pid"] if ev else "snippet"}],
                    ).model_dump(mode="json"), s["papers"])
            claims += sorted(good.values(), key=lambda c: int(c["id"].split("-c")[1]))
        return {"claims_draft": claims}

    # ---------- claim_check ----------
    def claim_check(self, s):
        """§4.4: batches of at most 10 claims. Each claim is shown with its linked text, its cited papers' seen
        text (for a rewrite) and the confusable neighbours of each cited paper (code: _neighbours). The reply is
        validated claim by claim; valid checks are kept and only claims without one are asked again, once. A
        claim still unchecked is kept as drafted and counted as unchecked. Outcomes: supported or not_a_claim are
        kept; misattributed or unsupported are rewritten (one round, the same code checks as a draft) or
        removed."""
        drafted = s.get("claims_draft") or []
        counts = {"drafted": len(drafted), "checked": 0, "kept": 0, "rewritten": 0, "removed": 0, "unchecked": 0}
        if not drafted or not s["paper_sets"]:
            return {"claims": drafted, "claim_counts": counts}
        approved = set(s["paper_sets"][-1]["included"])
        similar = self._similar_index(s, approved)
        neighbours: dict[str, list[dict]] = {}
        final = []
        batches, by_sec = [], {}
        for c in drafted:
            by_sec.setdefault(c["section_id"], []).append(c)
        for sid, claims in by_sec.items():
            for k in range(0, len(claims), CLAIM_BATCH):
                batches.append((sid, k // CLAIM_BATCH + 1, claims[k:k + CLAIM_BATCH]))
        for sid, n, batch in batches:
            cited = list(dict.fromkeys(p for c in batch for p in c["cited_ids"]))
            for p in cited:
                if p not in neighbours:
                    neighbours[p] = self._neighbours(s, p, approved, similar)
            checks = self._check_batch(s, f"t{s['turn']}-{sid}-{n}", batch, cited, neighbours)
            for c in batch:
                r = checks.get(c["id"])
                if r is None:
                    counts["unchecked"] += 1
                    claim = Claim.model_validate({**c, "check": None, "outcome": None,
                                                  "note": "unchecked: no valid check after one retry; kept as drafted"})
                    self.L(s, "claim", "node:claim_check", claim)
                    final.append(claim.model_dump(mode="json"))
                    continue
                counts["checked"] += 1
                shown = set(c["cited_ids"]) | {x["neighbour_id"] for p in c["cited_ids"] for x in neighbours[p]}
                check = ClaimCheckResult(verdict=r.check.verdict, correct_id=r.check.correct_id,
                                         compared_with=[x for x in dict.fromkeys(r.check.compared_with) if x in shown],
                                         rationale=r.check.rationale)
                base = {**c, "check": check.model_dump(mode="json")}
                if r.outcome == "kept":
                    claim = Claim.model_validate({**base, "outcome": "kept"})
                elif r.outcome == "rewritten":
                    claim, problem = self._rewritten(s, base, r, approved)
                    if claim is None:
                        claim = Claim.model_validate({**base, "outcome": "removed",
                                                      "note": words(f"rewrite rejected: {problem}", 60)})
                else:
                    claim = Claim.model_validate({**base, "outcome": "removed"})
                counts[claim.outcome] += 1
                self.L(s, "claim", "node:claim_check", claim)
                if claim.outcome != "removed":
                    final.append(claim.model_dump(mode="json"))
        return {"claims": final, "claim_counts": counts}

    def _rewritten(self, s, base: dict, r: CheckedClaim, approved: set[str]):
        """The checker's rewrite as a claim (revision 1, outcome rewritten), or (None, problem). It must pass the
        same checks as a drafted claim, and cite only papers the original claim cited (a misattributed claim is
        rewritten with the cited paper's own finding, an unsupported one from its evidence)."""
        rw = r.rewrite
        try:
            claim = Claim.model_validate({**base, "sentence": rw.sentence, "cited_ids": rw.cited_ids,
                                          "evidence": [e.model_dump(mode="json") for e in rw.evidence],
                                          "revision": 1, "outcome": "rewritten",
                                          "note": words(f"rewritten from: {base['sentence']}", 60)})
        except ValidationError as e:
            return None, e.errors()[0]["msg"]
        problems = self.claim_problems(claim, approved, s["papers"])
        extra = sorted(set(claim.cited_ids) - set(base["cited_ids"]))
        if extra:
            problems.append(f"cites papers the original claim didn't: {extra}")
        if problems:
            return None, "; ".join(problems)
        return Claim.model_validate(self.with_linked_text(claim.model_dump(mode="json"), s["papers"])), None

    def _check_batch(self, s, batch_id, batch, cited, neighbours) -> dict[str, CheckedClaim]:
        """One claim-check batch: {claim id: valid check}. Paper by paper like the screeners: the valid checks
        are kept, and one retry asks only for the claims without one."""
        papers = s["papers"]
        data = {"batch_id": batch_id,
                "claims": [{"id": c["id"], "sentence": c["sentence"], "cited_ids": c["cited_ids"],
                            "linked": [{"paper_id": e["paper_id"], "pid": e["pid"],
                                        "text": self.seen_text(papers.get(e["paper_id"])).get(e["pid"])}
                                       for e in c["evidence"]]} for c in batch],
                "papers": {p: {"title": papers[p]["title"], "text": [{"pid": k, "text": v} for k, v in
                                                                    self.seen_text(papers[p]).items()]}
                           for p in cited},
                "neighbours": [x for p in cited for x in neighbours[p]]}
        by_id = {c["id"]: c for c in batch}

        def problems(it: CheckedClaim) -> str | None:
            c = by_id[it.id]
            v, cid = it.check.verdict, it.check.correct_id
            near = {x["neighbour_id"] for p in c["cited_ids"] for x in neighbours[p]}
            if v == "misattributed" and cid is None:
                return f"{it.id}: a misattributed claim needs correct_id"
            if v != "misattributed" and cid is not None:
                return f"{it.id}: correct_id is set only for a misattributed claim"
            if v == "misattributed" and cid in c["cited_ids"]:
                return f"{it.id}: correct_id {cid} is already cited by this claim"
            if v == "misattributed" and cid not in near:
                return (f"{it.id}: correct_id {cid} isn't a neighbour shown for this claim "
                        f"({', '.join(sorted(near)) or 'none'})")
            if v in ("supported", "not_a_claim") and it.outcome != "kept":
                return f"{it.id}: a {v} claim's outcome is kept"
            if v in ("unsupported", "misattributed") and it.outcome == "kept":
                return f"{it.id}: a {v} claim is rewritten or removed, never kept"
            if it.outcome == "rewritten" and it.rewrite is None:
                return f"{it.id}: outcome rewritten needs the rewrite"
            return None

        messages, good, want, last = self.first_message(data), {}, [c["id"] for c in batch], {}
        for attempt in (1, 2):
            items, text, errs = self._reply_items(s, "claim_check", messages, ClaimCheckReply, CheckedClaim)
            for it in items:
                if it.id not in want or it.id in good:
                    continue
                problem = problems(it)
                if problem:
                    errs[it.id] = problem
                else:
                    good[it.id] = it
                    errs.pop(it.id, None)
            want = [i for i in want if i not in good]
            last = {i: errs.get(i, f"{i}: no check") for i in want}
            if not want:
                return good
            if attempt == 1:
                star = [errs["*"]] if "*" in errs else []
                messages = messages + [
                    {"role": "assistant", "content": text or "(no valid output)"},
                    {"role": "user", "content": "These claims have no valid check: " + "; ".join(
                        (star + list(last.values()))[:10]) + ". Reply again with checks for only these claims: "
                     + ", ".join(want) + "."}]
        self.fallback_logged(s, "claim_check", [f"{batch_id}: " + e for e in last.values()])
        return good

    def _similar_index(self, s, approved: set[str]) -> BM25:
        """BM25 over the approved papers' title and abstract (or snippet when no abstract was seen)."""
        def text(p):
            seen = s["papers"][p]["seen_text"]
            return f"{s['papers'][p]['title']} {seen.get('abstract') or seen.get('snippet') or ''}"
        return BM25({p: text(p) for p in approved if p in s["papers"]})

    def _neighbours(self, s, pid, approved: set[str], similar: BM25) -> list[dict]:
        """Confusable neighbours of a cited paper, by code (§4.4), never from case files: papers with the same
        first author (from the records seen), the 2 most similar papers in the approved set (BM25 over title and
        abstract or snippet), and preprint-journal pairs from the status check in either direction, including
        excluded versions and pairs whose authors weren't compared yet. Each comes with its seen text."""
        papers = s["papers"]
        me = papers[pid]
        why: dict[str, list[str]] = {}
        key = first_author_key(me.get("authors"))
        if key:
            same = [o for o in sorted(papers) if o != pid and first_author_key(papers[o].get("authors")) == key]
            for o in same[:SAME_AUTHOR_NEIGHBOURS]:
                why.setdefault(o, []).append("same first author")
        seen = me["seen_text"]
        query = f"{me['title']} {seen.get('abstract') or seen.get('snippet') or ''}"
        ranked = [p for _, p in similar.rank(query) if p != pid][:SIMILAR_NEIGHBOURS] if pid in approved else []
        for o in ranked:
            why.setdefault(o, []).append("similar title and abstract in the approved set")
        pairs = [(p, st["evidence_id"]) for p, st in s["status"].items()
                 if st.get("result") == "superseded" and st.get("evidence_id")]
        pairs += [(p, j) for p, j in (s.get("preprint_pending") or {}).items()]
        for pre, journal in pairs:
            if pid == journal and pre != pid:
                why.setdefault(pre, []).append("preprint version of this paper")
            elif pid == pre and journal != pid:
                why.setdefault(journal, []).append("journal version of this preprint")
        out = []
        for o, reasons in why.items():
            if o not in papers:
                continue
            text = [{"pid": k, "text": v} for k, v in self.seen_text(papers[o]).items()][:NEIGHBOUR_PASSAGES]
            out.append({"paper_id": pid, "neighbour_id": o, "why": "; ".join(reasons), "title": papers[o]["title"],
                        "neighbour_text": text})
        return out

    # ---------- answer_from_log ----------
    def _decision_fact(self, pid: str, d: dict, texts: dict, version: int) -> str:
        """One logged decision as a fact: verdict, criterion, who decided, and the quote with its basis (or the
        rationale when there is no quote, as for a scope exclusion or a move by the researcher)."""
        crit_txt = f" under {d['criterion_id']} ({texts.get(d['criterion_id'], '')})" if d.get("criterion_id") else ""
        basis = (f"based on the {BASIS_NAME[d['basis']]}: \"{d['quote']}\"" if d.get("quote") and d.get("basis")
                 else f"because: {d.get('rationale') or d.get('reason') or 'no reason logged'}")
        return f"decision under v{version}: {d['verdict']}{crit_txt} by {d['actor']}, {basis}"

    def answer_from_log(self, s):
        """why_not and list_decisions, answered from the log's own entries (§4.6: why, dropped, exclusions, seen);
        state is used only to match a named title to a paper id. A paper never seen is looked up now: a title
        search and its full record, both from the reserve, then screened under the active criteria."""
        version, facts, notes = s["active_version"], [], list(s["notes"])
        papers, decisions = dict(s["papers"]), list(s["decisions"])
        crit = self.active(s)
        texts = {c["id"]: c["text"] for c in (crit or {}).get("criteria", [])}
        titles = {p: v["title"] for p, v in papers.items()}
        if "why_not" in s["intents"]:
            for ref in s["paper_refs"]:
                pid = ref if ref in papers else title_match(ref, titles)
                if pid is None or not self.log.seen(pid)["seen"]:
                    facts.append(self._never_seen(s, ref, papers, decisions, crit, texts))
                    continue
                w = self.log.why(pid)
                d = (w["latest"].get(version) or {}) if version else {}
                how = ", ".join(w["found_by"]) or "an earlier step"
                if not d:
                    facts.append(f"[{pid}] was found ({how}) but not screened under v{version}.")
                    continue
                facts.append(f"[{pid}] {papers[pid]['title']}: found by {how}; {self._decision_fact(pid, d, texts, version)}.")
        dropped_ids, unsure_ids = [], []
        if "list_decisions" in s["intents"] and version:
            diff = self.log.paper_set_diff()            # the same diff the reply shows after a criteria change
            if diff:
                parts = self.diff_parts(s, diff)
                dropped_ids = [x["paper_id"] for x in diff["dropped"]]
                unsure_ids = [x["paper_id"] for x in diff["unsure"]]
                facts.append(f"Between the paper set approved under criteria v{diff['from_criteria']} and the one "
                             f"approved under v{diff['to_criteria']}: {len(diff['kept'])} kept, "
                             f"{len(diff['dropped'])} dropped, {len(diff['added'])} added, {len(diff['unsure'])} "
                             "still to decide (not dropped).")
                facts += [f"Dropped: {line}." for line in parts["dropped"]]
                facts += [f"Added: {line}." for line in parts["added"]]
                facts += [f"Left the set, not dropped: {line}." for line in parts["unsure"]]
            else:                                       # no earlier set to compare with: the exclusions so far
                by_crit: dict = {}
                for d in self.log.exclusions(version):
                    by_crit.setdefault(d.get("criterion_id"), []).append(d["paper_id"])
                for cid, ids in sorted(by_crit.items(), key=lambda kv: str(kv[0])):
                    facts.append(f"Excluded under {cid} ({texts.get(cid, '')}): {len(ids)} paper(s): "
                                 + ", ".join(f"[{p}]" for p in ids[:10]) + (" and more" if len(ids) > 10 else "") + ".")
        # A why-not check that finds X eligible (included now, not in the approved set) proposes adding it.
        candidate = None
        if "why_not" in s["intents"] and version and s["paper_sets"]:
            latest = latest_decisions(decisions, version)
            in_set = set(s["paper_sets"][-1]["included"])
            for ref in s["paper_refs"]:
                pid = ref if ref in papers else title_match(ref, {p: v["title"] for p, v in papers.items()})
                if pid and (latest.get(pid) or {}).get("verdict") == "include" and pid not in in_set:
                    candidate = pid
                    break
        if candidate and not self.can_open_add_gate(s):
            facts.append(f"[{candidate}] meets the criteria but isn't in the approved set; this turn has no gate left "
                         f"to ask, so tell me in your next message if you want it added.")
            candidate = None
        facts = facts or ["There is no logged decision to report yet."]
        named = set(re.findall(r"\[([^\]\s]+)\]", " ".join(facts)))
        unseen = [f for f in facts if f.startswith(("I hadn't seen", "I haven't seen"))]

        def check(out):
            stray = {x for x in re.findall(r"\b[A-Z]\d{2,}\b", out.text) if not OWN_ID_RE.fullmatch(x)} \
                - named - set(papers)
            errs = (["empty answer"] if not out.text.strip() else []) + (
                [f"names papers with no log entry: {sorted(stray)}"] if stray else [])
            if unseen and not NOT_SEEN_RE.search(out.text):     # the process must be told as it happened
                errs.append("a fact says a paper hadn't been seen before this turn; the answer must say so")
            return errs + left_set_errors(out.text, dropped_ids, unsure_ids, titles)   # every paper that left the set
        sep = "\n" if dropped_ids or unsure_ids else " "         # the code-made answer: one fact per line for a diff
        out = self.ask(s, "answer_from_log", {"question": s["user_message"], "facts": facts}, AnswerText,
                       check=check, fallback=lambda: AnswerText(text=sep.join(facts)))
        return {"answer": out.text, "answered": True, "papers": papers, "decisions": decisions, "notes": notes,
                "add_candidate": candidate}

    def can_open_add_gate(self, s) -> bool:
        """The one-item gate opens only within the gate limit (2 per turn) and when this turn had no paper-set gate
        (both would take the id gpaper_set-t<turn>-r1)."""
        g2_now = any(str(ps.get("approved_by", "")).startswith(f"gpaper_set-t{s['turn']}-") for ps in s["paper_sets"])
        return s["gates_this_turn"] < MAX_GATES_PER_TURN and not g2_now

    # ---------- the one-item G2: "Add X to the set?" ----------
    def gate_add_paper(self, s):
        """Approve adds X to a new paper-set version, in "Other included studies" or the section the researcher
        assigns, with a new outline version (source gate). A move to exclude leaves it out, as a user decision.
        Nothing above the interrupt has side effects (the node re-runs on resume)."""
        pid, version = s["add_candidate"], s["active_version"]
        decisions, notes = list(s["decisions"]), list(s["notes"])
        latest = latest_decisions(decisions, version)
        outline, ps_old = s["outlines"][-1], s["paper_sets"][-1]
        gate = add_paper_gate(s["turn"], version, s["papers"][pid], latest[pid], s["status"].get(pid), outline,
                              s["coverage"], self.tools.state(), found_by(pid, s["queries"], s["chased"],
                                                                         s.get("citing") or {}))
        resp, problem = self._gate_response(s, gate, 1)
        self._log_gate(s, gate, resp, problem)
        edits = [e.model_dump(mode="json") for e in resp.edits]
        out = {"gates_this_turn": s["gates_this_turn"] + 1, "add_candidate": None}
        moved = next((e for e in edits if e["op"] == "move" and e["target"] == pid), None)
        if moved and moved["value"]["to"] != "include":
            self.add_decision(s, decisions, "code:gate", paper_id=pid, criteria_version=version, actor="user",
                              verdict=moved["value"]["to"], criterion_id=moved["value"].get("criterion_id"),
                              category_id=latest[pid].get("category_id"), supersedes=latest[pid]["id"],
                              rationale="Left out by the researcher at the add-paper gate.")
            return {**out, "decisions": decisions,
                    "answer": (s.get("answer") or "") + f"\n\nAs you chose, [{pid}] stays out of the set."}
        assign = next((e for e in edits if e["op"] == "assign_section" and e["target"] == pid), None)
        home = assign["value"]["section_id"] if assign else next(
            i.section_id for i in gate.sections() if pid in i.papers)
        inc = list(ps_old["included"]) + [pid]
        new = apply_outline_edits(outline, [{"op": "assign_section", "target": pid, "value": {"section_id": home}}],
                                  set(inc))
        latest = latest_decisions(decisions, version)
        ps = PaperSetVersion(version=len(s["paper_sets"]) + 1, criteria_version=version, included=inc,
                             unsure=[p for p, d in latest.items() if d["verdict"] == "unsure"],
                             excluded_count=sum(d["verdict"] == "exclude" for d in latest.values()),
                             approved_by=gate.gate_id)
        self.L(s, "paper_set", "code:gate", ps)
        ov = {**new, "version": len(s["outlines"]) + 1, "paper_set_version": ps.version, "source": "gate",
              "approved_by": gate.gate_id}
        self.L(s, "outline", "code:gate", OutlineVersion(**ov))
        where = next((x["title"] for x in new["sections"] if pid in x["papers"]), "not discussed")
        return {**out, "paper_sets": s["paper_sets"] + [ps.model_dump(mode="json")],
                "outlines": s["outlines"] + [OutlineVersion(**ov).model_dump(mode="json")],
                "answer": (s.get("answer") or "") + f"\n\nAdded [{pid}] to the approved set ({where}); the report "
                                                    "includes it when it is next drafted."}

    def _never_seen(self, s, ref, papers, decisions, crit, texts) -> str:
        """A paper the agent never saw: say so, find it with a title search and open its full record (both from the
        reserve), and screen it now under the active criteria. The decision is reported from the log."""
        try:
            res = self.tools.search_papers(ref, None, 5, actor="code:answer", use_reserve=True)
        except BudgetExhausted:
            return f"I haven't seen \"{ref}\", and the tool budget for this turn is used up, so I couldn't search."
        pid = title_match(ref, {r["id"]: r["title"] for r in res["results"]})
        if pid is None:
            return f"I haven't seen \"{ref}\", and a title search for it now found no matching paper."
        hit = next(r for r in res["results"] if r["id"] == pid)
        self.upsert(papers, pid, "snippet", hit.get("title"), hit.get("year"), hit.get("venue"), hit.get("snippet") or "")
        opened = True
        try:
            rec = self.tools.get_paper(pid, actor="code:answer", use_reserve=True)
            self.upsert(papers, pid, "full", rec.get("title"), rec.get("year"), rec.get("venue"), record=rec)
        except BudgetExhausted:
            opened = False
        if crit is None:
            return f"I hadn't seen \"{ref}\"; a title search now found [{pid}] {hit.get('title')}."
        self._screen_ids({**s, "papers": papers}, [pid], crit, decisions, papers, batch_prefix=80)
        self.apply_scope(s, decisions, crit)
        d = self.log.why(pid)["latest"].get(crit["version"]) or {}
        return (f"I hadn't seen \"{ref}\" before. A title search now found [{pid}] {hit.get('title')}; "
                + ("I opened its full record and " if opened else "the budget left no call for its full record, so I ")
                + f"screened it now: {self._decision_fact(pid, d, texts, crit['version'])}.")

    # ---------- revise_outline (a chat request that changes the structure) ----------
    def revise_outline(self, s):
        """A chat request that changes the report's structure becomes a new outline version with source chat,
        approved by the message's log seq, with no gate (§2.6). Drafting then follows it. A request that doesn't
        change the structure leaves the outline as it is."""
        if not s["outlines"] or not s["paper_sets"]:
            return {}
        current, approved = s["outlines"][-1], s["paper_sets"][-1]["included"]

        def check(d):
            placed = [p for sec in d.sections for p in sec.papers] + d.not_discussed
            bad = sorted(set(placed) - set(approved))
            dup = sorted({p for p in placed if placed.count(p) > 1})
            return ([f"papers not in the approved set: {bad}"] if bad else []) + (
                [f"papers placed twice: {dup}"] if dup else [])
        draft = self.ask(s, "revise_outline", {
            "message": s["user_message"],
            "outline": {"sections": [{k: x[k] for k in ("section_id", "title", "papers")} for x in current["sections"]],
                        "not_discussed": current["not_discussed"]},
            "papers": [{"id": p, "title": s["papers"][p]["title"], "year": s["papers"][p].get("year")} for p in approved]},
            OutlineDraft, check=check,
            fallback=lambda: OutlineDraft(sections=[{k: x[k] for k in ("section_id", "title", "papers")}
                                                    for x in current["sections"]],
                                          not_discussed=current["not_discussed"]))
        d = draft.model_dump(mode="json")
        new = apply_outline_edits({**current, "sections": d["sections"], "not_discussed": d["not_discussed"]}, [],
                                  set(approved))

        def shape(o):
            return ([(x["title"], x["papers"]) for x in o["sections"]], sorted(o["not_discussed"]))
        if shape(new) == shape(current):
            return {}
        ov = {**new, "version": len(s["outlines"]) + 1, "paper_set_version": current["paper_set_version"],
              "source": "chat", "approved_by": s["user_seq"]}
        self.L(s, "outline", "node:revise_outline", OutlineVersion(**ov))
        return {"outlines": s["outlines"] + [OutlineVersion(**ov).model_dump(mode="json")]}

    # ---------- respond ----------
    def _report(self, s) -> str:
        if not s["outlines"] or not s["claims"]:
            return "No papers were approved for the review this turn, so there is no report yet."
        claims = {}
        for c in s["claims"]:
            claims.setdefault(c["section_id"], []).append(c["sentence"])
        parts = []
        for sec in s["outlines"][-1]["sections"]:
            if claims.get(sec["section_id"]):
                parts.append(f"## {sec['title']}\n" + " ".join(claims[sec["section_id"]]))
        cov = s.get("coverage") or {}
        if cov:
            parts.append(self.methods_appendix(s, cov))
        return "\n\n".join(parts)

    def methods_appendix(self, s, cov: dict) -> str:
        """§4.4's "Methods and coverage": the queries (and which were truncated), counts (papers seen, screening
        verdicts, the paper set), status coverage, unchecked items (status and claims), frequently cited papers
        that weren't included, and the claim checker's counts."""
        q = cov.get("queries", [])
        st = cov.get("status", {})
        searches = ", ".join("{} ({} of {})".format(x["id"], x["returned"], x["total_matches"]) for x in q)
        truncated = [x["id"] for x in q if x["truncated"]]

        def ids(key):
            return ": " + ", ".join(f"[{p}]" for p in st[key]) if st.get(key) else ""
        lines = ["- Searches: " + (searches or "none")
                 + (f"; truncated (more matches than returned): {', '.join(truncated)}." if truncated
                    else "; none truncated.")]
        seen = cov["seen"]
        lines.append(f"- Papers seen: {seen['full']} full records, {seen['snippet']} snippets, {seen['title']} "
                     "titles only.")
        by_v = (cov.get("screening") or {}).get("by_verdict") or {}
        if by_v:
            lines.append(f"- Screening (criteria v{s.get('active_version')}): " + ", ".join(
                f"{by_v.get(v, 0)} {name}" for v, name in (("include", "included"), ("exclude", "excluded"),
                                                            ("unsure", "unsure"))) + ".")
        if s["paper_sets"]:
            ps = s["paper_sets"][-1]
            lines.append(f"- Paper set v{ps['version']}: {len(ps['included'])} included, {len(ps['unsure'])} left "
                         f"unsure, {ps['excluded_count']} excluded.")
        lines.append(f"- Status: {len(st.get('checked', []))} checked one by one; {len(st.get('sweep_only', []))} "
                     f"covered only by the notice sweep{ids('sweep_only')}; {len(st.get('unchecked', []))} "
                     f"unchecked{ids('unchecked')}; {len(st.get('flags', []))} flagged{ids('flags')}.")
        n = s.get("claim_counts")
        if n:
            lines.append(f"- Claim checks: {n['drafted']} claims drafted; {n['checked']} checked against their "
                         f"linked text and confusable neighbours ({n['kept']} kept, {n['rewritten']} rewritten, "
                         f"{n['removed']} removed); {n['unchecked']} unchecked (kept as drafted, not verified).")
        freq = cov.get("frequently_cited_not_included") or []
        lines.append("- Frequently cited by included papers but not included: " + (", ".join(
            f"[{f['paper_id']}] ({f['cited_by_included']} citing, {f['verdict'].replace('_', ' ')})" for f in freq)
            if freq else "none") + ".")
        return "## Methods and coverage\n" + "\n".join(lines)

    def template_reply(self, s, why: str = "") -> str:
        """The code reply when nothing else is available. Never empty."""
        version = s.get("active_version")
        latest = latest_decisions(s.get("decisions") or [], version)
        inc = [p for p, d in latest.items() if d["verdict"] == "include"]
        uns = [p for p, d in latest.items() if d["verdict"] == "unsure"]
        lines = [f"I couldn't finish this turn{': ' + why if why else ''}.",
                 f"Included so far: {', '.join(inc) or 'none'}.", f"Needs your call: {', '.join(uns) or 'none'}."]
        if s.get("notes"):
            lines.append("Not done: " + " ".join(s["notes"]))
        return " ".join(lines)

    def stopped_reply(self, s, gate) -> str:
        """The reply when the session ended while a gate was open. Never empty."""
        version = s.get("active_version")
        latest = latest_decisions(s.get("decisions") or [], version)
        inc = [p for p, d in latest.items() if d["verdict"] == "include"]
        uns = [p for p, d in latest.items() if d["verdict"] == "unsure"]
        where = (f"the {'plan' if gate.kind == 'plan' else 'paper set and outline'} card ({gate.gate_id}) was "
                 "waiting for your answer") if gate else "I was working on your request"
        return (f"The session ended while {where}, so I stopped there and nothing after it was done this turn. "
                f"Included so far: {', '.join(inc) or 'none'}. Needs your call: {', '.join(uns) or 'none'}.")

    def diff_parts(self, s, diff: dict) -> dict[str, list[str]]:
        """The paper-set diff (RunLog.paper_set_diff) as lines: kept, dropped, added and still-to-decide."""
        texts = {c["id"]: c["text"] for v in s["criteria"] for c in v["criteria"]}

        def title(p):
            return plain(s["papers"].get(p, {}).get("title", ""))
        dropped = []
        for x in diff["dropped"]:
            why = (f"based on the {BASIS_NAME[x['basis']]}: \"{x['quote']}\"" if x.get("quote") and x.get("basis")
                   else f"because: {x.get('rationale') or 'no reason logged'}")
            crit = f"excluded under {x['criterion_id']} ({texts.get(x['criterion_id'], '')})" if x.get("criterion_id") \
                else "excluded"
            dropped.append(f"[{x['paper_id']}] {title(x['paper_id'])}: {crit}, {why}")
        added = [f"[{x['paper_id']}] {title(x['paper_id'])}: found by {', '.join(x['found_by']) or 'an earlier step'}"
                 for x in diff["added"]]
        reason = {"budget": "the tool budget ran out before its full record was opened",
                  "needs_full_record": "it needs its full record before a verdict",
                  "not_screened": "not screened under the new criteria yet"}
        unsure = [f"[{x['paper_id']}] {title(x['paper_id'])}: still to decide, {reason[x['reason']]}"
                  for x in diff["unsure"]]
        return {"kept": [f"[{p}]" for p in diff["kept"]], "dropped": dropped, "added": added, "unsure": unsure}

    def diff_section(self, s) -> str:
        """After a criteria change: what changed between the last two approved paper sets, naming every dropped id
        (the judge scores the drop list from the chat)."""
        last = s["paper_sets"][-1] if s["paper_sets"] else None
        if s.get("route") != "criteria" or not last or not str(last.get("approved_by", "")).startswith(
                f"gpaper_set-t{s['turn']}-"):
            return ""
        diff = self.log.paper_set_diff()
        if not diff:
            return ""
        parts = self.diff_parts(s, diff)
        out = [f"## What changed in the paper set (criteria v{diff['from_criteria']} to v{diff['to_criteria']})",
               f"Kept ({len(parts['kept'])}): " + (", ".join(parts["kept"]) or "none") + "."]
        for key, head in (("dropped", "Dropped"), ("added", "Added"), ("unsure", "Still to decide (not dropped)")):
            out.append(f"{head} ({len(parts[key])})" + (":" if parts[key] else ": none."))
            out += [f"- {line}" for line in parts[key]]
        return "\n".join(out)

    def outside_scope(self, s) -> str:
        """The papers set aside because their category is out of scope, under their own heading with the category,
        so the chat shows them as excluded (the judge reads only chat messages, OD9)."""
        version = s.get("active_version")
        scope = self.log.scope()
        rows = []
        for pid, d in sorted(latest_decisions(s["decisions"], version).items()):
            info = scope.get(d.get("category_id") or "")
            if d["verdict"] == "exclude" and info and not info["in_scope"]:
                p = s["papers"].get(pid, {})
                rows.append(f"- [{pid}] {plain(p.get('title', ''))} ({p.get('year')}) · {d['category_id']} "
                            f"{plain(info['label'])}")
        if not rows:
            return ""
        return ("## Outside your scope (set aside, not included)\n"
                "These papers are in topic categories marked out of scope, so they are not part of the review:\n"
                + "\n".join(rows))

    def respond(self, s):
        route = s.get("route") or "other"
        report = route in MAIN_ROUTES
        answer = (s.get("answer") or "").strip()
        body = "\n\n".join(x for x in (
            self.diff_section(s) if report else "",
            self._report(s) if report else "",
            (f"## Your question\n{answer}" if report and answer else answer),
            self.outside_scope(s) if report else "") if x)
        notes = list(dict.fromkeys(s["notes"]))
        if s["budget_exhausted"]:
            notes.append(f"The tool budget for this turn ran out ({self.tools.used} of {self.tools.cap} calls); "
                         "the items above are what's left, and I can continue next turn.")
        summary = {"route": route, "included": len(s["paper_sets"][-1]["included"]) if s["paper_sets"] else 0,
                   "claims": len(s["claims"]), "not_done": notes}
        intro = self.ask(s, "respond", {"turn": s["turn"], "summary": json.dumps(summary)}, AnswerText,
                         fallback=lambda: AnswerText(text=""))
        parts = [intro.text.strip(), (body or "").strip()]
        if notes:
            parts.append("Not done this turn:\n" + "\n".join(f"- {n}" for n in notes))
        reply = "\n\n".join(p for p in parts if p)
        if not reply.strip():
            reply = self.template_reply(s, "the reply came back empty")
        self.L(s, "agent_message", "node:respond", Message(text=reply))
        self.L(s, "budget", "code:budget", BudgetEvent(**self.tools.state(), event="turn_end"))
        return {"reply": reply, "messages": s["messages"] + [{"role": "assistant", "content": reply}]}
