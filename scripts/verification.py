"""Verification rules applied when a Verifier or tester status proposal merges, and the pass gate (brief section 4,
Verifier; section 7, ledger; gates 7-10 and 27; rules 2, 3, 12, 59).

`qa.py state merge` calls `check_update` for every row of a `status` proposal. The script, not the model, decides what
it can: a PASS that `validate_evidence.py` refuses never merges (it is INCONCLUSIVE/no_evidence), a PASS the script
cannot decide needs the Verifier's screenshot judgement (gate 7), a FAIL needs the four fields of the failure
interpretation and, from execution, its collector summary (gate 9), a final P0 PASS needs an end-state check by someone
other than the executing agent and a final P1 PASS an extra layer (gate 8), and every status carries what the status
dictionary requires. A final status writes the ledger row (verified, with evidence hashes); `verdict` computes the pass
gate (gate 10) and records the run's rows in the `run_results` table.
"""
from __future__ import annotations

import contextlib
import json
import sqlite3
from pathlib import Path

from scripts import validate_evidence
from scripts.common import ROOT, HarnessError, iso, read_json

PRECEDENCE = ["FAIL", "BLOCKED", "INCONCLUSIVE", "NOT_RUN", "PASS", "NOT_APPLICABLE"]
EXECUTED = {"PASS", "FAIL", "INCONCLUSIVE"}
NOT_EXECUTED = {"BLOCKED", "NOT_RUN", "NOT_APPLICABLE"}  # statuses that claim no execution in this run
RUNNERS = {"maestro", "playwright", "api-framework"}


def worst(statuses) -> str | None:
    found = [s for s in statuses if s]
    if not found:
        return None
    if all(s == "NOT_APPLICABLE" for s in found):
        return "NOT_APPLICABLE"
    return min((s for s in found if s != "NOT_APPLICABLE"), key=PRECEDENCE.index)


def _dictionary(root: Path) -> dict:
    return read_json(Path(root) / "config/statuses.json")["statuses"]


def independent(scenario: dict, verification: dict) -> bool:
    """Gate 8 for P0: the end state was observed by someone other than the agent that clicked (rule 59)."""
    if scenario.get("executed_by") in RUNNERS | {"tester"}:
        return True
    if (scenario.get("state_check") or {}).get("status") == "PASS":
        return True
    return (verification.get("independent_check") or {}).get("status") == "PASS"


