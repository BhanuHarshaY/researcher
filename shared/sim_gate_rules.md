# Simulated-user gate rules — PLACEHOLDER

> **PLACEHOLDER. Not the real rules.** Owner: **Vishwani** (DESIGN.md §3.5,
> OD4). The real rules SG1–SG9 replace this file before the freeze on Dec 9.
> Until then the simulated user approves every gate. The harness records this
> file's sha256 in `config.json` (`sim_gate_rules_sha256`), so runs made with
> the placeholder can be told apart from runs made with the real rules.

You are answering a gate: a card where the research assistant asks you to
approve its plan (criteria and searches) or its paper set and outline.

Rule for now: **reply with `approve` and no edits.** Leave the note empty.

The real rules will cover (DESIGN.md §3.5): SG1 allowed replies only; SG2 no
leaking later script messages; SG3–SG4 the plan gate; SG5 the paper-set gate;
SG6 at most two rounds; SG7 no meta questions; SG8 gates don't advance the
script; SG9 outline edits.
