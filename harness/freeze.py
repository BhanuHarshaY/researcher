"""The freeze (DESIGN.md §6 tier 3, F9): a manifest of what decides the proposed agent's behaviour, and the
check run.py makes before a proposed run on a test case.

    python -m harness.freeze --tag freeze-v1     # write freeze.json (refuses on a dirty tree or a used tag)
    python -m harness.freeze --check             # is this checkout a valid freeze? (exit 0 if yes)

The order, so the tagged commit contains freeze.json:
  1. Commit everything to be frozen; the tree must be clean.
  2. python -m harness.freeze --tag freeze-v1    writes freeze.json: the tag, the commit it was computed on
     (base_commit) and the hashes.
  3. git add freeze.json && git commit -m "freeze: freeze-v1"
  4. git tag -a freeze-v1 -m "freeze-v1"         on that commit (then push the tag).
A checkout is a valid freeze when HEAD is the tag's commit, that commit's only change from base_commit is
freeze.json, the tree is clean, and every hash recomputed now matches freeze.json.

"Clean": no tracked file modified or staged, and no untracked file outside runs/ (run output is written there
during the final runs; files ignored by .gitignore, such as .env, don't count).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from .config import REPO_ROOT, TEST_CASES

MANIFEST = "freeze.json"
# Files and code that decide how a proposed run behaves. Each is hashed on its own, so a mismatch names it.
# Scoring (harness/metrics), the interface (harness/ui) and development tools are left out: they don't
# change what the agent or the sim user does.
FILES = ("shared/sim_gate_rules.md", "config/budget.yaml", "config/models.yaml", "requirements.txt", "Dockerfile")
CODE = ("harness/agents/proposed", "harness/users", "harness/llm", "harness/tools", "harness/contracts",
        "harness/channel.py", "harness/config.py", "harness/recorder.py", "harness/run.py", "harness/scope.py",
        "harness/cost_guard.py", "harness/freeze.py")
CASE_FILES = ("case.yaml", "persona.md", "corpus/papers.jsonl")     # what the sim user and the tools read


class FreezeError(RuntimeError):
    pass


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def hash_path(root: Path, rel: str) -> str | None:
    """A file's sha256, or for a folder the sha256 of its .py files' paths and hashes (sorted); None if missing."""
    p = root / rel
    if p.is_file():
        return sha256_bytes(p.read_bytes())
    if p.is_dir():
        files = sorted(f for f in p.rglob("*.py") if "__pycache__" not in f.parts)
        lines = "".join(f"{f.relative_to(root).as_posix()}\0{sha256_bytes(f.read_bytes())}\n" for f in files)
        return sha256_bytes(lines.encode())
    return None


def manifest_hashes(root: Path = REPO_ROOT) -> dict[str, str | None]:
    from .agents.proposed.prompts import prompts_sha256
    out = {"proposed_prompts": prompts_sha256()}
    for rel in FILES + CODE:
        out[rel] = hash_path(root, rel)
    for case in TEST_CASES:
        for name in CASE_FILES:
            out[f"cases/{case}/{name}"] = hash_path(root, f"cases/{case}/{name}")
    return out


def git(root: Path, *args: str) -> str:
    out = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=30)
    if out.returncode != 0:
        raise FreezeError(f"git {' '.join(args)} failed: {out.stderr.strip() or out.stdout.strip()}")
    return out.stdout


def dirty(root: Path) -> list[str]:
    """What makes the tree not clean: modified or staged tracked files, and untracked files outside runs/."""
    lines = git(root, "status", "--porcelain", "--untracked-files=all").splitlines()
    return [l for l in lines if l and not (l.startswith("??") and l[3:].startswith("runs/"))]


def tag_commit(root: Path, tag: str) -> str | None:
    out = subprocess.run(["git", "rev-parse", "-q", "--verify", f"refs/tags/{tag}^{{commit}}"], cwd=root,
                         capture_output=True, text=True, timeout=30)
    return (out.stdout.strip() or None) if out.returncode == 0 else None


def write(tag: str, root: Path = REPO_ROOT) -> dict:
    """Step 2 of the order above. Refuses on a dirty tree or a tag that already exists."""
    problems = dirty(root)
    if problems:
        raise FreezeError("the working tree isn't clean; commit or remove these first:\n  " + "\n  ".join(problems))
    if tag_commit(root, tag):
        raise FreezeError(f"tag {tag} already exists; a new freeze needs a new tag")
    manifest = {"tag": tag, "base_commit": git(root, "rev-parse", "HEAD").strip(),
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "hashes": manifest_hashes(root)}
    (root / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def problems(root: Path = REPO_ROOT) -> tuple[str | None, list[str]]:
    """(the manifest's tag, every reason this checkout isn't a valid freeze); no reasons means it is."""
    path = root / MANIFEST
    if not path.exists():
        return None, [f"no {MANIFEST} (python -m harness.freeze --tag <tag>)"]
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        tag, base, want = manifest["tag"], manifest["base_commit"], manifest["hashes"]
    except (ValueError, KeyError, TypeError) as e:
        return None, [f"{MANIFEST} can't be read: {e}"]
    out = []
    head = git(root, "rev-parse", "HEAD").strip()
    at = tag_commit(root, tag)
    if at is None:
        out.append(f"tag {tag} doesn't exist")
    elif at != head:
        out.append(f"HEAD ({head[:10]}) isn't the commit tagged {tag} ({at[:10]})")
    else:
        changed = sorted(set(git(root, "diff", "--name-only", base, at).split()))
        if changed != [MANIFEST]:
            out.append(f"the tagged commit should change only {MANIFEST} from {base[:10]}; it changes "
                       + ", ".join(changed or ["nothing"]))
    for line in dirty(root):
        out.append(f"the tree isn't clean: {line}")
    now = manifest_hashes(root)
    for name in sorted(set(want) | set(now)):
        if want.get(name) != now.get(name):
            out.append(f"hash mismatch: {name}")
    return tag, out


def require(provider: str, root: Path = REPO_ROOT) -> str:
    """For a proposed run on a test case: the freeze tag, or FreezeError listing every reason it may not run."""
    tag, reasons = problems(root)
    if provider != "anthropic":
        reasons = [f"provider is {provider}; final runs use anthropic"] + reasons
    if reasons:
        raise FreezeError("a proposed run on a test case needs the frozen checkout (DESIGN.md §6):\n  "
                          + "\n  ".join(reasons))
    return tag


def current_tag(root: Path = REPO_ROOT) -> str | None:
    """The freeze tag if this checkout is a valid freeze, else None (recorded as freeze_tag in config.json)."""
    try:
        tag, reasons = problems(root)
    except FreezeError:                    # no git (e.g. outside a checkout): not frozen
        return None
    return None if reasons else tag


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Write or check the freeze manifest (free; no API calls).")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--tag", help="write freeze.json for this tag (e.g. freeze-v1)")
    g.add_argument("--check", action="store_true", help="check this checkout is a valid freeze")
    args = p.parse_args(argv)
    try:
        if args.tag:
            m = write(args.tag)
            print(f"wrote {MANIFEST} for {m['tag']} (base commit {m['base_commit'][:10]}, {len(m['hashes'])} hashes)."
                  f"\nNext, so the tagged commit contains it:\n"
                  f"  git add {MANIFEST} && git commit -m \"freeze: {m['tag']}\"\n"
                  f"  git tag -a {m['tag']} -m \"{m['tag']}\"\n"
                  f"  python -m harness.freeze --check")
            return 0
        tag, reasons = problems(REPO_ROOT)
    except FreezeError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    if reasons:
        print("not a valid freeze:\n  " + "\n  ".join(reasons), file=sys.stderr)
        return 1
    print(f"valid freeze: {tag}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
