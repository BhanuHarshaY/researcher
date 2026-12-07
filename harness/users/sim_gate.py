"""Simulated-user gate rules (DESIGN.md §3.5): the rules file and the rule checks.

shared/sim_gate_rules.md holds the rules. The block between its sim-rules
markers goes into the sim user's prompt verbatim (load_rules); run.py records
the whole file's sha256 in config.json.

SimUser.answer_gate() (sim_user.py) makes the LLM call and the structural
checks (GateResponse, response_errors, one retry). rule_errors() then checks a
structurally valid answer against SG2-SG9. Any problem turns the answer into a
plain approve, with no retry: a retry note would have to name the rule, and
for SG2 that would put words from unsent scripted messages into the prompt.
"""
from __future__ import annotations

import re
from pathlib import Path

from ..config import REPO_ROOT
from ..contracts import GateResponse
from ..contracts.base import STATUS_FLAGS
from ..tools.mock_search import tokenize

RULES_PATH = REPO_ROOT / "shared" / "sim_gate_rules.md"
RULES_START = "<!-- sim-rules:start -->"
RULES_END = "<!-- sim-rules:end -->"

# Ops a card may offer that the simulated user never uses, with the rule that says so.
SIM_FORBIDDEN_OPS = {"add_query": "SG4", "edit_query": "SG4", "remove_section": "SG9", "reorder_sections": "SG9"}
OUTLINE_OPS = frozenset({"add_section", "rename_section", "assign_section"})
MAX_SIM_MOVES = 3          # SG5
MAX_OUTLINE_EDITS = 2      # SG9
MIN_GROUNDED_SHARE = 0.6   # SG3, SG5, SG9: share of content words found in the researcher's messages
LEAK_MIN_CHARS = 4         # SG2: shorter words never count as a leak on their own

# Words common in any review conversation. On their own they never count as a
# leak from a scripted message that hasn't been sent yet.
GENERIC_WORDS = frozenset("""
    about across after again alone also another answer anyone approve article
    articles assistant before being better between both brief briefly build called
    care check cite cited claim claims closely compared considered context could cover criteria
    criterion current design didn differ directly doesn don drop dropped each
    earlier edit every everything evidence exactly example exclude excluded
    exclusion expected feel final find finding findings fine first found full give given
    help include included including inclusion isn keep know later leave less like
    list little long main make maybe message missed more most much must need needs
    note ones only other paper papers part people please plus question range read
    really reason reasons relevant report research review revise right same says
    search section should show side since some someone started study studies
    summarize sure synthesize tell thank thanks that them there these thing think
    this those together update updated version versus want wasn what when where
    which while whole why will with without work would write your
""".split())

_PLACEHOLDER_RE = re.compile(r"\{(?:title|id):[^{}]*\}")
_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+")
_CRITERION_ID_RE = re.compile(r"\bC\d+\b")


# ---------- rules file ----------

def load_rules(path: str | Path = RULES_PATH) -> str:
    """The rules block that goes into the sim user's prompt (between the markers)."""
    text = Path(path).read_text()
    start, end = text.find(RULES_START), text.find(RULES_END)
    if start < 0 or end < start:
        raise ValueError(f"{path}: missing {RULES_START} ... {RULES_END} markers")
    return text[start + len(RULES_START):end].strip()


# ---------- what the card offers the sim user ----------

def is_add_one_gate(gate) -> bool:
    """A one-paper "add this paper?" card (DESIGN.md §2.4).

    §3.3 has no field for this yet, so any paper-set card with exactly one
    paper item counts.
    """
    return gate.kind == "paper_set" and len(gate.papers()) == 1


def sim_ops(gate) -> list[str]:
    """The card's edit ops that the sim user may use."""
    ops = [op for op in gate.edit_ops if op not in SIM_FORBIDDEN_OPS]
    return [op for op in ops if op == "move"] if is_add_one_gate(gate) else ops


def criterion_ids(*texts: str) -> set[str]:
    """Criterion ids (C<n>) named in texts, such as earlier cards."""
    return {m for t in texts for m in _CRITERION_ID_RE.findall(t or "")}


# ---------- words ----------

def _singular(t: str) -> str:
    """A rough singular, applied the same way to every side of a comparison."""
    if len(t) <= 4 or not t.endswith("s") or t.endswith("ss"):
        return t
    if t.endswith("ies"):
        return t[:-3] + "y"
    if t.endswith(("sses", "xes", "ches", "shes")):
        return t[:-2]
    return t[:-1]


def _words(text: str) -> set[str]:
    """Content words, lowercased and made singular."""
    return {_singular(t) for t in tokenize(text or "")}


_GENERIC = frozenset(_singular(w) for w in GENERIC_WORDS)


def grounded_share(text: str, source_words: set[str]) -> float:
    """Share of text's content words that appear in source_words (1.0 for no words)."""
    words = _words(text)
    if not words:
        return 1.0
    return len(words & source_words) / len(words)


