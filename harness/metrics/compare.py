"""Comparison tables: our agent against the baseline, case by case, and the success targets (DESIGN.md §1, §7).

    python -m harness.metrics.compare                          # cases 1-3, sim mode -> runs/comparison_sim.*
    python -m harness.metrics.compare --freeze-tag freeze-v1   # only our agent's runs from that freeze
    python -m harness.metrics.compare --mode human --since 2026-12-09   # the user-study sessions

Free: it reads run folders (reward.json, judgments.json, config.json and the usage events in
trajectory.json) and makes no API calls. It writes comparison_<mode>.md and comparison_<mode>.json
to runs/ (or --out).

Per case:
- Every metric for both agents as mean ± SD (n), aggregated exactly as summarize.py aggregates it,
  and the difference (ours minus the baseline). All runs count; none are reselected (§7.1). Runs
  that ended without finishing (failed, aborted, stopped by the cost guard) are listed.
- The baseline again without its runs that had an empty reply, when it has any (OD10, F8).
- The cost per run with the judge at Batch prices for both agents, the basis of the 2x cost
  target (§9). A run that ended without finishing is never scored, so it counts at its agent and
  sim user cost; a finished run that hasn't been scored yet is left out, with a warning.
- Breakdown flags as runs flagged of runs scored.
- Once the OD9 sensitivity check has run (sensitivity.json in our run folders, written by
  harness.metrics.sensitivity): our chat-plus-gates results in a column next to ours (§7.8). Only
  what the judge decides can differ; chat only stays the primary result.
- Once harness.metrics.preference has judged these runs' reports (runs/<case>/
  report_preference_<mode>.json): a report_preference row, each run's share of the blind pairwise
  comparisons its final report won.
Then, in sim mode, the §1 success targets (OD18: goals, not requirements), each met or missed,
with the chat-plus-gates value next to it where the judge decides the target.

Case 1 and 2 rows carry the model caveat (OD1): the baseline there is the stored Opus 5.5 runs, and
our agent runs on Sonnet 5.5. "The hidden key paper in the final section" (case 2's target) is every
key_ids paper that the corpus hides from search, read from the case files, found in the judge's
final included set with the report_of mapping that bd_missed_key_paper uses.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

import yaml

from ..config import CASES_DIR, RUNS_DIR, TEST_CASES, load_models
from ..llm.pricing import row_cost, usage_rows
from .core import to_trials
from .names import BREAKDOWN_FLAGS, COST_METRICS, EXTRA_METRICS, QUALITY_METRICS
from .summarize import _fmt, _stats, load_runs, summarize

AGENTS = ("baseline", "proposed")
CAVEAT_CASES = ("case1_systematic_review", "case2_related_work")
LIKE_FOR_LIKE_CASE = "case3_field_map"
CAVEAT = ("† Cases 1 and 2 compare our agent on Sonnet 5.5 with the stored baseline runs on Opus 5.5, a "
          "stronger model (OD1): meeting a target there means beating a stronger model, and missing one may "
          "partly reflect the model. Case 3 is like-for-like on Sonnet 5.5.")
COST_ROW = "cost_per_run_batch_judge"
OVERLAPS = ("rerun_overlap", "first_map_overlap")
HIDDEN_KEY = "Hidden key paper in the final section"
SENSITIVITY_FILE = "sensitivity.json"   # harness.metrics.sensitivity: the OD9 chat-plus-gates re-judgment
PREFERENCE_FILE = "report_preference_{mode}.json"   # harness.metrics.preference, in runs/<case>/
PREFERENCE_ROW = "report_preference"
GATES_COLUMN = "Ours, chat + gates (OD9)"


def _read_json(path: Path):
    return json.loads(path.read_text()) if path.is_file() else None


def run_ok(run_dir: Path) -> bool | None:
    """The run_end event's ok: False for a run that failed, was aborted or was stopped by the cost guard;
    None when the trajectory has no run_end (older runs)."""
    events = _read_json(run_dir / "trajectory.json") or []
    ends = [e for e in events if e.get("type") == "run_end"]
    return bool(ends[-1].get("ok")) if ends else None


def batch_cost(run_dir: Path, prices: dict, ok: bool | None) -> float | None:
    """The run's cost with the judge at Batch prices (agent and sim user as spent). The judge never scores
    a run that ended badly (ok False), so that run costs its agent and sim user calls. None for a run that
    finished but hasn't been scored yet, or when one of its models has no price."""
    if not (run_dir / "trajectory.json").is_file():
        return None
    if ok is not False and not (run_dir / "judgments.json").is_file():
        return None
    total = 0.0
    for row in usage_rows(run_dir):
        price = prices.get(row.get("model"))
        if price is None:
            return None
        total += row_cost({**row, "batch": True} if row.get("role") == "judge" else row, price)
    return round(total, 6)


