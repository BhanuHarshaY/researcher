"""report_preference (DESIGN.md §7.2, §7.3): a blind pairwise judge on the two agents' final reports, asked in
both orders, with ties allowed.

    python -m harness.metrics.preference --dry-run                        # free: what a batch would carry
    python -m harness.metrics.preference                                  # paid: submit or collect, then exit
    python -m harness.metrics.preference --wait --case case3_field_map    # stay until the files are written

Sim mode, where the script says which messages ask for the report:
- **Final report:** the agent's last non-empty chat reply to a request for the report itself: the opening
  request, or a scripted followup of kind criteria_reveal, criteria_change or final_section (a criteria change
  the scorer finds without a kind counts too). Replies to the probes (why not X, list your exclusions, which
  papers did you drop) are answers, not reports. A run without such a reply has no report: it loses to a run
  that has one, and two runs without one tie, with no judge call.
- **What the judge sees:** the researcher's requests as the case's script words them (the opening request and
  the followups that aren't probes) and the two reports as Report A and Report B. It is never told which agent
  wrote which, and it doesn't see the papers: claim_support_rate covers whether the claims hold.
- **Pairs:** every report of ours against every report of the baseline (--pairs matched: run i against run i
  only), each pair asked twice with the order swapped.
- **Scores:** a pair scores 1 when ours is preferred, 0.5 for a tie and 0 when the baseline is, averaged over
  the two orders, so a pair where the order decided the verdict comes out 0.5 (counted as an order flip). Each
  run's score is the mean over its pairs from its own agent's side, so the two agents' means add up to 1.
  report_preference is ours over all pairs.

The calls go through the Message Batches API with score --batch's store, in one round. Exit status: 0 when
written (or after a dry run), 1 when a judge call failed twice, 2 while the batch is processing (rerun the same
command later, or add --wait), 3 at the MAX_ROUNDS safety stop. Writes runs/<case>/report_preference_sim.json,
which harness.metrics.compare puts in the case table.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

from ..config import CASES_DIR, RUNS_DIR, TEST_CASES, load_models
from ..llm.pricing import cost_usd
from . import core
from .batch import MAX_ROUNDS, POLL_SECONDS, BatchJudge, BatchStore, PendingJudgeCall, _collect
from .compare import AGENTS, PREFERENCE_FILE, _date, load_agent_runs
from .judge import JudgeError

MODE = "sim"
REPORT_KINDS = ("criteria_reveal", "criteria_change", "final_section")
PROBES = ("why_excluded", "exclusion_list", "drop_list")
VERDICTS = ("A", "B", "tie")


def report_turns(case: dict) -> set[int]:
    """User turns whose message asks for the report itself (followup after_turn n is user turn n + 1)."""
    turns = {1} | {int(f["after_turn"]) + 1 for f in (case.get("script") or {}).get("followups") or []
                   if f.get("kind") in REPORT_KINDS}
    change = core.classify_followups(case)["criteria_change"]
    return turns | {change["user_turn"]} if change else turns


def final_report(events: list[dict], turns: set[int]) -> dict | None:
    """The agent's last non-empty chat reply in a report turn, as {"turn", "text"}; None if it has none."""
    for t in reversed(core.conversation(events)):
        if t["turn"] in turns and (t["agent"] or "").strip():
            return {"turn": t["turn"], "text": t["agent"]}
    return None


def requests(case: dict) -> list[str]:
    """What the researcher asked of the report, as the case's script words it: the opening request and every
    scripted followup that isn't a probe. A probe names a paper picked at run time, so its words differ by run."""
    fu = core.classify_followups(case)
    probes = {fu[k]["user_turn"] for k in PROBES if fu.get(k)}
    return [case["initial_prompt"].strip()] + [
        f["message"].strip() for f in (case.get("script") or {}).get("followups") or []
        if int(f["after_turn"]) + 1 not in probes and f.get("kind") not in PROBES]


def load_reports(case: str, runs_dir: Path, cases_dir: Path, freeze_tag: str | None = None,
                 since: str | None = None) -> dict:
    """The case's requests and each agent's final reports, {agent: {run name: report or None}}, for the runs
    harness.metrics.compare compares (the same --freeze-tag and --since)."""
    spec = yaml.safe_load((cases_dir / case / "case.yaml").read_text())
    turns = report_turns(spec)
    out = {"requests": requests(spec), "report_turns": sorted(turns)}
    for agent in AGENTS:
        runs = load_agent_runs(case, agent, MODE, runs_dir, prices={}, since=since)
        if agent == "proposed" and freeze_tag is not None:
            runs = [r for r in runs if r["freeze_tag"] == freeze_tag]
        out[agent] = {}
        for r in runs:
            events = json.loads((runs_dir / case / agent / MODE / r["name"] / "trajectory.json").read_text())
            out[agent][r["name"]] = final_report(events, turns)
    return out