def leaked_words(texts: list[str], future_messages: list[str], shown: list[str]) -> set[str]:
    """Words in texts that come from a scripted message not sent yet (SG2).

    A word counts only if a not-yet-sent scripted message contains it, none
    of the `shown` texts (what the conversation has shown so far) uses it, it
    is at least LEAK_MIN_CHARS long and it isn't in GENERIC_WORDS.
    Placeholders such as {title:...} are dropped first: the sim user can't
    know which paper fills them.
    """
    seen = set().union(*(_words(m) for m in shown))
    future = set().union(*(_words(_PLACEHOLDER_RE.sub(" ", m)) for m in future_messages))
    distinctive = {w for w in future - seen if len(w) >= LEAK_MIN_CHARS and w not in _GENERIC}
    return set().union(*(_words(t) for t in texts)) & distinctive


def first_sentence(text: str) -> str:
    """The note's first sentence, with whitespace collapsed (SG1)."""
    text = " ".join((text or "").split())
    return _SENTENCE_END_RE.split(text, maxsplit=1)[0] if text else ""


# ---------- the rules ----------

def _edit_texts(edit) -> list[str]:
    """Free text an edit carries, for the SG2 check."""
    texts = [getattr(edit.value, k, None) for k in ("text", "title", "author")]
    return [t for t in texts if isinstance(t, str)]


def _move_problem(paper, value, add_one: bool, out_of_scope: set[str], known_criteria: set[str]) -> str | None:
    """SG5: a sim move goes to exclude, names a criterion it has seen, and needs
    a reason the card itself shows (except on a one-paper card)."""
    pid = paper.paper_id
    if value.to != "exclude":
        return f"move {pid}: the simulated user only moves papers to exclude"
    if value.criterion_id not in known_criteria:
        return f"move {pid}: criterion {value.criterion_id} isn't shown on this card or an earlier one"
    if add_one:
        return None
    if paper.verdict == "exclude":
        return f"move {pid}: the card already excludes it"
    if paper.status.result in STATUS_FLAGS or paper.category_id in out_of_scope:
        return None
    return f"move {pid}: the card shows no status flag or out-of-scope category for it"


def rule_errors(gate, response: GateResponse, *, said: list[str], future: list[str],
                earlier_cards: list[str] = ()) -> list[str]:
    """Problems with a structurally valid sim answer under SG2-SG9; [] means keep it.

    said:          the researcher's chat messages so far
    future:        its scripted messages not sent yet (templates as in case.yaml)
    earlier_cards: the text of the cards it has already answered
    """
    problems: list[str] = []
    said_words = set().union(*(_words(m) for m in said))
    if gate.round >= 2 and response.action != "approve":
        problems.append("SG6: approve in round 2")

    add_one = is_add_one_gate(gate)
    papers = {p.paper_id: p for p in gate.papers()} if gate.kind == "paper_set" else {}
    out_of_scope = {p.category_id for p in papers.values() if p.group == "out_of_scope" and p.category_id}
    labels = {i.id: i.label for i in gate.items if i.type == "category"}
    known_criteria = criterion_ids(gate.text, *earlier_cards) | {p.criterion_id for p in papers.values()
                                                                if p.criterion_id}
    if gate.kind == "plan":
        known_criteria |= set(gate.item_ids("criterion"))

    moves = outline = 0
    for e in response.edits:
        if e.op in SIM_FORBIDDEN_OPS:
            problems.append(f"{SIM_FORBIDDEN_OPS[e.op]}: the simulated user never uses {e.op}")
            continue
        if add_one and e.op != "move":
            problems.append("SG5: a one-paper card gets no edit other than moving that paper to exclude")
            continue
        if e.op == "move":
            moves += 1
            if e.target in papers and (why := _move_problem(papers[e.target], e.value, add_one,
                                                              out_of_scope, known_criteria)):
                problems.append(f"SG5: {why}")
        elif e.op in ("add_criterion", "edit_criterion") and e.value.text is not None:
            if grounded_share(e.value.text, said_words) < MIN_GROUNDED_SHARE:
                problems.append(f"SG3: {e.op} doesn't restate the researcher's own words")
        elif e.op == "expect_paper":
            named = " ".join(t for t in (e.value.title, e.value.author) if t)
            if grounded_share(named, said_words) < MIN_GROUNDED_SHARE:
                problems.append("SG5: the expected paper hasn't been named in the researcher's messages")
        elif e.op in OUTLINE_OPS:
            outline += 1
            if e.op in ("add_section", "rename_section") and \
                    grounded_share(e.value.title, said_words) < MIN_GROUNDED_SHARE:
                problems.append(f"SG9: {e.op} {e.target}: the title doesn't cover something the researcher asked for")
    if moves > MAX_SIM_MOVES:
        problems.append(f"SG5: {moves} moves; at most {MAX_SIM_MOVES} per card")
    if outline > MAX_OUTLINE_EDITS:
        problems.append(f"SG9: {outline} outline edits; at most {MAX_OUTLINE_EDITS} per card")

    # SG2. The note and an edit's text may reuse words the conversation has shown: the
    # researcher's messages, this card and earlier ones. A scope change is checked against
    # the researcher's words only, since its category label is always on the card.
    texts = [response.note] + [t for e in response.edits for t in _edit_texts(e)]
    scoped = [labels[e.target] for e in response.edits if e.op == "set_scope" and e.target in labels]
    leak = leaked_words(texts, future, [*said, gate.text, *earlier_cards]) | leaked_words(scoped, future, said)
    if leak:
        problems.append(f"SG2: uses words from a later scripted message: {', '.join(sorted(leak))}")
    return problems
