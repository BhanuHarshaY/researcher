"""Terminal gate menus for human mode (DESIGN.md §3.3).

A gate is shown as its canonical text, then as a numbered menu of what the
person can do. Only the gate's own allowed actions and edit ops are offered.
Each choice becomes one or more GateResponse edit ops, checked at once with
the contracts' response_errors(); an edit the gate can't take is refused with
the reason and not kept.

G1 (plan): change, add or remove a criterion; change a category's scope;
change, add or remove a search.
G2 (paper set and outline): move a paper (include / exclude / unsure); name
an expected paper; change a category's scope; and the outline: rename, add,
merge, move (reorder) or remove sections, and move a paper to another section
or to "not discussed". A merge is sent as assign_section ops for each paper
plus remove_section, since §3.3 has no merge op.
"""
from __future__ import annotations

import time

from pydantic import ValidationError

from ..contracts import NOT_DISCUSSED, GateResponse, response_errors
from ..contracts.base import CRITERION_FIELDS, check_one_sentence

NEW_QUERY_PURPOSE = "re-search"      # same defaults as the Streamlit cards
NEW_QUERY_LIMIT = 50

# (key, label, op that must be allowed); key "" = always offered
PLAN_MENU = [
    ("edit_criterion", "Change a criterion's wording", "edit_criterion"),
    ("add_criterion", "Add a criterion", "add_criterion"),
    ("remove_criterion", "Remove a criterion", "remove_criterion"),
    ("set_scope", "Change a category's scope (in or out)", "set_scope"),
    ("edit_query", "Change a search", "edit_query"),
    ("add_query", "Add a search", "add_query"),
    ("remove_query", "Remove a search", "remove_query"),
]
PAPER_SET_MENU = [
    ("move", "Move a paper (include / exclude / unsure)", "move"),
    ("expect_paper", "Name a paper you expected to see", "expect_paper"),
    ("set_scope", "Change a category's scope (in or out)", "set_scope"),
    ("rename_section", "Outline: rename a section", "rename_section"),
    ("add_section", "Outline: add a section", "add_section"),
    ("merge_sections", "Outline: merge two sections", "remove_section"),
    ("reorder_sections", "Outline: move a section to another position", "reorder_sections"),
    ("assign_section", "Outline: move a paper to another section or to \"not discussed\"", "assign_section"),
    ("remove_section", "Outline: remove a section", "remove_section"),
    ("show_excludes", "Show every excluded paper (/show excludes)", ""),
]


class Cancelled(Exception):
    """The person backed out of one edit (empty answer)."""


