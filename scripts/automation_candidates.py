"""Automation candidates by the rule of three and the regression criteria (rule 31, brief section 9).

A case becomes a candidate when all three conditions hold:

1. Repeatability: 3 verified PASS on 3 different builds with the same steps hash (`execution_ledger.candidates`), or the
   case qualifies for regression (the `regression` tag or the plan's `regression_candidate`; it will come back at every
   release), or it verifies a fixed defect (a retest item with a Jira key: rule 57 applies), or the Planner planned it
   (`automation_candidate`). A regression or fixed-defect candidate also needs a PASS to automate from (verified in the
   ledger, or this run's).
2. Stability: the feature's ticket is Done, the requirements of its basis are accepted, no view file of its area changed
   between the build of its last verified PASS and the commit read now (diff of the application repository), and its
   recent executions ran the same steps. A check that cannot be made (no database, no provenance commit) is `unknown`
   and shown to the tester; a failed check keeps the case out of the proposal with the reason.
3. No exclusion: exploratory charters, UX and WCAG with a screen reader, push from the backend on a physical iPhone,
   payments with 3DS or provider screens, camera, biometrics, NFC, one-off migration checks, features to be removed
   (retired), and the Planner's `automation_exclusion` (with its reason).

The superagent shows the proposed candidates in one question at the end of a batch (accept all, choose, defer); the
decision goes to `automation-candidates.json` with `python3 qa.py automation decide` (or `maintenance candidate`). A
rejected candidate comes back only after the case changed (its steps hash differs from the rejected one). The Planner's
`automation_level` (api or ui) is carried; business logic belongs to an API test, not the UI (brief section 9).

Usage: python3 qa.py automation candidates <run> [--project]   (--project: every project case, for the automation mode)
       python3 qa.py automation decide <run> <case> accepted|rejected|deferred --by <name>
"""
from __future__ import annotations

import contextlib
import json
import re
import sqlite3
import subprocess
from pathlib import Path

from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic

CANDIDATES = "automation-candidates.json"
DECISIONS = {"accepted", "rejected", "deferred"}
JIRA_KEY = re.compile(r"\b([A-Z][A-Z0-9_]*-[1-9][0-9]*)\b")
REQ_ID = re.compile(r"\b([A-Z][A-Z0-9_]*-[1-9][0-9]*-AC[1-9][0-9]*|[A-Z0-9][A-Z0-9_-]*-R[1-9][0-9]*)\b")
# Exclusions of brief section 9, matched in the case text (title, steps, expected result, setup, preconditions, data).
EXCLUSIONS = [
    ("exploratory testing", re.compile(r"\bexploratory\b|\bcharter\b", re.I)),
    ("UX or WCAG review with a screen reader", re.compile(r"\bvoice ?over\b|\btalk ?back\b|screen reader|\bwcag\b|\bux review\b", re.I)),
    ("push from the backend on a physical iPhone", re.compile(r"\bpush (notification|message)s?\b", re.I)),
    ("payment with 3DS or provider screens", re.compile(r"\b3-?d ?s(ecure)?\b|\b3ds2?\b|payment provider", re.I)),
    ("camera", re.compile(r"\bcamera\b|\bscan (a |the )?(qr|barcode)", re.I)),
    ("biometrics", re.compile(r"\bbiometric|\bface ?id\b|\btouch ?id\b|\bfingerprint\b", re.I)),
    ("NFC", re.compile(r"\bnfc\b", re.I)),
    ("one-off migration check", re.compile(r"\bmigration\b", re.I)),
]


def _case_text(case: dict) -> str:
    parts = [case.get("title") or "", case.get("expected") or "", case.get("setup") or "", case.get("preconditions") or "",
             case.get("data") or ""] + list(case.get("steps") or [])
    return "\n".join(str(p) for p in parts)


def exclusion(case: dict, retired: set[str]) -> str | None:
    if case.get("automation_exclusion"):
        return f"excluded by the plan: {case['automation_exclusion']}"
    if case["id"] in retired:
        return "the case is retired (feature to be removed)"
    if case.get("executor") == "tester":
        return "a tester's case (the agent cannot run it reliably: payment provider screens, physical actions)"
    text = _case_text(case)
    for reason, pattern in EXCLUSIONS:
        if pattern.search(text):
            if reason.startswith("push") and "ios" not in (case.get("platforms") or ["ios"]):
                continue  # push on Android only is not the physical-iPhone exclusion
            return reason
    return None


