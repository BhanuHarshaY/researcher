"""Sensitivity check (DESIGN.md §7.1, OD9): our agent's runs re-judged with the chat plus the gates.

    python -m harness.metrics.sensitivity --dry-run runs/<case>/proposed/sim/<run>/ ...   # free: what would be sent
    python -m harness.metrics.sensitivity runs/<case>/proposed/sim/<run>/ ...             # paid: the Batch API
    python -m harness.metrics.sensitivity --wait runs/<case>/proposed/sim/<run>/ ...      # stay until written

The main judgment (reward.json) reads chat messages only. Here each gate the user saw, its text and the
user's answer, goes into the turn where it happened (score_run with_gates, core.conversation_with_gates), and
every judgment that reads the conversation is made again: the paper roles with their status flags (the final
set, the key-paper observation, the sets before the criteria change and before the drop question), the
exclusion probes, the drop list, the scope flags and the correction labels. The claim sample still comes
from chat messages, so its labels are the run's stored ones and claim_support_rate is the same in both.

A judge call whose input the gates don't change (no gate in the turns it reads) gets the stored chat-only
answer: it costs nothing, and a difference between the two results comes from the gates alone. The other
calls go through the Message Batches API with score --batch's store, rounds and exit codes (2 while a batch
is processing: rerun the same command). Each run gets sensitivity.json: both results, the metrics that
changed, the gates inserted, the new calls' usage and cost, and the judgments made with the gates.
reward.json and judgments.json don't change, and the chat-only result stays the primary one.

A run qualifies when it is our agent's, was scored without judge errors, and its stored scoring replays
unchanged with the current scoring code (harness.metrics.replay): the chat-only answers come from that replay.
Otherwise nothing is sent and the runs to fix are listed (exit status 1).
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from ..config import load_models
from ..llm.pricing import cost_usd
from .batch import POLL_SECONDS, BatchJudge, BatchStore, score_batch
from .names import BREAKDOWN_FLAGS, QUALITY_METRICS
from .replay import ReplayJudge, diff
from .score import score_run

FILE = "sensitivity.json"
JUDGED_EXTRA = ("drop_list_f1", "scope_flag_rate", "interventions")   # extra metrics built on judge labels


def _call_key(step: str, args, kwargs) -> str:
    return json.dumps([step, args, kwargs], sort_keys=True, ensure_ascii=False, default=str)


class ChatOnlyReplay(ReplayJudge):
    """The run's chat-only scoring replayed from its judgments.json, recording each judge call's input and answer."""

    def __init__(self, judgments: dict):
        super().__init__(copy.deepcopy(judgments))
        self.answers: dict[str, object] = {}

    def _record(self, step: str, args, kwargs):
        out = getattr(ReplayJudge, step)(self, *args, **kwargs)
        self.answers[_call_key(step, args, kwargs)] = copy.deepcopy(out)
        return out

    def review_state(self, *args, **kwargs):
        return self._record("review_state", args, kwargs)

    def exclusion(self, *args, **kwargs):
        return self._record("exclusion", args, kwargs)

    def exclusion_list_extract(self, *args, **kwargs):
        return self._record("exclusion_list_extract", args, kwargs)

    def exclusion_grounding(self, *args, **kwargs):
        return self._record("exclusion_grounding", args, kwargs)

    def drop_list_extract(self, *args, **kwargs):
        return self._record("drop_list_extract", args, kwargs)

    def scope_flags(self, *args, **kwargs):
        return self._record("scope_flags", args, kwargs)

    def corrections(self, *args, **kwargs):
        return self._record("corrections", args, kwargs)


class SensitivityJudge(BatchJudge):
    """The judge for the with-gates pass. A call with the same input as one in the chat-only scoring gets that
    answer (no API call, no usage); the claim sample gets the run's stored labels; any other call goes to the
    batch store, marked "batch" in usage."""

    def __init__(self, judgments: dict, chat_answers: dict, store: BatchStore):
        super().__init__(judgments["judge_model"], store)   # the run's own judge model
        self.chat_answers = chat_answers
        self.stored = ReplayJudge(copy.deepcopy(judgments))
        self.reused = 0

    def _reuse(self, step: str, args, kwargs):
        key = _call_key(step, args, kwargs)
        if key in self.chat_answers:
            self.reused += 1
            return copy.deepcopy(self.chat_answers[key])
        return getattr(BatchJudge, step)(self, *args, **kwargs)

    def review_state(self, *args, **kwargs):
        return self._reuse("review_state", args, kwargs)

    def exclusion(self, *args, **kwargs):
        return self._reuse("exclusion", args, kwargs)

    def exclusion_list_extract(self, *args, **kwargs):
        return self._reuse("exclusion_list_extract", args, kwargs)

    def exclusion_grounding(self, *args, **kwargs):
        return self._reuse("exclusion_grounding", args, kwargs)

    def drop_list_extract(self, *args, **kwargs):
        return self._reuse("drop_list_extract", args, kwargs)

    def scope_flags(self, *args, **kwargs):
        return self._reuse("scope_flags", args, kwargs)

    def corrections(self, *args, **kwargs):
        return self._reuse("corrections", args, kwargs)

    def claims(self, *args, **kwargs):   # the claim sample is chat-only (OD9): never judged again
        self.reused += 1
        return self.stored.claims(*args, **kwargs)


def chat_only(run_dir: Path) -> dict:
    """The run's chat-only scoring, replayed: {"answers", "judgments", "reward"}, or {"unfit": why}."""
    cfg = json.loads((run_dir / "config.json").read_text()) if (run_dir / "config.json").is_file() else {}
    if cfg.get("agent") != "proposed":
        return {"unfit": "not our agent's run (the check re-judges our agent's runs, OD9)"}
    if not (run_dir / "judgments.json").is_file() or not (run_dir / "reward.json").is_file():
        return {"unfit": "not scored yet: score it first (harness.metrics.score --batch)"}
    stored_j = json.loads((run_dir / "judgments.json").read_text())
    if stored_j.get("errors"):
        return {"unfit": "its scoring had judge errors: rescore it first"}
    stored_r = json.loads((run_dir / "reward.json").read_text())
    judge = ChatOnlyReplay(stored_j)
    try:
        reward, j = score_run(run_dir, judge=judge)
    except Exception as e:   # a broken run folder is listed with the others, not a traceback
        return {"unfit": f"its scoring can't be replayed: {type(e).__name__}: {e}"}
    if j["errors"] or diff(stored_r, json.loads(json.dumps(reward))):
        return {"unfit": "its stored scoring doesn't replay with the current scoring code: check it with "
                         "harness.metrics.replay (free), then update it (--write) or rescore it"}
    return {"answers": judge.answers, "judgments": stored_j, "reward": stored_r}