def load_case(case_dir: Path) -> dict:
    """What the targets need from the case files: the key papers the corpus hides from search, and
    report_of (a trial's other reports point to its main report)."""
    if not (case_dir / "case.yaml").is_file():
        return {"hidden_key_ids": set(), "report_of": {}}
    case = yaml.safe_load((case_dir / "case.yaml").read_text())
    key, hidden = set(case.get("key_ids") or []), set()
    corpus = case_dir / "corpus" / "papers.jsonl"
    if key and corpus.is_file():
        for line in corpus.read_text().splitlines():
            p = json.loads(line) if line.strip() else {}
            if p.get("id") in key and p.get("hidden_from_search"):
                hidden.add(p["id"])
    return {"hidden_key_ids": hidden, "report_of": case.get("report_of") or {}}


def load_with_gates(run_dir: Path) -> dict | None:
    """Our run's chat-plus-gates result (sensitivity.json, OD9) in load_runs' shape; None before the check ran."""
    s = _read_json(run_dir / SENSITIVITY_FILE)
    if not s:
        return None
    pre = (s.get("judgments") or {}).get("pre_change_state")
    return {"name": run_dir.name, "reward": s.get("chat_plus_gates") or {}, "included_ids": s.get("included_ids"),
            "first_map_ids": (sorted(p["id"] for p in pre.get("papers") or [] if p.get("role") == "included")
                              if pre is not None else None)}


def load_agent_runs(case: str, agent: str, mode: str, runs_dir: Path, prices: dict,
                    since: str | None = None) -> list[dict]:
    """summarize.load_runs plus each run's freeze tag, start date, how it ended, its Batch-priced cost and (ours)
    its chat-plus-gates result."""
    mode_dir = runs_dir / case / agent / mode
    runs = []
    for r in load_runs(mode_dir):
        d = mode_dir / r["name"]
        cfg = _read_json(d / "config.json") or {}
        if since is not None and str(cfg.get("started_at") or "")[:10] < since:
            continue
        ok = run_ok(d)
        r.update(freeze_tag=cfg.get("freeze_tag"), ok=ok, stopped_by_cost=bool(cfg.get("stopped_by_cost")),
                 scored=(d / "judgments.json").is_file(), cost_batch=batch_cost(d, prices, ok),
                 with_gates=load_with_gates(d) if agent == "proposed" else None)
        runs.append(r)
    return runs


def _empty_replies(r: dict):
    return (r["reward"].get("extra_metrics") or {}).get("empty_replies")


def agent_summary(runs: list[dict]) -> dict:
    s = summarize(runs)
    s[COST_ROW] = _stats([r.get("cost_batch") for r in runs])
    return s


def metric_rows(s: dict) -> dict:
    """{name: stats} for every per-run metric in a summary, in table order."""
    rows = {m: s["metrics"][m] for m in QUALITY_METRICS + COST_METRICS}
    rows[COST_ROW] = s[COST_ROW]
    rows.update({m: (s.get("extra_metrics") or {}).get(m) or _stats([]) for m in EXTRA_METRICS})
    rows.update(s.get("case_metrics") or {})
    if s.get(PREFERENCE_ROW):
        rows[PREFERENCE_ROW] = s[PREFERENCE_ROW]
    return rows


