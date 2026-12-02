"""Retest mode (brief section 3 Modes, section 7 Naming, section 10 Retest queue).

`start` creates `<artifact_root>/task-<KEY>/retest_<parent_run_id>_<run_id>/` with the parent's accepted plan reduced to
the retested cases and platforms, and a `retest` block naming each retested row with its reason and, for a defect fix,
the Jira key (`retest_of`); a row retested without a Jira defect gets `retest_parent` = `<parent>:<case>:<platform>`
when it merges (decision 2026-12-02). Every other final row of the parent is imported into `run-results.json` by
reference (`imported_from`, no evidence copied), so the retest's verdict covers the whole task. The plan stays
`proposed` until the tester accepts it (gate 4); executors run on Haiku (`qa.py herdr start --retest`, brief section 4).

Usage: python3 qa.py retest start <parent run> --case L-x:<platform> [--case ...] [--of L-x:<platform>=KEY-1]
       --reason "<why>" [--environment <env>]
"""
from __future__ import annotations

import copy
from pathlib import Path

from scripts import profile as profile_mod, run_folder, state
from scripts.common import ROOT, HarnessError, iso, write_json_atomic

IMPORT_KEEP = ("id", "platform", "title", "classification", "requirement_id", "status", "subtype", "reason", "data_mode",
               "assertion_scope", "checked_scope", "executed_by", "automation_status", "build", "priority", "defects",
               "retest_of", "retest_parent", "expected", "observed")


def parse_items(values: list[str]) -> list[tuple[str, str]]:
    items = []
    for value in values or []:
        case, _, platform = value.partition(":")
        if not case.startswith("L-") or platform not in {"ios", "android", "web", "api"}:
            raise HarnessError(f"{value!r}: name a retested row as L-<hex>:<platform>")
        items.append((case, platform))
    if not items:
        raise HarnessError("A retest names at least one row: --case L-<hex>:<platform>")
    return items


def parse_of(values: list[str]) -> dict[tuple[str, str], str]:
    out = {}
    for value in values or []:
        row, _, key = value.partition("=")
        out[parse_items([row])[0]] = key
    return out


def start(root: Path, parent_ref: str, items: list[tuple[str, str]], reason: str, of: dict | None = None,
          environment: str | None = None) -> Path:
    root = Path(root)
    parent = run_folder.resolve_run(root, parent_ref)
    run = state.load(parent, "run.json", root)
    plan = state.load(parent, "plan.json", root)
    results = state.load(parent, "run-results.json", root)
    if plan["status"] != "accepted":
        raise HarnessError("The parent run has no accepted plan to retest")
    cases = {c["id"]: c for c in plan["cases"]}
    rows = {(s["id"], s["platform"]): s for s in results["scenarios"]}
    for case, platform in items:
        if case not in cases or platform not in cases[case]["platforms"]:
            raise HarnessError(f"{case} on {platform} is not in the parent plan")
    of = of or {}
    platforms = sorted({p for _, p in items})
    run_dir = run_folder.create_run(root, run["issue"], "retest", environment or run["environment"], platforms,
                                    run["run_id"], allow_parallel=True)
    retested = {}
    for case, platform in items:
        retested.setdefault(case, []).append(platform)
    new_cases = []
    for case_id, case_platforms in retested.items():
        case = copy.deepcopy(cases[case_id])
        case["platforms"] = [p for p in case["platforms"] if p in case_platforms]
        case.pop("status", None)
        new_cases.append(case)
    base = run_folder.artifact_root(root, profile_mod.load(root))
    payload = {"level": plan["level"], "time_box_minutes": plan.get("time_box_minutes"),
               "estimate_minutes": sum((c.get("estimate_minutes") or 0) * len(c["platforms"]) for c in new_cases),
               "estimate_basis": "parent plan estimates of the retested cases", "risks": plan.get("risks") or [],
               "cases": new_cases, "cut_cases": [],
               "retest": {"parent_run_id": run["run_id"], "parent_dir": parent.relative_to(base.resolve()).as_posix()
                          if parent.is_relative_to(base.resolve()) else str(parent),
                          "items": [{"case": c, "platform": p, "reason": reason,
                                     **({"retest_of": of[(c, p)]} if (c, p) in of else {})} for c, p in items]}}
    proposal = run_dir / "proposals" / "plan-retest.json"
    write_json_atomic(proposal, {"schema_version": 1, "kind": "plan", "role": "superagent", "created_at": iso(),
                                 "payload": payload, "summary": f"retest of {len(items)} row(s) from run {run['run_id']}"})
    state.merge_proposal(run_dir, proposal, root)
    _import_rows(run_dir, root, results, set(items))
    return run_dir


def _import_rows(run_dir: Path, root: Path, parent_results: dict, retested: set[tuple[str, str]]) -> int:
    with state.locked(run_dir):
        results = state.load(run_dir, "run-results.json", root)
        results["requirements"] = parent_results.get("requirements") or []
        results["scope"] = parent_results.get("scope") or results["scope"]
        results["open_risks"] = list(parent_results.get("open_risks") or [])
        results["parent_run_id"] = parent_results["run_id"]
        imported = 0
        not_final = []
        for row in parent_results["scenarios"]:
            if (row["id"], row["platform"]) in retested or not row.get("status"):
                continue
            entry = {k: row[k] for k in IMPORT_KEEP if k in row}
            # a row without a final status comes along as it is, so the verdict still names its requirement (gate 10)
            entry.update(evidence=[], imported_from=parent_results["run_id"], status_source="imported",
                         final=bool(row.get("final")))
            results["scenarios"].append(entry)
            imported += 1
            if not row.get("final"):
                not_final.append(f"{row['id']} {row['platform']} {row['status']}")
        if not_final:
            results["limitations"].append("rows of the parent run without a final status, imported as they are (retest "
                                          "them, or decide them here as BLOCKED, NOT_RUN or NOT_APPLICABLE): "
                                          + ", ".join(not_final))
        state.save(run_dir, "run-results.json", results, root)
    return imported