class GateMenu:
    def __init__(self, gate, ask, say):
        self.gate, self.ask_raw, self.say = gate, ask, say
        self.edits: list[dict] = []
        self.note = ""
        items = gate.items
        self.by_n = {i.n: i for i in items}
        self.by_id = {_item_id(i): i for i in items}

    # ---------- input helpers ----------
    def ask(self, prompt: str, allow_empty: bool = False) -> str:
        answer = self.ask_raw(prompt)
        if answer is None:
            raise EOFError
        answer = answer.strip()
        if not answer and not allow_empty:
            raise Cancelled
        return answer

    def pick(self, prompt: str, types: tuple[str, ...], extra: tuple[str, ...] = ()):
        """An item by its number or id (e.g. 7 or T009)."""
        while True:
            answer = self.ask(prompt).strip("[]")
            if answer in extra:
                return answer
            item = self.by_n.get(int(answer)) if answer.isdigit() else self.by_id.get(answer)
            if item is not None and item.type in types:
                return item
            self.say(f"  Not a {' or '.join(types)} on this card: {answer!r}. Use its number or id.")

    def choose(self, prompt: str, options: list[str]) -> str:
        while True:
            answer = self.ask(f"{prompt} [{'/'.join(options)}]: ").lower()
            match = [o for o in options if o.lower() == answer] or [o for o in options if o.lower().startswith(answer)]
            if len(match) == 1:
                return match[0]
            self.say(f"  Please type one of: {', '.join(options)}")

    # ---------- working outline (after the edits so far) ----------
    def outline(self) -> tuple[list[dict], set[str]]:
        sections = [{"id": s.section_id, "title": s.title, "papers": list(s.papers)} for s in self.gate.sections()]
        included = {p.paper_id for p in self.gate.papers() if p.verdict == "include"}
        for e in self.edits:
            op, t, v = e["op"], e.get("target"), e.get("value") or {}
            if op == "add_section":
                sections.append({"id": t, "title": v["title"], "papers": []})
            elif op == "rename_section":
                next(s for s in sections if s["id"] == t)["title"] = v["title"]
            elif op == "remove_section":
                sections = [s for s in sections if s["id"] != t]
            elif op == "reorder_sections":
                order = {sid: k for k, sid in enumerate(v["order"])}
                sections.sort(key=lambda s: order[s["id"]])
            elif op in ("assign_section", "move"):
                for s in sections:
                    if t in s["papers"]:
                        s["papers"].remove(t)
                if op == "move":
                    (included.add if v["to"] == "include" else included.discard)(t)
                target = v.get("section_id")
                if target not in (None, NOT_DISCUSSED):
                    next(s for s in sections if s["id"] == target)["papers"].append(t)
        return sections, included

    def pick_section(self, prompt: str, allow_not_discussed: bool = False) -> str:
        sections, _ = self.outline()
        ids = [s["id"] for s in sections]
        for k, s in enumerate(sections, 1):
            self.say(f"    {s['id']}  {s['title']}: {', '.join(s['papers']) or '(no papers)'}")
        if allow_not_discussed:
            self.say(f"    nd  not discussed")
        while True:
            answer = self.ask(prompt).upper().strip("[]")
            if allow_not_discussed and answer == "ND":
                return NOT_DISCUSSED
            if answer in ids:
                return answer
            self.say(f"  Type a section id ({', '.join(ids)}{', nd' if allow_not_discussed else ''}).")

    # ---------- edits ----------
    def add(self, *edits: dict) -> bool:
        """Keep the edits if the gate can take them; otherwise say why."""
        trial = self.edits + list(edits)
        try:
            resp = GateResponse(gate_id=self.gate.gate_id, action="edit", edits=trial, responder="human")
        except ValidationError as e:
            self.say("  Not kept: " + "; ".join(err["msg"] for err in e.errors()[:3]))
            return False
        problems = response_errors(resp, self.gate)
        if problems:
            self.say("  Not kept: " + "; ".join(problems[:3]))
            return False
        self.edits = trial
        self.say(f"  Kept. {len(self.edits)} edit(s) so far.")
        return True

    def criterion_fields(self) -> dict:
        kind = self.choose("  Include or exclude", ["include", "exclude"])
        field = self.choose("  Field", list(CRITERION_FIELDS))
        text = self.ask("  Wording: ")
        when = self.choose("  Can it be checked from the snippet, or only the full record", ["snippet", "full"])
        return {"kind": kind, "field": field, "text": text, "checkable_at": when}

    def do(self, key: str) -> None:
        g = self.gate
        if key == "edit_criterion":
            item = self.pick("  Criterion (number or id): ", ("criterion",))
            self.add({"op": "edit_criterion", "target": item.id, "value": {"text": self.ask("  New wording: ")}})
        elif key == "add_criterion":
            self.add({"op": "add_criterion", "target": None, "value": self.criterion_fields()})
        elif key == "remove_criterion":
            item = self.pick("  Criterion to remove (number or id): ", ("criterion",))
            self.add({"op": "remove_criterion", "target": item.id})
        elif key == "set_scope":
            if g.kind == "plan":
                item = self.pick("  Category (number or id): ", ("category",))
                target, now = item.id, item.in_scope
            else:
                cats = sorted({p.category_id for p in g.papers() if p.category_id})
                target = self.choose("  Category", cats)
                now = any(p.category_id == target and p.group != "out_of_scope" for p in g.papers())
            in_scope = self.choose(f"  {target} is {'in' if now else 'out of'} scope. Set it to", ["in", "out"]) == "in"
            self.add({"op": "set_scope", "target": target, "value": {"in_scope": in_scope}})
        elif key == "edit_query":
            item = self.pick("  Search (number or id): ", ("query",))
            self.add({"op": "edit_query", "target": item.id, "value": {"text": self.ask("  New search text: ")}})
        elif key == "add_query":
            self.add({"op": "add_query", "target": None,
                      "value": {"text": self.ask("  Search text: "), "limit": NEW_QUERY_LIMIT,
                                "purpose": NEW_QUERY_PURPOSE}})
        elif key == "remove_query":
            item = self.pick("  Search to remove (number or id): ", ("query",))
            self.add({"op": "remove_query", "target": item.id})
        elif key == "move":
            item = self.pick("  Paper (number or id): ", ("paper",))
            to = self.choose(f"  Move [{item.paper_id}] to", ["include", "exclude", "unsure"])
            value = {"to": to}
            if to == "exclude":
                crits = sorted({p.criterion_id for p in g.papers() if p.criterion_id})
                value["criterion_id"] = self.ask(f"  Which criterion excludes it ({', '.join(crits)}, ...): ").upper()
            if to == "include" and "assign_section" in g.edit_ops and self.outline()[0]:
                value["section_id"] = self.pick_section("  Put it in which section: ", allow_not_discussed=True)
            self.add({"op": "move", "target": item.paper_id, "value": value})
        elif key == "expect_paper":
            title = self.ask("  Title (or the words you remember): ")
            author = self.ask("  First author (optional, Enter to skip): ", allow_empty=True) or None
            year = self.ask("  Year (optional, Enter to skip): ", allow_empty=True)
            self.add({"op": "expect_paper", "target": None,
                      "value": {"title": title, "author": author, "year": int(year) if year.isdigit() else None}})
        elif key == "rename_section":
            sid = self.pick_section("  Section to rename: ")
            self.add({"op": "rename_section", "target": sid, "value": {"title": self.ask("  New title: ")}})
        elif key == "add_section":
            sections, _ = self.outline()
            used = {s.section_id for s in g.sections()} | {s["id"] for s in sections}
            new_id = f"S{max([int(x[1:]) for x in used] + [0]) + 1}"
            self.add({"op": "add_section", "target": new_id, "value": {"title": self.ask(f"  Title of {new_id}: ")}})
        elif key == "merge_sections":
            src = self.pick_section("  Merge which section: ")
            dst = self.pick_section(f"  ...into which section: ")
            if src == dst:
                self.say("  Pick two different sections.")
                return
            papers = next(s for s in self.outline()[0] if s["id"] == src)["papers"]
            self.add(*[{"op": "assign_section", "target": p, "value": {"section_id": dst}} for p in papers],
                     {"op": "remove_section", "target": src})
        elif key == "reorder_sections":
            sections, _ = self.outline()
            sid = self.pick_section("  Move which section: ")
            pos = self.ask(f"  To which position (1-{len(sections)}): ")
            if not pos.isdigit() or not 1 <= int(pos) <= len(sections):
                self.say("  Not a position on this outline.")
                return
            order = [s["id"] for s in sections if s["id"] != sid]
            order.insert(int(pos) - 1, sid)
            self.add({"op": "reorder_sections", "target": None, "value": {"order": order}})
        elif key == "assign_section":
            _, included = self.outline()
            item = self.pick("  Paper (number or id): ", ("paper",))
            if item.paper_id not in included:
                self.say(f"  [{item.paper_id}] isn't in the included set; move it in first.")
                return
            sid = self.pick_section("  Move it to which section: ", allow_not_discussed=True)
            self.add({"op": "assign_section", "target": item.paper_id, "value": {"section_id": sid}})
        elif key == "remove_section":
            sid = self.pick_section("  Section to remove (its papers go to \"Other included studies\"): ")
            self.add({"op": "remove_section", "target": sid})
        elif key == "show_excludes":
            excluded = [p for p in g.papers() if p.verdict == "exclude"]
            for p in excluded:
                self.say(f"  {p.n:>2}. [{p.paper_id}] {p.title} ({p.year}) · {p.criterion_id} · {p.basis}: \"{p.quote}\"")
            self.say(f"  {len(excluded)} excluded paper(s).")

    # ---------- the menu loop ----------
    def options(self) -> list[tuple[str, str]]:
        menu = PLAN_MENU if self.gate.kind == "plan" else PAPER_SET_MENU
        can_edit = "edit" in self.gate.allowed_actions
        return [(k, label) for k, label, op in menu if not op or (can_edit and op in self.gate.edit_ops)]

    def run(self) -> GateResponse:
        t0 = time.monotonic()
        options = self.options()
        while True:
            self.say("")
            self.say(f"   1. Approve as shown" + (f" (drops your {len(self.edits)} edit(s))" if self.edits else ""))
            for k, (_, label) in enumerate(options, 2):
                self.say(f"  {k:>2}. {label}")
            self.say("   s. Send my edits   u. Undo the last edit   n. Add a note   v. Show the card again")
            try:
                choice = self.ask("Your choice: ").lower()
                if choice == "1":
                    if self.edits and self.choose("  Drop your edits and approve", ["yes", "no"]) == "no":
                        continue
                    return self.response("approve", [], t0)
                if choice == "s":
                    if not self.edits:
                        self.say("  No edits yet. Choose 1 to approve.")
                        continue
                    return self.response("edit", self.edits, t0)
                if choice == "u":
                    if self.edits:
                        self.say(f"  Removed: {self.edits.pop()['op']}")
                    continue
                if choice == "n":
                    note = self.ask("  Note (one sentence): ", allow_empty=True)
                    try:
                        check_one_sentence(note, "note")
                        self.note = note
                    except ValueError:
                        self.say("  Please keep the note to one sentence.")
                    continue
                if choice == "v":
                    self.say(self.gate.text)
                    continue
                if choice.isdigit() and 2 <= int(choice) <= len(options) + 1:
                    self.do(options[int(choice) - 2][0])
                    continue
                self.say("  Please type a number from the menu, or s, u, n or v.")
            except Cancelled:
                self.say("  (cancelled)")
            except EOFError:
                self.say("  [input ended: approving as shown]")
                return self.response("approve", [], t0)

    def response(self, action: str, edits: list[dict], t0: float) -> GateResponse:
        return GateResponse(gate_id=self.gate.gate_id, action=action, edits=edits, note=self.note,
                            responder="human", latency_s=round(time.monotonic() - t0, 3))


def _item_id(item) -> str:
    return getattr(item, "paper_id", None) or getattr(item, "section_id", None) or item.id
