"""Search snapshot check (DESIGN.md §4.1, §4.6): does a proposed-agent run's
log reproduce exactly from its case corpus?

    python -m harness.snapshot runs/<case>/proposed/<mode>/<run> [<run> ...]

For each run folder:
1. rebuilds MockSearch from the run's case corpus (cases/<case>/corpus/
   papers.jsonl, with the search_ranking in config.json);
2. checks the corpus sha256 against config.json's corpus_sha256;
3. re-executes every tool_call entry in log.jsonl directly on MockSearch (not
   through BudgetedTools, so no budget, recorder or log is involved) and
   compares the paper ids, the sha256 of the JSON output and the error flag
   with the tool_result entry logged after it.

Free: mock search only, no model calls. Exit code 1 if any run has a
mismatch (or no log), 0 if every run reproduces. It lives outside
harness/agents/proposed/, which must never name the case files (§3.6).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from .config import CASES_DIR
from .contracts import LogEntry
from .tools.mock_search import MockSearch

MAX_SHOWN = 20


def check_run(run_dir: str | Path, cases_dir: str | Path = CASES_DIR) -> dict:
    """{"run_dir", "case", "corpus_sha256_ok", "calls", "reproduced", "problems"}; no problems means it reproduces."""
    run_dir, problems = Path(run_dir), []
    config = json.loads((run_dir / "config.json").read_text(encoding="utf-8"))
    out = {"run_dir": str(run_dir), "case": config.get("case"), "corpus_sha256_ok": False, "calls": 0,
           "reproduced": 0, "problems": problems}
    corpus = Path(cases_dir) / config["case"] / "corpus" / "papers.jsonl"
    search = MockSearch(corpus, ranking=config.get("search_ranking") or "bm25")
    out["corpus_sha256_ok"] = search.corpus_sha256 == config.get("corpus_sha256")
    if not out["corpus_sha256_ok"]:
        problems.append(f"corpus sha256 {search.corpus_sha256[:12]}… doesn't match config.json "
                        f"({str(config.get('corpus_sha256'))[:12]}…)")
    log = run_dir / "log.jsonl"
    if not log.exists():
        problems.append("no log.jsonl (only proposed-agent runs log their tool results)")
        return out
    entries = [LogEntry.model_validate_json(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
    for k, e in enumerate(entries):
        if e.kind != "tool_call":
            continue
        out["calls"] += 1
        result = entries[k + 1] if k + 1 < len(entries) else None
        where = f"seq {e.seq} {e.payload.name}({json.dumps(e.payload.input, ensure_ascii=False)[:80]})"
        if result is None or result.kind != "tool_result" or result.payload.name != e.payload.name:
            problems.append(f"{where}: no tool_result logged after it")
            continue
        content, is_error = search.execute(e.payload.name, e.payload.input)
        diffs = []
        if search.find_ids(content) != list(result.payload.ids):
            diffs.append("ids")
        if hashlib.sha256(content.encode()).hexdigest() != result.payload.sha256:
            diffs.append("sha256")
        if is_error != result.payload.is_error:
            diffs.append("is_error")
        if diffs:
            problems.append(f"{where}: {', '.join(diffs)} differ")
        else:
            out["reproduced"] += 1
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Re-execute a run's logged tool calls on its corpus (free).")
    p.add_argument("run_dirs", nargs="+")
    p.add_argument("--cases-dir", default=str(CASES_DIR), help="where the case folders are (default: cases/)")
    args = p.parse_args(argv)
    failed = 0
    for d in args.run_dirs:
        try:
            r = check_run(d, args.cases_dir)
        except (OSError, ValueError, KeyError) as e:
            print(f"{d}: FAILED ({type(e).__name__}: {e})")
            failed += 1
            continue
        sha = "corpus sha256 matches config.json" if r["corpus_sha256_ok"] else "corpus sha256 DIFFERS"
        if r["problems"]:
            print(f"{d}: FAILED: {r['reproduced']} of {r['calls']} tool calls reproduced; {sha}")
            for x in r["problems"][:MAX_SHOWN]:
                print(f"    {x}")
            if len(r["problems"]) > MAX_SHOWN:
                print(f"    ... and {len(r['problems']) - MAX_SHOWN} more")
            failed += 1
        else:
            print(f"{d}: OK: all {r['calls']} tool calls reproduced (ids and sha256); {sha}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