def _pairs(data: dict, pairs: str) -> list[tuple[str, str]]:
    ours, base = sorted(data["proposed"]), sorted(data["baseline"])
    return list(zip(ours, base)) if pairs == "matched" else [(o, b) for o in ours for b in base]


def compare_pairs(data: dict, judge, pairs: str = "all") -> list[dict]:
    """Every pair, each order answered by the judge where it can be. A request still waiting for its batch is
    left out of its pair (the judge keeps it in `pending`); a failed one is kept as an error."""
    out = []
    for o, b in _pairs(data, pairs):
        ro, rb = data["proposed"][o], data["baseline"][b]
        pair = {"ours": o, "baseline": b, "ours_report_turn": ro and ro["turn"],
                "baseline_report_turn": rb and rb["turn"]}
        if ro is None or rb is None:
            pair["auto"] = ("neither run has a report" if ro is rb else
                            "only ours has a report" if rb is None else "only the baseline has a report")
            pair["score"] = 0.5 if ro is rb else 1.0 if rb is None else 0.0
            out.append(pair)
            continue
        orders = []
        for ours_as in ("A", "B"):
            a, b_ = (ro, rb) if ours_as == "A" else (rb, ro)
            try:
                res = judge.report_preference(data["requests"], a["text"], b_["text"])
            except PendingJudgeCall:
                continue
            except JudgeError as e:
                orders.append({"ours_as": ours_as, "error": str(e)[:300]})
                continue
            v = res.get("preference")
            if v not in VERDICTS:
                orders.append({"ours_as": ours_as, "error": f"unusable verdict: {v!r}"})
                continue
            orders.append({"ours_as": ours_as, "preference": v, "rationale": res.get("rationale", ""),
                           "ours_score": 0.5 if v == "tie" else float(v == ours_as)})
        scores = [x["ours_score"] for x in orders if "ours_score" in x]
        pair.update(orders=orders, score=round(statistics.fmean(scores), 4) if scores else None,
                    order_flip=len(scores) == 2 and (scores[0] - 0.5) * (scores[1] - 0.5) < 0)
        out.append(pair)
    return out


def summarize_pairs(pairs: list[dict]) -> dict:
    scored = [p for p in pairs if p["score"] is not None]
    sides: dict[str, dict[str, list[float]]] = {a: {} for a in AGENTS}
    for p in scored:
        sides["proposed"].setdefault(p["ours"], []).append(p["score"])
        sides["baseline"].setdefault(p["baseline"], []).append(1 - p["score"])
    return {
        "report_preference": round(statistics.fmean(p["score"] for p in scored), 4) if scored else None,
        "n_pairs": len(pairs), "n_scored": len(scored),
        "ours_preferred": sum(p["score"] > 0.5 for p in scored),
        "baseline_preferred": sum(p["score"] < 0.5 for p in scored),
        "even": sum(p["score"] == 0.5 for p in scored),
        "order_flips": sum(bool(p.get("order_flip")) for p in scored),
        "decided_without_judge": sum("auto" in p for p in pairs),
        "judge_errors": sum("error" in x for p in pairs for x in p.get("orders") or []),
        "run_scores": {a: {r: round(statistics.fmean(v), 4) for r, v in sorted(d.items())} for a, d in sides.items()},
    }


def write_preference(path: Path, case: str, data: dict, pairs: list[dict], judge, how: str,
                     freeze_tag: str | None, since: str | None, prices: dict) -> dict:
    usage = [{**u, "role": "judge", "model": judge.model} for u in judge.usage]
    doc = {
        "about": "report_preference (DESIGN.md §7.2): blind pairwise judgments of the two agents' final reports, "
                 "in both orders (harness.metrics.preference). A pair scores 1 when ours is preferred, 0.5 for a "
                 "tie, 0 when the baseline is, averaged over the two orders.",
        "case": case, "mode": MODE, "judge_model": judge.model,
        "written_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "pairs": how, "freeze_tag": freeze_tag, "since": since,
        "requests": data["requests"], "report_turns": data["report_turns"],
        "runs": {a: sorted(data[a]) for a in AGENTS},
        "reports": {a: {r: rep and {"turn": rep["turn"], "chars": len(rep["text"])}
                        for r, rep in sorted(data[a].items())} for a in AGENTS},
        "summary": summarize_pairs(pairs),
        "comparisons": pairs,
        "judge_usage": judge.usage,
        "cost_usd": cost_usd(usage, prices)["cost_usd"],
    }
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    return doc


