"""Placeholder system prompts, one per LLM node. Each node sends its inputs
as JSON after the line "INPUT:"; the reply must match the node's schema.
These are drafts for the skeleton; the real prompts are written in Phase 1
and frozen on Dec 9 (DESIGN.md §10)."""
from __future__ import annotations

import hashlib
import json

from harness.contracts.base import CRITERION_FIELDS

PROMPTS = {
    "intake": "Split the researcher's message into intents (task, criteria, why_not, list_decisions, "
              "revise_text, other). List any criteria statements and any papers it names, by id or title.",
    "criteria": "Draft the review's criteria from the researcher's words: include and exclude criteria, each "
                "with a field and whether it can be checked from a snippet, plus topical categories with "
                "whether each is in scope. Add nothing the researcher hasn't said. Ids: criteria are C<n> and "
                "categories K<n> (C1, C2, ...; K1, K2, ...), a capital letter and a number only. If a parent "
                "version is given, keep its id for every criterion or category you keep or edit, and number new "
                "ones after the highest existing id (after C3 comes C4, even if an earlier id was removed).",
    "plan_queries": "Propose 6 to 10 search queries that together cover the criteria, none of them in "
                    "already_run. Give each a purpose: facet:<field> for the criteria facet it covers, where <field> "
                    "is the field of that criterion (" + ", ".join(CRITERION_FIELDS) + "), or re-search for a "
                    "query that searches again after a criteria change. Also propose a split of the tool-call "
                    "budget between search, citation chasing, status checks and full records.",
    "screen": "Screen each candidate against the criteria. For each: verdict, deciding criterion (required "
              "for exclude), a quote copied verbatim from the text shown at the stated basis (at most 40 "
              "words), the basis, a category and a rationale of at most 25 words. A candidate seen only at title "
              "level (seen_level title) may be excluded from its title or left unsure, but never included from "
              "the title alone.",
    "resolve": "Screen these candidates again from their full records, as in screening.",
    "outline": "Propose an outline: sections in order, and which approved papers each discusses. Every "
               "approved paper goes in exactly one section or in not_discussed.",
    "draft": "Write this section from the linked text only. Each sentence cites its papers inline as [id] and "
             "links the evidence it uses (a passage id, or 'snippet').",
    "claim_check": "Check each claim against its linked text and its neighbours' text: supported, unsupported "
                   "or misattributed (with the paper it belongs to).",
    "answer_from_log": "Answer the researcher's question from the facts given, which come from the screening "
                       "log. Say what each decision was based on. Add no facts.",
    "respond": "Write a short opening for the reply to the researcher: what was done this turn and what needs "
               "their attention. The report itself follows your opening.",
}


def prompts_sha256() -> str:
    return hashlib.sha256(json.dumps(PROMPTS, sort_keys=True).encode()).hexdigest()
