"""Append-only <run_dir>/log.jsonl (DESIGN.md §4.6).

Each line is a contracts LogEntry; seq increases by one per line and
prev_sha256 chains each line to the one before. Entries are written before
the state update they describe, and are never edited.

Query helpers (stubs for now; answer_from_log uses only these):
- why(paper_id): every decision on the paper, the latest per criteria
  version, and how it was found;
- dropped(vA, vB): papers included under vA and not under vB;
- exclusions(version): the latest excluding decision per paper.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from harness.contracts import LogEntry, line_sha256
from harness.contracts.log import Usage


class RunLog:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.seq, self.prev = 0, None
        if self.path.exists():                       # resuming: continue the chain
            lines = self.path.read_text().splitlines()
            if lines:
                self.seq = json.loads(lines[-1])["seq"]
                self.prev = line_sha256(lines[-1])

    def append(self, kind: str, actor: str, payload, turn: int, usage: dict | None = None) -> LogEntry:
        entry = LogEntry(seq=self.seq + 1, ts=datetime.now(timezone.utc), turn=max(turn, 1), kind=kind,
                         actor=actor, payload=payload, prev_sha256=self.prev,
                         usage=Usage(**usage) if usage else None)
        line = entry.model_dump_json()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a") as f:
            f.write(line + "\n")
        self.seq, self.prev = entry.seq, line_sha256(line)
        return entry

    def entries(self, kind: str | None = None) -> list[LogEntry]:
        if not self.path.exists():
            return []
        out = [LogEntry.model_validate_json(line) for line in self.path.read_text().splitlines()]
        return [e for e in out if kind is None or e.kind == kind]

    # ---------- query helpers (stubs) ----------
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
