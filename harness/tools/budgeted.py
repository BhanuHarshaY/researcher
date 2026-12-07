"""BudgetedTools: the proposed agent's only path to the mock-search tools
(DESIGN.md §3.6, §4.5, OD2).

- The four tools, with the signatures in TOOL_DEFS; nothing else from the
  corpus (no paper records, no status, no access to cases/).
- One cap for every executed call, whether an LLM or code asked for it:
  MAX_TOOL_CALLS (40) per user turn. The cap is never raised.
- A reserve (default 4) kept for the reply and a same-turn "why not X":
  ordinary calls stop at cap - reserve; calls marked use_reserve may go on to
  the cap. Past the limit, BudgetExhausted is raised and nothing runs.
- Every executed call is recorded as the same tool_call / tool_result events
  the baseline writes, so the metrics' "what the agent saw" reconstruction
  works unchanged.
"""
from __future__ import annotations

import hashlib
import json

from ..config import MAX_TOOL_CALLS
from .mock_search import MockSearch

DEFAULT_RESERVE = 4


class BudgetExhausted(Exception):
    def __init__(self, used: int, limit: int, name: str):
        super().__init__(f"tool budget reached: {used} of {limit} calls used this turn; {name} not run")
        self.used, self.limit, self.name = used, limit, name


class BudgetedTools:
    def __init__(self, search: MockSearch, recorder, cap: int = MAX_TOOL_CALLS, reserve: int = DEFAULT_RESERVE,
                 on_call=None):
        if not 0 <= reserve < cap:
            raise ValueError("reserve must be below the cap")
        self._search = search            # private: the agent gets tool results only
        self._recorder = recorder
        self.cap, self.reserve = cap, reserve
        self.turn, self.used, self._n = 0, 0, 0
        self.by_actor: dict[str, int] = {}     # calls this turn per actor (one actor per retrieval step)
        self.on_call = on_call           # optional hook(name, input, actor, result) for the agent's log
        self.tool_defs = search.tool_defs
        self.corpus_sha256 = search.corpus_sha256

    # ---------- budget ----------
    def start_turn(self, turn: int) -> None:
        self.turn, self.used, self.by_actor = turn, 0, {}

    def remaining(self) -> int:
        return self.cap - self.used

    def available(self, use_reserve: bool = False) -> int:
        """Calls that may still run this turn."""
        return self.remaining() if use_reserve else max(0, self.remaining() - self.reserve)

    def used_by(self, actor: str) -> int:
        return self.by_actor.get(actor, 0)

    def state(self) -> dict:
        return {"cap": self.cap, "used": self.used, "reserve": self.reserve}

    # ---------- calls ----------
    def call(self, name: str, tool_input: dict, actor: str = "code", use_reserve: bool = False) -> tuple[dict, bool]:
        """Run one tool; returns (parsed result, is_error). Raises BudgetExhausted."""
        limit = self.cap if use_reserve else self.cap - self.reserve
        if self.used >= limit:
            raise BudgetExhausted(self.used, limit, name)
        self.used += 1
        self.by_actor[actor] = self.by_actor.get(actor, 0) + 1
        self._n += 1
        tool_use_id = f"pt{self.turn}_{self._n:03d}"
        self._recorder.tool_call(name, tool_input, tool_use_id, turn=self.turn)
        content, is_error = self._search.execute(name, tool_input)
        ids = self._search.find_ids(content)
        self._recorder.tool_result(tool_use_id, content, is_error, turn=self.turn, paper_ids=ids)
        result = json.loads(content)
        if self.on_call is not None:
            self.on_call(name, tool_input, actor, {"ids": ids, "is_error": is_error,
                                                   "sha256": hashlib.sha256(content.encode()).hexdigest()})
        return result, is_error

    def search_papers(self, query: str, year_from: int | None = None, limit: int = 20, **kw) -> dict:
        return self.call("search_papers", {"query": query, "year_from": year_from, "limit": limit}, **kw)[0]

    def get_paper(self, id: str, **kw) -> dict:
        return self.call("get_paper", {"id": id}, **kw)[0]

    def get_references(self, id: str, **kw) -> dict:
        return self.call("get_references", {"id": id}, **kw)[0]

    def get_citations(self, id: str, **kw) -> dict:
        return self.call("get_citations", {"id": id}, **kw)[0]