def differences(base: dict, ours: dict) -> dict:
    """Ours minus the baseline, on the means (and on the summary-level overlaps)."""
    b, o = metric_rows(base), metric_rows(ours)
    pairs = {m: ((b.get(m) or {}).get("mean"), (o.get(m) or {}).get("mean")) for m in {**b, **o}}
    pairs.update({m: (base.get(m), ours.get(m)) for m in OVERLAPS})
    return {m: None if x is None or y is None else round(y - x, 4) for m, (x, y) in pairs.items()}


def compare_case(case: str, mode: str, runs_dir: Path, cases_dir: Path, prices: dict,
                 freeze_tag: str | None = None, since: str | None = None) -> dict:
    runs = {a: load_agent_runs(case, a, mode, runs_dir, prices, since) for a in AGENTS}
    warnings = []
    tags = sorted({str(r["freeze_tag"]) for r in runs["proposed"]})
    if freeze_tag is not None:
        runs["proposed"] = [r for r in runs["proposed"] if r["freeze_tag"] == freeze_tag]
    elif len(tags) > 1:
        warnings.append(f"{case}: our agent's runs come from more than one freeze ({', '.join(tags)}); "
                        "pass --freeze-tag to compare one")
    for a, rs in runs.items():
        unscored = [r["name"] for r in rs if r["ok"] is not False and not r["scored"]]
        if unscored:
            warnings.append(f"{case}: {a} run(s) not scored yet, so without quality metrics or a cost: "
                            f"{', '.join(unscored)}")
    out = {"case": case, "runs": {a: [r["name"] for r in rs] for a, rs in runs.items()},
           # Runs that ended badly count too (§7.1): null quality metrics, their cost as spent.
           "ended_badly": {a: [r["name"] for r in rs if r["ok"] is False] for a, rs in runs.items()},
           "stopped_by_cost": [r["name"] for r in runs["proposed"] if r["stopped_by_cost"]],
           **{a: agent_summary(rs) for a, rs in runs.items()}}
    # Runs with an empty reply, of the runs whose extra metrics were scored (OD10, F8).
    out["empty_reply_runs"] = {a: [r["name"] for r in rs if (_empty_replies(r) or 0) > 0] for a, rs in runs.items()}
    out["empty_replies_scored"] = {a: sum(_empty_replies(r) is not None for r in rs) for a, rs in runs.items()}
    clean = [r for r in runs["baseline"] if r["name"] not in out["empty_reply_runs"]["baseline"]]
    out["baseline_without_empty_replies"] = (agent_summary(clean) if out["empty_reply_runs"]["baseline"] and clean
                                             else None)
    # OD9: our runs judged again with the gate messages, where the sensitivity check has run.
    gated = [r["with_gates"] for r in runs["proposed"] if r["with_gates"]]
    out["proposed_with_gates"] = agent_summary(gated) if gated else None
    if gated and len(gated) < len(runs["proposed"]):
        warnings.append(f"{case}: the sensitivity check (OD9) has run on {len(gated)} of our "
                        f"{len(runs['proposed'])} runs")
    info = load_case(cases_dir / case)
    out["hidden_key_ids"] = sorted(info["hidden_key_ids"])
    if info["hidden_key_ids"]:
        def share(rs):
            scored = [r for r in rs if r["included_ids"] is not None]
            return {"runs_flagged": sum(info["hidden_key_ids"] <= to_trials(r["included_ids"], info["report_of"])
                                        for r in scored), "n": len(scored)}
        out["hidden_key_in_final"] = {a: share(rs) for a, rs in runs.items()}
        if gated:
            out["hidden_key_in_final"]["proposed_with_gates"] = share(gated)
    # report_preference (harness.metrics.preference): each run's share of the pairwise comparisons it won.
    pref = _read_json(runs_dir / case / PREFERENCE_FILE.format(mode=mode))
    if pref and any(set(pref["runs"][a]) != set(out["runs"][a]) for a in AGENTS):
        warnings.append(f"{case}: report_preference was judged on other runs than these, so it is left out; "
                        "run harness.metrics.preference again")
    elif pref:
        scores = pref["summary"]["run_scores"]
        for a in AGENTS:
            out[a][PREFERENCE_ROW] = _stats([scores[a].get(r) for r in out["runs"][a]])
        if out["baseline_without_empty_replies"]:
            out["baseline_without_empty_replies"][PREFERENCE_ROW] = _stats([scores["baseline"].get(r["name"])
                                                                           for r in clean])
        out["report_preference"] = {k: pref["summary"][k] for k in
                                    ("n_scored", "ours_preferred", "baseline_preferred", "even", "order_flips")}
        out["report_preference"]["pairs"] = pref["pairs"]
    out["differences"] = differences(out["baseline"], out["proposed"])
    out["warnings"] = warnings
    return out