AS_OF = "@as_of"  # the time of the Jira data the statuses come from (never a ticket key)


def _ticket_statuses(root: Path, keys: set[str]) -> dict[str, str | None]:
    from scripts import qa_db
    path = qa_db.db_path(root)
    if not keys or not path.is_file():
        return {}
    with contextlib.closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as conn:
        rows = conn.execute(f"SELECT key, status_category FROM jira_issues WHERE key IN ({','.join('?' * len(keys))})",
                            sorted(keys)).fetchall()
        statuses = {key: category for key, category in rows}
        if statuses:
            with contextlib.suppress(sqlite3.Error):
                statuses[AS_OF] = qa_db.as_of(conn)
    return statuses


def _issue_type(root: Path, key: str | None) -> str | None:
    from scripts import qa_db
    path = qa_db.db_path(root)
    if not key or not path.is_file():
        return None
    with contextlib.closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as conn:
        row = conn.execute("SELECT issue_type FROM jira_issues WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def _defect_of_run(run_dir: Path | None, root: Path) -> str | None:
    """The defect a run in mode automation automates (rule 57): its issue when Jira lists it as a defect type
    (`enrich_issue_types`, default Bug). A retest names its defect in plan.retest instead."""
    from scripts import profile as profile_mod
    path = Path(run_dir) / "run.json" if run_dir is not None else None
    if path is None or not path.is_file():
        return None
    run = read_json(path)
    if run.get("mode") != "automation" or not run.get("issue"):
        return None
    types = set(profile_mod.load(root).get("enrich_issue_types") or ["Bug"])
    return run["issue"] if _issue_type(root, run["issue"]) in types else None


def _area_paths(root: Path, suite: str) -> list[str]:
    path = Path(root) / "config/areas.json"
    if not path.is_file():
        return []
    areas = read_json(path).get("areas") or {}
    items = areas.items() if isinstance(areas, dict) else ((a.get("id"), a) for a in areas)
    return sorted({p for _name, area in items if (area or {}).get("suite", "").lower() == (suite or "").lower()
                   for p in (area or {}).get("paths", [])})


def _run_commit(root: Path, run_id: str, platform: str) -> str | None:
    from scripts import profile as profile_mod, run_folder
    try:
        base = run_folder.artifact_root(root, profile_mod.load(root))
    except (HarnessError, KeyError, OSError, ValueError):
        return None
    for path in Path(base).glob(f"task-*/*{run_id}*/build-provenance.json"):
        entry = (read_json(path).get("platforms") or {}).get(platform) or {}
        if entry.get("commit"):
            return entry["commit"]
    return None


def _changed_views(root: Path, old: str, new: str, paths: list[str], runner=subprocess.run) -> list[str] | None:
    from scripts import build_sim
    try:
        repo = build_sim.app_repo(root)
    except HarnessError:
        return None
    proc = runner(["git", "-C", str(repo), "diff", "--name-only", f"{old}..{new}", "--", *paths],
                  capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        return None
    return [line for line in (proc.stdout or "").splitlines() if line.strip()]


def stability(case: dict, rows: list[dict], root: Path, registry: dict, statuses: dict, current_commit: str | None,
              runner=subprocess.run) -> dict:
    checks = []
    keys = {k for k in JIRA_KEY.findall(" ".join(case.get("labels") or []) + " " + (case.get("basis") or ""))
            if not REQ_ID.fullmatch(k)}
    keys |= {re.sub(r"-(AC\d+)$", "", r) for r in REQ_ID.findall(case.get("basis") or "") if "-AC" in r}
    if keys and statuses:
        open_keys = sorted(k for k in keys if (statuses.get(k) or "").lower() != "done")
        stamp = f" (Jira data of {statuses.get(AS_OF) or 'an unknown time'}; python3 qa.py sync refreshes it)"
        checks.append({"check": "ticket done", "ok": not open_keys,
                       "detail": f"not done: {', '.join(open_keys)}{stamp}" if open_keys else ", ".join(sorted(keys))})
    else:
        checks.append({"check": "ticket done", "ok": None,
                       "detail": "no project database or no ticket key in the case" if keys or not statuses else "no ticket key"})
    basis = REQ_ID.findall(case.get("basis") or "")
    known = [r for r in basis if r in registry]
    if known:
        weak = [f"{r} {registry[r].get('status')}" for r in known if registry[r].get("status") != "accepted"]
        missing = [r for r in basis if r not in registry]
        checks.append({"check": "requirements accepted", "ok": False if weak else (None if missing else True),
                       "detail": "; ".join(weak + [f"{r} not in the registry" for r in missing]) or ", ".join(basis)})
    elif basis:
        checks.append({"check": "requirements accepted", "ok": None, "detail": f"{', '.join(basis)} not in the registry"})
    else:
        checks.append({"check": "requirements accepted", "ok": None, "detail": "basis is not a registry requirement"})
    verified = sorted((r for r in rows if r["case_id"] == case["id"] and r["verified"] and r.get("status_source") != "runner"),
                      key=lambda r: r["executed_at"])
    passes = [r for r in verified if r["status"] == "PASS"]
    last = passes[-1] if passes else None
    paths = _area_paths(root, case.get("suite", ""))
    old = _run_commit(root, last["run_id"], last["platform"]) if last else None
    if old and current_commit and paths:
        changed = _changed_views(root, old, current_commit, paths, runner)
        checks.append({"check": "views unchanged since the last execution", "ok": None if changed is None else not changed,
                       "detail": "git diff failed" if changed is None else
                       (f"{len(changed)} changed: {', '.join(changed[:5])}" if changed else f"{old[:12]}..{current_commit[:12]}")})
    else:
        checks.append({"check": "views unchanged since the last execution", "ok": None,
                       "detail": "no area paths" if not paths else "no commit of the last execution or of the build now"})
    recent = verified[-2:]
    checks.append({"check": "same steps in recent executions", "ok": len({r["steps_hash"] for r in recent}) <= 1,
                   "detail": f"{len(recent)} recent rows"})
    failed = [c for c in checks if c["ok"] is False]
    return {"ok": False if failed else (None if any(c["ok"] is None for c in checks) else True), "checks": checks}


def _run_passes(run_dir: Path | None) -> set[str]:
    if run_dir is None or not (Path(run_dir) / "run-results.json").is_file():
        return set()
    return {s["id"] for s in read_json(Path(run_dir) / "run-results.json").get("scenarios", []) if s.get("status") == "PASS"}


def _implemented_in_run(run_dir: Path | None) -> set[str]:
    """Cases the run's own automation agent reported implemented (results/exec-auto-*.json). Their flows are already in
    the index as `full`, but stay candidates of the run until gate 17 and the tester's commit; skipping them dropped the
    tester's accepted decision on the next refresh, and `automation merge` then refused the case (step 6 demo, 2026-12-05)."""
    if run_dir is None:
        return set()
    found: set[str] = set()
    for path in sorted((Path(run_dir) / "results").glob("exec-auto-*.json")):
        try:
            data = read_json(path)
        except (OSError, ValueError):
            continue
        found |= {c["id"] for c in data.get("cases") or [] if isinstance(c, dict) and c.get("status") == "implemented"}
    return found


def _current_commit(run_dir: Path | None, root: Path) -> str | None:
    if run_dir is not None and (Path(run_dir) / "build-provenance.json").is_file():
        for entry in (read_json(Path(run_dir) / "build-provenance.json").get("platforms") or {}).values():
            if entry.get("commit"):
                return entry["commit"]
    app_code = Path(run_dir) / "app-code.json" if run_dir is not None else None
    if app_code is not None and app_code.is_file():
        return read_json(app_code).get("commit")
    return None


def find(root: Path = ROOT, run_dir: Path | None = None, project: bool = False, runner=subprocess.run) -> dict:
    """Candidates (proposed) and cases that met a repeatability condition but not stability or exclusions (not_proposed)."""
    from scripts import automation_index, execution_ledger, requirements_registry, testcase_files
    root = Path(root)
    project_cases = testcase_files.load_all(root)
    plan = read_json(Path(run_dir) / "plan.json") if run_dir is not None and (Path(run_dir) / "plan.json").is_file() else {"cases": []}
    planned = {c["id"]: c for c in plan.get("cases", [])}
    cases = dict(project_cases) if project else {}
    for case_id, case in planned.items():
        cases[case_id] = dict(project_cases.get(case_id) or {}, **case)
    index = automation_index.load(root, missing_ok=True).get("entries") or {}
    rows = execution_ledger.read(root)
    three = {c["case_id"]: c for c in execution_ledger.candidates(root, rows)}
    passes_now = _run_passes(run_dir)
    retests = {i["case"]: i for i in ((plan.get("retest") or {}).get("items") or []) if i.get("retest_of")}
    defect = _defect_of_run(run_dir, root)
    retired = {r["id"] for r in plan.get("retire") or []}
    retired_file = root / "testcases/retired.json"
    if retired_file.is_file():
        data = read_json(retired_file)
        retired |= {r["id"] for r in (data.get("retired") if isinstance(data, dict) else data) or [] if isinstance(r, dict)}
    registry = requirements_registry.all_requirements(root)
    statuses = _ticket_statuses(root, {k for c in cases.values() for k in JIRA_KEY.findall(" ".join(c.get("labels") or []) + " "
                                                                                             + (c.get("basis") or ""))})
    commit = _current_commit(run_dir, root)
    implemented_now = _implemented_in_run(run_dir)
    proposed, not_proposed = [], []
    for case_id in sorted(cases):
        case = dict(cases[case_id], id=case_id)
        entry = index.get(case_id) or {}
        if entry.get("status") == "full" and case_id not in implemented_now:
            continue
        digest = execution_ledger.steps_hash(case)
        has_pass = case_id in passes_now or any(r["case_id"] == case_id and r["verified"] and r["status"] == "PASS"
                                                and r.get("status_source") != "runner" for r in rows)
        reasons = []
        if case.get("automation_candidate"):
            reasons.append("planned by the Planner")
        found = three.get(case_id)
        if found and found["steps_hash"] == digest:
            reasons.append(f"rule of three: PASS on builds {', '.join(found['builds'])}")
        regression = "regression" in (case.get("labels") or []) or case.get("regression_candidate")
        if regression and has_pass:
            reasons.append("regression: it comes back at every release")
        retest = retests.get(case_id)
        fixed = retest["retest_of"] if retest and case_id in passes_now else None
        if fixed is None and defect and case_id in planned and (
                defect in (case.get("labels") or []) or (case.get("basis") or "").startswith(defect)):
            fixed = defect  # mode automation of a defect: the before-and-after check proves it (rule 57)
        if fixed:
            reasons.append(f"verifies the fixed defect {fixed} (rule 57)")
        if not reasons:
            continue
        item = {"id": case_id, "title": case.get("title"), "reason": "; ".join(reasons), "reasons": reasons,
                "steps_hash": digest, "level": case.get("automation_level") or "ui",
                "current_automation": entry.get("status") or "none",
                "fixed_defect": {"key": fixed} if fixed else None}
        excluded = exclusion(case, retired)
        stable = stability(case, rows, root, registry, statuses, commit, runner)
        item.update(exclusion=excluded, stability=stable)
        if excluded or stable["ok"] is False:
            item["why_not"] = excluded or "; ".join(f"{c['check']}: {c['detail']}" for c in stable["checks"] if c["ok"] is False)
            not_proposed.append(item)
        else:
            proposed.append(item)
    return {"proposed": proposed, "not_proposed": not_proposed, "commit": commit}


def refresh(run_dir: Path, root: Path = ROOT, project: bool = False, runner=subprocess.run) -> dict:
    """Write automation-candidates.json with the tester's decisions kept: this run's, else the latest of earlier runs; a
    rejection stands while the steps hash is the one rejected, a changed case is proposed again."""
    from scripts import maintenance
    run_dir = Path(run_dir).resolve()
    path = run_dir / CANDIDATES
    known = {c["id"]: c for c in (read_json(path)["candidates"] if path.is_file() else [])}
    earlier = maintenance.earlier_decisions(root, run_dir)
    found = find(root, run_dir, project, runner)
    candidates, suppressed = [], []
    for item in found["proposed"]:
        decided = known.get(item["id"]) if (known.get(item["id"]) or {}).get("decision") else earlier.get(item["id"])
        if decided and decided.get("decision") == "rejected" and decided.get("steps_hash") not in (None, item["steps_hash"]):
            decided = None  # the case changed since the rejection: proposed again
        if decided and decided.get("decision") == "rejected":
            suppressed.append({"id": item["id"], "rejected_at": decided.get("decided_at")})
        merged = dict(item, decision=None)
        if decided and decided.get("decision") in DECISIONS:
            merged.update({k: decided[k] for k in ("decision", "decided_by", "decided_at", "carried_from", "announced_at",
                                                   "implemented") if k in decided})
        elif known.get(item["id"], {}).get("announced_at"):
            merged["announced_at"] = known[item["id"]]["announced_at"]
        candidates.append(merged)
    data = {"schema_version": 1, "generated_at": iso(), "scope": "project" if project else "run", "commit": found["commit"],
            "candidates": candidates, "not_proposed": found["not_proposed"], "rejected_unchanged": suppressed}
    write_json_atomic(path, data)
    return data


def pending(run_dir: Path, root: Path = ROOT, runner=subprocess.run) -> list[dict]:
    """Candidates of the run that the tester has not decided and the superagent has not shown yet (end of a batch);
    marks them announced, so the drive stops for them once."""
    data = refresh(run_dir, root, runner=runner)
    fresh = [c for c in data["candidates"] if not c.get("decision") and not c.get("announced_at")]
    if fresh:
        for candidate in data["candidates"]:
            if candidate in fresh:
                candidate["announced_at"] = iso()
        write_json_atomic(Path(run_dir) / CANDIDATES, data)
    return fresh


def decide(run_dir: Path, case_id: str, decision: str, by: str) -> dict:
    if decision not in DECISIONS:
        raise HarnessError(f"decision must be one of {sorted(DECISIONS)}")
    path = Path(run_dir) / CANDIDATES
    if not path.is_file():
        raise HarnessError("No automation candidates yet: python3 qa.py automation candidates <run>")
    data = read_json(path)
    entry = next((c for c in data["candidates"] if c["id"] == case_id), None)
    if entry is None:
        raise HarnessError(f"{case_id} is not an automation candidate of this run")
    entry.update(decision=decision, decided_by=by, decided_at=iso())
    entry.pop("carried_from", None)  # decided again in this run
    write_json_atomic(path, data)
    return entry


def mark(run_dir: Path, case_id: str, **fields) -> dict:
    path = Path(run_dir) / CANDIDATES
    data = read_json(path)
    entry = next((c for c in data["candidates"] if c["id"] == case_id), None)
    if entry is None:
        raise HarnessError(f"{case_id} is not an automation candidate of this run")
    entry.update(fields)
    write_json_atomic(path, data)
    return entry


def accepted(run_dir: Path) -> list[dict]:
    path = Path(run_dir) / CANDIDATES
    return [c for c in (read_json(path)["candidates"] if path.is_file() else []) if c.get("decision") == "accepted"]


def render(data: dict) -> str:
    lines = [f"Automation candidates ({data['scope']}): {len(data['candidates'])} proposed, {len(data['not_proposed'])} not proposed"]
    for c in data["candidates"]:
        unknown = [k["check"] for k in c["stability"]["checks"] if k["ok"] is None]
        lines.append(f"- {c['id']} {c.get('title') or ''}: {c['reason']}; level {c['level']}; decision "
                     f"{c.get('decision') or 'pending'}" + (f"; not checked: {', '.join(unknown)}" if unknown else ""))
    for c in data["not_proposed"]:
        lines.append(f"- not proposed {c['id']}: {c['why_not']}")
    return "\n".join(lines)


def to_json(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)
