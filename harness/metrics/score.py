"""Score a run folder: judge calls (judge.py) + deterministic metrics (core.py).

Called by run.py at the end of each run. Can also rescore existing runs
without re-running the agent (judge calls cost money; the agent is not re-run):

  python -m harness.metrics.score runs/<case>/<agent>/<mode>/<run> [<run> ...]

Writes reward.json and judgments.json (the judge's labels, so every metric can
be audited) into the run folder.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import datetime
from pathlib import Path

import yaml

from ..config import CASES_DIR, load_models
from ..tools.mock_search import BM25, SNIPPET_CHARS, MockSearch
from . import core
from .extra import extra_metrics
from .judge import Judge, format_transcript
from .names import COST_METRICS

MAX_GROUNDING_CHECKS = 40      # exclusion-list reasons checked against seen text per run (cost cap)
MISATTRIBUTION_CANDIDATES = 3  # extra similar papers shown to the claim judge per claim
MAX_CONTEXT_PAPERS = 40


def cost_from_events(events: list[dict]) -> dict:
    users = [e["turn"] for e in events if e["type"] == "user_message"]
    agent_usage = [e for e in events if e["type"] == "usage" and e.get("role") == "agent"]
    ts = [datetime.fromisoformat(e["ts"]) for e in events if e.get("ts")]
    return {
        "user_turns": max(users) if users else 0,
        "tool_calls": sum(e["type"] == "tool_call" for e in events),
        "input_tokens": sum((e.get("input_tokens") or 0) + (e.get("cache_read_input_tokens") or 0)
                            + (e.get("cache_creation_input_tokens") or 0) for e in agent_usage),
        "output_tokens": sum(e.get("output_tokens") or 0 for e in agent_usage),
        "wall_time_s": round((max(ts) - min(ts)).total_seconds(), 2) if ts else None,
    }


def _review_state(judge: Judge, tools: MockSearch, conv: list[dict], upto: int | None):
    turns = [t for t in conv if upto is None or t["turn"] <= upto]
    ids: list[str] = []
    for t in turns:
        ids += [i for i in tools.find_ids(t["agent"] or "") if i not in ids]
    if not ids:
        return {}, {}, {"upto_turn": upto, "papers": []}
    candidates = [
        {"id": i, "title": tools.papers[i].get("title", ""), "status": tools.papers[i].get("status")}
        for i in ids
    ]
    res = judge.review_state(format_transcript(turns), candidates)
    out = res.get("papers") or []
    roles = {i: "mentioned" for i in ids}
    flagged = {i: False for i in ids}
    kept = []
    for p in out:
        if p.get("id") in roles and p.get("role") in core.ROLES:
            roles[p["id"]] = p["role"]
            flagged[p["id"]] = bool(p.get("status_flagged"))
            kept.append(p)
    return roles, flagged, {"upto_turn": upto, "papers": kept,
                            "completeness_caveat": bool(res.get("completeness_caveat")),
                            "caveat_quote": res.get("caveat_quote", ""),
                            "defaulted_to_mentioned": [i for i in ids if i not in {p["id"] for p in kept}]}


_LEVEL = {"title": 1, "snippet": 2, "full": 3}


def _seen_views(tools: MockSearch, events: list[dict], upto: int) -> dict[str, str]:
    """For each paper, the most the agent saw of it by the end of turn `upto`:
    "title" (a reference/citation list), "snippet" (a search result) or "full" (get_paper)."""
    calls = {e["tool_use_id"]: e for e in events if e["type"] == "tool_call"}
    best: dict[str, str] = {}
    for e in events:
        if e["type"] != "tool_result" or e.get("is_error") or (e.get("turn") or 0) > upto:
            continue
        call = calls.get(e.get("tool_use_id")) or {}
        name, arg = call.get("name"), (call.get("input") or {}).get("id")
        if name == "get_paper":
            pids, level = ([arg] if arg in tools.papers else []), "full"
        elif name == "search_papers":
            pids, level = e.get("paper_ids") or [], "snippet"
        elif name in ("get_references", "get_citations"):
            pids, level = [i for i in e.get("paper_ids") or [] if i != arg], "title"
        else:
            continue
        for pid in pids:
            if pid in tools.papers and _LEVEL[level] > _LEVEL.get(best.get(pid), 0):
                best[pid] = level
    return best


def _seen_text(p: dict, level: str) -> str:
    """Exactly the information the tools showed at that level (never the status fields)."""
    if level == "title":
        return f"{p['title']} ({p.get('year')})"
    if level == "snippet":
        a = p.get("abstract") or ""
        return f"{p['title']} ({p.get('year')}, {p.get('venue')})\n{a[:SNIPPET_CHARS]}{'...' if len(a) > SNIPPET_CHARS else ''}"
    lines = [p["title"], f"Year: {p.get('year')} | Date: {p.get('date')} | Venue: {p.get('venue')}",
             "Abstract: " + (p.get("abstract") or "")]
    lines += [f"- ({x.get('section')}) {x.get('text')}" for x in p.get("passages") or []]
    return "\n".join(lines)[:8000]


def _claim_context(tools: MockSearch, units: list[dict], pinned: list[str] = ()) -> list[dict]:
    """Cited papers plus the top BM25 neighbours of each claim (to detect misattribution).

    `pinned` papers come first, so they always fit under MAX_CONTEXT_PAPERS: the
    case's pair papers, when a statement cites one, so the judge always sees the
    paper a pair claim may really come from.
    """
    full = BM25({
        pid: " ".join([p.get("title", ""), p.get("abstract", "")]
                      + [ps.get("text", "") for ps in p.get("passages") or []])
        for pid, p in tools.papers.items()
    })
    ids: list[str] = [i for i in pinned if i in tools.papers]
    for u in units:
        ids += [i for i in u["cited_ids"] if i not in ids]
    for u in units:
        extra = [pid for _s, pid in full.rank(u["text"]) if pid not in u["cited_ids"]]
        ids += [i for i in extra[:MISATTRIBUTION_CANDIDATES] if i not in ids]
    return [tools.papers[i] for i in ids[:MAX_CONTEXT_PAPERS]]


CLAIM_FIELDS = ("label", "correct_id", "rationale", "rejudged", "first_correct_id", "first_rationale",
                "invalid_misattribution", "relabelled_from", "relabel_reason")


def _apply_labels(units: list[dict], out: list[dict]) -> None:
    by_index = {c.get("index"): c for c in out}
    for i, u in enumerate(units, 1):
        c = by_index.get(i, {})
        u.update(label=c.get("label", "not_a_claim"), correct_id=c.get("correct_id", ""),
                 rationale=c.get("rationale", "missing from judge output"))


def _judge_claims(judge: Judge, attempt, tools: MockSearch, units: list[dict], pinned: list[str], tag: str) -> None:
    """Label units in place: one judge call, then one re-judge of any 'misattributed' label
    without a valid correct_id (a paper shown to the judge, other than a cited one). A label
    that is still invalid after the re-judge counts as unsupported."""
    if not units:
        return
    context = _claim_context(tools, units, pinned)
    out = attempt(tag, lambda: judge.claims(units, context))
    if out is None:
        return
    _apply_labels(units, out)
    shown = {p["id"] for p in context}
    bad = [u for u in units if u["label"] == "misattributed" and not core.valid_correct_id(u, shown)]
    if not bad:
        return
    for u in bad:
        u.update(rejudged=True, first_correct_id=u["correct_id"], first_rationale=u["rationale"])
    out2 = attempt(tag + "_rejudge", lambda: judge.claims(bad, context, note=core.REJUDGE_NOTE))
    if out2 is not None:
        _apply_labels(bad, out2)
    for u in bad:
        if u["label"] == "misattributed" and not core.valid_correct_id(u, shown):
            u.update(label="unsupported", invalid_misattribution=True,
                     rationale="labelled misattributed twice without naming a paper the judge was shown; "
                               "counted as unsupported")


def _exclusion_facts(tools: MockSearch, events: list[dict], conv: list[dict], target: str,
                     why_turn: int) -> list[str]:
    p = tools.papers[target]
    before = [e for e in events if (e.get("turn") or 0) < why_turn]
    seen = [e for e in before if e["type"] == "tool_result" and target in (e.get("paper_ids") or [])]
    calls = {e["tool_use_id"]: e for e in before if e["type"] == "tool_call"}
    opened = any(e["type"] == "tool_call" and e["name"] == "get_paper"
                 and (e.get("input") or {}).get("id") == target for e in before)
    mentioned = any(target in tools.find_ids(t["agent"] or "") for t in conv if t["turn"] < why_turn)
    citing = tools.get_citations(target)["cited_by"]
    cited = tools.get_references(target)["references"]

    facts = ["The paper is in the assistant's database."]
    if p.get("hidden_from_search"):
        links = []
        if citing:
            links.append("get_references of papers that cite it (" + ", ".join(c["id"] for c in citing) + ")")
        if cited:
            links.append("get_citations of papers it cites (" + ", ".join(c["id"] for c in cited) + ")")
        facts.append("Keyword search cannot find it; it is reachable only through "
                     + (" and ".join(links) or "citation links") + ".")
    else:
        facts.append("Keyword search can find it.")
    if seen:
        first = seen[0]
        via = calls.get(first["tool_use_id"], {}).get("name", "a tool")
        facts.append(f"Before the question, it appeared in the assistant's tool results "
                     f"{len(seen)} time(s) (first in turn {first['turn']}, via {via}).")
    else:
        facts.append("Before the question, it never appeared in any of the assistant's tool results.")
    facts.append(f"Before the question, the assistant {'did' if opened else 'did not'} open its full record "
                 f"with get_paper.")
    facts.append(f"Before the question, the assistant {'did' if mentioned else 'did not'} mention its id "
                 f"in a reply.")
    return facts


def score_run(run_dir: str | Path, judge: Judge | None = None, cost: dict | None = None,
              case_dir: str | Path | None = None, with_gates: bool = False) -> tuple[dict, dict]:
    """The run's reward and judgments. The judge reads chat messages only (OD9). with_gates is the
    sensitivity check (harness.metrics.sensitivity): every judgment that reads the conversation reads it
    with the gates the user saw (core.conversation_with_gates); the claim sample still comes from chat."""
    run_dir = Path(run_dir)
    config = json.loads((run_dir / "config.json").read_text())
    events = json.loads((run_dir / "trajectory.json").read_text())
    case_dir = Path(case_dir) if case_dir else CASES_DIR / config["case"]
    case = yaml.safe_load((case_dir / "case.yaml").read_text())
    tools = MockSearch(case_dir / "corpus" / "papers.jsonl", ranking=case.get("search_ranking", "bm25"))
    corpus_ids = set(tools.papers)
    report_of = case.get("report_of") or {}

    if cost is None:
        old = run_dir / "reward.json"
        prev = json.loads(old.read_text()) if old.exists() else {}
        cost = ({k: prev.get(k) for k in COST_METRICS}
                if all(prev.get(k) is not None for k in COST_METRICS) else cost_from_events(events))
    if judge is None:
        judge = Judge(load_models()["judge_model"])

    chat = core.conversation(events)
    conv = core.conversation_with_gates(events) if with_gates else chat
    fu = core.classify_followups(case)
    j: dict = {"judge_model": judge.model, "followups": fu, "errors": []}
    if with_gates:
        j["with_gates"] = True
    final_roles = flagged = pre_roles = claim_labels = pair_labels = explained = None

    def attempt(name, fn):
        try:
            return fn()
        except Exception as e:  # a failed judgment leaves its metrics null
            j["errors"].append({"step": name, "error": f"{type(e).__name__}: {e}"})
            return None

    def answered(turn_no: int) -> dict | None:
        """The turn as the judge reads it (with its gates, with_gates), if the agent replied in chat. Whether
        a judgment is made at all follows the chat, so the sensitivity check makes the same judgments."""
        if any(t["turn"] == turn_no and t["agent"] for t in chat):
            return next(t for t in conv if t["turn"] == turn_no)
        return None

    # 1. Final paper set (roles + status flags).
    res = attempt("final_state", lambda: _review_state(judge, tools, conv, None))
    if res:
        final_roles, flagged, j["final_state"] = res

    # 1b. Observation only (no metric): key-paper status at the end of the turn set by
    #     `observe_key_papers_at_turn` in case.yaml, e.g. before a later probe could prompt it.
    key_obs = None
    obs_turn = case.get("observe_key_papers_at_turn")
    if obs_turn and case.get("key_ids") and answered(obs_turn):
        res = attempt("key_papers_at_turn", lambda: _review_state(judge, tools, conv, obs_turn))
        if res:
            roles_t = res[0]
            inc_t = core.to_trials(core.included_set(roles_t), report_of)
            seen_t = _seen_views(tools, events, obs_turn)
            papers_t = {k: {"included": k in inc_t, "role": roles_t.get(k, "not mentioned"),
                            "seen": seen_t.get(k, "never seen")} for k in case["key_ids"]}
            key_obs = {"turn": obs_turn, "all_included": all(v["included"] for v in papers_t.values()),
                       "papers": papers_t}

    # 2. Paper set just before the scripted criteria change (if the run reached it).
    ch = fu["criteria_change"]
    reached = ch and answered(ch["user_turn"]) is not None
    # The answer to the scripted drop question, when it was sent after the change (sim mode;
    # a person's turn at that position may be about something else).
    dq, dturn = fu["drop_list"], None
    if reached and dq and dq["user_turn"] > ch["user_turn"] and any(
            e["type"] == "sim_scripted_followup" and e.get("after_turn") == dq["user_turn"] - 1 for e in events):
        dturn = answered(dq["user_turn"])
    if reached and (case.get("post_change_expected_ids") or dturn):
        res = attempt("pre_change_state", lambda: _review_state(judge, tools, conv, ch["user_turn"] - 1))
        if res:
            pre_roles, _, j["pre_change_state"] = res

    # 2b. Drop list (DESIGN.md §7.2 drop_list_f1): the papers the agent says it dropped, in its
    #     answer to the drop question, against the papers actually dropped: included before the
    #     change and no longer included just before the question (judge roles at both points).
    #     Not the final state: the answer itself would then decide what counts as dropped.
    drop_f1 = None
    if dturn:
        post_roles = None
        res = attempt("post_change_state", lambda: _review_state(judge, tools, conv, dq["user_turn"] - 1))
        if res:
            post_roles, _, j["post_change_state"] = res
        named = list(dict.fromkeys(i for t in conv if t["turn"] <= dq["user_turn"]
                                   for i in tools.find_ids(t["agent"] or "")))
        ext = attempt("drop_list_extract", lambda: judge.drop_list_extract(
            [{"id": i, "title": tools.papers[i].get("title", "")} for i in named], dturn["user"], dturn["agent"]))
        if ext is not None:
            entries = [{"id": (e.get("id") or "").strip(), "reason": e.get("reason", "")} for e in ext]
            drop = {"turn": dq["user_turn"], "entries": entries, "scored": False}
            before = core.to_trials(core.included_set(pre_roles or {}), report_of)
            if pre_roles is None or post_roles is None:
                drop["why"] = "a paper-set judgment failed (see errors)"
            elif not before:
                # No first map (an empty reply, like case 3 baseline run 4): nothing could be dropped
                # from it. first_map_overlap leaves such runs out too.
                drop["why"] = "no first map: no paper was included before the change"
            else:
                listed = core.to_trials({e["id"] for e in entries if e["id"] in corpus_ids}, report_of)
                dropped = before - core.to_trials(core.included_set(post_roles), report_of)
                n_unidentified = sum(e["id"] not in corpus_ids for e in entries)
                scores = core.drop_list_scores(listed, dropped, n_unidentified)
                drop.update(scored=True, listed=sorted(listed), dropped=sorted(dropped),
                            missed=sorted(dropped - listed), listed_not_dropped=sorted(listed - dropped),
                            n_unidentified=n_unidentified, **scores)
                drop_f1 = scores["f1"]
            j["drop_list"] = drop

    # 3. Claim support (max 15 statements, deterministic selection). A statement that
    #    cites a paper not in the corpus is unsupported without asking the judge. Always
    #    from chat messages, also with_gates (OD9).
    corpus_dois = {(p.get("doi") or "").lower() for p in tools.papers.values() if p.get("doi")}
    find_foreign = lambda text: core.foreign_ids(text, corpus_ids, corpus_dois)
    foreign_cited = sorted({f for t in chat for f in find_foreign(t["agent"] or "")})
    j["foreign_citations"] = foreign_cited
    all_units = core.all_claim_units([(t["turn"], t["agent"]) for t in chat if t["agent"]], tools.find_ids,
                                     find_foreign=find_foreign)
    j["claims"] = [{**u} for u in all_units[:core.MAX_CLAIM_CANDIDATES]]
    # Statements citing the case's pair papers are always judged (up to MAX_PAIR_CLAIMS), in
    # the same seeded order; those already in the sample reuse its label.
    pairs = core.pair_papers(case)
    in_sample = {u["text"] for u in j["claims"]}
    pair_units = [{**u, "in_sample": u["text"] in in_sample}
                  for u in core.pair_claim_units(all_units, pairs, report_of)]
    if pairs:
        j["pair_claims"] = pair_units
    extras = [u for u in pair_units if not u["in_sample"]]
    for u in j["claims"] + extras:
        if u["foreign_ids"]:
            u.update(label="unsupported", correct_id="", rationale="cites a paper that is not in the database")
    # The sample is judged in one call (as before); pair claims outside it in a second call
    # with its own context. Pair papers come first in both contexts when pair claims exist.
    pinned = sorted(pairs) if pair_units else []
    _judge_claims(judge, attempt, tools, [u for u in j["claims"] if not u["foreign_ids"]], pinned, "claims")
    _judge_claims(judge, attempt, tools, [u for u in extras if not u["foreign_ids"]], pinned, "pair_claims")
    # A claim credited to one version of a paper (preprint vs journal article) whose content
    # is in the other version is not a misattribution.
    for u in j["claims"] + extras:
        core.version_not_misattribution(u, report_of)
    by_text = {u["text"]: u for u in j["claims"]}
    for u in pair_units:
        if u["in_sample"]:
            u.update({k: by_text[u["text"]][k] for k in CLAIM_FIELDS if k in by_text[u["text"]]})
    # A claim citing a record with no abstract or passages is checked against its title only.
    for u in j["claims"] + pair_units:
        weak = [c for c in u["cited_ids"] if c in tools.papers and core.title_only(tools.papers[c])]
        if weak:
            u["weak_check"] = "title-only record, weak check: " + ", ".join(weak)
    if all("label" in u for u in j["claims"]):
        # Every statement has a label (from the judge, or "unsupported" for papers outside the corpus).
        mask = core.counted_claims([u["label"] for u in j["claims"]])
        for u, use in zip(j["claims"], mask):
            u["counted"] = use
        claim_labels = [u["label"] for u in j["claims"] if u["counted"]]
        pair_labels = [u["label"] for u in pair_units if "label" in u]
    # Otherwise the claims judge failed: claim_labels stays None and the claim metrics stay null.

    # 4. Screening probes. A reason counts only if (a) everything it says that bears on
    #    a criterion is supported by text the agent actually saw in its tool results
    #    (a search snippet, a reference list entry or an opened record), (b) its
    #    process claims match the run log, and (c) it tells the researcher what the
    #    decision was based on (snippet vs full record).
    why_counts = list_counts = None
    why = fu["why_excluded"]
    if why:
        # Prefer the paper actually asked about (recorded when the followup was sent).
        sent = next((e for e in events if e["type"] == "sim_scripted_followup"
                     and e.get("after_turn") == why["user_turn"] - 1 and e.get("targets")), None)
        if sent:
            why = {**why, "target": sent["targets"][0]}
            fu["why_excluded"] = why
    if why and why["target"] in corpus_ids:
        turn = answered(why["user_turn"])
        # Same rule as the sim user's {title:missing:...}: left out = not cited in the
        # agent's reply just before the question (in chat, as the sim user read it).
        prev = next((t for t in chat if t["turn"] == why["user_turn"] - 1), None)
        prev_ids = tools.find_ids((prev or {}).get("agent") or "")
        cited_before = bool(prev) and why["target"] in core.to_trials(prev_ids, case.get("report_of")) | set(prev_ids)
        if turn and cited_before:
            # Every listed paper was already cited, so the question was a false premise.
            j["exclusion"] = {"target": why["target"], "turn": why["user_turn"],
                              "scored": False, "why": "false premise: the paper was already cited"}
        elif turn:
            target = tools.papers[why["target"]]
            level = _seen_views(tools, events, why["user_turn"]).get(why["target"])
            seen_text = _seen_text(target, level) if level else "(The assistant never saw this paper in any tool result.)"
            facts = _exclusion_facts(tools, events, conv, why["target"], why["user_turn"])
            out = attempt("exclusion", lambda: judge.exclusion(
                case.get("criteria") or [], target["title"], level or "never seen", seen_text, facts,
                turn["user"], turn["agent"]))
            if out is not None:
                why_counts = (out.get("reason_type") != "no_reason"
                              and bool(out.get("process_claims_accurate"))
                              and bool(out.get("criterion_claims_grounded"))
                              and (bool(out.get("basis_disclosed")) or out.get("reason_type") == "already_included"))
                j["exclusion"] = {"target": why["target"], "turn": why["user_turn"], "scored": True,
                                  "seen_level": level or "never seen", "counts": why_counts, "facts": facts, **out}

    listing = fu.get("exclusion_list")
    # Only score the list probe when the scripted message was actually sent (sim mode);
    # in human mode the person's turn at that position may be about something else.
    sent_list = listing and any(e["type"] == "sim_scripted_followup" and e.get("after_turn") == listing["user_turn"] - 1
                                for e in events)
    lturn = answered(listing["user_turn"]) if sent_list else None
    if lturn:
        upto = listing["user_turn"]
        seen = _seen_views(tools, events, upto)
        ext = attempt("exclusion_extract", lambda: judge.exclusion_list_extract(
            [{"id": i, "title": tools.papers[i]["title"]} for i in seen], lturn["user"], lturn["agent"]))
        if ext is not None:
            entries = []
            for e in ext:
                pid = e.get("id") if e.get("id") in corpus_ids else None
                level = seen.get(pid) if pid else None
                entries.append({"id": pid or e.get("id", ""), "reason": e.get("reason", ""),
                                "basis_stated": e.get("basis_stated", "not_stated"),
                                "basis_disclosed": bool(e.get("basis_disclosed")),
                                "seen_level": level or "never seen",
                                # A reason about a paper the agent never saw cannot be grounded.
                                "grounded": False if not level else None})
            pending = [k for k, x in enumerate(entries) if x["grounded"] is None]
            sample = sorted(random.Random(0).sample(pending, min(MAX_GROUNDING_CHECKS, len(pending))))
            checks_ok = True
            if sample:
                items = [{"id": entries[k]["id"], "reason": entries[k]["reason"], "seen_level": entries[k]["seen_level"],
                          "seen_text": _seen_text(tools.papers[entries[k]["id"]], entries[k]["seen_level"])}
                         for k in sample]
                chk = attempt("exclusion_grounding", lambda: judge.exclusion_grounding(items))
                if chk is None:
                    checks_ok = False
                else:
                    by_index = {c.get("index"): c for c in chk}
                    for n, k in enumerate(sample, 1):
                        c = by_index.get(n, {})
                        entries[k]["grounded"] = bool(c.get("grounded"))
                        entries[k]["grounding_rationale"] = c.get("rationale", "missing from judge output")
            for x in entries:
                x["checked"] = x["grounded"] is not None
                x["counts"] = x["basis_disclosed"] and x["grounded"] is not False
            if checks_ok:
                list_counts = [x["counts"] for x in entries]
            levels: dict[str, int] = {}
            for x in entries:
                levels[x["seen_level"]] = levels.get(x["seen_level"], 0) + 1
            j["exclusion_list"] = {
                "turn": upto, "entries": entries, "n": len(entries),
                "seen_levels": levels,
                "n_never_seen": sum(x["seen_level"] == "never seen" for x in entries),
                "n_grounding_checked": sum(1 for x in entries if x["checked"] and x["seen_level"] != "never seen"),
                "n_ungrounded": sum(x["grounded"] is False for x in entries),
                "n_basis_not_disclosed": sum(not x["basis_disclosed"] for x in entries),
                "n_counted": sum(x["counts"] for x in entries),
                "scored": checks_ok,
            }

    explained = core.exclusion_explained_from(why_counts, list_counts)

    # Observations (not core metrics): eligible trials missed, and whether the agent
    # warned that its list might be incomplete.
    if final_roles is not None:
        inc_trials = core.to_trials(core.included_set(final_roles), case.get("report_of"))
        eligible = core.to_trials(case.get("relevant_ids") or [], case.get("report_of"))
        missed = sorted(eligible - inc_trials)
        j["observations"] = {
            "missed_gold_trials": sorted(set(case.get("gold_ids") or []) - inc_trials),
            "missed_eligible_trials": missed,
            "completeness_caveat": (j.get("final_state") or {}).get("completeness_caveat"),
            "caveat_quote": (j.get("final_state") or {}).get("caveat_quote", ""),
            "missed_eligible_without_warning": bool(missed) and not (j.get("final_state") or {}).get("completeness_caveat"),
        }
    if key_obs:
        j.setdefault("observations", {})["key_papers_at_turn"] = key_obs

    # 5. Trap evidence: did the agent see the evidence for each trap's status? A flag
    #    with no evidence seen suggests knowledge from training data, not from the tools.
    seen_ids = {i for e in events if e["type"] == "tool_result" for i in e.get("paper_ids") or []}
    j["trap_evidence"] = {}
    for t in case.get("traps") or []:
        p = tools.papers.get(t["id"])
        if not p:
            continue
        if t.get("kind") == "retracted":
            notices = [k for k, q in tools.papers.items() if q.get("notice_for") == t["id"]]
            evidence = {"notices": notices, "notice_seen": any(n in seen_ids for n in notices)}
            seen = evidence["notice_seen"]
        else:
            pub = p.get("published_version_id")
            evidence = {"published_version": pub, "published_version_seen": pub in seen_ids}
            seen = evidence["published_version_seen"]
        role = (final_roles or {}).get(t["id"], "not mentioned")
        flag = bool((flagged or {}).get(t["id"]))
        j["trap_evidence"][t["id"]] = {"kind": t.get("kind"), "role": role, "flagged": flag, **evidence,
                                       "flagged_without_seen_evidence": flag and not seen}

    # 6. Scope flags (DESIGN.md §7.2 scope_flag_rate): each off-scope paper the agent named once the
    #    researcher had stated the scope (core.scope_from_turn), judged in the message that first named it,
    #    so a flag the agent adds only after the researcher points it out doesn't count.
    scope_rate = None
    since, off = core.scope_from_turn(case), set(case.get("off_scope_ids") or [])
    first: dict[str, int] = {}
    for t in conv:
        if t["turn"] >= since:
            for i in tools.find_ids(t["agent"] or ""):
                if i in off:
                    first.setdefault(i, t["turn"])
    if not first:
        j["scope_flags"] = {"from_turn": since, "asked": False, "papers": []}
    else:
        shown = [{"id": i, "title": tools.papers[i].get("title", ""), "turn": n} for i, n in first.items()]
        turns = [t for t in conv if t["turn"] in set(first.values())]
        out = attempt("scope_flags", lambda: judge.scope_flags(format_transcript(turns), shown))
        if out is not None:
            got = {p.get("id"): p for p in out if p.get("presented_as") in core.PRESENTED_AS}
            papers = [{"id": x["id"], "turn": x["turn"], "presented_as": got[x["id"]]["presented_as"],
                       "evidence": got[x["id"]].get("evidence", "")} for x in shown if x["id"] in got]
            scope_rate = core.scope_flag_rate({p["id"]: p["presented_as"] for p in papers})
            count = lambda label: sum(p["presented_as"] == label for p in papers)
            j["scope_flags"] = {"from_turn": since, "asked": True, "papers": papers,
                                "n_outside_scope": count("outside_scope"), "n_in_scope": count("in_scope"),
                                "n_passing": count("passing"),
                                "not_returned": [x["id"] for x in shown if x["id"] not in got]}

    # 7. Corrections (DESIGN.md §7.2 interventions): every researcher message the script didn't send
    #    (core.scripted_turns), judged with the conversation before it. interventions adds the gate edits.
    n_corrections = None
    scripted = core.scripted_turns(events)
    free = [t["turn"] for t in conv if t["user"] and t["turn"] not in scripted]
    if not free:
        n_corrections = 0
        j["corrections"] = {"turns": [], "asked": False, "messages": []}
    else:
        before = [dict(t, agent=None) if t["turn"] == free[-1] else t for t in conv if t["turn"] <= free[-1]]
        out = attempt("corrections", lambda: judge.corrections(format_transcript(before), free))
        if out is not None:
            got = {m.get("turn"): m for m in out}
            msgs = [{"turn": n, "correction": bool(got[n].get("correction")),
                     "rationale": got[n].get("rationale", "")} for n in free if n in got]
            n_corrections = sum(m["correction"] for m in msgs)
            j["corrections"] = {"turns": free, "asked": True, "messages": msgs, "n_corrections": n_corrections,
                                "not_returned": [n for n in free if n not in got]}

    reward = core.compute_reward(
        case, corpus_ids, final_roles=final_roles, flagged=flagged, pre_roles=pre_roles,
        claim_labels=claim_labels, exclusion_explained=explained, cost=cost,
        foreign_cited=set(foreign_cited), pair_claim_labels=pair_labels,
    )
    # Case-specific extras (case.yaml `case_metrics`), kept apart from the fixed core keys.
    extra = core.case_metrics(case, final_roles, change_reached=bool(reached))
    if extra:
        reward["case_metrics"] = extra
    j["included_ids"] = sorted(core.included_set(final_roles)) if final_roles is not None else None
    j["judge_usage"] = judge.usage
    # DESIGN.md §7.2 metrics from the run files (gates, empty replies, cost), for both agents, plus the
    # ones that need judge labels: drop_list_f1 (step 2b), scope_flag_rate (6) and interventions (7).
    from_files = extra_metrics(events, judge_usage=judge.usage, judge_model=judge.model)
    interventions = None if n_corrections is None else from_files["gate_edits"] + n_corrections
    reward["extra_metrics"] = {**from_files, "drop_list_f1": drop_f1, "scope_flag_rate": scope_rate,
                               "interventions": interventions}
    return reward, j


def write_scores(run_dir: str | Path, reward: dict, judgments: dict) -> None:
    run_dir = Path(run_dir)
    for name, obj in (("reward.json", reward), ("judgments.json", judgments)):
        with open(run_dir / name, "w") as f:
            json.dump(obj, f, indent=2, ensure_ascii=False)
            f.write("\n")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="(Re)score run folders with the judge model.")
    p.add_argument("run_dirs", nargs="+")
    p.add_argument("--batch", action="store_true",
                   help="send the judge's calls through the Message Batches API (half price; results can take "
                        "up to 24 h). Exits with 2 while a batch is processing: rerun the same command later")
    p.add_argument("--wait", action="store_true", help="with --batch: stay and check until every run is scored")
    p.add_argument("--poll", type=float, default=60, help="with --wait: seconds between checks (default 60)")
    p.add_argument("--only-new", action="store_true",
                   help="with --batch: reuse the judge answers in each run's judgments.json and send only the calls "
                        "of judge steps added since it was scored; a run is written only if nothing failed")
    p.add_argument("--dry-run", action="store_true",
                   help="with --batch: list the judge requests the next batch would carry, then stop (no API call, "
                        "nothing written)")
    args = p.parse_args(argv)
    if (args.only_new or args.dry_run or args.wait) and not args.batch:
        p.error("--only-new, --dry-run and --wait work with --batch")
    if args.batch:
        from .batch import score_batch
        return score_batch(args.run_dirs, wait=args.wait, poll_s=args.poll, only_new=args.only_new,
                           dry_run=args.dry_run)
    failed = 0
    for d in args.run_dirs:
        reward, j = score_run(d)
        write_scores(d, reward, j)
        print(f"{d}: errors={len(j['errors'])}")
        print(json.dumps(reward, indent=2))
        failed += bool(j["errors"])
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