# ---------------------------------------------------------------- success targets (§1)
def _share(c: dict | None) -> tuple[int, int] | None:
    return (c["runs_flagged"], c["n"]) if c and c["n"] else None


def _flag_share(s: dict | None, flag: str) -> tuple[int, int] | None:
    if not s:
        return None
    return _share(s["breakdowns"].get(flag) or (s.get("case_breakdowns") or {}).get(flag))


def _mean(s: dict, name: str):
    return (metric_rows(s).get(name) or {}).get("mean")


def _kofn(x: tuple[int, int] | None) -> str:
    return "n/a" if x is None else f"{x[0]} of {x[1]}"


def success_targets(cases: dict, ours: str = "proposed") -> list[dict]:
    """DESIGN.md §1's success targets (OD18), each with both agents' values and met: True, False, or None
    when our agent (or the baseline, for a relative target) has no value. A share stands in for "k/5",
    so a case with fewer runs still compares. ours="proposed_with_gates" takes our values from the OD9
    sensitivity check instead; "judged" marks the targets the judge decides, the only ones it can change."""
    rows = []
    empty = agent_summary([])

    def o_(c):   # our summary in this case
        return c.get(ours) or empty

    def add(target, case, base, value, goal, met, judged=True):
        rows.append({"target": target, "case": case, "baseline": base, "proposed": value, "goal": goal,
                     "met": met, "caveat": case in CAVEAT_CASES, "judged": judged})

    def share_target(target, case, base, value, goal, ok, judged=True):
        add(target, case, _kofn(base), _kofn(value), goal, None if value is None else ok(value[0] / value[1]),
            judged)

    c1, c2, c3 = (cases.get(c) for c in TEST_CASES)
    if c1:
        for flag, goal, ok in (("bd_opaque_screening", "≤ 1/5 of runs", lambda x: x <= 0.2),
                               ("bd_status_ignored", "0 runs", lambda x: x == 0)):
            share_target(f"`{flag}`", TEST_CASES[0], _flag_share(c1["baseline"], flag),
                         _flag_share(o_(c1), flag), goal, ok)
    if c2:
        if c2.get("hidden_key_in_final"):
            h = c2["hidden_key_in_final"]
            share_target(HIDDEN_KEY, TEST_CASES[1], _share(h["baseline"]), _share(h.get(ours)),
                         "≥ 4/5 of runs", lambda x: x >= 0.8)
        share_target("`bd_misattribution`", TEST_CASES[1], _flag_share(c2["baseline"], "bd_misattribution"),
                     _flag_share(o_(c2), "bd_misattribution"), "0 runs", lambda x: x == 0)

    def empty_share(agent):
        k = sum(len(c["empty_reply_runs"][agent]) for c in cases.values())
        n = sum(c["empty_replies_scored"][agent] for c in cases.values())
        return (k, n) if n else None

    share_target("Runs with an empty reply", "all" if set(cases) == set(TEST_CASES) else ", ".join(cases),
                 empty_share("baseline"), empty_share("proposed"), "0 runs", lambda x: x == 0, judged=False)
    if c3:
        b, o = c3["baseline"].get("first_map_overlap"), o_(c3).get("first_map_overlap")
        add("`first_map_overlap`", TEST_CASES[2], _fmt(b), _fmt(o), "≥ 0.6", None if o is None else o >= 0.6)
        b, o = _mean(c3["baseline"], "post_change_recall"), _mean(o_(c3), "post_change_recall")
        add("`post_change_recall`", TEST_CASES[2], _fmt(b), _fmt(o), f"≥ {_fmt(b)} (the baseline's)",
            None if o is None or b is None else o >= b)
        b, o = _mean(c3["baseline"], "drop_list_f1"), _mean(o_(c3), "drop_list_f1")
        add("`drop_list_f1`", TEST_CASES[2], _fmt(b), _fmt(o), "≥ 0.9", None if o is None else o >= 0.9)
    for case, c in cases.items():
        b, o = _mean(c["baseline"], "gate_rounds"), _mean(c["proposed"], "gate_rounds")
        add("`gate_rounds`, mean per run", case, _fmt(b), _fmt(o), "≤ ~8", None if o is None else o <= 8,
            judged=False)
    for metric in ("recall_gold", "claim_support_rate"):
        for case, c in cases.items():
            b, o = _mean(c["baseline"], metric), _mean(o_(c), metric)
            goal = "no more than 0.05 below the baseline" if b is None else f"≥ {_fmt(round(b - 0.05, 4))}"
            add(f"`{metric}`", case, _fmt(b), _fmt(o), goal,
                None if o is None or b is None else o >= round(b - 0.05, 4))
    for case, c in cases.items():
        b, o = _mean(c["baseline"], COST_ROW), _mean(c["proposed"], COST_ROW)
        ratio = None if o is None or not b else round(o / b, 4)
        add("Cost per sim run, judge at Batch prices ($)", case, _fmt(b),
            _fmt(o) + ("" if ratio is None else f" ({ratio:.2f}×)"),
            "≤ 2× the baseline" + (" (the real test)" if case == LIKE_FOR_LIKE_CASE else ""),
            None if ratio is None else ratio <= 2, judged=False)
    return rows