def check_update(run_dir: Path, results: dict, cases: dict, update: dict, role: str, run_id: str,
                 root: Path = ROOT) -> tuple[list[str], dict, dict]:
    """Problems of one proposed row (empty: it may merge), the verification block to store and the evidence check."""
    key = f"{update['id']} on {update['platform']}"
    scenario = next((s for s in results["scenarios"] if (s["id"], s["platform"]) == (update["id"], update["platform"])), None)
    if scenario is None:
        return [f"{key} has no executor result yet"], {}, {}
    if scenario.get("imported_from") and (scenario.get("final") or update["status"] not in NOT_EXECUTED):
        return [f"{key} is imported from run {scenario['imported_from']}; it is verified there"
                + ("" if scenario.get("final") else f"; without a final status there, this run can only decide it as one "
                   f"of {sorted(NOT_EXECUTED)} (retest it for a result)")], {}, {}
    if scenario.get("final"):
        return [f"{key} already has a final status; a new execution (retest) changes it"], {}, {}
    case = cases.get(update["id"], {})
    status, proposed = update["status"], dict(update.get("verification") or {})
    problems = []
    entry = _dictionary(root)[status]
    if "reason" in entry["requires"] and not (update.get("reason") or "").strip():
        problems.append(f"{key}: {status} needs a reason (status dictionary)")
    if "subtype" in entry["requires"] and update.get("subtype") not in entry["subtypes"]:
        problems.append(f"{key}: {status} needs a subtype from {entry['subtypes']}")
    if update.get("subtype") and update["subtype"] not in entry["subtypes"]:
        problems.append(f"{key}: subtype {update['subtype']} does not belong to {status}")
    candidate = dict(scenario, status=status)
    others = validate_evidence.run_hashes(run_dir, results, (update["id"], update["platform"]))
    others.update({h: ("", o) for h, o in validate_evidence.ledger_hashes(root, run_id, update["id"]).items() if h not in others})
    check = validate_evidence.check_scenario(run_dir, candidate, case, run_id, others,
                                             validate_evidence.shared_paths(run_dir, results, scenario))
    if status == "PASS":
        if check["result"] == "fail":
            problems.append(f"{key}: the evidence check refuses the PASS (gate 27: {'; '.join(check['problems'][:3])}); "
                            "propose INCONCLUSIVE with subtype no_evidence")
        if check["result"] == "undecided" and proposed.get("screenshot_quality") != "ok":
            problems.append(f"{key}: the script could not decide the assertion; a PASS needs your judgement of the "
                            "screenshot (verification.screenshot_quality ok, gate 7)")
        if proposed.get("screenshot_quality") == "fail":
            problems.append(f"{key}: a screenshot that fails the quality gate cannot prove a PASS (gate 7)")
        if scenario.get("assertion_scope") == "ui+state" and (scenario.get("state_check") or {}).get("status") == "FAIL":
            problems.append(f"{key}: the state check through the API failed; a PASS needs the effect too (rule 59)")
        priority = case.get("priority")
        if update.get("final") and priority == "P0" and not independent(scenario, proposed):
            problems.append(f"{key}: a final P0 PASS needs an independent end-state check (gate 8): write a request for "
                            "the API executor or a script and propose final false until it passes")
        if update.get("final") and priority == "P1" and not (proposed.get("layers") or independent(scenario, proposed)):
            problems.append(f"{key}: a final P1 PASS needs an additional verification layer recorded in "
                            "verification.layers (reload, cold start, payload, platform comparison or another role; gate 8)")
    if status == "FAIL":
        if not proposed.get("failure_interpretation"):
            problems.append(f"{key}: a FAIL needs assertion target, requirement source, evidence boundary and "
                            "contradiction check; without them it is INCONCLUSIVE/clarification_needed (gate 9)")
        if check["result"] == "fail":
            problems.append(f"{key}: {'; '.join(check['problems'][:3])}")
    verification = {"by": "verifier" if role == "verifier" else "tester", "at": iso(),
                    "evidence_check": check.get("result", "not_applicable")}
    if check.get("problems"):
        verification["evidence_problems"] = check["problems"][:8]
    for field in ("screenshot_quality", "failure_interpretation", "layers", "independent_check", "notes"):
        if proposed.get(field):
            verification[field] = proposed[field]
    return problems, verification, check


def ledger_row(run_id: str, scenario: dict, case: dict, check: dict, source: str) -> dict:
    from scripts import execution_ledger
    end = (scenario.get("timing") or {}).get("end") or iso()
    row = {"case_id": scenario["id"], "executed_at": end, "build": scenario.get("build") or "unknown",
           "platform": scenario["platform"], "executed_by": scenario["executed_by"], "status": scenario["status"],
           "run_id": run_id, "steps_hash": execution_ledger.steps_hash(case), "verified": True,
           "batch": scenario.get("batch"), "retest_of": scenario.get("retest_of"),
           "retest_parent": scenario.get("retest_parent"), "evidence_hashes": sorted(set(check.get("hashes") or [])),
           "status_source": source}
    return {k: v for k, v in row.items() if v is not None or k in ("retest_of", "retest_parent")}


# --- pass gate (gate 10) -------------------------------------------------------------------------

def compute_verdict(results: dict, plan: dict, run: dict) -> dict:
    """PASS only when every requirement, every platform in scope and every P0 case is PASS or NOT_APPLICABLE. Platform
    rows aggregate requirement results and P0 cases; extended results are reported apart (rule 3) and named in the
    reasons when they failed. Risk acceptances never change it (brief section 7)."""
    cases = {c["id"]: c for c in plan["cases"]}
    rows = results["scenarios"]
    reasons = []
    priority = lambda s: s.get("priority") or cases.get(s["id"], {}).get("priority")  # imported rows carry their own
    counted = [s for s in rows if s.get("classification") == "requirement" or priority(s) == "P0"]
    platforms = {}
    for platform in run.get("platforms") or sorted({s["platform"] for s in rows}):
        statuses = [s.get("status") for s in counted if s["platform"] == platform]
        platforms[platform] = worst(statuses) or "NOT_RUN"
        if not statuses:
            reasons.append(f"{platform}: no requirement or P0 result")
    requirement_ids = [r["id"] for r in results.get("requirements") or []] or sorted(
        {s.get("requirement_id") for s in rows if s.get("requirement_id")})
    requirements = {}
    for rid in requirement_ids:
        statuses = [s.get("status") for s in rows if s.get("requirement_id") == rid]
        requirements[rid] = worst(statuses) or "NOT_RUN"
    p0_rows = [s.get("status") for s in rows if priority(s) == "P0"]
    p0 = worst(p0_rows) or "NOT_APPLICABLE"
    parts = list(platforms.values()) + list(requirements.values()) + [p0]
    status = "PASS" if all(p in {"PASS", "NOT_APPLICABLE"} for p in parts) else worst(parts)
    not_final = [f"{s['id']} {s['platform']}" for s in rows if not s.get("final")]
    if not_final:
        reasons.append(f"{len(not_final)} result(s) not final yet: {', '.join(not_final[:6])}")
    for name, value in sorted(requirements.items()):
        if value not in {"PASS", "NOT_APPLICABLE"}:
            reasons.append(f"requirement {name}: {value}")
    extended = [f"{s['id']} {s['platform']} {s['status']}" for s in rows if s.get("classification") == "extended"
                and s.get("status") not in {"PASS", "NOT_APPLICABLE"}]
    if extended:
        reasons.append("extended results not passed (reported apart, rule 3): " + ", ".join(extended[:6]))
    verdict = {"status": status, "computed_at": iso(), "platforms": platforms, "requirements": requirements, "p0": p0,
               "reasons": reasons}
    imported = sum(1 for s in rows if s.get("imported_from"))
    if imported:
        verdict["imported"] = imported
    return verdict


