"""Shared configuration: repo paths, pinned models, loop limits.

Model names live ONLY in config/models.yaml. Every module that needs a model
name gets it through load_models().
"""
from __future__ import annotations

import os
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
MODELS_PATH = REPO_ROOT / "config" / "models.yaml"
CASES_DIR = REPO_ROOT / "cases"
RUNS_DIR = REPO_ROOT / "runs"

# Loop limits (CLAUDE.md: max 40 tool calls per turn, max 6 user turns).
MAX_TOOL_CALLS = 40
MAX_USER_TURNS = 6

# max_tokens per model call. Non-streaming requests, so stay well under SDK timeouts.
AGENT_MAX_TOKENS = 16000
SIM_USER_MAX_TOKENS = 16000  # includes the sim model's thinking tokens

_REQUIRED_KEYS = ("agent_model", "sim_user_model", "judge_model", "temperature")


PROVIDERS = ("anthropic", "gemini", "ollama", "fake")
# The three test cases (DESIGN.md §7.4): proposed runs on them need the freeze (harness/freeze.py).
TEST_CASES = ("case1_systematic_review", "case2_related_work", "case3_field_map")
THINKING_LEVELS = ("minimal", "low", "medium", "high")
DEFAULT_THINKING_LEVEL = {"gemini": "low"}   # development only; anthropic never gets one
EFFORT = "api_default"   # OD7: no effort parameter is ever sent; recorded in config.json
_ROLE_KEYS = ("agent_model", "sim_user_model", "judge_model")


def load_models() -> dict:
    with open(MODELS_PATH) as f:
        cfg = yaml.safe_load(f)
    missing = [k for k in _REQUIRED_KEYS if k not in cfg]
    if missing:
        raise ValueError(f"{MODELS_PATH} is missing keys: {missing}")
    return cfg


def resolve_models(cfg: dict | None = None) -> dict:
    """The provider and the models each role uses.

    provider: anthropic (the default) returns the top-level models unchanged,
    so the baseline, sim user and judge run exactly as before. Any other
    provider takes its models from dev_models.<provider>.
    """
    cfg = load_models() if cfg is None else cfg
    provider = cfg.get("provider", "anthropic")
    if provider not in PROVIDERS:
        raise ValueError(f"provider must be one of {PROVIDERS}, got {provider!r}")
    if "thinking_level" in cfg:
        raise ValueError("thinking_level is development-only: set it under dev_models.<provider>")
    out = {"provider": provider, "temperature": cfg["temperature"], "thinking_level": None,
           "prices_usd_per_mtok": cfg.get("prices_usd_per_mtok") or {}}
    if provider == "anthropic":
        out.update({k: cfg[k] for k in _ROLE_KEYS})
        return out
    dev = (cfg.get("dev_models") or {}).get(provider)
    if not dev:
        raise ValueError(f"provider {provider!r} needs dev_models.{provider} in {MODELS_PATH}")
    missing = [k for k in _ROLE_KEYS if k not in dev]
    if missing:
        raise ValueError(f"dev_models.{provider} is missing {missing}")
    out.update({k: dev[k] for k in _ROLE_KEYS})
    level = dev.get("thinking_level", DEFAULT_THINKING_LEVEL.get(provider))
    if level is not None and provider not in DEFAULT_THINKING_LEVEL:
        raise ValueError(f"thinking_level isn't supported for provider {provider!r}")
    if level is not None and level not in THINKING_LEVELS:
        raise ValueError(f"thinking_level must be one of {THINKING_LEVELS}, got {level!r}")
    out["thinking_level"] = level
    return out


BUDGET_PATH = REPO_ROOT / "config" / "budget.yaml"
BUDGET_STEPS = ("search", "chase", "full_record", "status")


def load_budget(path=None) -> dict:
    """The proposed agent's tool-call budget per user turn (config/budget.yaml)."""
    path = BUDGET_PATH if path is None else path
    with open(path) as f:
        b = yaml.safe_load(f)
    if b["cap"] != MAX_TOOL_CALLS:
        raise ValueError(f"{path}: cap is {b['cap']}, but the harness cap is {MAX_TOOL_CALLS} (OD2: never raised)")
    if sorted(b["split"]) != sorted(BUDGET_STEPS):
        raise ValueError(f"{path}: split needs exactly {BUDGET_STEPS}")
    if any(not isinstance(v, int) or v < 0 for v in b["split"].values()) or not 0 <= b["reserve"] < b["cap"]:
        raise ValueError(f"{path}: split values and the reserve must be non-negative integers below the cap")
    if sum(b["split"].values()) + b["reserve"] > b["cap"]:
        raise ValueError(f"{path}: split ({sum(b['split'].values())}) plus reserve ({b['reserve']}) "
                         f"exceeds the cap ({b['cap']})")
    c = b["chase"]
    if c["max_seeds"] + c["citations_for_top"] > b["split"]["chase"] or c["citations_for_top"] > c["max_seeds"]:
        raise ValueError(f"{path}: chasing {c['max_seeds']} seeds plus {c['citations_for_top']} citation lists "
                         f"doesn't fit the chase split ({b['split']['chase']})")
    return b


def read_secret(name: str) -> str | None:
    """An API key from the environment, else from the repo's .env. Never logged."""
    if os.environ.get(name):
        return os.environ[name]
    env_file = REPO_ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                if k.strip() == name:
                    return v.strip().strip('"').strip("'") or None
    return None