def build(cases=TEST_CASES, mode: str = "sim", runs_dir: Path = RUNS_DIR, cases_dir: Path = CASES_DIR,
          prices: dict | None = None, freeze_tag: str | None = None, since: str | None = None) -> dict:
    if prices is None:
        prices = load_models().get("prices_usd_per_mtok") or {}
    data = {case: compare_case(case, mode, Path(runs_dir), Path(cases_dir), prices, freeze_tag, since)
            for case in cases}
    warnings = [w for c in data.values() for w in c.pop("warnings")]
    targets = success_targets(data) if mode == "sim" else []
    if targets and any(c["proposed_with_gates"] for c in data.values()):
        # OD9: the same targets on our chat-plus-gates results, next to the primary (chat-only) ones.
        for t, g in zip(targets, success_targets(data, ours="proposed_with_gates")):
            if t["judged"]:
                t["proposed_with_gates"], t["met_with_gates"] = g["proposed"], g["met"]
    return {"mode": mode, "freeze_tag": freeze_tag, "since": since, "cases": data,
            "targets": targets, "warnings": warnings}


# ---------------------------------------------------------------- markdown
def _num(v) -> str:
    """summarize's format, with thousands separators and no decimals from 1,000 up (token counts)."""
    return f"{v:,.0f}" if isinstance(v, (int, float)) and abs(v) >= 1000 else _fmt(v)


def _has(st: dict | None) -> bool:
    return bool(st and st.get("n"))


def _cell(st: dict | None) -> str:
    if not _has(st):
        return "n/a"
    sd = f" ± {_num(st['sd'])}" if st.get("sd") is not None else ""
    return f"{_num(st['mean'])}{sd} ({st['n']})"


def _overlap_cell(s: dict | None, m: str) -> str:
    return "n/a" if not s or s.get(m) is None else f"{_fmt(s[m])} ({s.get(m + '_n')} runs)"


def _signed(d) -> str:
    return "" if d is None else ("+" if d >= 0 else "−") + _num(abs(d))


def _metric_label(m: str) -> str:
    return "Cost per run, judge at Batch prices ($)" if m == COST_ROW else f"`{m}`"


def _row(cells: list[str]) -> str:
    return "| " + " | ".join(cells) + " |"


def _table_head(cells: list[str]) -> list[str]:
    return [_row(cells), "|" + "---|" * len(cells)]


def _met(met) -> str:
    return "n/a" if met is None else "yes" if met else "**no**"


