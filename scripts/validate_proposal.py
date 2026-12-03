"""validate_proposal.py: a read-only check of a role's proposal before the superagent merges it (rule 61).

The same checks `qa.py state merge` runs first, without writing anything: the proposal schema and, for a requirements
proposal, the registry rules including rule 58 references (the referring requirement is accepted, code citations
resolve at their commit). A role runs it on its own output; the first demo of 0.5.7 found no way to check a proposal
without a merge, which only the superagent may do.

Usage: python3 scripts/validate_proposal.py <run>/proposals/<name>.json
Exit 0 valid, 1 invalid, 2 on errors.
"""
from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.common import ROOT, HarnessError, read_json
from scripts.jsonschema_lite import validate


def check(path: Path, root: Path = ROOT) -> list[str]:
    proposal = read_json(Path(path))
    errors = [f"proposal: {e}" for e in validate(proposal, read_json(Path(root) / "config/proposal.schema.json"))]
    if errors:
        return errors[:15]
    if proposal["kind"] == "requirements":
        from scripts import requirements_registry
        try:
            requirements_registry.check(proposal["payload"], root, "requirements proposal")
        except HarnessError as exc:
            return [str(exc)]
    return []


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print(__doc__.split("Usage: ")[1].splitlines()[0], file=sys.stderr)
        return 2
    path = Path(argv[0])
    if not path.is_file():
        print(f"Error: {path} not found", file=sys.stderr)
        return 2
    problems = check(path)
    print("\n".join(problems) if problems else f"OK: {path.name} would merge")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
