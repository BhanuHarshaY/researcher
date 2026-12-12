"""The cost dashboard (DESIGN.md §9, OD22): spending against the Claude and Gemini budgets, what each
calibration run cost, and what the rest of the Claude plan costs at that rate.

    python -m harness.metrics.cost_dashboard                       # every run folder under runs/
    python -m harness.metrics.cost_dashboard --claude-spent 14.20  # the console's figure for money spent
    python -m harness.metrics.cost_dashboard --per-run-usd 2.40    # what if a proposed run costs $2.40
    python -m harness.metrics.cost_dashboard --out runs/_costs     # also write dashboard.md and dashboard.json

Free: it reads run folders and makes no API calls. Each model call is priced as cost.json prices it
(harness/llm/pricing.py): the agent and sim user from trajectory.json, the judge from judgments.json.
So it sees only the runs on this disk, and only the judge calls in each run's judgments.json (a full
rescore replaces them). The consoles have the full record: --claude-spent and --gemini-spent take it.

Where a call's cost goes:
- The model decides the budget: claude-* calls count against Claude's $55, gemini-* calls against the
  $40 Gemini cap, and fake calls cost nothing.
- Runs that started before the budgets (1 Dec 2026, OD22) were paid for before them. Their judge calls
  sent through the Batch API came later: those are the judge additions for stored runs.
- After that, the run decides the item. A proposed sim run with the agent on Claude is a final run on
  a test case and a calibration run on any other case but _toy. A human session on a test case with
  the agent on Claude is the user study (§8), and human sessions on Gemini are the interface pilot.
  Other Claude calls (a dev run scored by the Claude judge, a _toy run) are "checks and other"; other
  Gemini calls are development.

The projection prices what the Claude plan (§9) still has to do. A proposed run's agent and sim user
come from complete proposed sim runs on Claude (calibration and final), and its judge, at Batch prices,
from proposed runs the Claude judge scored. Where nothing is measured yet, §9's estimates stand in, and
the output says which is which. If the rest doesn't fit, it applies §9's cut order and says how many
final runs the money left buys.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

from ..config import REPO_ROOT, RUNS_DIR, TEST_CASES, load_models
from ..llm.pricing import row_cost, usage_rows

BUDGET_START = "2026-12-01"          # OD22, decided 1 Dec 2026
CLAUDE_BUDGET_USD = 55.0             # $15, plus the $40 top-up before the calibration runs
GEMINI_CAP_USD = 40.0                # the spending cap on $75 of Gemini credits

# DESIGN.md §9, the Claude plan in $: the required items, the user study and the reserve
PLAN_USD = {"calibration": 7.0, "final": 25.5, "judge_additions": 2.0, "sensitivity": 2.5,
            "user_study": 7.0, "reserve": 11.0}
CALIBRATION_RUNS = 5                 # 4–5; the cut order's step 3 makes it 4
FINAL_RUNS_PER_CASE = 5
SENSITIVITY_RUNS = 15                # OD9: our agent's final runs, judged again with the gate messages
STUDY_SESSIONS = 6                   # the 3-participant minimum, each using both systems
SESSION_USD = 1.15                   # §9's estimate per session
MIN_PARTICIPANTS, MAX_PARTICIPANTS = 3, 6
DESIGN_RUN_USD = {"agent": 1.55, "sim_user": 0.07, "judge": 0.15}   # §9, one proposed sim run at case 1 size

LABELS = {
    "calibration": "Calibration on the dev case",
    "final": "Final proposed runs (5 per case)",
    "judge_additions": "Judge additions for stored runs (Batch)",
    "sensitivity": "Sensitivity re-judge (OD9)",
    "user_study": "User study, 3-participant minimum",
    "other": "Checks and other",
    "development": "Development",
    "interface_pilot": "Interface pilot (human sessions)",
}
CLAUDE_ITEMS = ("calibration", "final", "judge_additions", "sensitivity", "user_study", "other")
GEMINI_ITEMS = ("development", "interface_pilot")
ERROR_EVENTS = ("error", "agent_error", "sim_user_error")
ROLES = ("agent", "sim_user", "judge")


def provider_of(model) -> str:
    """claude, gemini, fake or other, from the model name."""
    name = str(model or "")
    for provider in ("claude", "gemini"):
        if name.startswith(provider):
            return provider
    return "fake" if name == "fake" else "other"


def run_kind(cfg: dict) -> str:
    """The §9 item a run belongs to after the budget start: calibration, final, user_study, pilot or dev.
    User-study sessions are on the test cases (§8); the interface pilot is the human sessions on Gemini."""
    on = provider_of(cfg.get("agent_model"))
    if cfg.get("mode") == "human":
        if on == "gemini":
            return "pilot"
        return "user_study" if on == "claude" and cfg.get("case") in TEST_CASES else "dev"
    if cfg.get("agent") == "proposed" and cfg.get("mode") == "sim" and on == "claude":
        if cfg.get("case") in TEST_CASES:
            return "final"
        if cfg.get("case") and cfg.get("case") != "_toy":
            return "calibration"
    return "dev"


def run_status(cfg: dict, events: list) -> str:
    if cfg.get("stopped_by_cost") or any(e.get("type") == "stopped_by_cost" for e in events):
        return "stopped by cost"
    end = next((e for e in reversed(events) if e.get("type") == "run_end"), None)
    if end is None:
        return "no run_end"
    if end.get("ok"):
        return "done"
    return "aborted" if any(e.get("type") == "user_aborted" for e in events) else "failed"


def run_flags(events: list) -> dict:
    fallbacks = Counter(str(e.get("reason") or "unknown") for e in events if e.get("type") == "sim_gate_fallback")
    return {"sim_gate_fallbacks": dict(sorted(fallbacks.items())),
            "llm_fallbacks": sum(1 for e in events if e.get("type") == "llm_fallback"),
            "errors": sum(1 for e in events if e.get("type") in ERROR_EVENTS)}


def _shown(path: Path) -> str:
    try:
        return str(Path(path).resolve().relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def find_runs(roots) -> list[Path]:
    """Run folders (those with a trajectory.json) at or under each root."""
    found = set()
    for root in map(Path, roots):
        if (root / "trajectory.json").is_file():
            found.add(root)
        elif root.is_dir():
            found.update(p.parent for p in root.rglob("trajectory.json"))
    return sorted(found)


def run_costs(rows: list[dict]) -> dict:
    """$ by role as spent, the judge at Batch prices, and the totals (missing_price: a call had no price)."""
    c = {"agent": 0.0, "sim_user": 0.0, "judge": 0.0, "judge_batch": 0.0, "missing_price": False}
    for row in rows:
        if row["usd"] is None:
            c["missing_price"] = True
            continue
        c[row["role"]] += row["usd"]
        if row["role"] == "judge":
            c["judge_batch"] += row["usd_batch"]
    c["total"] = c["agent"] + c["sim_user"] + c["judge"]
    c["total_batch"] = c["agent"] + c["sim_user"] + c["judge_batch"]
    c["scored"] = any(row["role"] == "judge" for row in rows)
    return c


def load_run(run_dir, prices: dict) -> dict:
    run_dir = Path(run_dir)
    cfg_path = run_dir / "config.json"
    cfg = json.loads(cfg_path.read_text()) if cfg_path.is_file() else {}
    events = json.loads((run_dir / "trajectory.json").read_text())
    rows = []
    for row in usage_rows(run_dir):
        role = row.get("role") if row.get("role") in ROLES else "agent"
        row = {**row, "role": role}
        price = prices.get(row.get("model"))
        row["usd"] = None if price is None else row_cost(row, price)
        row["usd_batch"] = (None if price is None else
                            row_cost({**row, "batch": True}, price) if role == "judge" else row["usd"])
        rows.append(row)
    started = cfg.get("started_at") or next((e["ts"] for e in events if e.get("ts")), None)
    before = bool(started) and str(started)[:10] < BUDGET_START
    return {"path": _shown(run_dir), "set": _shown(run_dir.parent), "case": cfg.get("case"),
            "agent": cfg.get("agent"), "mode": cfg.get("mode"), "agent_model": cfg.get("agent_model"),
            "started_at": started, "has_config": bool(cfg), "before_budget": before,
            "kind": "stored" if before else run_kind(cfg), "status": run_status(cfg, events),
            "flags": run_flags(events), "rows": rows, "cost": run_costs(rows)}


def item_of(run: dict, row: dict) -> tuple[str, str] | None:
    """(budget, item) for one model call; None when it counts against neither budget."""
    budget = provider_of(row.get("model"))
    if budget not in ("claude", "gemini"):
        return None
    if run["before_budget"]:
        if budget == "claude" and row["role"] == "judge" and row.get("batch"):
            return budget, "judge_additions"
        return budget, "before_budget"
    if budget == "gemini":
        return budget, "interface_pilot" if run["kind"] == "pilot" else "development"
    return budget, run["kind"] if run["kind"] in ("calibration", "final", "user_study") else "other"


def spending(runs: list[dict]) -> tuple[dict, dict, dict]:
    """$ and runs per (budget, item), and the calls with no price per model."""
    usd, runs_of, unpriced = defaultdict(float), defaultdict(set), defaultdict(set)
    for run in runs:
        for row in run["rows"]:
            key = item_of(run, row)
            if key is None:
                continue
            if row["usd"] is None:
                unpriced[str(row.get("model"))].add(run["path"])
                continue
            usd[key] += row["usd"]
            runs_of[key].add(run["path"])
    return usd, runs_of, unpriced


def per_run_basis(runs: list[dict], per_run_usd: float | None = None) -> dict:
    """The cost of one proposed run for the projection, and of its sensitivity re-judge, with sources."""
    done = [r for r in runs if r["kind"] in ("calibration", "final") and r["status"] == "done"
            and not r["cost"]["missing_price"]]
    if done:
        agent_sim = mean(r["cost"]["agent"] + r["cost"]["sim_user"] for r in done)
        agent_sim_src = f"measured on {len(done)} complete proposed run{'s' * (len(done) != 1)} on Claude"
    else:
        agent_sim = DESIGN_RUN_USD["agent"] + DESIGN_RUN_USD["sim_user"]
        agent_sim_src = "§9's estimate: no complete proposed run on Claude here yet"
    judged = []
    for r in runs:
        if r["agent"] != "proposed" or r["before_budget"]:
            continue
        rows = [x for x in r["rows"] if x["role"] == "judge" and provider_of(x.get("model")) == "claude"
                and x["usd_batch"] is not None]
        if rows:   # the sensitivity re-judge repeats the steps that read the conversation: all but the claims
            judged.append((sum(x["usd_batch"] for x in rows),
                           sum(x["usd_batch"] for x in rows if not str(x.get("tag") or "").startswith("claims"))))
    if judged:
        judge, sensitivity = mean(j for j, _ in judged), mean(s for _, s in judged)
        judge_src = f"measured on {len(judged)} proposed run{'s' * (len(judged) != 1)} the Claude judge scored"
        sensitivity_src = f"the judge's conversation steps, measured on {len(judged)} run{'s' * (len(judged) != 1)}"
    else:
        judge, sensitivity = DESIGN_RUN_USD["judge"], PLAN_USD["sensitivity"] / SENSITIVITY_RUNS
        judge_src = sensitivity_src = "§9's estimate"
    return {"agent_sim": agent_sim, "agent_sim_source": agent_sim_src, "judge": judge, "judge_source": judge_src,
            "sensitivity_per_run": sensitivity, "sensitivity_source": sensitivity_src, "override": per_run_usd,
            "per_run": per_run_usd if per_run_usd is not None else agent_sim + judge}


def project(runs: list[dict], additions_spent: float, spent: float, budget: float,
            per_run_usd: float | None = None, calibration_runs: int = CALIBRATION_RUNS) -> dict:
    """What the rest of the Claude plan costs, whether it fits, and §9's cut order if it doesn't."""
    basis = per_run_basis(runs, per_run_usd)
    per_run = basis["per_run"]
    cal_done = sum(1 for r in runs if r["kind"] == "calibration" and r["status"] == "done")
    final_done = Counter(r["case"] for r in runs if r["kind"] == "final" and r["status"] == "done")
    sessions = [r for r in runs if r["kind"] == "user_study" and r["status"] == "done"
                and not r["cost"]["missing_price"]]
    session_usd = mean(r["cost"]["total_batch"] for r in sessions) if sessions else SESSION_USD
    cal_left = max(0, calibration_runs - cal_done)
    final_left = sum(max(0, FINAL_RUNS_PER_CASE - final_done[c]) for c in TEST_CASES)
    study_left = max(0, STUDY_SESSIONS - len(sessions))
    lines = [
        {"item": "calibration", "units": cal_left, "usd": cal_left * per_run},
        {"item": "final", "units": final_left, "usd": final_left * per_run},
        {"item": "sensitivity", "units": SENSITIVITY_RUNS, "usd": SENSITIVITY_RUNS * basis["sensitivity_per_run"]},
        {"item": "judge_additions", "units": None,
         "usd": max(0.0, PLAN_USD["judge_additions"] - additions_spent)},
        {"item": "user_study", "units": study_left, "usd": study_left * session_usd},
    ]
    need, left = sum(line["usd"] for line in lines), budget - spent
    out = {"basis": basis, "session_usd": session_usd,
           "session_source": (f"measured on {len(sessions)} session{'s' * (len(sessions) != 1)}" if sessions
                              else "§9's estimate"),
           "calibration_done": cal_done, "final_done": {c: final_done[c] for c in TEST_CASES},
           "sessions_done": len(sessions), "lines": lines, "need": need, "spent": spent, "budget": budget,
           "left": left}
    if need <= left + 1e-9:
        spare = left - need
        extra = int(spare // (2 * session_usd)) if session_usd > 0 else MAX_PARTICIPANTS - MIN_PARTICIPANTS
        out.update(fits=True, spare=spare, extra_participants=min(MAX_PARTICIPANTS - MIN_PARTICIPANTS, extra))
        return out
    # §9's cut order: 1. the user study at the 3-participant minimum and 2. the reserve spent are already
    # how `need` is counted; 3. use 4 calibration runs instead of 5.
    cut = (cal_left - max(0, 4 - cal_done)) * per_run if calibration_runs > 4 and cal_left > 0 else 0.0
    need_after = need - cut
    affordable = final_left
    if need_after > left + 1e-9:
        money_for_final = left - (need_after - final_left * per_run)
        affordable = (0 if per_run <= 0 or money_for_final <= 0 else
                      min(final_left, math.floor(money_for_final / per_run + 1e-9)))
    out.update(fits=False, short=need - left, calibration_cut=cut, need_after_cuts=need_after,
               short_after_cuts=max(0.0, need_after - left), final_left=final_left, final_affordable=affordable)
    return out


def run_sets(runs: list[dict]) -> list[dict]:
    sets = defaultdict(list)
    for r in runs:
        sets[r["set"]].append(r)
    out = []
    for name, rs in sorted(sets.items()):
        priced = [r for r in rs if not r["cost"]["missing_price"]]
        days = sorted({str(r["started_at"])[:10] for r in rs if r["started_at"]})
        out.append({"set": name, "runs": len(rs), "agent_models": sorted({str(r["agent_model"]) for r in rs}),
                    "started": days[0] if len(days) == 1 else f"{days[0]} to {days[-1]}" if days else None,
                    "priced_runs": len(priced),
                    "per_run": mean(r["cost"]["total"] for r in priced) if priced else None,
                    "per_run_batch_judge": mean(r["cost"]["total_batch"] for r in priced) if priced else None})
    return out


def build(roots, *, prices: dict | None = None, claude_spent: float | None = None,
          gemini_spent: float | None = None, claude_budget: float = CLAUDE_BUDGET_USD,
          per_run_usd: float | None = None, calibration_runs: int = CALIBRATION_RUNS,
          now: datetime | None = None) -> dict:
    """The dashboard's data. Reads run folders only (prices default to config/models.yaml's)."""
    if prices is None:
        prices = load_models().get("prices_usd_per_mtok") or {}
    warnings, runs = [], []
    for d in find_runs(roots):
        try:
            runs.append(load_run(d, prices))
        except (OSError, ValueError, KeyError, TypeError) as e:
            warnings.append(f"{_shown(d)}: skipped ({type(e).__name__}: {e})")
    usd, runs_of, unpriced = spending(runs)
    for model, paths in sorted(unpriced.items()):
        warnings.append(f"no price for {model} in config/models.yaml: {len(paths)} run(s) leave those calls out")
    unverified = sorted({str(row.get("model")) for r in runs for row in r["rows"]
                         if (prices.get(row.get("model")) or {}).get("verify")})
    if unverified:
        warnings.append(f"prices still marked verify in config/models.yaml: {', '.join(unverified)}")
    for r in runs:
        if not r["has_config"]:
            warnings.append(f"{r['path']}: no config.json, so it counts as checks and other, or development")
        elif not r["started_at"]:
            warnings.append(f"{r['path']}: no start time, so it counts as after the budget start")

    def budget_block(name: str, items: tuple, console: float | None, total: float) -> dict:
        on_disk = sum(usd[(name, i)] for i in items)
        spent = console if console is not None else on_disk
        return {"items": {i: {"usd": usd[(name, i)], "runs": len(runs_of[(name, i)])} for i in items},
                "on_disk": on_disk, "console": console, "spent": spent, "budget": total, "left": total - spent,
                "before_budget": {"usd": usd[(name, "before_budget")],
                                  "runs": len(runs_of[(name, "before_budget")])}}

    claude = budget_block("claude", CLAUDE_ITEMS, claude_spent, claude_budget)
    gemini = budget_block("gemini", GEMINI_ITEMS, gemini_spent, GEMINI_CAP_USD)
    calibration = [{"path": r["path"], "status": r["status"], "flags": r["flags"],
                    **{k: r["cost"][k] for k in ("agent", "sim_user", "judge", "judge_batch", "total",
                                                 "total_batch", "scored", "missing_price")},
                    "judge_rows_batch": all(x.get("batch") for x in r["rows"] if x["role"] == "judge")}
                   for r in runs if r["kind"] == "calibration"]
    projection = project(runs, usd[("claude", "judge_additions")], claude["spent"], claude_budget,
                         per_run_usd, calibration_runs)
    return {"generated_at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M UTC"),
            "roots": [_shown(r) for r in map(Path, roots)], "runs": len(runs),
            "claude": claude, "gemini": gemini, "calibration": calibration, "projection": projection,
            "run_sets": run_sets(runs), "warnings": warnings}


def _usd(x) -> str:
    return "n/a" if x is None else f"{x:,.2f}"


def _notes(flags: dict) -> str:
    parts = [f"gate fallbacks: {', '.join(f'{k} {v}' for k, v in flags['sim_gate_fallbacks'].items())}"
             if flags["sim_gate_fallbacks"] else "",
             f"LLM fallbacks: {flags['llm_fallbacks']}" if flags["llm_fallbacks"] else "",
             f"errors: {flags['errors']}" if flags["errors"] else ""]
    return "; ".join(p for p in parts if p)


def render(d: dict) -> str:
    c, g, p = d["claude"], d["gemini"], d["projection"]
    roots = ", ".join(d["roots"])
    out = ["# Cost dashboard", "",
           f"Generated {d['generated_at']} from {d['runs']} run folders under {roots}. It reads files only. "
           "Calls are priced from each run's usage records, so this covers the runs on this disk and each "
           "run's latest scoring. The consoles have the full record.", "",
           f"## Claude: ${_usd(c['budget'])} budget", "",
           "| Item | Plan $ | Spent $ | Runs |", "|---|---:|---:|---:|"]
    for item in CLAUDE_ITEMS:
        row = c["items"][item]
        plan = _usd(PLAN_USD[item]) if item in PLAN_USD else "–"
        spent = "not tracked yet" if item == "sensitivity" else _usd(row["usd"])
        out.append(f"| {LABELS[item]} | {plan} | {spent} | {'' if item == 'sensitivity' else row['runs']} |")
    out += [f"| Reserve | {_usd(PLAN_USD['reserve'])} | | |",
            f"| **Total** | **{_usd(sum(PLAN_USD.values()))}** | **{_usd(c['on_disk'])}** | |", ""]
    if c["console"] is None:
        out.append(f"Spent: ${_usd(c['spent'])}, from the runs on this disk. Left: ${_usd(c['left'])} of "
                   f"${_usd(c['budget'])}. For the real balance, pass the console's figure with --claude-spent.")
    elif c["spent"] >= c["on_disk"]:
        out.append(f"Spent: ${_usd(c['spent'])} by the console (${_usd(c['on_disk'])} of it is on this disk, "
                   f"${_usd(c['spent'] - c['on_disk'])} isn't). Left: ${_usd(c['left'])} of ${_usd(c['budget'])}.")
    else:
        out.append(f"Spent: ${_usd(c['spent'])} by the console, but the runs on this disk add up to "
                   f"${_usd(c['on_disk'])}: the console's figure may be out of date. Left: ${_usd(c['left'])} of "
                   f"${_usd(c['budget'])}.")
    out.append(f"Before the budget (not counted): ${_usd(c['before_budget']['usd'])} on "
               f"{c['before_budget']['runs']} runs.")
    out += ["", f"## Gemini: ${_usd(g['budget'])} cap (of $75 in credits)", "",
            "| Item | Spent $ | Runs |", "|---|---:|---:|"]
    for item in GEMINI_ITEMS:
        out.append(f"| {LABELS[item]} | {_usd(g['items'][item]['usd'])} | {g['items'][item]['runs']} |")
    source = "from the runs on this disk" if g["console"] is None else "by the console"
    out += ["", f"Spent: ${_usd(g['spent'])}, {source}. Left under the cap: ${_usd(g['left'])}.", "",
            "## Calibration runs", ""]
    if not d["calibration"]:
        out.append("None on this disk yet: proposed sim runs on Claude on the dev case.")
    else:
        out += ["| Run | Status | Agent $ | Sim user $ | Judge $ | Total $ | Total, judge at Batch prices $ | Notes |",
                "|---|---|---:|---:|---:|---:|---:|---|"]
        for r in d["calibration"]:
            judge = (_usd(r["judge"]) + ("" if r["judge_rows_batch"] else " (not Batch)")) if r["scored"] \
                else "not scored"
            notes = _notes(r["flags"]) + ("; a call had no price" if r["missing_price"] else "")
            out.append(f"| {r['path']} | {r['status']} | {_usd(r['agent'])} | {_usd(r['sim_user'])} | {judge} | "
                       f"{_usd(r['total'])} | {_usd(r['total_batch'])} | {notes.strip('; ')} |")
    b = p["basis"]
    out += ["", "## Projection: the rest of the Claude plan", ""]
    if b["override"] is not None:
        out.append(f"Per proposed run: ${_usd(b['per_run'])} (--per-run-usd). For comparison, the agent and sim "
                   f"user come to ${_usd(b['agent_sim'])} ({b['agent_sim_source']}) and the judge to "
                   f"${_usd(b['judge'])} at Batch prices ({b['judge_source']}).")
    else:
        out.append(f"Per proposed run: ${_usd(b['per_run'])}. The agent and sim user come to "
                   f"${_usd(b['agent_sim'])} ({b['agent_sim_source']}), and the judge to ${_usd(b['judge'])} "
                   f"at Batch prices ({b['judge_source']}).")
    n = {line["item"]: line["units"] for line in p["lines"]}
    units = {"calibration": f"{n['calibration']} runs", "final": f"{n['final']} runs",
             "sensitivity": f"{n['sensitivity']} runs at ${_usd(b['sensitivity_per_run'])} ({b['sensitivity_source']})",
             "judge_additions": f"plan ${_usd(PLAN_USD['judge_additions'])} less what's spent",
             "user_study": f"{n['user_study']} sessions at ${_usd(p['session_usd'])} ({p['session_source']})"}
    out += ["", "| Still to do | How much | $ |", "|---|---|---:|"]
    for line in p["lines"]:
        label = "Judge additions left" if line["item"] == "judge_additions" else LABELS[line["item"]]
        out.append(f"| {label} | {units[line['item']]} | {_usd(line['usd'])} |")
    out += [f"| **Total** | | **{_usd(p['need'])}** |", ""]
    if p["fits"]:
        each, extra = _usd(2 * p["session_usd"]), p["extra_participants"]
        room = (f"enough for {extra} more participant{'s' * (extra != 1)} (${each} each, up to "
                f"{MAX_PARTICIPANTS} in all)" if extra else f"not enough for a fourth participant (${each})")
        out.append(f"Money left: ${_usd(p['left'])}. **It fits**, with ${_usd(p['spare'])} to spare: {room}.")
    else:
        out += [f"Money left: ${_usd(p['left'])}. **Short by ${_usd(p['short'])}.** §9's cut order:", "",
                "1. Keep the user study at the 3-participant minimum: already assumed above.",
                "2. Spend the rest of the reserve: already assumed, nothing is held back.",
                f"3. Use 4 calibration runs instead of 5: saves ${_usd(p['calibration_cut'])}."
                if p["calibration_cut"] else "3. Use 4 calibration runs instead of 5: nothing left to save there.",
                ""]
        if p["short_after_cuts"] > 0:
            per_case = (f", {p['final_affordable'] // len(TEST_CASES)} per case"
                        if p["final_left"] == FINAL_RUNS_PER_CASE * len(TEST_CASES) else "")
            out.append(f"Still short by ${_usd(p['short_after_cuts'])}: the money left buys "
                       f"{p['final_affordable']} of the {p['final_left']} final runs still to do{per_case}.")
        else:
            out.append("With the cuts, it fits.")
    out += ["", "## All run folders", "",
            "| Run set | Runs | Agent model | Started | $ per run | $ per run, judge at Batch prices |",
            "|---|---:|---|---|---:|---:|"]
    for s in d["run_sets"]:
        out.append(f"| {s['set']} | {s['runs']} | {', '.join(s['agent_models'])} | {s['started'] or '?'} | "
                   f"{_usd(s['per_run'])} | {_usd(s['per_run_batch_judge'])} |")
    if d["warnings"]:
        out += ["", "## Warnings", ""] + [f"- {w}" for w in d["warnings"]]
    return "\n".join(out) + "\n"


def _jsonable(d: dict) -> dict:
    return json.loads(json.dumps(d, default=str), parse_float=lambda s: round(float(s), 6))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="The cost dashboard: spending against the Claude and Gemini "
                                            "budgets and the projection for the rest (free; no API calls).")
    p.add_argument("roots", nargs="*", help="run folders, or folders to search for them (default: runs/)")
    p.add_argument("--claude-spent", type=float,
                   help="Claude spending so far in $, from the console (default: what the runs here cost)")
    p.add_argument("--gemini-spent", type=float, help="Gemini spending so far in $, from the console")
    p.add_argument("--claude-budget", type=float, default=CLAUDE_BUDGET_USD,
                   help="the Claude budget in $ (default 55, OD22, which counts the $40 top-up)")
    p.add_argument("--per-run-usd", type=float,
                   help="what if one proposed run costs this much (agent, sim user and judge at Batch prices)")
    p.add_argument("--calibration-runs", type=int, default=CALIBRATION_RUNS,
                   help="calibration runs planned in all, done ones included (default 5; §9 allows 4)")
    p.add_argument("--out", help="also write dashboard.md and dashboard.json to this folder")
    args = p.parse_args(argv)
    for flag in ("claude_spent", "gemini_spent", "claude_budget", "per_run_usd", "calibration_runs"):
        if getattr(args, flag) is not None and getattr(args, flag) < 0:
            p.error(f"--{flag.replace('_', '-')} can't be negative")
    roots = [Path(r) for r in args.roots] or [RUNS_DIR]
    missing = [str(r) for r in roots if not r.exists()]
    if missing:
        p.error(f"no such folder: {', '.join(missing)}")
    data = build(roots, claude_spent=args.claude_spent, gemini_spent=args.gemini_spent,
                 claude_budget=args.claude_budget, per_run_usd=args.per_run_usd,
                 calibration_runs=args.calibration_runs)
    text = render(data)
    print(text, end="")
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "dashboard.md").write_text(text)
        (out / "dashboard.json").write_text(json.dumps(_jsonable(data), indent=2) + "\n")
        print(f"wrote {out / 'dashboard.md'} and {out / 'dashboard.json'}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