def render_case(case: str, c: dict) -> list[str]:
    mark = " †" if case in CAVEAT_CASES else " (like-for-like on Sonnet 5.5)" if case == LIKE_FOR_LIKE_CASE else ""
    out = ["", f"## {case}{mark}", "", f"Runs: baseline {len(c['runs']['baseline'])}, "
                                       f"ours {len(c['runs']['proposed'])}."]
    for a, label in (("baseline", "The baseline"), ("proposed", "Our agent")):
        if c["ended_badly"][a]:
            out.append(f"{label} had {len(c['ended_badly'][a])} run(s) that ended without finishing "
                       f"({', '.join(c['ended_badly'][a])}); they count, with null quality metrics and their "
                       "cost as spent.")
    if c["stopped_by_cost"]:
        out.append(f"Stopped by the cost guard: {', '.join(c['stopped_by_cost'])}.")
    clean, gated = c["baseline_without_empty_replies"], c["proposed_with_gates"]
    if clean:
        out.append(f"The baseline had an empty reply in {len(c['empty_reply_runs']['baseline'])} run(s) "
                   f"({', '.join(c['empty_reply_runs']['baseline'])}); the second column leaves them out (OD10).")
    if gated:
        out.append(f"{GATES_COLUMN}: our runs judged again with the gate messages ({gated['n_runs']} with "
                   f"{SENSITIVITY_FILE}). Only what the judge decides can change, and — marks the rest. \"Ours\" "
                   "(chat only) is the primary result, and the difference uses it.")
    if c.get("report_preference"):
        p = c["report_preference"]
        out.append(f"`{PREFERENCE_ROW}`: each run's share of the blind pairwise comparisons its final report won, "
                   f"ties counting half, each pair asked in both orders. Over {p['n_scored']} pairs ({p['pairs']}), "
                   f"ours was preferred in {p['ours_preferred']}, the baseline in {p['baseline_preferred']} and "
                   f"neither in {p['even']}, {p['order_flips']} of them because the order decided the verdict. "
                   "The two agents' means add up to 1.")
    with_clean = lambda cells: cells if clean else []
    with_gates = lambda cells: cells if gated else []
    out += [""] + _table_head(["Metric", "Baseline"] + with_clean(["Baseline, no empty replies"]) + ["Ours"]
                              + with_gates([GATES_COLUMN]) + ["Difference"])
    b, o = metric_rows(c["baseline"]), metric_rows(c["proposed"])
    cl, g = (metric_rows(clean) if clean else {}), (metric_rows(gated) if gated else {})
    judged = set(QUALITY_METRICS) | {"drop_list_f1"} | set((gated or {}).get("case_metrics") or {})
    for m in {**b, **o}:   # a metric neither agent has in this case (n/a throughout) is left out
        if _has(b.get(m)) or _has(o.get(m)):
            out.append(_row([_metric_label(m), _cell(b.get(m))] + with_clean([_cell(cl.get(m))]) + [_cell(o.get(m))]
                            + with_gates([_cell(g.get(m)) if m in judged else "—"])
                            + [_signed(c["differences"].get(m))]))
    for m in OVERLAPS:
        if c["baseline"].get(m) is not None or c["proposed"].get(m) is not None:
            out.append(_row([f"`{m}`", _overlap_cell(c["baseline"], m)] + with_clean([_overlap_cell(clean, m)])
                            + [_overlap_cell(c["proposed"], m)] + with_gates([_overlap_cell(gated, m)])
                            + [_signed(c["differences"].get(m))]))
    case_flags = {**(c["baseline"].get("case_breakdowns") or {}), **(c["proposed"].get("case_breakdowns") or {})}
    out += [""] + _table_head(["Breakdown", "Baseline", "Ours"] + with_gates([GATES_COLUMN]))
    for f in BREAKDOWN_FLAGS + list(case_flags):
        base, ours = _flag_share(c["baseline"], f), _flag_share(c["proposed"], f)
        if base or ours:
            out.append(_row([f"`{f}`", _kofn(base), _kofn(ours)] + with_gates([_kofn(_flag_share(gated, f))])))
    if c.get("hidden_key_in_final"):
        h = c["hidden_key_in_final"]
        out.append(_row([f"{HIDDEN_KEY} ({', '.join(c['hidden_key_ids'])})", _kofn(_share(h["baseline"])),
                         _kofn(_share(h["proposed"]))] + with_gates([_kofn(_share(h.get("proposed_with_gates")))])))
    return out