def judged(reward: dict) -> dict:
    """The part of a reward.json that a judge decides, in reward.json's shape: the core quality metrics and
    breakdown flags, the case's own metrics, and the extra metrics built on judge labels (drop_list_f1,
    scope_flag_rate, interventions). Cost metrics don't change."""
    out = {k: reward.get(k) for k in QUALITY_METRICS + BREAKDOWN_FLAGS}
    if reward.get("case_metrics"):
        out["case_metrics"] = reward["case_metrics"]
    extra = reward.get("extra_metrics") or {}
    out["extra_metrics"] = {k: extra.get(k) for k in JUDGED_EXTRA}
    return out


def _flat(r: dict) -> dict:
    out = {k: v for k, v in r.items() if not isinstance(v, dict)}
    for k, v in r.items():
        if isinstance(v, dict):
            out.update({f"{k}.{name}": x for name, x in v.items()})
    return out


def changed(chat: dict, gates: dict) -> list[str]:
    a, b = _flat(chat), _flat(gates)
    return [k for k in {**a, **b} if a.get(k) != b.get(k)]


def gates_shown(events: list[dict]) -> list[dict]:
    """The gates the user saw, in order, with the action of each answer."""
    answers = {e.get("gate_id"): e.get("action") for e in events if e["type"] == "gate_response"}
    return [{"turn": e["turn"], "gate_id": e.get("gate_id"), "kind": e.get("kind"),
             "answer": answers.get(e.get("gate_id"))} for e in events if e["type"] == "gate_request"]


