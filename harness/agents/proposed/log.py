"""Append-only <run_dir>/log.jsonl (DESIGN.md §4.6).

Each line is a contracts LogEntry; seq increases by one per line and
prev_sha256 chains each line to the one before. Entries are written before
the state update they describe, and are never edited.

Query helpers (§4.6; answer_from_log uses only these for its facts):
- why(paper_id): every decision on the paper, the latest per criteria
  version, and how it was found;
- dropped(vA, vB): papers included under vA and not under vB;
- exclusions(version): the latest excluding decision per paper;
- queries(): every query with its latest state and result;
- seen(paper_id): whether any tool result returned the paper, and which;
- scope(): each category's scope by the shared rule (harness/scope.py);
- found_by(paper_id): the queries and citation lists that surfaced it;
- paper_set_diff(): kept, dropped, added and unsure between the last two
  approved paper sets (the reply after a criteria change and "what did you
  drop" both use it).

The file is read and written as UTF-8 whatever the locale.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from harness.contracts import LogEntry, line_sha256
from harness.contracts.log import Usage
from harness.scope import category_scope


class RunLog:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.seq, self.prev = 0, None
        if self.path.exists():                       # resuming: continue the chain
            lines = self.path.read_text(encoding="utf-8").splitlines()
            if lines:
                self.seq = json.loads(lines[-1])["seq"]
                self.prev = line_sha256(lines[-1])

    def append(self, kind: str, actor: str, payload, turn: int, usage: dict | None = None) -> LogEntry:
        entry = LogEntry(seq=self.seq + 1, ts=datetime.now(timezone.utc), turn=max(turn, 1), kind=kind,
                         actor=actor, payload=payload, prev_sha256=self.prev,
                         usage=Usage(**usage) if usage else None)
        line = entry.model_dump_json()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        self.seq, self.prev = entry.seq, line_sha256(line)
        return entry

    def entries(self, kind: str | None = None) -> list[LogEntry]:
        if not self.path.exists():
            return []
        out = [LogEntry.model_validate_json(line) for line in self.path.read_text(encoding="utf-8").splitlines()]
        return [e for e in out if kind is None or e.kind == kind]

    # ---------- query helpers ----------
    def _latest_by_version(self) -> dict[tuple[str, int], object]:
        latest = {}
        for e in self.entries("decision"):
            d = e.payload
            latest[(d.paper_id, d.criteria_version)] = d
        return latest

    def why(self, paper_id: str) -> dict:
        decisions = [e.payload for e in self.entries("decision") if e.payload.paper_id == paper_id]
        latest = {v: d for (p, v), d in self._latest_by_version().items() if p == paper_id}
        found_by = []
        for e in self.entries("query"):
            res = getattr(e.payload, "result", None)
            if res is not None and paper_id in res.ids:
                found_by.append(e.payload.id)
        for e in self.entries("tool_result"):
            if e.payload.name in ("get_references", "get_citations") and paper_id in e.payload.ids:
                found_by.append(f"{e.payload.name}#{e.seq}")
        return {"paper_id": paper_id, "seen": bool(decisions or found_by), "found_by": found_by,
                "decisions": [d.model_dump(mode="json") for d in decisions],
                "latest": {v: d.model_dump(mode="json") for v, d in sorted(latest.items())}}

    def dropped(self, version_a: int, version_b: int) -> list[dict]:
        latest = self._latest_by_version()
        out = []
        for (pid, v), d in sorted(latest.items()):
            if v != version_a or d.verdict != "include":
                continue
            after = latest.get((pid, version_b))
            if after is None or after.verdict != "include":
                out.append({"paper_id": pid, "under_a": d.model_dump(mode="json"),
                            "under_b": after.model_dump(mode="json") if after else None})
        return out

    def exclusions(self, version: int) -> list[dict]:
        return [d.model_dump(mode="json") for (pid, v), d in sorted(self._latest_by_version().items())
                if v == version and d.verdict == "exclude"]

    def queries(self) -> list[dict]:
        """Every query, in first-logged order, with later updates (state, result) applied."""
        out: dict[str, dict] = {}
        for e in self.entries("query"):
            q = e.payload.model_dump(mode="json", exclude_none=True)
            out[q["id"]] = {**out.get(q["id"], {}), **q}
        return list(out.values())

    def seen(self, paper_id: str) -> dict:
        """Whether a tool result returned the paper: the tools and log seqs, and whether its record was opened."""
        hits = [{"seq": e.seq, "tool": e.payload.name, "actor": e.actor} for e in self.entries("tool_result")
                if paper_id in e.payload.ids]
        return {"paper_id": paper_id, "seen": bool(hits), "hits": hits,
                "record_opened": any(h["tool"] == "get_paper" for h in hits)}

    def raw_entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def scope(self) -> dict[str, dict]:
        """Category id -> {in_scope, label, set_by, seq}: the shared rule (harness/scope.py)."""
        return category_scope(self.raw_entries())

    def found_by(self, paper_id: str) -> list[str]:
        """How a paper was found, readable: query ids, "references of X", "citations of X", or a title search."""
        entries = self.entries()
        out = []
        for e in entries:
            if e.kind == "query" and getattr(e.payload, "result", None) is not None and paper_id in e.payload.result.ids:
                out.append(e.payload.id)
        calls = {e.seq: e for e in entries if e.kind == "tool_call"}
        for e in entries:
            if e.kind != "tool_result" or paper_id not in e.payload.ids:
                continue
            call = calls.get(e.seq - 1)
            target = (call.payload.input.get("id") if call else None) or "?"
            if e.payload.name == "get_references" and e.actor == "code:chase":
                out.append(f"references of {target}")
            elif e.payload.name == "get_citations" and e.actor == "code:chase":
                out.append(f"citations of {target}")
            elif e.actor == "code:answer" and e.payload.name == "search_papers":
                out.append("a title search for a paper you named")
        return list(dict.fromkeys(out))

    def paper_set_diff(self) -> dict | None:
        """Between the last two approved paper sets (DESIGN.md §4.3): kept; dropped, with the deciding criterion,
        quote and basis (or the rationale); added, with what found it; and unsure, split by reason (the budget ran
        out, or it needs the full record). A paper the budget left unsure is never listed as dropped. None until
        two sets exist."""
        sets = [e.payload for e in self.entries("paper_set")]
        if len(sets) < 2:
            return None
        a, b = sets[-2], sets[-1]
        latest = self._latest_by_version()
        prev, cur = set(a.included), set(b.included)
        dropped, unsure = [], []
        for pid in sorted(prev - cur):
            d = latest.get((pid, b.criteria_version))
            if d is not None and d.verdict == "exclude":
                dropped.append({"paper_id": pid, "criterion_id": d.criterion_id, "quote": d.quote, "basis": d.basis,
                                "rationale": d.rationale, "actor": d.actor})
            else:
                why = ("budget" if d is not None and d.reason == "budget_exhausted" else
                       "needs_full_record" if d is not None else "not_screened")
                unsure.append({"paper_id": pid, "reason": why})
        return {"from_set": a.version, "to_set": b.version, "from_criteria": a.criteria_version,
                "to_criteria": b.criteria_version, "kept": sorted(prev & cur), "dropped": dropped,
                "added": [{"paper_id": pid, "found_by": self.found_by(pid)} for pid in sorted(cur - prev)],
                "unsure": unsure}