def cut_case_risk(case: dict) -> str:
    """One "Open risks" line for a case cut from the plan, in the words of the plan view (rules 21 and 56)."""
    return f"{case['title']}: {case['risk']} (area {case['area']}, weight {case['weight']})"


def open_risks(results: dict, plan: dict) -> list[str]:
    """Rule 56: every cut case's remaining risk goes into "Open risks". Items already recorded (a retest copies its
    parent's) stay first and unchanged; a cut case's line is added once (rule 21: never reworded or dropped)."""
    risks = list(results.get("open_risks") or [])
    for case in plan.get("cut_cases") or []:
        line = cut_case_risk(case)
        if line not in risks:
            risks.append(line)
    return risks


def run_timing(results: dict, plan: dict, run: dict) -> dict:
    """Time estimated and actual for the report and the comment (rule 16), from the files only: the plan's estimate (or
    the sum of the case estimates), the execution windows of this run's own rows and the run's measured agent minutes."""
    own = [s for s in results["scenarios"] if not s.get("imported_from")]
    if plan.get("estimate_minutes"):
        estimated = f"{plan['estimate_minutes']} min (plan{': ' + plan['estimate_basis'] if plan.get('estimate_basis') else ''})"
    else:
        cases = {c["id"]: c for c in plan.get("cases") or []}
        values = [cases[i]["estimate_minutes"] for i in dict.fromkeys(s["id"] for s in own)
                  if isinstance((cases.get(i) or {}).get("estimate_minutes"), (int, float))]
        estimated = f"{sum(values)} min (sum of {len(values)} case estimates)" if values else "Not recorded"
    minutes = [s["timing"]["minutes"] for s in own if isinstance((s.get("timing") or {}).get("minutes"), (int, float))]
    parts = [f"{round(sum(minutes), 1)} min of case execution ({len(minutes)} rows)"] if minutes else []
    usage = (run.get("budget") or {}).get("usage") or {}
    if isinstance(usage.get("minutes"), (int, float)) and usage["minutes"] > 0:
        parts.append(f"{round(usage['minutes'], 1)} agent minutes in the run (measured {usage.get('measured_at', '?')})")
    return {"estimated": estimated, "actual": "; ".join(parts) or "Not recorded"}


def record_results_db(db: Path, results: dict, issue: str | None) -> int:
    """Rows of the run in the run_results table (brief section 7); a final status replaces the earlier row."""
    if not Path(db).is_file():
        return 0
    rows = [s for s in results["scenarios"] if s.get("final") and not s.get("imported_from")]
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        for s in rows:
            conn.execute("INSERT OR REPLACE INTO run_results (case_id, run_id, issue, platform, status, executed_by, "
                         "classification, data_mode, build, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (s["id"], results["run_id"], issue, s["platform"], s["status"], s["executed_by"],
                          s["classification"], s.get("data_mode", "Live"), s.get("build"), iso()))
    return len(rows)


def render_verdict(verdict: dict) -> str:
    lines = [f"Verdict (gate 10): {verdict['status']}; P0 {verdict['p0']}; platforms "
             + ", ".join(f"{k} {v}" for k, v in verdict["platforms"].items())]
    lines += [f"- {r}" for r in verdict["reasons"]]
    return "\n".join(lines)


def to_json(data) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise HarnessError(message)
