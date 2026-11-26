"""Gate 14: plan cases have a valid test basis, technique and coverage; every AC is covered or explained.

Checks a run's plan.json (proposed or accepted) against the requirements registry (project files plus the
run's pending entries) and the profile:
- basis is a registry requirement ID, a plan risk `RISK-n`, a specification section (`SPEC: ...`) or a named
  heuristic (`HEURISTIC: ...`); never a code reference (rule 58); a requirement-classified case needs a
  requirement ID; an outdated or removed requirement is an error;
- technique and coverage item present (rule 32); `ui+state` cases carry a `state_check` (rule 59);
- computed expected values say "computed from <ID>" with `computed_from` naming an existing requirement (rule 63);
- every accepted AC of the ticket has a case or an `uncovered_ac` entry with a reason;
- the scenario limit holds, cut cases carry their risk (rule 56), IDs are unique, `depends_on` resolves;
- an `update` case whose expected result differs from the project file without a registry change in this run
  is flagged for the tester (rule 63), and new or updated cases have a draft file in the run.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

if __package__ in (None, ""):  # the post-write hook runs this file directly
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import profile as profile_mod, requirements_registry as registry, testcase_files
from scripts.common import ROOT, HarnessError, read_json

REQ_ID = re.compile(r"^([A-Z][A-Z0-9_]*-[1-9][0-9]*-AC[1-9][0-9]*|[A-Z0-9][A-Z0-9_-]*-R[1-9][0-9]*)$")
CODE_REF = re.compile(r"[\w/.-]+\.[A-Za-z]{1,6}:\d+")
COMPUTED = re.compile(r"computed from\s+([A-Z0-9][A-Z0-9_-]*-(?:AC|R)\d+)", re.I)


def _requirements(root: Path, run_dir: Path) -> dict[str, dict]:
    found = registry.all_requirements(root)
    pending = run_dir / "requirements-pending"
    for path in sorted(pending.glob("*.json")) if pending.is_dir() else []:
        for req in read_json(path).get("requirements", []):
            found[req["id"]] = dict(req, pending=True)
    return found


def validate(run_dir: Path, root: Path = ROOT) -> dict:
    run_dir = Path(run_dir)
    plan = read_json(run_dir / "plan.json")
    run = read_json(run_dir / "run.json")
    data = profile_mod.load(root)
    reqs = _requirements(root, run_dir)
    errors, warnings = [], []
    cases = plan.get("cases", [])
    ids = [c["id"] for c in cases]
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        errors.append(f"{dup}: duplicate case ID")
    risks = {r["id"] for r in plan.get("risks", [])}
    pending_keys = {p.stem for p in (run_dir / "requirements-pending").glob("*.json")} if (run_dir / "requirements-pending").is_dir() else set()
    project_cases = testcase_files.load_all(root)
    covered = set()
    for case in cases:
        cid, basis = case["id"], case.get("basis", "").strip()
        if CODE_REF.search(basis):
            errors.append(f"{cid}: basis {basis!r} is a code reference; code is never the oracle (rule 58)")
        elif REQ_ID.match(basis):
            req = reqs.get(basis)
            if req is None:
                errors.append(f"{cid}: basis {basis} is not in the requirements registry")
            elif req["status"] in {"outdated", "removed"}:
                errors.append(f"{cid}: basis {basis} is {req['status']}" + (f" (superseded by {req['superseded_by']})" if req.get("superseded_by") else ""))
            else:
                covered.add(basis)
                if req["status"] == "ASSUMPTION" and not case.get("assumption"):
                    warnings.append(f"{cid}: basis {basis} is an ASSUMPTION; mark the case with assumption: true")
        elif re.match(r"^RISK-\d+$", basis):
            if basis not in risks:
                errors.append(f"{cid}: risk {basis} is not in the plan's risks")
        elif not re.match(r"^(SPEC|HEURISTIC):\s*\S", basis, re.I):
            errors.append(f"{cid}: basis {basis!r} must be a requirement ID, RISK-n, 'SPEC: <section>' or 'HEURISTIC: <name>'")
        if case.get("classification") == "requirement" and not REQ_ID.match(basis):
            errors.append(f"{cid}: a requirement case needs a requirement ID as basis (rule 3)")
        if not case.get("technique", "").strip():
            errors.append(f"{cid}: no technique (rule 32)")
        if not case.get("coverage_item"):
            warnings.append(f"{cid}: no coverage item (which class, boundary, column or transition)")
        if case.get("assertion_scope") == "ui+state" and not case.get("state_check"):
            errors.append(f"{cid}: ui+state needs a state_check done by a script or the API executor (rule 59)")
        match = COMPUTED.search(case.get("expected", ""))
        if match or case.get("computed_from"):
            source = case.get("computed_from") or match.group(1)
            if source not in reqs:
                errors.append(f"{cid}: computed from {source}, which is not in the registry (rule 63)")
            elif not match:
                errors.append(f"{cid}: expected result must say 'computed from {source}' (rule 63)")
        for dep in case.get("depends_on", []):
            if dep not in ids:
                errors.append(f"{cid}: depends_on {dep} is not in the plan")
        if case.get("origin") in {"new", "update"}:
            draft = run_dir / "testcases" / testcase_files.slug(case["suite"]) / f"{cid}.test.md"
            if not draft.is_file():
                warnings.append(f"{cid}: no draft file {draft.relative_to(run_dir)}")
        if case.get("origin") == "update" and cid in project_cases:
            before = " ".join(project_cases[cid].get("expected", "").split())
            after = " ".join(case.get("expected", "").split())
            key = basis.rsplit("-AC", 1)[0] if "-AC" in basis else None
            if before and before != after and key not in pending_keys:
                errors.append(f"{cid}: expected result changed without a registry change in this run; the tester decides (rule 63)")
    issue = run.get("issue")
    if issue:
        explained = {u["id"] for u in plan.get("uncovered_ac", [])}
        for req_id, req in sorted(reqs.items()):
            if req_id.startswith(f"{issue}-AC") and req["status"] in {"accepted", "ASSUMPTION"} and req_id not in covered | explained:
                errors.append(f"{req_id}: no case and no reason in uncovered_ac (gate 14)")
    limit = data.get("scenario_limit")
    if limit and len(cases) > int(limit):
        errors.append(f"{len(cases)} cases exceed scenario_limit {limit}; cut by risk and record cut_cases (rule 56)")
    if plan.get("time_box_minutes") and plan.get("estimate_minutes") and plan["estimate_minutes"] > plan["time_box_minutes"]:
        errors.append(f"estimate {plan['estimate_minutes']} min exceeds the time box {plan['time_box_minutes']} min (rule 56)")
    for cut in plan.get("cut_cases", []):
        if not cut.get("risk", "").strip():
            errors.append(f"cut case {cut.get('title')}: no remaining risk recorded (rule 56)")
    for charter in plan.get("charters", []):
        for hypothesis in charter.get("hypotheses", []):
            if not hypothesis.get("source", "").strip():
                errors.append(f"{charter['id']}: hypothesis without a source")
    return {"run": str(run_dir), "cases": len(cases), "errors": errors, "warnings": warnings, "passed": not errors}


def validate_file(path: Path) -> dict:
    """One case file right after it is written (post-write hook): format and basis rules."""
    path = Path(path)
    errors = []
    if not testcase_files.CASE_ID.match(path.name.removesuffix(".test.md")):
        errors.append(f"{path.name}: case files are named <L-id>.test.md with the local ID L-<hex>")
    try:
        case = testcase_files.parse(path.read_text(encoding="utf-8"), path.name.removesuffix(".test.md"))
    except HarnessError as exc:
        return {"run": str(path), "cases": 0, "errors": errors + [str(exc)], "warnings": [], "passed": False}
    if not case["steps"]:
        errors.append(f"{path.name}: no numbered steps under '### Steps'")
    if not case["expected"]:
        errors.append(f"{path.name}: no '### Expected result'")
    if "**Pass:**" not in path.read_text(encoding="utf-8"):
        errors.append(f"{path.name}: no explicit '**Pass:** ... **Fail:** ...' line")
    if not case.get("technique"):
        errors.append(f"{path.name}: no technique (rule 32)")
    basis = case.get("basis", "")
    if not basis:
        errors.append(f"{path.name}: no basis (rule 58)")
    elif CODE_REF.search(basis):
        errors.append(f"{path.name}: basis {basis!r} is a code reference; code is never the oracle (rule 58)")
    return {"run": str(path), "cases": 1, "errors": errors, "warnings": [], "passed": not errors}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", help="Run folder (plan.json) or one <L-id>.test.md file")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        target = Path(args.run)
        result = validate_file(target) if target.is_file() else validate(target, ROOT)
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result))
    else:
        print(f"{'PASS' if result['passed'] else 'FAIL'}: {result['cases']} cases")
        print("\n".join([f"ERROR {e}" for e in result["errors"]] + [f"WARN {w}" for w in result["warnings"]]))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
