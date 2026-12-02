"""Export JSON Schemas for the contract models to harness/contracts/schemas/.

    python -m harness.contracts.export_schemas          # write the files
    python -m harness.contracts.export_schemas --check  # exit 1 if any file is stale

A unit test runs the check, so the committed schemas always match the models.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pydantic import TypeAdapter

from . import gates, log, models, modules

SCHEMA_DIR = Path(__file__).resolve().parent / "schemas"

# file stem -> model or type
EXPORTS = {
    # §3.2 shared data models
    "PaperView": models.PaperView,
    "CriteriaVersion": models.CriteriaVersion,
    "Query": models.Query,
    "Decision": models.Decision,
    "StatusCheck": models.StatusCheck,
    "PaperSetVersion": models.PaperSetVersion,
    "OutlineVersion": models.OutlineVersion,
    "Claim": models.Claim,
    "BudgetState": models.BudgetState,
    "LogEntry": log.LogEntry,
    # §3.3 gates
    "Gate": gates.Gate,
    "PlanGate": gates.PlanGate,
    "PaperSetGate": gates.PaperSetGate,
    "GateResponse": gates.GateResponse,
    "CoverageReport": gates.CoverageReport,
    # §3.7 module inputs and outputs
    "RetrievalInput": modules.RetrievalInput,
    "ScreeningInput": modules.ScreeningInput,
    "ScreeningOutput": modules.ScreeningOutput,
    "SteeringInput": modules.SteeringInput,
    "SteeringOutput": modules.SteeringOutput,
    "SynthesisInput": modules.SynthesisInput,
    "ClaimCheckOutput": modules.ClaimCheckOutput,
}


def render(name: str, tp) -> str:
    schema = TypeAdapter(tp).json_schema()
    schema = {"$schema": "https://json-schema.org/draft/2020-12/schema", "title": name, **schema}
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def expected_files() -> dict[str, str]:
    return {f"{name}.json": render(name, tp) for name, tp in EXPORTS.items()}


def stale_files(schema_dir: Path = SCHEMA_DIR) -> list[str]:
    """Files that are missing, out of date or no longer exported."""
    want = expected_files()
    have = {p.name for p in schema_dir.glob("*.json")} if schema_dir.exists() else set()
    stale = [n for n, text in want.items() if n not in have or (schema_dir / n).read_text() != text]
    return sorted(stale + [n for n in have if n not in want])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="only check; exit 1 if stale")
    args = ap.parse_args(argv)
    if args.check:
        stale = stale_files()
        for n in stale:
            print(f"stale: {SCHEMA_DIR / n}")
        return 1 if stale else 0
    SCHEMA_DIR.mkdir(exist_ok=True)
    want = expected_files()
    for p in SCHEMA_DIR.glob("*.json"):
        if p.name not in want:
            p.unlink()
    for n, text in want.items():
        (SCHEMA_DIR / n).write_text(text)
    print(f"wrote {len(want)} schemas to {SCHEMA_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