def write_sensitivity(run_dir: Path, chat_reward: dict, reward: dict, j: dict, prices: dict | None = None) -> dict:
    """sensitivity.json for one run: the chat-only result (as stored) and the chat-plus-gates result."""
    prices = (load_models().get("prices_usd_per_mtok") or {}) if prices is None else prices
    events = json.loads((run_dir / "trajectory.json").read_text())
    usage = j.get("judge_usage") or []
    rows = [{**u, "role": "judge", "model": j["judge_model"]} for u in usage]
    a, b = judged(chat_reward), judged(reward)
    out = {
        "about": "OD9 sensitivity check (DESIGN.md §7.1): the run judged with chat plus gate messages. "
                 "reward.json holds the primary, chat-only result.",
        "judge_model": j["judge_model"],
        "scored_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "gates": gates_shown(events),
        "chat_only": a,
        "chat_plus_gates": b,
        "changed": changed(a, b),
        "included_ids": j.get("included_ids"),
        "reused_chat_only_answers": j.get("reused_chat_only_answers", 0),
        "new_judge_calls": len(usage),
        "cost_usd": cost_usd(rows, prices)["cost_usd"],
        "judge_usage": usage,
        # Everything the with-gates judge decided; the claims are the stored chat-only ones (judgments.json).
        "judgments": {k: v for k, v in j.items()
                      if k not in ("claims", "pair_claims", "judge_usage", "reused_chat_only_answers")},
    }
    with open(run_dir / FILE, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2, ensure_ascii=False)
        f.write("\n")
    return out


def sensitivity_batch(run_dirs, api=None, store: BatchStore | None = None, wait: bool = False,
                      poll_s: float = POLL_SECONDS, log=print, dry_run: bool = False,
                      prices: dict | None = None) -> int:
    """Re-judge run folders with chat plus gates through the Message Batches API. See the module docstring."""
    run_dirs = [Path(d) for d in run_dirs]
    chat = {d: chat_only(d) for d in run_dirs}
    unfit = {d: c["unfit"] for d, c in chat.items() if "unfit" in c}
    if unfit:
        log("Nothing sent. Fix these runs first: " + "; ".join(f"{d} ({why})" for d, why in unfit.items()))
        return 1
    store = store or BatchStore()

    def make_judge(d: Path) -> SensitivityJudge:
        return SensitivityJudge(chat[d]["judgments"], chat[d]["answers"], store)

    def score(d: Path, judge: SensitivityJudge) -> tuple[dict, dict]:
        reward, j = score_run(d, judge=judge, with_gates=True)
        j["reused_chat_only_answers"] = judge.reused
        return reward, j

    def write(d: Path, reward: dict, j: dict) -> None:
        s = write_sensitivity(d, chat[d]["reward"], reward, j, prices)
        log(f"{d}: {len(s['gates'])} gate(s) inserted, {s['new_judge_calls']} new judge call(s), "
            f"changed: {', '.join(s['changed']) or 'nothing'}")

    return score_batch(run_dirs, api=api, store=store, wait=wait, poll_s=poll_s, log=log, dry_run=dry_run,
                       make_judge=make_judge, score=score, write=write)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="OD9 sensitivity check: re-judge our agent's scored runs with the chat "
                                            "plus the gates, through the Message Batches API (--dry-run is free).")
    p.add_argument("run_dirs", nargs="+")
    p.add_argument("--wait", action="store_true", help="stay and check until every run is written")
    p.add_argument("--poll", type=float, default=POLL_SECONDS, help="with --wait: seconds between checks (default 60)")
    p.add_argument("--dry-run", action="store_true",
                   help="list the judge requests the next batch would carry, then stop (no API call, nothing written)")
    args = p.parse_args(argv)
    return sensitivity_batch(args.run_dirs, wait=args.wait, poll_s=args.poll, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
