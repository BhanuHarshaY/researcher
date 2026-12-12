"""cost_usd from token usage and prices_usd_per_mtok (config/models.yaml).

    python -m harness.llm.pricing runs/<case>/<agent>/<mode>/<run> [...]   # free; prints the cost

Run cost = agent + sim user (usage events in trajectory.json) + judge
(judge_usage in judgments.json, priced at its judge_model). Usage counts:
input_tokens is the uncached input; cache reads and cache writes (5-minute
TTL) have their own prices, falling back to the input price when the table
has none. A model missing from the table makes the total null and is listed.
Usage marked "batch": true (judge calls sent through the Message Batches API,
harness/metrics/batch.py) costs half.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..config import load_models

ROLES = ("agent", "sim_user", "judge")
BATCH_DISCOUNT = 0.5  # Message Batches API: half the standard price


def row_cost(row: dict, price: dict) -> float:
    per = 1_000_000
    cost = (
        (row.get("input_tokens") or 0) * price["input"]
        + (row.get("output_tokens") or 0) * price["output"]
        + (row.get("cache_read_input_tokens") or 0) * price.get("cache_read", price["input"])
        + (row.get("cache_creation_input_tokens") or 0) * price.get("cache_write_5m", price["input"])
    ) / per
    return cost * BATCH_DISCOUNT if row.get("batch") else cost


def cost_usd(rows: list[dict], prices: dict) -> dict:
    """rows: [{role, model, input_tokens, output_tokens, cache_read_input_tokens,
    cache_creation_input_tokens}]. Returns totals by role and overall; a role
    (and the total) is null when one of its models has no price."""
    by_role: dict = {r: 0.0 for r in ROLES}
    missing, unverified, unpriced_roles = set(), set(), set()
    for row in rows:
        role = row.get("role") or "agent"
        price = prices.get(row.get("model"))
        if price is None:
            missing.add(str(row.get("model")))
            unpriced_roles.add(role)
            continue
        if price.get("verify"):
            unverified.add(row["model"])
        by_role[role] = by_role.get(role, 0.0) + row_cost(row, price)
    by_role = {k: (None if k in unpriced_roles else round(v, 6)) for k, v in by_role.items()}
    total = None if missing else round(sum(by_role.values()), 6)
    return {"cost_usd": total, "by_role": by_role, "missing_prices": sorted(missing),
            "unverified_prices": sorted(unverified)}


def usage_rows(run_dir: str | Path) -> list[dict]:
    run_dir = Path(run_dir)
    events = json.loads((run_dir / "trajectory.json").read_text())
    rows = [{k: e.get(k) for k in ("role", "model", "input_tokens", "output_tokens",
                                   "cache_read_input_tokens", "cache_creation_input_tokens")}
            for e in events if e.get("type") == "usage"]
    jpath = run_dir / "judgments.json"
    if jpath.exists():
        j = json.loads(jpath.read_text())
        rows += [{**u, "role": "judge", "model": j.get("judge_model")} for u in j.get("judge_usage") or []]
    return rows


def run_cost(run_dir: str | Path, prices: dict | None = None) -> dict:
    if prices is None:
        prices = load_models().get("prices_usd_per_mtok") or {}
    return cost_usd(usage_rows(run_dir), prices)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="cost_usd of stored runs (free; no API calls).")
    p.add_argument("run_dirs", nargs="+")
    args = p.parse_args(argv)
    for d in args.run_dirs:
        c = run_cost(d)
        total = "n/a" if c["cost_usd"] is None else f"${c['cost_usd']:.4f}"
        parts = ", ".join(f"{k} " + ("n/a" if v is None else f"${v:.4f}") for k, v in c["by_role"].items())
        extra = f"  (no price for {c['missing_prices']})" if c["missing_prices"] else ""
        extra += f"  (unverified prices: {c['unverified_prices']})" if c["unverified_prices"] else ""
        print(f"{d}: {total}  [{parts}]{extra}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
