"""Judge scoring through the Message Batches API (DESIGN.md §7.1): half price, asynchronous.

    python -m harness.metrics.score --batch runs/<case>/<agent>/<mode>/*/          # submit or collect, then exit
    python -m harness.metrics.score --batch --wait runs/<case>/<agent>/<mode>/*/   # stay until every run is scored

Scoring is the same code as synchronous scoring (score_run); only the judge's API
calls change. They come in rounds, because two of them depend on earlier answers
(the claims re-judge and exclusion grounding). Each pass scores every run with a
judge whose client answers from the batch store and records each request it can't
answer yet; those requests go out together as one batch. When a pass records no
request, the runs are written: reward.json, judgments.json and cost.json. Scoring
usually takes two rounds, and each can take up to 24 hours.

The store (runs/_judge_batches/, gitignored) keeps each answer under a hash of its
request. A rerun of the command therefore collects finished batches and goes on
where it stopped: scoring is deterministic, so every pass makes the same requests.
Identical requests (the same transcript scored twice) are sent once. A request that
errors, expires or is canceled is sent once more; after that it counts as a judge
error, as a failed synchronous call does. Judge usage from a batch is marked
"batch": true, and harness.llm.pricing charges it at half price.

Exit status: 0 when every run is written, 1 when a written run has judge errors,
2 while a batch is still processing (rerun the command later, or use --wait), and
3 when one call has sent MAX_ROUNDS batches and requests are still unanswered (a
safety stop: the judge's requests would have to be changing between passes).
"""
from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from anthropic.types import Message

from ..config import RUNS_DIR, load_models
from ..llm.pricing import run_cost
from .judge import Judge, JudgeError
from .score import score_run, write_scores

STORE_DIR = RUNS_DIR / "_judge_batches"
MAX_ATTEMPTS = 2   # a request that errors, expires or is canceled is sent once more
MAX_ROUNDS = 5     # batches one call may send: two dependent rounds plus resends fit well within it
POLL_SECONDS = 60


