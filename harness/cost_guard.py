"""The run's cost guard (run.py --max-cost-usd; off by default).

It prices every model call's usage event as cost.json does (harness/llm/pricing.row_cost: agent and sim user;
the judge runs after the conversation and isn't counted). Once the run's cost so far passes the limit it
records a stopped_by_cost event, and from then on no model call is made: a guarded client's complete() raises
CostLimitReached before calling the provider. The proposed agent ends that turn with its never-empty code
reply; run_session marks the run stopped_by_cost in config.json. The call that passed the limit has already
been made, so a run can end up to one call's cost over it.

It guards the harness/llm clients (the proposed agent's and the sim user's). The baseline calls the Anthropic
SDK itself and stays unchanged, so the guard isn't offered for it.
"""
from __future__ import annotations

from .llm.base import LLMError
from .llm.pricing import row_cost

COUNTED_ROLES = ("agent", "sim_user")


class CostLimitReached(LLMError):
    """Raised instead of a model call once the run's cost limit is passed."""


class CostGuard:
    def __init__(self, limit_usd: float, prices: dict, recorder, models: list[str]):
        if limit_usd is None or limit_usd < 0:
            raise ValueError("--max-cost-usd must be a non-negative number")
        missing = sorted({m for m in models if m not in prices})
        if missing:
            raise ValueError(f"--max-cost-usd needs a price for {', '.join(missing)} in config/models.yaml")
        self.limit, self.prices, self.recorder = float(limit_usd), prices, recorder
        self.cost, self.tripped = 0.0, False
        chained = recorder.on_event

        def on_event(ev):
            if chained is not None:
                chained(ev)
            self.observe(ev)
        recorder.on_event = on_event

    def observe(self, ev: dict) -> None:
        if ev.get("type") != "usage" or ev.get("role") not in COUNTED_ROLES:
            return
        price = self.prices.get(ev.get("model"))
        if price is not None:
            self.cost += row_cost(ev, price)
        if not self.tripped and self.cost > self.limit:
            self.tripped = True
            self.recorder.event("stopped_by_cost", turn=ev.get("turn"), cost_usd=round(self.cost, 6),
                                max_cost_usd=self.limit)

    def check(self) -> None:
        if self.tripped:
            raise CostLimitReached(f"the run's cost limit was reached (${self.cost:.4f} of "
                                   f"${self.limit:.4f}, --max-cost-usd); no more model calls are made")

    def guard(self, client) -> None:
        """Make client.complete() raise CostLimitReached instead of calling the model once the limit is passed."""
        if client is None or getattr(client, "_cost_guarded", False):
            return
        original = client.complete

        def complete(*args, **kwargs):
            self.check()
            return original(*args, **kwargs)
        client.complete = complete
        client._cost_guarded = True
