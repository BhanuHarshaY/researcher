"""Extra metrics (DESIGN.md §7.2) from the run files alone: no judge calls.

score_run writes them under reward.json["extra_metrics"], for both agents:

    gate_count        gates shown to the user (gate_request events)
    gate_rounds       gate answers given, second rounds included (the "gate interactions" target)
    gate_edits        gate answers that changed something (action "edit"), outline edits included
    gate_items_shown  items shown across gates: criteria, categories, queries, papers and outline
                      sections (reading load)
    gate_time_s       time a person spent answering gates (human mode; null when no person answered)
    empty_replies     agent messages with no text
    cost_usd          agent + sim user + judge, from token usage x prices_usd_per_mtok, priced by
                      harness.llm.pricing (the same total as cost.json)

Gate events are the ones the channel records (harness/channel.py), so gates the
agent approved by itself (responder "auto": the per-turn gate limit, or the
round limit) aren't counted. The baseline has no gates, so its gate metrics are 0.

The §7.2 metrics that need judge labels live elsewhere: drop_list_f1, scope_flag_rate
and interventions (gate_edits plus the researcher's corrections) in score.py (steps 2b,
6 and 7), and the summary-level first_map_overlap in summarize.py. report_preference
compares reports across runs, so it isn't a per-run metric.
"""
from __future__ import annotations

from ..config import load_models
from ..llm.pricing import cost_usd as priced

USAGE_KEYS = ("role", "model", "input_tokens", "output_tokens",
              "cache_read_input_tokens", "cache_creation_input_tokens")


def gate_metrics(events: list[dict]) -> dict:
    requests = [e.get("gate") or {} for e in events if e.get("type") == "gate_request"]
    responses = [e for e in events if e.get("type") == "gate_response"]
    latencies = [r["latency_s"] for r in responses
                 if r.get("responder") == "human" and isinstance(r.get("latency_s"), (int, float))]
    return {
        "gate_count": len(requests),
        "gate_rounds": len(responses),
        "gate_edits": sum(1 for r in responses if r.get("action") == "edit"),
        "gate_items_shown": sum(len(g.get("items") or []) for g in requests),
        "gate_time_s": round(sum(latencies), 2) if latencies else None,
    }


def empty_replies(events: list[dict]) -> int:
    return sum(1 for e in events if e.get("type") == "agent_message" and not (e.get("text") or "").strip())


def run_cost_usd(events: list[dict], prices: dict, judge_usage: list[dict] = (),
                 judge_model: str | None = None) -> float | None:
    """The run's total cost: usage events (agent, sim user) plus the judge's usage at
    judge_model. Null when a model has no price (harness.llm.pricing)."""
    rows = [{k: e.get(k) for k in USAGE_KEYS} for e in events if e.get("type") == "usage"]
    rows += [{**u, "role": "judge", "model": judge_model} for u in judge_usage or []]
    return priced(rows, prices)["cost_usd"]


def extra_metrics(events: list[dict], judge_usage: list[dict] = (), judge_model: str | None = None,
                  prices: dict | None = None) -> dict:
    """All metrics in this module for one run, in names.EXTRA_METRICS order (score.py adds
    drop_list_f1, scope_flag_rate and interventions)."""
    if prices is None:
        prices = load_models().get("prices_usd_per_mtok") or {}
    return {**gate_metrics(events), "empty_replies": empty_replies(events),
            "cost_usd": run_cost_usd(events, prices, judge_usage, judge_model)}