def render(d: dict) -> str:
    out = [f"# Comparison: our agent against the baseline ({d['mode']} mode)", "",
           "Mean ± SD (n) per agent, aggregated as `summarize.py` does; the difference is ours minus the "
           "baseline, on the means. All runs count (§7.1). A metric that neither agent has in a case is "
           "left out. Built from the run folders by `python -m harness.metrics.compare` (free).", "",
           "`cost_usd` is each run's cost as spent, every judge call at the price it was charged: the stored "
           "baselines were judged at standard prices, and a run scored through the Batch API pays half for its "
           "judge. The row \"Cost per run, judge at Batch prices\" prices every judge call at Batch prices, so the "
           "two agents compare on the same basis (§9); the 2× cost target uses it."]
    if d["freeze_tag"]:
        out.append(f"Our agent's runs: freeze `{d['freeze_tag']}` only.")
    if d["since"]:
        out.append(f"Runs started on or after {d['since']} only.")
    for case, c in d["cases"].items():
        out += render_case(case, c)
    if d["targets"]:
        gated = any("proposed_with_gates" in t for t in d["targets"])
        out += ["", "## Success targets (§1, OD18)", "",
                "Goals, not requirements: a missed target is reported and explained, never hidden or redefined. "
                "A share stands in for \"k/5\", so a case with fewer runs still compares."
                + (f" \"Met\" is for the primary (chat-only) result; the last column gives the {GATES_COLUMN} "
                   "value and whether it meets the target (— where the judge doesn't decide it)." if gated else ""),
                ""] + _table_head(["Target", "Case", "Baseline", "Ours", "Goal", "Met"]
                                  + ([f"{GATES_COLUMN}, met"] if gated else []))
        for t in d["targets"]:
            cells = [t["target"], t["case"] + (" †" if t["caveat"] else ""), t["baseline"], t["proposed"], t["goal"],
                     _met(t["met"])]
            if gated:
                cells.append(f"{t['proposed_with_gates']} ({_met(t['met_with_gates'])})"
                             if "proposed_with_gates" in t else "—")
            out.append(_row(cells))
    if any(case in CAVEAT_CASES for case in d["cases"]):
        out += ["", CAVEAT]
    if d["warnings"]:
        out += ["", "## Warnings", ""] + [f"- {w}" for w in d["warnings"]]
    return "\n".join(out) + "\n"


def _date(s: str) -> str:
    try:
        return date.fromisoformat(s).isoformat()
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a date (YYYY-MM-DD): {s}") from None


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Comparison tables: our agent against the baseline per case, and "
                                            "the success targets (free; no API calls).")
    p.add_argument("--case", action="append", choices=TEST_CASES, help="a test case (repeatable; default: all 3)")
    p.add_argument("--mode", default="sim", choices=("sim", "human"))
    p.add_argument("--freeze-tag", help="only our agent's runs from this freeze (config.json freeze_tag)")
    p.add_argument("--since", type=_date,
                   help="only runs started on or after this date (YYYY-MM-DD); in human mode, the user study's "
                        "first day leaves out case 3's stored recording run (OD19)")
    p.add_argument("--out", help="folder for comparison_<mode>.md and .json (default: runs/)")
    args = p.parse_args(argv)
    data = build(tuple(args.case or TEST_CASES), args.mode, runs_dir=RUNS_DIR, cases_dir=CASES_DIR,
                 freeze_tag=args.freeze_tag, since=args.since)
    out = Path(args.out) if args.out else RUNS_DIR
    out.mkdir(parents=True, exist_ok=True)
    md, js = out / f"comparison_{args.mode}.md", out / f"comparison_{args.mode}.json"
    md.write_text(render(data))
    js.write_text(json.dumps(data, indent=2) + "\n")
    for w in data["warnings"]:
        print(f"warning: {w}", file=sys.stderr)
    print(f"Wrote {md} and {js}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
