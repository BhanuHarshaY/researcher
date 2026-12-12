"""Judge scoring through the Message Batches API (DESIGN.md §7.1): half price, asynchronous.

    python -m harness.metrics.score --batch runs/<case>/<agent>/<mode>/*/          # submit or collect, then exit
    python -m harness.metrics.score --batch --wait runs/<case>/<agent>/<mode>/*/   # stay until every run is scored
    python -m harness.metrics.score --batch --only-new runs/<...>/<run>/           # only the calls the run lacks
    python -m harness.metrics.score --batch --dry-run [--only-new] runs/<...>/     # list the requests; send nothing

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

--only-new is for runs that were scored before a judge step existed (today: the
drop list's two calls, the scope flags and the correction labels). The judge
answers every call it can from the run's stored judgments.json, as
harness.metrics.replay does, and only the new steps' calls go through the batch,
so the run's stored labels (and the metrics built on them) stay as they are. It
takes only runs scored without judge errors: a failed older step could otherwise
be judged now, and replay can't line up the paper-set answers of
such a run. A run is written only if nothing failed. A stored answer missing for an
older step (the run was scored by older scoring code) means the run needs a full
rescore, as writing it would drop that step's labels, and its new calls aren't sent.
A new call that fails (its request errored twice, or the answer was unusable) also
leaves the run as it was. cost.json is rewritten only where the run already has one
(the stored baselines don't); reward.json's cost_usd includes the new calls either
way. A run that needs no new call is written at once, as replay --write would.

--dry-run scores each run once from the store and lists the requests a batch would
carry, by run and judge step, with their size. It makes no API call and writes
nothing. Steps that depend on an earlier answer (the claims re-judge, exclusion
grounding) show up only once that answer is in; with --only-new, a run that would be
left unwritten is listed with its failed steps and adds no request.

Exit status: 0 when every run is written (or after a dry run), 1 when a written run
has judge errors, an --only-new run was left unwritten or a run can't take
--only-new, 2 while a batch is still processing (rerun the command later, or use
--wait), and 3 when one call has sent MAX_ROUNDS batches and requests are still
unanswered (a safety stop: the judge's requests would have to be changing between
passes).
"""
from __future__ import annotations

import hashlib
import json
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from anthropic.types import Message

from ..config import RUNS_DIR, load_models
from ..llm.pricing import run_cost
from .judge import Judge, JudgeError
from .replay import ReplayJudge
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
    """The judge, answered from the batch store. Requests it couldn't answer are in `pending`, and the judge
    step that made each one in `tags`."""

    def __init__(self, model: str, store: BatchStore):
        self.pending: dict[str, dict] = {}
        self.tags: dict[str, str] = {}
        super().__init__(model, client=SimpleNamespace(messages=_StoredMessages(store, self.pending)))

    def _json_call(self, tag: str, prompt: str, schema: dict) -> dict:
        n = len(self.usage)
        try:
            return super()._json_call(tag, prompt, schema)
        except PendingJudgeCall as e:
            self.tags[e.args[0]] = tag
            raise
        finally:
            for u in self.usage[n:]:
                u["batch"] = True


class NewCallsJudge(BatchJudge):
    """--only-new: answers from the run's stored judgments.json where it has the answer (ReplayJudge), and sends
    to the batch store only the calls of steps the run was scored without: a paper-set state beyond the stored
    ones (the state before the drop question), the drop-list extraction, the scope flags and the correction
    labels. Any other missing answer stays the replay's KeyError, so an older step is never re-judged in part.
    New usage is added to the stored usage."""

    def __init__(self, judgments: dict, store: BatchStore):
        super().__init__(judgments["judge_model"], store)    # the run's own judge model, for every answer
        self.stored = ReplayJudge(judgments)
        self.usage = self.stored.usage

    def review_state(self, transcript, candidates):
        if self.stored.states:      # a state the run was scored with: its stored answer (or the replay's error)
            return self.stored.review_state(transcript, candidates)
        return super().review_state(transcript, candidates)

    def drop_list_extract(self, named, question, answer):
        if "drop_list" in self.stored.j:
            return self.stored.drop_list_extract(named, question, answer)
        return super().drop_list_extract(named, question, answer)

    def scope_flags(self, transcript, papers):
        if (self.stored.j.get("scope_flags") or {}).get("asked"):
            return self.stored.scope_flags(transcript, papers)
        return super().scope_flags(transcript, papers)

    def corrections(self, transcript, turns):
        if (self.stored.j.get("corrections") or {}).get("asked"):
            return self.stored.corrections(transcript, turns)
        return super().corrections(transcript, turns)

    def claims(self, *args, **kwargs):
        return self.stored.claims(*args, **kwargs)

    def exclusion(self, *args, **kwargs):
        return self.stored.exclusion(*args, **kwargs)

    def exclusion_list_extract(self, *args, **kwargs):
        return self.stored.exclusion_list_extract(*args, **kwargs)

    def exclusion_grounding(self, *args, **kwargs):
        return self.stored.exclusion_grounding(*args, **kwargs)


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


