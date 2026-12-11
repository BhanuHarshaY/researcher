"""Verbatim quotes for screening decisions (DESIGN.md §4.2).

A screener's quote passes when it matches one text the tools showed at its
stated basis word for word, after normalizing case, whitespace, accents,
Unicode compatibility forms (ligatures, non-breaking spaces), curly quotes
and dashes. The decision then stores the matched span as the text has it, so
every decision with quote_verified also passes the contract's plain check
(quote_in_seen_text), which compares characters exactly.
"""
from __future__ import annotations

import re
import unicodedata

from harness.contracts.models import SeenText, text_at_basis

_TRANSLATE = str.maketrans({
    "‘": "'", "’": "'", "‚": "'", "‛": "'",
    "“": '"', "”": '"', "„": '"',
    "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "−": "-",
})
_QUOTE_EDGES = " \t\n\"'`.,;:!?()[]"


def _normalized(text: str) -> tuple[str, list[int]]:
    """normalize(text), and for each of its characters the index in text of the character it came from."""
    out: list[str] = []
    where: list[int] = []
    gap = False
    for i, ch in enumerate(text):
        for c in unicodedata.normalize("NFKD", ch).translate(_TRANSLATE).casefold():
            if unicodedata.combining(c):
                continue                                   # accents: "café" and "cafe" match
            if c.isspace():
                gap = bool(out)
                continue
            if gap:
                out.append(" ")
                where.append(i)
                gap = False
            out.append(c)
            where.append(i)
    return "".join(out), where


def normalize(text: str | None) -> str:
    """Casefolded NFKD text without accents, with straight quotes and hyphens and single spaces."""
    return _normalized(text or "")[0]


def find_quote(quote: str, seen: dict, basis: str) -> str | None:
    """The span of one text seen at this basis (seen: a PaperView's seen_text) that the quote matches after
    normalize(), as that text has it; None if no text has it. A quote can't run from one text into another
    (the title into the snippet, say). Quote marks and punctuation around the quote are dropped when the text
    doesn't have them."""
    q = normalize(quote)
    options = [x for x in dict.fromkeys((q, q.strip(_QUOTE_EDGES))) if x]
    for text in text_at_basis(SeenText(**seen), basis):
        norm, where = _normalized(text)
        for x in options:
            k = norm.find(x)
            if k >= 0:
                return text[where[k]:where[k + len(x) - 1] + 1]
    return None


def first_words(text: str, n: int) -> str:
    """The first n words of text with the text's own spacing, so the result is a verbatim quote of it."""
    m = re.match(r"\s*(\S+(?:\s+\S+){0,%d})" % (n - 1), text or "")
    return m.group(1) if m else ""
