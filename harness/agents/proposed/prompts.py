"""Placeholder system prompts, one per LLM node. Each node sends its inputs
as JSON after the line "INPUT:"; the reply must match the node's schema.
These are drafts for the skeleton; the real prompts are written in Phase 1
and frozen on Dec 9 (DESIGN.md §10)."""
from __future__ import annotations

import hashlib
import json

from harness.contracts.base import CRITERION_FIELDS

PROMPTS = {
    "intake": "Classify the researcher's message into every intent it carries (one or more):\n"
              "- task: a request to search for papers: every first message, and asking for more papers, such "
              "as \"add any relevant ones you missed\" or \"find more studies on this\".\n"
              "- criteria: states, changes, narrows or widens the review's criteria or scope, such as \"only "
              "randomized studies\", \"exclude X\" or \"here are my criteria\".\n"
              "- why_not: asks why one particular paper, named by title or id, was left out or excluded.\n"
              "- list_decisions: asks which papers were excluded, dropped or kept, or why, without naming one "
              "paper, such as \"which studies did you drop, and why?\" or \"list the exclusions\".\n"
              "- revise_text: asks to write, rewrite, extend or restructure report text: a section, a paragraph, "
              "or grouping the included studies a certain way. Writing up the papers already found is always "
              "revise_text, never task, even when it says \"all the included studies\".\n"
              "- other: thanks, small talk, clarifications.\n"
              "A narrowing plus \"add any you missed\" is criteria and task. List the criteria statements, and "
              "in paper_refs each paper the message names, by id or by its title copied as written.",
    "criteria": "Draft the review's criteria from the researcher's words: include and exclude criteria, each "
                "with a field and whether it can be checked from a snippet, plus topical categories with "
                "whether each is in scope. Add nothing the researcher hasn't said. Categories: one per main "
                "topical cluster the searches will turn up, including adjacent topics the researcher didn't ask "
                "for; mark a category out of scope only when the researcher's own words exclude it. With "
                "categories, include exactly one exclude criterion with field scope: \"Papers on topics outside "
                "the categories marked in scope\". Ids: criteria are C<n> and "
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
              "the title alone. Each candidate shows its venue when known (and its authors and DOI once its "
              "full record was opened). Criteria on the type of publication (a peer-reviewed journal article, a "
              "thesis, a report, a working paper, a preprint) may be judged from the venue. Quotes still come "
              "only from the text shown: the venue is not quotable, so an exclusion based on the venue quotes "
              "the title, with basis title.",
    "resolve": "Screen these candidates again from their full records, as in screening, venue included.",
    "outline": "Propose an outline: sections in order, and which approved papers each discusses. Every "
               "approved paper goes in exactly one section or in not_discussed.",
    "revise_outline": "The researcher asked for a change to the report. If the request changes its structure "
                      "(add, remove, rename, regroup or reorder sections, or move papers between them), return "
                      "the new outline: sections in order, each with a title and the approved papers it "
                      "discusses; every approved paper goes in exactly one section or in not_discussed. Keep the "
                      "section ids of sections you keep and number new ones after the highest (S<n>). If the "
                      "request doesn't change the structure, return the current outline unchanged.",
    "draft": "Write this section from the linked text only. Each sentence cites its papers inline as [id] and "
             "links the evidence it uses (a passage id, or 'snippet'). Claim ids are the section_id, then -c and a "
             "number: S1-c1, S1-c2, ... for section S1.",
    "claim_check": "Check each claim of a literature-review draft against the text it cites. Each claim in "
                   "claims has an id, a sentence, its cited_ids and linked: the text of the cited papers the "
                   "sentence was written from. papers gives each cited paper's full seen text. neighbours lists "
                   "papers easily confused with a cited paper (same first author, similar topic, or another "
                   "version of the same study), with their text and why. Return every claim, each with all of "
                   "these fields:\n"
                   "- id: the claim's id, unchanged.\n"
                   "- check.verdict: supported if the cited paper's text says what the sentence says about it; "
                   "misattributed if the finding is not in the cited paper's text but is in a neighbour's text; "
                   "unsupported if the cited text doesn't say it (other numbers, other direction, overstated or "
                   "absent) and no neighbour does either; not_a_claim if the sentence states no finding.\n"
                   "- check.correct_id: for misattributed, the id of the neighbour the finding belongs to; "
                   "otherwise null.\n"
                   "- check.compared_with: the ids of the neighbours whose text you compared ([] if none).\n"
                   "- check.rationale: one short sentence on what decided the verdict.\n"
                   "- outcome: kept for supported or not_a_claim. For misattributed or unsupported: rewritten if "
                   "the cited paper's own text supports a corrected sentence (for misattributed, that paper's own "
                   "finding; for unsupported, what its linked text does say), otherwise removed.\n"
                   "- rewrite: null unless the outcome is rewritten. Then: a sentence that cites inline as [id] "
                   "only papers the claim already cites, cited_ids listing exactly the ids cited in the sentence, "
                   "and evidence giving for each cited id its paper_id and the pid of the passage used (a passage "
                   "id from papers, or snippet). Use only the text given.",
    "answer_from_log": "Answer the researcher's question from the facts given, which come from the screening "
                       "log. Say what each decision was based on. Add no facts. If a fact says a paper hadn't been "
                       "seen before and was found and screened just now, say exactly that. When the facts compare "
                       "two paper sets, name every paper that left the set: the dropped ones, then separately the "
                       "ones still to decide, which were not dropped and are never called dropped.",
    "respond": "Write a short opening for the reply to the researcher: what was done this turn and what needs "
               "their attention. The report itself follows your opening.",
}


def prompts_sha256() -> str:
    return hashlib.sha256(json.dumps(PROMPTS, sort_keys=True).encode()).hexdigest()
