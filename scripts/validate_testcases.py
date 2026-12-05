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
  is flagged for the tester (rule 63): a warning before the plan acceptance, which records the tester's decision
  (`expected_changes_accepted`), an error after an acceptance without that record; registry changes of the run count
  while pending and after the acceptance applied them; new or updated cases have a draft file in the run;
- style warnings for the short checklist form (tester's decision 2026-12-04, calibration round 3): an expected
  result with states after earlier steps or longer than two short sentences, setup or preconditions with case IDs,
  document references or more than a short sentence, a technical identifier or value in the title, more than
  six steps.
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
AFTER_STEP = re.compile(r"\bafter steps? \d", re.I)
START_REFS = re.compile(r"\bL-[0-9a-f]{6,12}\b|app-knowledge|code[- ]map|\bK-\d+\b|\bquestion [A-Z]*-?[A-Z]?\d", re.I)
TECHNICAL = re.compile(r"\b[a-z]+_[a-z0-9_]+\b|=|\b[A-Z]+\s+/\S+|/v\d+/")
MAX_START_CHARS = 160
MAX_EXPECTED_CHARS = 300
MAX_STEPS = 6


def style_warnings(case: dict, label: str) -> list[str]:
    """Short checklist form of a case (tester's decision 2026-12-04): warnings, never errors."""
    found = []
    expected = str(case.get("expected") or "")
    if AFTER_STEP.search(expected):
        found.append(f"{label}: the expected result describes only the state after the last step; a state after an "
                     "earlier step is a case of its own")
    if len(expected) > MAX_EXPECTED_CHARS:
        found.append(f"{label}: expected result of {len(expected)} characters; one or two short sentences of the end state")
    for key in ("setup", "preconditions"):
        value = str(case.get(key) or "")
        if START_REFS.search(value):
            found.append(f"{label}: {key} refers to another case or a document; describe the start state, and put the "
                         "order of cases into depends_on or execution_order and executor details into execution_notes")
        elif len(value) > MAX_START_CHARS:
            found.append(f"{label}: {key} of {len(value)} characters; a short phrase or sentence")
    if TECHNICAL.search(str(case.get("title") or "")):
        found.append(f"{label}: the title holds a technical identifier or a value; name the behaviour as a user sees it")
    if len(case.get("steps") or []) > MAX_STEPS:
        found.append(f"{label}: {len(case['steps'])} steps; a checklist case has a few, with a navigation path as one step")
    return found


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
    pending_keys = registry_keys(run_dir)
    accepted_changes = {e["id"] for e in plan.get("expected_changes_accepted") or []}
    decided = []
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
        for frame in case.get("design_frames") or []:  # rule 41, build step 7
            names = {f.stem.rsplit("__", 1)[0] for f in (Path(run_dir) / "design/figma").glob("*.png")} if run_dir else set()
            if names and frame not in names:
                warnings.append(f"{cid}: design frame {frame} is not in design/figma/ (python3 qa.py figma import)")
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
            warnings += style_warnings(case, cid)
            draft = run_dir / "testcases" / testcase_files.slug(case["suite"]) / f"{cid}.test.md"
            if not draft.is_file():
                warnings.append(f"{cid}: no draft file {draft.relative_to(run_dir)}")
        if cid in changed_expected(case, project_cases, pending_keys):
            if cid in accepted_changes:
                decided.append(cid)  # the tester accepted the changed expected result with the plan (rule 63, 0.5.10)
            elif plan.get("status") == "accepted":
                errors.append(f"{cid}: expected result changed without a registry change in this run and without the "
                              "tester's decision; reopen the plan and accept it again (rule 63)")
            else:
                warnings.append(f"{cid}: expected result changed without a registry change in this run; show the change "
                                "to the tester: accepting the plan records the decision (rule 63)")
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
    return {"run": str(run_dir), "cases": len(cases), "errors": errors, "warnings": warnings, "passed": not errors,
            "expected_changes_accepted": decided}


def registry_keys(run_dir: Path) -> set[str]:
    """Source keys whose registry documents this run changed: pending in `requirements-pending/` or already applied by
    the plan acceptance (`requirements-pending/accepted/`); before 0.5.10 only the pending ones counted, so every update
    was reported again after the acceptance."""
    folder = Path(run_dir) / "requirements-pending"
    if not folder.is_dir():
        return set()
    return {p.stem for p in folder.glob("*.json")} | {p.stem for p in (folder / "accepted").glob("*.json")}


def changed_expected(case: dict, project_cases: dict, keys: set[str]) -> set[str]:
    """{case ID} when an updated case's expected result differs from the project's case and the run changed no registry
    document of its basis (rule 63); an empty set otherwise."""
    cid = case["id"]
    if case.get("origin") != "update" or cid not in project_cases:
        return set()
    before = " ".join(project_cases[cid].get("expected", "").split())
    after = " ".join(case.get("expected", "").split())
    basis = case.get("basis", "").strip()
    key = basis.rsplit("-AC", 1)[0] if "-AC" in basis else None
    return {cid} if before and before != after and key not in keys else set()


def expected_changes(run_dir: Path, plan: dict, root: Path = ROOT) -> list[str]:
    """Updated cases of the plan whose expected result changes without a registry change of the run (rule 63)."""
    project_cases = testcase_files.load_all(root)
    keys = registry_keys(run_dir)
    return sorted(cid for case in plan.get("cases", []) for cid in changed_expected(case, project_cases, keys))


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
    if not case.get("technique"):
        errors.append(f"{path.name}: no technique (rule 32)")
    basis = case.get("basis", "")
    if not basis:
        errors.append(f"{path.name}: no basis (rule 58)")
    elif CODE_REF.search(basis):
        errors.append(f"{path.name}: basis {basis!r} is a code reference; code is never the oracle (rule 58)")
    return {"run": str(path), "cases": 1, "errors": errors, "warnings": style_warnings(case, path.name), "passed": not errors}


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