def request_key(params: dict) -> str:
    """A request's custom_id: the sha256 of its canonical JSON (64 hex characters)."""
    blob = json.dumps(params, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class PendingJudgeCall(Exception):
    """A judge request with no batch answer yet; it goes in the next batch."""


class BatchStore:
    """Answers by request key (answers/<key>.json) and the batches sent (batches.json)."""

    def __init__(self, root: str | Path = STORE_DIR):
        self.root = Path(root)
        self.answers = self.root / "answers"
        self.index = self.root / "batches.json"

    def answer(self, key: str) -> dict | None:
        path = self.answers / f"{key}.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def save_answer(self, key: str, result: dict) -> None:
        if result["type"] != "succeeded":
            result = {**result, "attempts": (self.answer(key) or {}).get("attempts", 0) + 1}
        self.answers.mkdir(parents=True, exist_ok=True)
        (self.answers / f"{key}.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")

    def batches(self) -> list[dict]:
        return json.loads(self.index.read_text(encoding="utf-8")) if self.index.exists() else []

    def save_batches(self, batches: list[dict]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.index.write_text(json.dumps(batches, indent=2) + "\n", encoding="utf-8")


class _StoredMessages:
    """Stands in for client.messages: answers create() from the store, or records the request."""

    def __init__(self, store: BatchStore, pending: dict):
        self.store, self.pending = store, pending

    def create(self, **params) -> Message:
        key = request_key(params)
        found = self.store.answer(key)
        if found and found["type"] == "succeeded":
            return Message.model_validate(found["message"])
        if found and found.get("attempts", 0) >= MAX_ATTEMPTS:
            raise JudgeError(f"batch request {found['type']} {found['attempts']} times: {found.get('error', '')}"[:300])
        self.pending[key] = params
        raise PendingJudgeCall(key)


class BatchJudge(Judge):
    """The judge, answered from the batch store. Requests it couldn't answer are in `pending`."""

    def __init__(self, model: str, store: BatchStore):
        self.pending: dict[str, dict] = {}
        super().__init__(model, client=SimpleNamespace(messages=_StoredMessages(store, self.pending)))

    def _json_call(self, tag: str, prompt: str, schema: dict) -> dict:
        n = len(self.usage)
        try:
            return super()._json_call(tag, prompt, schema)
        finally:
            for u in self.usage[n:]:
                u["batch"] = True


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _collect(api, store: BatchStore, log) -> int:
    """Save the answers of every ended batch not yet collected. Returns how many still process."""
    batches, still = store.batches(), 0
    for b in batches:
        if b.get("collected"):
            continue
        if api.messages.batches.retrieve(b["id"]).processing_status != "ended":
            still += 1
            continue
        counts: dict[str, int] = {}
        got = set()
        for r in api.messages.batches.results(b["id"]):
            res = r.result
            got.add(r.custom_id)
            counts[res.type] = counts.get(res.type, 0) + 1
            if res.type == "succeeded":
                store.save_answer(r.custom_id, {"type": "succeeded", "message": res.message.model_dump(mode="json")})
            else:
                store.save_answer(r.custom_id, {"type": res.type, "error": str(getattr(res, "error", ""))[:500]})
        for key in set(b["keys"]) - got:
            store.save_answer(key, {"type": "missing", "error": "no result for this request"})
            counts["missing"] = counts.get("missing", 0) + 1
        b.update(collected=True, collected_at=_now(), counts=counts)
        log(f"batch {b['id']} collected: {counts}")
    store.save_batches(batches)
    return still


def _write_cost(run_dir: Path) -> None:
    """cost.json as run.py writes it, now with the judge (at batch prices)."""
    with open(run_dir / "cost.json", "w", encoding="utf-8") as f:
        json.dump(run_cost(run_dir), f, indent=2)
        f.write("\n")


def score_batch(run_dirs, api=None, store: BatchStore | None = None, wait: bool = False,
                poll_s: float = POLL_SECONDS, model: str | None = None, log=print) -> int:
    """Score run folders through the Message Batches API. See the module docstring."""
    store = store or BatchStore()
    model = model or load_models()["judge_model"]
    run_dirs = [Path(d) for d in run_dirs]
    clients = {}

    def batches_api():  # created only when a batch is sent or checked (needs ANTHROPIC_API_KEY)
        if "api" not in clients:
            if api is None:
                import anthropic
                clients["api"] = anthropic.Anthropic(max_retries=5)
            else:
                clients["api"] = api
        return clients["api"]

    errors: dict[Path, int] = {}
    sent = 0
    while True:
        if any(not b.get("collected") for b in store.batches()):
            still = _collect(batches_api(), store, log)
            if still:
                if not wait:
                    log(f"{still} batch(es) still processing. Rerun this command later, or add --wait.")
                    return 2
                time.sleep(poll_s)
                continue
        pending: dict[str, dict] = {}
        waiting_runs = 0
        for d in run_dirs:
            if d in errors:
                continue
            judge = BatchJudge(model, store)
            reward, j = score_run(d, judge=judge)
            if judge.pending:
                pending.update(judge.pending)
                waiting_runs += 1
                continue
            write_scores(d, reward, j)
            _write_cost(d)
            errors[d] = len(j["errors"])
            log(f"{d}: scored, judge errors: {errors[d]}")
        if not pending:
            return 1 if any(errors.values()) else 0
        if sent >= MAX_ROUNDS:
            log(f"Stopped: this call sent {sent} batches and {len(pending)} judge request(s) are still "
                "unanswered. The requests may be changing between passes; nothing more was sent.")
            return 3
        sent += 1
        b = batches_api().messages.batches.create(
            requests=[{"custom_id": k, "params": p} for k, p in pending.items()])
        store.save_batches(store.batches() + [{"id": b.id, "submitted_at": _now(), "runs": waiting_runs,
                                               "keys": sorted(pending), "collected": False}])
        log(f"batch {b.id} submitted: {len(pending)} judge request(s) for {waiting_runs} run(s).")
        if not wait:
            log("Rerun this command when the batch has ended (up to 24 h), or add --wait.")
            return 2
        time.sleep(poll_s)