def preference_batch(cases=TEST_CASES, runs_dir: Path = RUNS_DIR, cases_dir: Path = CASES_DIR, api=None,
                     store: BatchStore | None = None, wait: bool = False, poll_s: float = POLL_SECONDS,
                     model: str | None = None, log=print, dry_run: bool = False, pairs: str = "all",
                     freeze_tag: str | None = None, since: str | None = None, prices: dict | None = None) -> int:
    """report_preference for each case through the Message Batches API. See the module docstring."""
    store = store or BatchStore()
    models = load_models()
    model = model or models["judge_model"]
    if prices is None:
        prices = models.get("prices_usd_per_mtok") or {}
    runs_dir, cases_dir = Path(runs_dir), Path(cases_dir)
    data = {}
    for case in cases:
        d = load_reports(case, runs_dir, cases_dir, freeze_tag, since)
        if d["proposed"] and d["baseline"]:
            data[case] = d
        else:
            log(f"{case}: nothing to compare (runs: baseline {len(d['baseline'])}, ours {len(d['proposed'])})")
    clients = {}

    def batches_api():   # created only when a batch is sent or checked (needs ANTHROPIC_API_KEY)
        if "api" not in clients:
            if api is None:
                import anthropic
                clients["api"] = anthropic.Anthropic(max_retries=5)
            else:
                clients["api"] = api
        return clients["api"]

    sent = 0
    while True:
        if not dry_run and any(not b.get("collected") for b in store.batches()):
            still = _collect(batches_api(), store, log)
            if still:
                if not wait:
                    log(f"{still} batch(es) still processing. Rerun this command later, or add --wait.")
                    return 2
                time.sleep(poll_s)
                continue
        judges = {case: BatchJudge(model, store) for case in data}
        results = {case: compare_pairs(d, judges[case], pairs) for case, d in data.items()}
        pending = {k: p for j in judges.values() for k, p in j.pending.items()}
        if dry_run:
            for case, res in results.items():
                log(f"{case}: {len(res)} pair(s), {sum('auto' in p for p in res)} decided without the judge, "
                    f"{len(judges[case].pending)} request(s) to send")
            chars = sum(len(m["content"]) for p in pending.values() for m in p["messages"])
            log(f"Dry run: {len(pending)} request(s) would go in the next batch ({chars:,} prompt characters, "
                f"about {chars // 4:,} input tokens); nothing was sent or written.")
            return 0
        if pending:
            if sent >= MAX_ROUNDS:
                log(f"Stopped: this call sent {sent} batches and {len(pending)} judge request(s) are still "
                    "unanswered; nothing more was sent.")
                return 3
            sent += 1
            b = batches_api().messages.batches.create(requests=[{"custom_id": k, "params": p}
                                                                for k, p in pending.items()])
            store.save_batches(store.batches() + [{
                "id": b.id, "submitted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "runs": 0, "purpose": "report_preference", "keys": sorted(pending), "collected": False}])
            log(f"batch {b.id} submitted: {len(pending)} report_preference request(s) for {len(data)} case(s).")
            if not wait:
                log("Rerun this command when the batch has ended (up to 24 h), or add --wait.")
                return 2
            time.sleep(poll_s)
            continue
        errors = 0
        for case, res in results.items():
            path = runs_dir / case / PREFERENCE_FILE.format(mode=MODE)
            doc = write_preference(path, case, data[case], res, judges[case], pairs, freeze_tag, since, prices)
            s = doc["summary"]
            errors += s["judge_errors"]
            log(f"{case}: report_preference {s['report_preference']} over {s['n_scored']} pair(s) (ours preferred "
                f"{s['ours_preferred']}, baseline {s['baseline_preferred']}, even {s['even']}; order flips "
                f"{s['order_flips']}; judge errors {s['judge_errors']}): {path}")
        return 1 if errors else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="report_preference: a blind pairwise judge on the final reports of "
                                            "both agents, through the Batch API (paid; --dry-run is free).")
    p.add_argument("--case", action="append", choices=TEST_CASES, help="a test case (repeatable; default: all 3)")
    p.add_argument("--pairs", choices=("all", "matched"), default="all",
                   help="all: every report of ours against every report of the baseline (default); matched: "
                        "run i against run i only, a fifth of the calls with 5 runs each")
    p.add_argument("--freeze-tag", help="only our agent's runs from this freeze (as harness.metrics.compare)")
    p.add_argument("--since", type=_date, help="only runs started on or after this date (YYYY-MM-DD)")
    p.add_argument("--wait", action="store_true", help="stay and check until the files are written")
    p.add_argument("--poll", type=float, default=POLL_SECONDS, help="with --wait: seconds between checks")
    p.add_argument("--dry-run", action="store_true",
                   help="list the requests the batch would carry, then stop (no API call, nothing written)")
    args = p.parse_args(argv)
    return preference_batch(tuple(args.case or TEST_CASES), wait=args.wait, poll_s=args.poll,
                            dry_run=args.dry_run, pairs=args.pairs, freeze_tag=args.freeze_tag, since=args.since)


if __name__ == "__main__":
    sys.exit(main())
