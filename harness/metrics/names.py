"""Fixed core metric names (CLAUDE.md). Identical across all cases.

Standard library only, so summarize.py can run on the host without installing
anything.
"""

QUALITY_METRICS = [
    "recall_gold",
    "precision_set",
    "off_scope_rate",
    "claim_support_rate",
    "trap_flag_rate",
    "near_miss_exclusion_rate",
    "exclusion_explained",
    "steer_preservation",
]
COST_METRICS = ["user_turns", "tool_calls", "input_tokens", "output_tokens", "wall_time_s"]
BREAKDOWN_FLAGS = [
    "bd_scope_drift",
    "bd_missed_key_paper",
    "bd_opaque_screening",
    "bd_cant_steer",
    "bd_misattribution",
    "bd_status_ignored",
]
ALL_METRICS = QUALITY_METRICS + COST_METRICS + BREAKDOWN_FLAGS
# DESIGN.md §7.2 metrics under reward.json["extra_metrics"]; not core metrics. The first seven
# come from the run files alone (harness/metrics/extra.py); drop_list_f1, scope_flag_rate and
# interventions need judge labels (score.py).
EXTRA_METRICS = ["gate_count", "gate_rounds", "gate_edits", "gate_items_shown", "gate_time_s",
                 "empty_replies", "cost_usd", "drop_list_f1", "scope_flag_rate", "interventions"]


def null_reward() -> dict:
    return {k: None for k in ALL_METRICS}