def _failed(j: dict) -> list[dict]:
    """The judge errors of a pass that aren't a request still waiting for its batch answer."""
    return [e for e in j["errors"] if not e["error"].startswith(PendingJudgeCall.__name__)]


def _failure_text(failed: list[dict], limit: int) -> str:
    return "; ".join(f"{e['step']}: {e['error']}" for e in failed)[:limit]


def _score(d: Path, judge) -> tuple[dict, dict]:
    return score_run(d, judge=judge)


def _dry_run(run_dirs: list[Path], make_judge, store: BatchStore, log, only_new: bool, score=_score) -> int:
    """List the requests the next batch would carry, by run and judge step. No API call; nothing written."""
    uncollected = sum(not b.get("collected") for b in store.batches())
    if uncollected:
        log(f"{uncollected} batch(es) sent earlier aren't collected (a dry run doesn't check them); "
            "their requests are listed as unanswered.")
    pending: dict[str, dict] = {}
    for d in run_dirs:
        judge = make_judge(d)
        _, j = score(d, judge)
        failed = _failed(j)
        if only_new and failed:
            log(f"{d}: would not be written, nothing to send: {_failure_text(failed, 400)}")
            continue
        steps = Counter(judge.tags.get(k, "?") for k in judge.pending)
        line = ", ".join(f"{t} x{n}" for t, n in steps.items()) or "nothing to send"
        if failed:
            line += f" | failed: {_failure_text(failed, 400)}"
        log(f"{d}: {line}")
        pending.update(judge.pending)
    chars = sum(len(m["content"]) for p in pending.values() for m in p["messages"])
    log(f"Dry run: {len(pending)} request(s) would go in the next batch ({chars:,} prompt characters, about "
        f"{chars // 4:,} input tokens); nothing was sent or written.")
    return 0


def score_batch(run_dirs, api=None, store: BatchStore | None = None, wait: bool = False,
                poll_s: float = POLL_SECONDS, model: str | None = None, log=print, only_new: bool = False,
                dry_run: bool = False, make_judge=None, score=_score, write=None) -> int:
    """Score run folders through the Message Batches API. See the module docstring.

    make_judge(run_dir), score(run_dir, judge) and write(run_dir, reward, judgments) replace how each pass
    makes the run's judge, scores the run and writes the result; harness.metrics.sensitivity uses them. The
    defaults are score --batch's."""
    store = store or BatchStore()
    model = model or load_models()["judge_model"]
    run_dirs = [Path(d) for d in run_dirs]
    clients = {}

    if make_judge is None:
        def make_judge(d: Path) -> BatchJudge:
            if only_new:
                return NewCallsJudge(json.loads((d / "judgments.json").read_text(encoding="utf-8")), store)
            return BatchJudge(model, store)

    if write is None:
        def write(d: Path, reward: dict, j: dict) -> None:
            write_scores(d, reward, j)
            if not only_new or (d / "cost.json").exists():
                _write_cost(d)

    def unfit(d: Path) -> str | None:   # why a run can't take --only-new
        path = d / "judgments.json"
        if not path.exists():
            return "no judgments.json"
        if json.loads(path.read_text(encoding="utf-8")).get("errors"):
            return "its scoring had judge errors"
        return None

    unfit_runs = {d: why for d in run_dirs if only_new and (why := unfit(d))}
    if unfit_runs:
        log("--only-new adds to a run scored without judge errors; score these with --batch instead: "
            + "; ".join(f"{d} ({why})" for d, why in unfit_runs.items()))
        return 1
    if dry_run:
        return _dry_run(run_dirs, make_judge, store, log, only_new, score)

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
            judge = make_judge(d)
            reward, j = score(d, judge)
            failed = _failed(j)
            if only_new and failed:
                # Keep the stored files (writing could drop a failed older step's labels), and send none of
                # this run's new calls: it won't be written. The errors say which step failed and why.
                errors[d] = len(failed)
                log(f"{d}: not written: {_failure_text(failed, 600)}")
                continue
            if judge.pending:
                pending.update(judge.pending)
                waiting_runs += 1
                continue
            errors[d] = len(j["errors"])
            write(d, reward, j)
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
