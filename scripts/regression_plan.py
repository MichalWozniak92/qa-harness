"""regression_plan.py: the plan of a regression run from the project's regression set (brief sections 3 and 9), no model.

The regression set is every project case tagged `regression` (the "Regression" plan in testomat.io filters the same
tag). `propose <run>` splits it:

- the automated part: cases with full automation outside the quarantine on the run's platforms; they run from the
  command line as the `rc` suite on the agent's simulator or emulator (`qa.py suite rc --run <run>`), their JUnit goes to
  testomat.io as the run's results (`qa.py testomat junit`, consent) and into the readiness report;
- the checklist: every other regression case (no automation, partial, quarantined, or a platform without a flow); it
  becomes the run's plan proposal, executed by the agent or the tester like a task's plan after the tester accepts it
  (gate 4).

`--impact` limits the set to the regression subset of `impact.json` (each case keeps its reason) and `--only` to the
cases the tester names; the tester decides (the superagent shows the impact first). `regression-scope.json` keeps both parts and the reasons; the release readiness
report closes the run (`qa.py release-readiness <run>`).

Usage: python3 qa.py regression plan <run> [--impact] [--only L-x ...] [--include L-x ...]
"""
from __future__ import annotations

from pathlib import Path

from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic

REQUIRED_DEFAULTS = {"technique": "regression checklist", "classification": "requirement", "executor": "agent",
                     "assertion_scope": "ui"}


def _plan_case(case: dict, automation: str, entry: dict | None, platforms: list[str]) -> dict:
    out = {k: v for k, v in case.items() if k not in {"path", "automation_ref"} and v not in (None, "", [])}
    for key, value in REQUIRED_DEFAULTS.items():
        out.setdefault(key, value)
    out["platforms"] = [p for p in (case.get("platforms") or platforms) if p in platforms] or platforms
    out["automation"] = automation
    if entry and automation in {"full", "partial"}:
        out["automation_ref"] = entry["path"]
        if automation == "partial" and entry.get("continuation_step"):
            out["continuation_step"] = entry["continuation_step"]
    out["origin"] = "existing"
    out.setdefault("basis", "regression set")
    out["labels"] = sorted(set(case.get("labels") or []) | {"regression"})
    return out


def _uncovered_ac(run_dir: Path, root: Path, issue: str | None, checklist: list[dict], automated: list[dict],
                  cases: dict, chosen_from: str) -> list[dict]:
    """The ticket's ACs no checklist case has as its basis, each with the reason gate 14 asks for (first project,
    2026-12-05: a plan of the cases the tester named was refused until this was written by hand)."""
    if not issue:
        return []
    from scripts.validate_testcases import _requirements
    planned = {c.get("basis") for c in checklist}
    by_automation = {}
    for item in automated:
        by_automation.setdefault(cases[item["id"]].get("basis"), []).append(item["id"])
    found = []
    for req_id, req in sorted(_requirements(root, run_dir).items()):
        if not req_id.startswith(f"{issue}-AC") or req.get("status") not in {"accepted", "ASSUMPTION"} or req_id in planned:
            continue
        reason = (f"Regression run: covered by the automated part (rc suite): {', '.join(by_automation[req_id])}"
                  if req_id in by_automation else
                  f"Regression run: no case of {chosen_from} has this AC as its basis")
        found.append({"id": req_id, "reason": reason})
    return found


def propose(run_dir: Path, root: Path = ROOT, use_impact: bool = False, include: list[str] | None = None,
            only: list[str] | None = None) -> dict:
    from scripts import automation_index, state, testcase_files
    run_dir, root = Path(run_dir).resolve(), Path(root)
    run = state.load(run_dir, "run.json", root)
    if run.get("mode") != "regression":
        raise HarnessError("The regression plan belongs to a run in mode regression (python3 qa.py start <KEY> --mode regression)")
    platforms = [p for p in run["platforms"] if p in {"ios", "android", "web"}]
    cases = testcase_files.load_all(root)
    chosen = {c: "tagged regression" for c, case in cases.items() if "regression" in (case.get("labels") or [])}
    if use_impact:
        path = run_dir / "impact.json"
        if not path.is_file():
            raise HarnessError("No impact.json in the run: python3 qa.py impact <run> first")
        subset = {c["id"]: c["reason"] for c in read_json(path)["regression_subset"]}
        chosen = {c: subset[c] for c in chosen if c in subset}
    if only:
        unknown = [c for c in only if c not in chosen]
        if unknown:
            raise HarnessError(f"Not in the regression set{' of the impact subset' if use_impact else ''}: {', '.join(unknown)} "
                               "(--include adds a case outside it)")
        chosen = {c: f"{chosen[c]}; chosen by the tester" for c in only}
    for case_id in include or []:
        if case_id not in cases:
            raise HarnessError(f"{case_id} is not a project case")
        chosen[case_id] = "added by the tester"
    if not chosen:
        raise HarnessError("The regression set is empty (no case tagged regression" + (" in the impact subset)" if use_impact else ")"))
    index = automation_index.load(root, missing_ok=True).get("entries") or {}
    automated, checklist = [], []
    for case_id in sorted(chosen):
        entry = index.get(case_id)
        status = (entry or {}).get("status") or "none"
        runnable = [p for p in platforms if entry and p in entry.get("platforms", [])]
        if entry and status == "full" and not entry.get("quarantine") and runnable == [p for p in platforms
                                                                                         if p in (cases[case_id].get("platforms") or platforms)]:
            automated.append({"id": case_id, "flow": entry["path"], "platforms": runnable, "reason": chosen[case_id]})
            continue
        why = ("in quarantine (rule 50)" if (entry or {}).get("quarantine") else
               f"automation {status}" if status != "full" else "no flow for every platform")
        checklist.append(dict(_plan_case(cases[case_id], "none" if status == "full" else status,
                                         entry if status != "full" else None, platforms), reason=f"{chosen[case_id]}; {why}"))
    scope = {"schema_version": 1, "generated_at": iso(), "impact": use_impact, "automated": automated,
             "checklist": [{"id": c["id"], "reason": c.pop("reason")} for c in checklist]}
    write_json_atomic(run_dir / "regression-scope.json", scope)
    plan = state.load(run_dir, "plan.json", root)
    folder = run_dir / "proposals"
    number = 1 + max([int(p.stem.split("-")[-1]) for p in folder.glob("plan-*.json") if p.stem.split("-")[-1].isdigit()] or [0])
    target = folder / f"plan-{number}.json"
    estimate = 5 * len(checklist)
    payload = {"level": "lite", "time_box_minutes": None, "estimate_minutes": estimate,
               "estimate_basis": f"{len(checklist)} regression checklist cases x 5 agent minutes; {len(automated)} automated "
                                 "cases run as the rc suite",
               "risks": [], "cases": checklist, "cut_cases": [],
               "uncovered_ac": _uncovered_ac(run_dir, root, run.get("issue"), checklist, automated, cases,
                                             "the cases the tester named" if only else
                                             "the impact subset" if use_impact else "the regression set")}
    write_json_atomic(target, {"schema_version": 1, "kind": "plan", "role": "superagent", "created_at": iso(),
                               "base_revision": plan["revision"],
                               "summary": f"regression: {len(checklist)} checklist cases, {len(automated)} automated",
                               "payload": payload})
    return {"proposal": target.relative_to(run_dir).as_posix(), "checklist": len(checklist), "automated": len(automated),
            "scope": "regression-scope.json"}
