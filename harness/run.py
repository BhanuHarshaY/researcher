"""Entry point.

  python -m harness.run --case case1_systematic_review --mode sim --agent baseline --runs 5
  python -m harness.run --case case1_systematic_review --mode human --agent baseline

Each run writes runs/<case>/<agent>/<mode>/<UTC timestamp>_<n>/ containing
trajectory.json, reward.json, config.json, judgments.json (judge labels
behind the metrics) and cost.json (cost_usd from config/models.yaml prices);
in human mode also survey.json and interview_notes.md.

run_session() is the one run function: this CLI calls it, and so will the
Streamlit app (passing its own user_factory and survey).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from dataclasses import dataclass
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path

import yaml

from .agents.baseline import PROMPT_PATH as BASELINE_PROMPT_PATH
from .agents.baseline import BaselineAgent
from .agents.proposed import ProposedAgent
from .agents.proposed.prompts import prompts_sha256
from . import freeze
from .channel import UserAborted, run_conversation
from .config import (
    CASES_DIR, EFFORT, MAX_TOOL_CALLS, MAX_USER_TURNS, PROVIDERS, RUNS_DIR, TEST_CASES, load_budget, load_models,
    resolve_models,
)
from .cost_guard import CostGuard, CostLimitReached
from .llm.pricing import run_cost
from .metrics.score import score_run, write_scores
from .recorder import Recorder, git_commit, now_iso, null_reward, sha256_file
from .survey.survey import run_survey, write_interview_template
from .tools.budgeted import BudgetedTools
from .tools.mock_search import MockSearch
from .users.human_user import HumanUser
from .users.sim_user import GATE_RULES_PATH, SimUser, sim_client

AGENTS = {"baseline": BaselineAgent, "proposed": ProposedAgent}
# The baseline, sim user and judge call the Anthropic SDK directly (Claude tool calling,
# stored runs on Claude), so they run only under provider: anthropic.
ANTHROPIC_ONLY_AGENTS = {"baseline"}


def provider_config(models: dict) -> dict:
    """config.json fields for the provider (DESIGN.md §3.1, §6)."""
    out = {"provider": models["provider"], "effort": EFFORT, "thinking_level": models["thinking_level"]}
    if models["provider"] == "gemini":
        out["google_genai_version"] = version("google-genai")
    return out


def write_cost(run_dir, prices: dict) -> dict:
    """cost.json: agent + sim user + judge, from usage x prices_usd_per_mtok."""
    cost = run_cost(run_dir, prices)
    with open(run_dir / "cost.json", "w", encoding="utf-8") as f:
        json.dump(cost, f, indent=2)
        f.write("\n")
    return cost


def load_case(case_name: str) -> dict:
    case_dir = CASES_DIR / case_name
    if not (case_dir / "case.yaml").exists():
        sys.exit(f"Case not found: {case_dir / 'case.yaml'}")
    with open(case_dir / "case.yaml") as f:
        case = yaml.safe_load(f)
    return {
        "dir": case_dir,
        "spec": case,
        "persona": (case_dir / "persona.md").read_text(),
        "corpus_path": case_dir / "corpus" / "papers.jsonl",
        "search_ranking": case.get("search_ranking", "bm25"),   # default keeps earlier cases unchanged
    }


def progress_printer(ev: dict) -> None:
    """Human mode: show tool activity while the agent works (like Claude Research's activity feed)."""
    if ev["type"] == "tool_call":
        args = ", ".join(f"{k}={v!r}" for k, v in ev["input"].items())
        print(f"  · {ev['name']}({args})", file=sys.stderr, flush=True)


def sim_progress(run_index: int):
    """Sim mode: one line when each user turn starts and when the agent replies."""
    state = {"t0": time.monotonic(), "calls": 0}

    def show(ev: dict) -> None:
        el = time.monotonic() - state["t0"]
        if ev["type"] == "user_message":
            state["calls"] = 0
            print(f"[run {run_index}] turn {ev['turn']}: user message sent ({el:.0f}s)", flush=True)
        elif ev["type"] == "tool_call":
            state["calls"] += 1
        elif ev["type"] == "agent_message":
            print(f"[run {run_index}] turn {ev['turn']}: agent replied after {state['calls']} tool calls "
                  f"({el:.0f}s)", flush=True)
        elif ev["type"] in ("user_done", "max_user_turns_reached", "error"):
            print(f"[run {run_index}] {ev['type']} ({el:.0f}s)", flush=True)
    return show


@dataclass
class RunResult:
    ok: bool
    run_dir: Path
    config: dict
    reward: dict
    cost: dict | None = None


class UnsupportedProvider(ValueError):
    pass


def check_provider(agent: str, models: dict) -> None:
    if agent in ANTHROPIC_ONLY_AGENTS and models["provider"] != "anthropic":
        raise UnsupportedProvider(
            f"--agent {agent} runs only with provider: anthropic (config/models.yaml has provider: "
            f"{models['provider']}). It uses Claude tool calling, and its stored runs are on Claude.")


def check_freeze(case_name: str, agent_name: str, models: dict) -> str | None:
    """A proposed run on a test case runs only from the frozen checkout on anthropic (DESIGN.md §6): returns
    the freeze tag, or raises freeze.FreezeError with every reason. Other runs aren't restricted (the dev
    case and _toy carry the calibration runs before the freeze); for a proposed run there, the tag is
    recorded if this checkout happens to be a valid freeze, else null. The baseline is unchanged."""
    if agent_name != "proposed":
        return None
    if case_name in TEST_CASES:
        return freeze.require(models["provider"])
    return freeze.current_tag()


class CostGuardUnsupported(ValueError):
    pass


def check_cost_guard(agent_name: str, max_cost_usd: float | None) -> None:
    if max_cost_usd is not None and agent_name != "proposed":
        raise CostGuardUnsupported(
            f"--max-cost-usd guards the proposed agent's and the sim user's model calls; --agent {agent_name} "
            "calls the Anthropic SDK itself and stays unchanged, so it can't be guarded")
    if max_cost_usd is not None and max_cost_usd < 0:
        raise CostGuardUnsupported("--max-cost-usd must be a non-negative number")


def build_agent(agent_name: str, models: dict, tools: MockSearch, recorder):
    """The proposed agent gets the tools only through BudgetedTools (DESIGN.md §3.6)."""
    if agent_name == "proposed":
        budget = load_budget()
        return ProposedAgent(models, BudgetedTools(tools, recorder, cap=budget["cap"], reserve=budget["reserve"]),
                             recorder, budget=budget)
    return AGENTS[agent_name](models["agent_model"], tools, recorder, max_tool_calls=MAX_TOOL_CALLS)


def proposed_config() -> dict:
    """config.json fields for the proposed agent (DESIGN.md §3.1)."""
    return {"proposed_prompts_sha256": prompts_sha256(), "langgraph_version": version("langgraph"),
            "budget_plan": load_budget()}


def default_user(mode: str, case: dict, tools, models: dict, recorder):
    if mode == "sim":
        return SimUser(
            case["spec"], case["persona"], tools.papers, models["sim_user_model"], recorder,
            max_user_turns=MAX_USER_TURNS, find_ids=tools.find_ids, client=sim_client(models),
        )
    return HumanUser(case["spec"])


def terminal_survey(run_dir: Path, config: dict) -> None:
    survey = run_survey(run_dir)
    write_interview_template(run_dir, config, survey.get("participant_id"))


def run_session(case_name: str, mode: str, agent_name: str = "baseline", run_index: int = 1, *,
                models: dict | None = None, case: dict | None = None, user_factory=None, survey=None,
                score: bool = True, on_event=None, max_cost_usd: float | None = None) -> RunResult:
    """One run, from building the agent to cost.json. Every entry point calls
    this (the terminal CLI below; the Streamlit app passes its own
    user_factory and survey), so output folders, config.json and the survey
    are the same everywhere (DESIGN.md §3.1).

    user_factory(mode, case, tools, models, recorder) -> User; survey(run_dir,
    config) runs after a successful human-mode session. max_cost_usd turns on
    the cost guard (harness/cost_guard.py; proposed agent only).
    """
    models = models or resolve_models(load_models())
    check_provider(agent_name, models)
    check_cost_guard(agent_name, max_cost_usd)
    freeze_tag = check_freeze(case_name, agent_name, models)     # refuses before any folder is made
    case = case or load_case(case_name)
    started = datetime.now(timezone.utc)
    run_dir = (
        RUNS_DIR / case_name / agent_name / mode
        / f"{started.strftime('%Y%m%dT%H%M%SZ')}_{run_index}"
    )
    if on_event is None:
        on_event = progress_printer if mode == "human" else sim_progress(run_index)
    recorder = Recorder(run_dir, on_event=on_event)
    tools = MockSearch(case["corpus_path"], ranking=case["search_ranking"])

    # Build the agent before creating the folder, so a setup failure leaves no empty folder.
    agent = build_agent(agent_name, models, tools, recorder)
    user = (user_factory or default_user)(mode, case, tools, models, recorder)
    guard = None
    if max_cost_usd is not None:
        guard = CostGuard(max_cost_usd, models["prices_usd_per_mtok"], recorder,
                          [models["agent_model"], models["sim_user_model"]])
        guard.guard(getattr(agent, "llm", None))
        guard.guard(getattr(user, "client", None))

    recorder.create_dir()
    config = {
        "case": case_name,
        "mode": mode,
        "agent": agent_name,
        "agent_model": models["agent_model"],
        "sim_user_model": models["sim_user_model"],
        "judge_model": models["judge_model"],
        "temperature": models["temperature"],
        "temperature_note": "API default; not sent (API version 2026-10-21 rejects sampling params).",
        "baseline_prompt_sha256": sha256_file(BASELINE_PROMPT_PATH),
        "corpus_sha256": tools.corpus_sha256,
        "search_ranking": tools.ranking,
        "case_yaml_sha256": sha256_file(case["dir"] / "case.yaml"),
        "git_commit": git_commit(),
        "anthropic_sdk_version": version("anthropic"),
        **provider_config(models),
        "sim_gate_rules_sha256": sha256_file(GATE_RULES_PATH),
        **(proposed_config() if agent_name == "proposed" else {}),
        **({"freeze_tag": freeze_tag, "max_cost_usd": max_cost_usd, "stopped_by_cost": False}
           if agent_name == "proposed" else {}),
        "max_tool_calls": MAX_TOOL_CALLS,
        "max_user_turns": MAX_USER_TURNS,
        "started_at": started.isoformat(timespec="seconds"),
        "run_index": run_index,
    }
    recorder.write_config(config)

    t0 = time.monotonic()
    ok, aborted = True, False
    try:
        run_conversation(agent, user, recorder, MAX_USER_TURNS)
    except KeyboardInterrupt:
        recorder.event("interrupted")
        ok = False
        raise
    except UserAborted as e:  # the person ended the session without /done: not an error, no survey
        recorder.event("user_aborted", reason=e.reason, message=str(e))
        ok, aborted = False, True
    except CostLimitReached:  # the guard's stopped_by_cost event is already in the trajectory
        ok = False
    except Exception as e:  # record, keep the partial trajectory, move on to the next run
        recorder.event("error", error_type=type(e).__name__, message=str(e),
                       traceback=traceback.format_exc())
        print(f"[run {run_index}] ERROR: {type(e).__name__}: {e}", file=sys.stderr)
        ok = False
    finally:
        # Written first so the trajectory is on disk even if the survey or scoring fails.
        stopped = guard is not None and guard.tripped
        if stopped:               # a cost stop is never silent: config.json, the trajectory and the status line
            ok = False
            config["stopped_by_cost"] = True
            recorder.write_config(config)
        cost = recorder.cost_metrics(time.monotonic() - t0)
        recorder.event("run_end", ok=ok, ended_at=now_iso())
        recorder.write_trajectory()
        reward = null_reward()
        reward.update(cost)
        recorder.write_reward(reward)
        status = "done" if ok else "stopped by cost (--max-cost-usd)" if stopped else "aborted" if aborted \
            else "FAILED"
        print(f"[run {run_index}] {status}: {recorder.run_dir}", flush=True)

    # Failed runs keep null quality metrics (scoring a broken conversation would mislead).
    if ok and mode == "human":
        (survey or terminal_survey)(recorder.run_dir, config)
    if ok and score and models["provider"] != "anthropic":
        print(f"[run {run_index}] not scored: the judge is Anthropic-only for now. "
              f"Rescore later: python -m harness.metrics.score {recorder.run_dir}", flush=True)
    elif ok and score:
        print(f"[run {run_index}] scoring with judge model {models['judge_model']}...", flush=True)
        try:
            reward, judgments = score_run(recorder.run_dir, cost=cost, case_dir=case["dir"])
            write_scores(recorder.run_dir, reward, judgments)
            for err in judgments["errors"]:
                print(f"[run {run_index}] judge error in {err['step']}: {err['error']}", file=sys.stderr)
            flags = [k for k, v in reward.items() if k.startswith("bd_") and v == 1]
            print(f"[run {run_index}] scored. breakdowns: {', '.join(flags) or 'none'}", flush=True)
        except Exception as e:
            print(f"[run {run_index}] SCORING FAILED ({type(e).__name__}: {e}). "
                  f"Rescore later: python -m harness.metrics.score {recorder.run_dir}", file=sys.stderr)
    run_cost_ = None
    try:
        run_cost_ = write_cost(recorder.run_dir, models["prices_usd_per_mtok"])
        total = "n/a (no price for " + ", ".join(run_cost_["missing_prices"]) + ")" \
            if run_cost_["cost_usd"] is None else f"${run_cost_['cost_usd']:.4f}"
        print(f"[run {run_index}] cost: {total}", flush=True)
    except Exception as e:  # a cost problem never fails a run
        print(f"[run {run_index}] cost not computed ({type(e).__name__}: {e})", file=sys.stderr)
    return RunResult(ok=ok, run_dir=recorder.run_dir, config=config, reward=reward, cost=run_cost_)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Run a lit-review test case.")
    p.add_argument("--case", required=True, help="case folder name under cases/")
    p.add_argument("--mode", choices=["sim", "human"], required=True)
    p.add_argument("--agent", choices=sorted(AGENTS), default="baseline")
    p.add_argument("--runs", type=int, default=1)
    p.add_argument("--start-index", type=int, default=1,
                   help="run_index of the first run (to add runs to an existing set, or run them in parallel)")
    p.add_argument("--no-score", action="store_true",
                   help="skip the judge; quality metrics stay null (rescore later with harness.metrics.score)")
    p.add_argument("--provider", choices=PROVIDERS,
                   help="override config/models.yaml's provider for this run (development, e.g. the fake "
                        "_toy smoke run; final runs use anthropic). Recorded in config.json.")
    p.add_argument("--max-cost-usd", type=float, default=None,
                   help="proposed agent only: stop making model calls once the run's agent + sim user cost "
                        "passes this (priced as cost.json). Off by default. The turn ends with the code reply "
                        "and the run is marked stopped_by_cost.")
    args = p.parse_args(argv)

    if args.mode == "human" and args.runs != 1:
        p.error("human mode runs one session at a time (--runs 1)")

    cfg = load_models()
    models = resolve_models({**cfg, "provider": args.provider} if args.provider else cfg)
    try:
        check_provider(args.agent, models)
        check_cost_guard(args.agent, args.max_cost_usd)
        check_freeze(args.case, args.agent, models)
    except (UnsupportedProvider, CostGuardUnsupported, freeze.FreezeError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    case = load_case(args.case)

    failures = 0
    for i in range(args.start_index, args.start_index + args.runs):
        try:
            result = run_session(args.case, args.mode, args.agent, i, models=models, case=case,
                                 score=not args.no_score, max_cost_usd=args.max_cost_usd)
        except NotImplementedError as e:
            print(f"ERROR: {e}", file=sys.stderr)
            return 2
        failures += 0 if result.ok else 1
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
