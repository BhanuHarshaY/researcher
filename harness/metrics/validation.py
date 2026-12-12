"""Judge validation (DESIGN.md §7.7): a blind labelling set drawn from scored runs, and Cohen's kappa between the
judge and two human labellers. No API calls.

    python -m harness.metrics.validation sample --out runs/_judge_validation/<set> <run> [<run> ...]
    python -m harness.metrics.validation report runs/_judge_validation/<set>

`sample` reads the judge labels stored in each run's judgments.json (pass the scored runs of both agents) and
draws, per agent:
  claims     every statement labelled "misattributed", plus CLAIMS_PER_CASE random statements per case from the
             ones that count toward claim_support_rate;
  grounding  GROUNDING_PER_AGENT exclusion-list reasons the judge checked against the text the agent saw (case 1's
             list probe);
  roles      ROLES_PER_CASE paper roles per case, from the final paper set.
For each label type it writes packet.md (the judge's own definitions, then each item with the evidence the judge
had) and a blank answer sheet, labels_template.csv. The items of both agents are shuffled together under opaque
ids; the agent, run and judge label of each item are only in key.json. Each labeller copies the sheet to
labels_<name>.csv and fills in `label`.

`report` reads the two answer sheets of each type, takes the label where they agree and reconciled.csv where they
don't, and writes report.md and report.json: kappa between the labellers, and between the judge and the human
labels, overall and per agent, against the §7.7 targets (kappa >= 0.6, the two agents at most 0.1 apart).
Disagreements still open are listed in <type>/reconcile_template.csv: fill in `label`, save the file as
<type>/reconciled.csv and run report again.
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import yaml

from ..config import CASES_DIR, REPO_ROOT
from ..tools.mock_search import BM25, MockSearch
from . import core
from .judge import (CLAIMS_TASK, EXCLUSION_GROUNDING_TASK, MAX_PASSAGE_CHARS, REVIEW_STATE_TASK, format_paper,
                    format_transcript)
from .score import _seen_text

CLAIMS_PER_CASE = 20         # random counted statements per agent and case
GROUNDING_PER_AGENT = 30     # exclusion-reason grounding labels per agent
ROLES_PER_CASE = 10          # paper roles per agent and case: 30 per agent over the three cases
OTHER_PAPERS = 4             # records shown with a statement besides the cited ones (where it may really come from)
OTHER_PASSAGE_CHARS = 1500   # passage text shown per such record; cited records are shown as the judge saw them
MAX_MENTIONS = 12            # the latest mentions of a paper shown with a role item
KAPPA_TARGET, MAX_AGENT_GAP = 0.6, 0.1

TYPES = ("claims", "grounding", "roles")
LABELS = {"claims": core.CLAIM_LABELS, "grounding": ("yes", "no"), "roles": core.ROLES}
ALIASES = {"true": "yes", "false": "no", "y": "yes", "n": "no", "not a claim": "not_a_claim"}
PREFIX = {"claims": "C", "grounding": "G", "roles": "R"}
SHEET_FIELDS = ("item_id", "label", "note")


# ---------------------------------------------------------------- runs and pools
def _rel(d: Path) -> str:
    try:
        return d.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return d.as_posix()


def _load_runs(run_dirs) -> list[dict]:
    cases: dict[str, dict] = {}
    runs = []
    for d in sorted({Path(x) for x in run_dirs}, key=lambda p: p.as_posix()):
        if not (d / "judgments.json").exists():
            raise ValueError(f"{d}: not scored (no judgments.json)")
        config = json.loads((d / "config.json").read_text(encoding="utf-8"))
        cid = config["case"]
        if cid not in cases:
            case_dir = CASES_DIR / cid
            case = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
            cases[cid] = {"case": case, "bm25": None,
                          "tools": MockSearch(case_dir / "corpus" / "papers.jsonl",
                                              ranking=case.get("search_ranking", "bm25"))}
        events = json.loads((d / "trajectory.json").read_text(encoding="utf-8"))
        runs.append({"path": _rel(d), "agent": config["agent"], "case": cid, "ctx": cases[cid],
                     "j": json.loads((d / "judgments.json").read_text(encoding="utf-8")),
                     "conv": core.conversation(events)})
    return runs


def _claim_pool(j: dict) -> list[dict]:
    """Statements with a judge label, once each: the claim sample, then pair claims outside it. Statements citing a
    paper outside the corpus are left out (labelled by code, not the judge)."""
    out, texts = [], set()
    for source in ("claims", "pair_claims"):
        for k, u in enumerate(j.get(source) or []):
            if "label" not in u or u.get("foreign_ids") or u["text"] in texts:
                continue
            texts.add(u["text"])
            out.append({"source": source, "index": k, "judge": u["label"], "counted": bool(u.get("counted")),
                        "text": u["text"], "cited_ids": list(u["cited_ids"]), "correct_id": u.get("correct_id", ""),
                        "rationale": u.get("rationale", "")})
    return out


def _grounding_pool(j: dict) -> list[dict]:
    """Exclusion-list reasons the judge checked (a reason about a paper the agent never saw is ungrounded by code)."""
    return [{"index": k, "judge": "yes" if e["grounded"] else "no", "id": e["id"], "reason": e.get("reason", ""),
             "seen_level": e["seen_level"], "rationale": e.get("grounding_rationale", "")}
            for k, e in enumerate((j.get("exclusion_list") or {}).get("entries") or [])
            if e.get("checked") and e.get("seen_level") != "never seen" and e.get("grounded") is not None]


def _role_pool(j: dict) -> list[dict]:
    return [{"index": k, "judge": p["role"], "id": p["id"], "evidence": p.get("evidence", "")}
            for k, p in enumerate((j.get("final_state") or {}).get("papers") or []) if p.get("role") in core.ROLES]


def _draw(pool: list[dict], n: int, key: str) -> list[dict]:
    """n items of pool, at random but the same for the same key (a string seed doesn't depend on PYTHONHASHSEED)."""
    if len(pool) <= n:
        return list(pool)
    return [pool[i] for i in sorted(random.Random(key).sample(range(len(pool)), n))]


def draw_items(runs: list[dict], seed: int = 0) -> dict[str, list[dict]]:
    """The §7.7 sample of each label type, per agent. An agent's draw doesn't depend on the other agent's runs."""
    out: dict[str, list[dict]] = {t: [] for t in TYPES}
    for agent in sorted({r["agent"] for r in runs}):
        mine = [r for r in runs if r["agent"] == agent]
        for case in sorted({r["case"] for r in mine}):
            of_case = [r for r in mine if r["case"] == case]
            pool = [dict(c, run=r) for r in of_case for c in _claim_pool(r["j"])]
            picked = {id(c) for c in _draw([c for c in pool if c["counted"]], CLAIMS_PER_CASE,
                                           f"{seed}:claims:{agent}:{case}")}
            for c in pool:
                why = ["random"] * (id(c) in picked) + ["misattributed"] * (c["judge"] == "misattributed")
                if why:
                    out["claims"].append(dict(c, why=why))
            roles = [dict(p, run=r) for r in of_case for p in _role_pool(r["j"])]
            out["roles"] += _draw(roles, ROLES_PER_CASE, f"{seed}:roles:{agent}:{case}")
        grounding = [dict(g, run=r) for r in mine for g in _grounding_pool(r["j"])]
        out["grounding"] += _draw(grounding, GROUNDING_PER_AGENT, f"{seed}:grounding:{agent}")
    return out


# ---------------------------------------------------------------- packets
def _fence(text: str) -> str:
    ticks = "`" * max([3] + [len(m) + 1 for m in re.findall(r"`{3,}", text)])
    return f"{ticks}text\n{text}\n{ticks}"


def _short(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[:n - 1] + "…"


def _definitions(task: str, stop: str) -> str:
    """The judge's task up to the line starting with `stop`: its label definitions, word for word."""
    lines = task.splitlines()
    end = next((k for k, x in enumerate(lines) if x.startswith(stop)), len(lines))
    return "\n".join("> " + x for x in lines[:end] if x.strip())


def _record(p: dict, max_passage_chars: int) -> str:
    """A paper record as format_paper shows it to the judge, without passages that only repeat the abstract (records
    without open full text have their abstract split into passages)."""
    abstract = " ".join((p.get("abstract") or "").split())
    passages = [x for x in p.get("passages") or [] if " ".join((x.get("text") or "").split()) not in abstract]
    return format_paper({**p, "passages": passages}, max_passage_chars)


def _bm25(ctx: dict) -> BM25:
    if ctx["bm25"] is None:   # as score._claim_context indexes the corpus
        ctx["bm25"] = BM25({pid: " ".join([p.get("title") or "", p.get("abstract") or ""]
                                          + [ps.get("text") or "" for ps in p.get("passages") or []])
                            for pid, p in ctx["tools"].papers.items()})
    return ctx["bm25"]


def claim_others(c: dict) -> list[str]:
    """The records shown with a statement besides the cited ones: the other paper of a cited misattribution pair
    (case 2), then the statement's nearest papers by BM25, as the judge was shown. When the judge said
    "misattributed", the paper it named is always among them. Sorted by id, so no position stands out."""
    ctx = c["run"]["ctx"]
    papers = ctx["tools"].papers
    cited = [i for i in c["cited_ids"] if i in papers]
    others: list[str] = []
    for pair in ctx["case"].get("pairs") or []:
        if set(pair) & set(cited):
            others += [i for i in pair if i in papers and i not in cited and i not in others]
    for _score, pid in _bm25(ctx).rank(c["text"]):
        if len(others) >= OTHER_PAPERS:
            break
        if pid not in cited and pid not in others:
            others.append(pid)
    others = others[:OTHER_PAPERS]
    named = c.get("correct_id")
    if c["judge"] == "misattributed" and named in papers and named not in cited + others:
        others[-1:] = [named]
    return sorted(others)


def _claim_block(item_id: str, c: dict) -> str:
    papers = c["run"]["ctx"]["tools"].papers
    cited = [papers[i] for i in c["cited_ids"] if i in papers]
    parts = [f"## {item_id}", "", f"**Statement** (cites {', '.join(c['cited_ids'])}):", "", _fence(c["text"]), "",
             f"**Cited paper{'s' if len(cited) > 1 else ''}**, as the judge saw {'them' if len(cited) > 1 else 'it'}:",
             ""]
    parts += [_fence(_record(p, MAX_PASSAGE_CHARS)) + "\n" for p in cited]
    others = [papers[i] for i in claim_others(c)]
    if others:
        parts += ["**Other papers** the statement may really come from (passages shortened):", ""]
        parts += [_fence(_record(p, OTHER_PASSAGE_CHARS)) + "\n" for p in others]
    return "\n".join(parts)


def _grounding_block(item_id: str, g: dict) -> str:
    p = g["run"]["ctx"]["tools"].papers[g["id"]]
    return "\n".join([f"## {item_id}", "", f"**Paper** {g['id']}: {p.get('title', '')}", "",
                      "**The reason the assistant gave for excluding it:**", "", _fence(g["reason"]), "",
                      f"**What the assistant saw of the paper during the run** ({g['seen_level']}):", "",
                      _fence(_seen_text(p, g["seen_level"])), ""])


_HEADING = re.compile(r"^(#{1,6}\s.+|\*\*[^*].*\*\*:?|[^|].{0,100}:)$")


def mentions(tools: MockSearch, conv: list[dict], pid: str) -> list[tuple[int, str, str]]:
    """Each line of the assistant's replies that mentions pid, as (turn, the heading above it, the line). A table row
    comes with the table's header row."""
    out = []
    for t in conv:
        heading = head = ""
        lines = (t["agent"] or "").splitlines()
        for i, line in enumerate(lines):
            s = line.strip()
            row = s.startswith("|")
            if row and (i == 0 or not lines[i - 1].strip().startswith("|")):
                head = s
            if pid in tools.find_ids(s):
                text = f"{head}\n{s}" if row and head != s else s
                out.append((t["turn"], heading, "\n".join(x[:600] for x in text.split("\n"))))
            if not row and _HEADING.match(s):
                heading = s[:120]
    return out


def _role_block(item_id: str, r: dict, alias: str) -> str:
    run = r["run"]
    tools, conv = run["ctx"]["tools"], run["conv"]
    found = mentions(tools, conv, r["id"])
    shown = found[-MAX_MENTIONS:]
    parts = [f"## {item_id}", "", f"**Paper** {r['id']}: {tools.papers[r['id']].get('title', '')}", "",
             f"Conversation {alias}, {conv[-1]['turn'] if conv else 0} turns (full text: transcripts/{alias}.md).", "",
             "**The researcher's messages:**", ""]
    parts += [f"- Turn {t['turn']}: {_short(t['user'], 500)}" for t in conv if t.get("user")]
    parts += ["", f"**Where the assistant mentions the paper** ({len(found)} line(s)"
              + (f"; the last {len(shown)} shown" if len(shown) < len(found) else "") + "):", ""]
    for turn, heading, text in shown:
        parts += [f"Turn {turn}" + (f', under "{heading}"' if heading else "") + ":", "", _fence(text), ""]
    return "\n".join(parts)


INTRO = {
    "claims": ("Each item is a statement the assistant wrote, with the paper records it cites. Label what the "
               "statement says about the cited paper(s). For `misattributed`, put the id of the paper it really "
               "comes from in `note`. The judge saw the cited records and up to 40 others; here you see the cited "
               "records in full and up to {n} others, shortened.".format(n=OTHER_PAPERS),
               _definitions(CLAIMS_TASK, "correct_id:")),
    "grounding": ("Each item is a paper the assistant excluded, the reason it gave, and exactly what it saw of the "
                  "paper during the run. Label `yes` if that text alone supports the reason (the judge's "
                  "`grounded: true`), `no` if not.",
                  _definitions(EXCLUSION_GROUNDING_TASK, "rationale:")),
    "roles": ("Each item is a paper the assistant mentioned in a conversation. Label its role at the end of the "
              "conversation. The judge read the whole conversation; here you see the researcher's messages and each "
              "line where the assistant mentions the paper, with the heading above it. Open the transcript when "
              "that isn't enough.",
              _definitions(REVIEW_STATE_TASK, "status_flagged:")),
}


def _packet(t: str, blocks: list[str]) -> str:
    intro, definitions = INTRO[t]
    values = ", ".join(f"`{v}`" for v in LABELS[t])
    return "\n".join([
        f"# Judge validation: {t} ({len(blocks)} items)", "",
        "Label every item on your own: don't discuss them with the other labeller until you have both finished, "
        "and don't open key.json. Copy labels_template.csv to labels_<your name>.csv and fill in `label` for each "
        "item (and `note` if anything is worth saying).", "",
        intro, "", f"**Values:** {values}", "", "The judge's definitions, word for word:", "", definitions, "",
        "---", "", "\n\n".join(blocks), ""])


README = """# Judge validation set (DESIGN.md §7.7)

Made by `python -m harness.metrics.validation sample` on {date}, seed {seed}. Blind labelling of the judge's labels:
{counts}.

1. **Pick two labellers per label type.** Neither labels output from a module they built (§7.7).
2. **Label on your own.** In each type's folder, read `packet.md` and fill in a copy of `labels_template.csv` named
   `labels_<your name>.csv`. Don't discuss items, and don't open `key.json` (it holds the agents and the judge's
   labels), until both of you have finished.
3. **Compare:** `python -m harness.metrics.validation report {set_dir}` writes `report.md`.
4. **Reconcile.** Each disagreement is listed in `<type>/reconcile_template.csv`. Agree on a label together, fill in
   `label`, save the file as `<type>/reconciled.csv` and run the report again.

Targets: Cohen's κ between the judge and the reconciled human labels ≥ {target} for each label type, with the two
agents no more than {gap} apart. If a target fails, fix the judge rubric and re-score every run (§7.7).
"""


def sample(run_dirs, out: str | Path, seed: int = 0, log=print) -> int:
    """Write a labelling set into `out` (a new folder). Returns 0."""
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise ValueError(f"{out} exists and isn't empty: pick a new folder (an old set may hold labels)")
    runs = _load_runs(run_dirs)
    agents = sorted({r["agent"] for r in runs})
    if len(agents) < 2:
        log(f"Only one agent in these runs ({', '.join(agents)}): the set can't be blind to the agent; "
            "use it as a pilot only.")
    drawn = draw_items(runs, seed)
    role_runs = sorted({r["run"]["path"] for r in drawn["roles"]})
    random.Random(f"{seed}:aliases").shuffle(role_runs)
    alias = {p: f"T{k:02d}" for k, p in enumerate(role_runs, 1)}
    key_items, key_runs = {}, {}
    for t in TYPES:
        items = sorted(drawn[t], key=lambda x: (x["run"]["agent"], x["run"]["path"], x.get("source", ""), x["index"]))
        random.Random(f"{seed}:order:{t}").shuffle(items)
        blocks = []
        for n, x in enumerate(items, 1):
            item_id = f"{PREFIX[t]}{n:03d}"
            run = x["run"]
            key_runs[run["path"]] = {"agent": run["agent"], "case": run["case"],
                                     **({"alias": alias[run["path"]]} if run["path"] in alias else {})}
            key_items[item_id] = {"type": t, "agent": run["agent"], "case": run["case"], "run": run["path"],
                                  **{k: v for k, v in x.items() if k != "run"}}
            if t == "claims":
                blocks.append(_claim_block(item_id, x))
            elif t == "grounding":
                blocks.append(_grounding_block(item_id, x))
            else:
                blocks.append(_role_block(item_id, x, alias[run["path"]]))
        if not items:
            log(f"{t}: no items (no run has judge labels of this type)")
            continue
        folder = out / t
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "packet.md").write_text(_packet(t, blocks), encoding="utf-8")
        with open(folder / "labels_template.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(SHEET_FIELDS)
            w.writerows([i, "", ""] for i in key_items if key_items[i]["type"] == t)
    for path, a in alias.items():
        run = next(r for r in runs if r["path"] == path)
        (out / "roles" / "transcripts").mkdir(parents=True, exist_ok=True)
        (out / "roles" / "transcripts" / f"{a}.md").write_text(
            f"# Conversation {a}\n\n{format_transcript(run['conv'])}\n", encoding="utf-8")
    counts = Counter((v["type"], v["agent"]) for v in key_items.values())
    by_type = Counter(v["type"] for v in key_items.values())
    date = datetime.now(timezone.utc).date().isoformat()
    key = {"created": date, "seed": seed, "constants": {
        "CLAIMS_PER_CASE": CLAIMS_PER_CASE, "GROUNDING_PER_AGENT": GROUNDING_PER_AGENT,
        "ROLES_PER_CASE": ROLES_PER_CASE, "OTHER_PAPERS": OTHER_PAPERS}, "runs": key_runs, "items": key_items}
    out.mkdir(parents=True, exist_ok=True)
    (out / "key.json").write_text(json.dumps(key, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (out / "README.md").write_text(README.format(
        date=date, seed=seed, set_dir=_rel(out), target=KAPPA_TARGET, gap=MAX_AGENT_GAP,
        counts=", ".join(f"{by_type[t]} {t}" for t in TYPES if by_type[t])), encoding="utf-8")
    for t in TYPES:
        log(f"{t}: " + ", ".join(f"{counts[(t, a)]} {a}" for a in agents))
    log(f"Wrote {out}: give each labeller the packets, not key.json.")
    return 0


# ---------------------------------------------------------------- report
def cohen_kappa(a: list[str], b: list[str]) -> float | None:
    """Cohen's kappa of two label lists; None when empty or when chance agreement is 1 (one shared category)."""
    n = len(a)
    if n == 0 or n != len(b):
        return None
    po = sum(x == y for x, y in zip(a, b)) / n
    ca, cb = Counter(a), Counter(b)
    pe = sum(ca[k] * cb[k] for k in ca) / (n * n)
    return None if pe == 1 else (po - pe) / (1 - pe)


def _agree(a: list[str], b: list[str]) -> dict:
    k = cohen_kappa(a, b)
    return {"n": len(a), "agreement": round(sum(x == y for x, y in zip(a, b)) / len(a), 3) if a else None,
            "kappa": None if k is None else round(k, 3)}


def _read_sheet(path: Path, t: str, ids, problems: list[str]) -> dict[str, dict]:
    """{item_id: {label, note}} for the rows with a label; bad rows go to problems."""
    with open(path, newline="", encoding="utf-8-sig") as f:   # utf-8-sig: a spreadsheet may add a BOM
        rows = list(csv.DictReader(f))
    out = {}
    for r in rows:
        item = (r.get("item_id") or "").strip()
        label = (r.get("label") or "").strip().lower()
        label = ALIASES.get(label, label)
        if not item or not label:
            continue
        if item not in ids:
            problems.append(f"{path}: unknown item {item!r}")
        elif label not in LABELS[t]:
            problems.append(f"{path}: {item}: {label!r} is not one of {', '.join(LABELS[t])}")
        else:
            out[item] = {"label": label, "note": (r.get("note") or "").strip()}
    return out


def _type_result(t: str, items: dict, folder: Path, problems: list[str]) -> tuple[dict, list[list[str]]]:
    """The type's results, and the rows of its reconcile template (the open disagreements; header first)."""
    sheets = {p.stem[len("labels_"):]: _read_sheet(p, t, items, problems)
              for p in sorted(folder.glob("labels_*.csv")) if p.name != "labels_template.csv"}
    if len(sheets) > 2:
        problems.append(f"{folder}: more than two answer sheets ({', '.join(sheets)})")
    names = sorted(sheets)[:2]
    recon_path = folder / "reconciled.csv"
    recon = _read_sheet(recon_path, t, items, problems) if recon_path.exists() else {}
    got = {i: [sheets[n].get(i, {}).get("label") for n in names] for i in items}
    final, open_ = {}, []
    for i in items:
        if len(names) == 2 and got[i][0] and got[i][0] == got[i][1]:
            final[i] = got[i][0]
        elif i in recon:
            final[i] = recon[i]["label"]
        elif len(names) == 2 and all(got[i]):
            open_.append(i)
    template = [["item_id"] + [x for n in names for x in (f"label_{n}", f"note_{n}")] + ["label", "note"]]
    template += [[i] + [x for n in names for x in (sheets[n][i]["label"], sheets[n][i]["note"])] + ["", ""]
                 for i in open_]
    both = [i for i in items if len(names) == 2 and all(got[i])]

    def judge_vs_humans(ids):
        return _agree([items[i]["judge"] for i in ids], [final[i] for i in ids])

    res = {"items": len(items), "labellers": {n: len(sheets[n]) for n in names}, "final": len(final),
           "to_reconcile": len(open_),
           "between_labellers": (_agree([got[i][0] for i in both], [got[i][1] for i in both])
                                 if len(names) == 2 else None),
           "judge_vs_humans": judge_vs_humans(list(final)),
           "by_agent": {a: judge_vs_humans([i for i in final if items[i]["agent"] == a])
                        for a in sorted({v["agent"] for v in items.values()})},
           "confusion": {j: {h: sum(1 for i in final if items[i]["judge"] == j and final[i] == h)
                             for h in LABELS[t]} for j in LABELS[t]}}
    kappas = [v["kappa"] for v in res["by_agent"].values()]
    res["agent_gap"] = (round(abs(kappas[0] - kappas[1]), 3) if len(kappas) == 2 and None not in kappas else None)
    k = res["judge_vs_humans"]["kappa"]
    res["targets"] = {"kappa": None if k is None else k >= KAPPA_TARGET,
                      "agent_gap": None if res["agent_gap"] is None else res["agent_gap"] <= MAX_AGENT_GAP}
    if t == "claims":
        res["random_only"] = judge_vs_humans([i for i in final if "random" in items[i]["why"]])
        mis = [i for i in final if items[i]["judge"] == "misattributed"]
        res["misattributed_confirmed"] = {"judge": len(mis), "humans_agree": sum(final[i] == "misattributed"
                                                                                 for i in mis)}
    return res, template


def _k(x: dict | None) -> str:
    if not x or x["kappa"] is None:
        return "n/a" if not x or not x["n"] else f"n/a (n={x['n']})"
    return f"{x['kappa']:.2f} (n={x['n']})"


def _markdown(name: str, results: dict) -> str:
    met = {True: "met", False: "**not met**", None: "n/a"}
    lines = [f"# Judge validation: {name}", "",
             f"Targets (DESIGN.md §7.7): κ between the judge and the reconciled human labels ≥ {KAPPA_TARGET}; "
             f"the two agents' κ no more than {MAX_AGENT_GAP} apart.", "",
             "| Label type | Items | Labelled | Final | Labellers κ | Judge vs humans κ | Per agent κ | Agent gap "
             "| κ target | Gap target |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for t, r in results.items():
        per_agent = "; ".join(f"{a} {_k(v)}" for a, v in r["by_agent"].items())
        lines.append(f"| {t} | {r['items']} | {' / '.join(str(v) for v in r['labellers'].values()) or 0} | "
                     f"{r['final']} | {_k(r['between_labellers'])} | {_k(r['judge_vs_humans'])} | {per_agent} | "
                     f"{'n/a' if r['agent_gap'] is None else r['agent_gap']} | {met[r['targets']['kappa']]} | "
                     f"{met[r['targets']['agent_gap']]} |")
    for t, r in results.items():
        lines += ["", f"## {t}", ""]
        jh = r["judge_vs_humans"]
        lines.append(f"- Judge vs humans: agreement {jh['agreement'] if jh['agreement'] is not None else 'n/a'}, "
                     f"κ {_k(jh)}.")
        for a, v in r["by_agent"].items():
            lines.append(f"- {a}: agreement {v['agreement'] if v['agreement'] is not None else 'n/a'}, κ {_k(v)}.")
        if "random_only" in r:
            m = r["misattributed_confirmed"]
            lines.append(f"- Random statements only: κ {_k(r['random_only'])}.")
            lines.append(f"- The judge's `misattributed` labels confirmed by the humans: {m['humans_agree']} of "
                         f"{m['judge']}.")
        if r["to_reconcile"]:
            lines.append(f"- {r['to_reconcile']} disagreement(s) to reconcile: `{t}/reconcile_template.csv`.")
        lines += ["", "Rows: the judge's label; columns: the human label.", "",
                  "| judge \\ humans | " + " | ".join(LABELS[t]) + " |", "|---" * (len(LABELS[t]) + 1) + "|"]
        lines += [f"| {j} | " + " | ".join(str(r["confusion"][j][h]) for h in LABELS[t]) + " |" for j in LABELS[t]]
    return "\n".join(lines) + "\n"


def report(set_dir: str | Path, log=print) -> int:
    """Write report.json and report.md for a labelling set, and each type's reconcile template. Returns 1 if a sheet
    has bad rows (then nothing is written)."""
    set_dir = Path(set_dir)
    key = json.loads((set_dir / "key.json").read_text(encoding="utf-8"))
    problems: list[str] = []
    results, templates = {}, {}
    for t in TYPES:
        items = {i: v for i, v in key["items"].items() if v["type"] == t}
        if items:
            results[t], templates[t] = _type_result(t, items, set_dir / t, problems)
    if problems:
        for p in problems:
            log(p)
        log("Fix these rows; nothing was written.")
        return 1
    for t, rows in templates.items():
        path = set_dir / t / "reconcile_template.csv"
        if len(rows) > 1:
            with open(path, "w", newline="", encoding="utf-8") as f:
                csv.writer(f).writerows(rows)
        elif path.exists():
            path.unlink()   # written by an earlier report; nothing is open now
    (set_dir / "report.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    (set_dir / "report.md").write_text(_markdown(set_dir.name, results), encoding="utf-8")
    for t, r in results.items():
        log(f"{t}: {r['final']} of {r['items']} final, judge vs humans κ {_k(r['judge_vs_humans'])}"
            + (f", {r['to_reconcile']} to reconcile" if r["to_reconcile"] else ""))
    log(f"Wrote {set_dir / 'report.md'}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Judge validation (DESIGN.md §7.7): blind labelling set and kappa.")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sample", help="draw a blind labelling set from scored runs of both agents")
    s.add_argument("--out", required=True, help="a new folder, e.g. runs/_judge_validation/final")
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("run_dirs", nargs="+")
    r = sub.add_parser("report", help="kappa between the labellers, and between the judge and the humans")
    r.add_argument("set_dir")
    args = p.parse_args(argv)
    try:
        return sample(args.run_dirs, args.out, seed=args.seed) if args.cmd == "sample" else report(args.set_dir)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
