"""Maintenance at the end of a task (brief section 3, task loop step 6; rule 35; gate 19).

`changes` builds, without a model, the change list the tester accepts before anything reaches testomat.io:

- `testcase-changes.json` and its view `testcase-changes.md`: new, updated and removed cases (run drafts in
  `testcases/<suite>/<id>.test.md` against the project's `testcases/`, with a short diff and the testomat.io ID from
  `testcases/id-map.json`), "no changes" with the reason when there are none;
- `regression-delta.md`: cases that gain or lose the `regression` tag;
- `automation-candidates.json`: candidates from the plan and from the ledger's rule of three, each waiting for the
  tester's decision (accepted, rejected, deferred);
- API tests written in the run (`automation/api/test_*.py`) to move into the project and the requirement changes the
  run applied, as pointers.

`check` is gate 19 (`maintenance_check.py` in the brief): the files exist, every candidate has a decision and every
updated case with automation names the flow to fix. Writes to testomat.io happen only in `testomat_publish.py`.

Usage: python3 qa.py maintenance changes|check <run>; python3 qa.py maintenance candidate <run> <case> accepted|rejected|deferred --by <name>
"""
from __future__ import annotations

import difflib
import re
from pathlib import Path

from scripts import testcase_files
from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic, write_text_atomic

CHANGES_JSON, CHANGES_MD, DELTA_MD, CANDIDATES = ("testcase-changes.json", "testcase-changes.md", "regression-delta.md",
                                                 "automation-candidates.json")
DECISIONS = {"accepted", "rejected", "deferred"}


def _tags(text: str) -> set[str]:
    match = re.search(r"^tags:\s*(.*)$", text or "", re.M)
    return {t.strip() for t in match.group(1).split(",") if t.strip()} if match else set()


def _with_automation(case: dict, entry: dict | None) -> dict:
    """The case as it goes to testomat.io: automation status and flow from the automation index when it lists the case
    (the Planner's draft may predate the flow), and exactly one `automation:<status>` label that matches."""
    case = dict(case)
    if entry:
        case["automation"] = entry.get("status") or case.get("automation") or "none"
        if entry.get("path"):
            case["automation_ref"] = entry["path"]
    labels = [l for l in case.get("labels") or [] if not str(l).startswith("automation:")]
    case["labels"] = labels + [f"automation:{case.get('automation') or 'none'}"]
    return case


def _draft(run_dir: Path, case: dict) -> tuple[Path, str]:
    """The run's draft of the case, written again from plan.json (the source of truth: the Planner's first draft misses
    later plan revisions) so the change list shows what testomat.io will get."""
    path = testcase_files.write_case(Path(run_dir), case)
    return path, path.read_text(encoding="utf-8")


def _diff(before: str, after: str, limit: int = 24) -> list[str]:
    lines = [l for l in difflib.unified_diff(before.splitlines(), after.splitlines(), "testomat.io", "draft", lineterm="", n=0)
             if not l.startswith(("---", "+++", "@@"))]
    return lines[:limit] + ([f"... {len(lines) - limit} more lines"] if len(lines) > limit else [])


def changes(run_dir: Path, root: Path = ROOT) -> dict:
    from scripts import automation_index, execution_ledger, testomat
    run_dir = Path(run_dir).resolve()
    plan = read_json(run_dir / "plan.json")
    if plan["status"] != "accepted":
        raise HarnessError("The change list needs an accepted plan")
    id_map = testomat.id_map(root)
    index = automation_index.load(root, missing_ok=True).get("entries") or {}
    items, delta = [], []
    for case in plan["cases"]:
        case = _with_automation(case, index.get(case["id"]))
        draft_path, draft = _draft(run_dir, case)
        project = Path(root) / "testcases" / testcase_files.slug(case["suite"]) / f"{case['id']}.test.md"
        current = project.read_text(encoding="utf-8") if project.is_file() else None
        removal = case.get("status") in {"remove", "obsolete"}
        if removal and current is not None:
            kind = "delete"
        elif current is None:
            kind = "new"
        elif current.strip() != draft.strip():
            kind = "update"
        else:
            continue
        item = {"id": case["id"], "kind": kind, "suite": case["suite"], "title": case["title"],
                "draft": draft_path.relative_to(run_dir).as_posix(),
                "testomat_id": (id_map.get(case["id"]) or {}).get("id") if isinstance(id_map.get(case["id"]), dict)
                else id_map.get(case["id"]), "tags": sorted(_tags(draft)), "automation": case.get("automation") or "none"}
        if kind == "update":
            item["diff"] = _diff(current, draft)
            if case.get("automation") in {"full", "partial"}:
                item["automation_followup"] = case.get("automation_ref") or "the case's flow"
        items.append(item)
        before, after = _tags(current or ""), _tags(draft)
        if "regression" in after - before:
            delta.append({"id": case["id"], "change": "added", "title": case["title"]})
        elif "regression" in before - after or (removal and "regression" in before):
            delta.append({"id": case["id"], "change": "removed", "title": case["title"]})
    candidates_path = run_dir / CANDIDATES
    known = read_json(candidates_path)["candidates"] if candidates_path.is_file() else []
    decided = {c["id"]: c for c in known}
    candidates = []
    for case in plan["cases"]:
        if case.get("automation_candidate"):
            candidates.append(decided.get(case["id"]) or {"id": case["id"], "reason": "planned as an automation candidate",
                                                          "decision": None})
    for found in execution_ledger.candidates(root):
        if found["case_id"] not in {c["id"] for c in candidates}:
            candidates.append(decided.get(found["case_id"]) or {
                "id": found["case_id"], "reason": f"rule of three: PASS on builds {', '.join(found['builds'])}", "decision": None})
    api_tests = sorted(p.relative_to(run_dir).as_posix() for p in (run_dir / "automation/api").glob("test_*.py")) \
        if (run_dir / "automation/api").is_dir() else []
    requirement_changes = [n for n in ("requirements-changes-applied.md", "requirements-changes.md") if (run_dir / n).is_file()]
    data = {"schema_version": 1, "run_id": plan["run_id"], "issue": plan.get("issue"), "generated_at": iso(), "items": items,
            "regression_delta": delta, "api_tests": api_tests, "requirement_changes": requirement_changes,
            "no_changes_reason": None if items else "every planned case equals the project's version"}
    write_json_atomic(run_dir / CHANGES_JSON, data)
    write_json_atomic(candidates_path, {"schema_version": 1, "candidates": candidates})
    write_text_atomic(run_dir / CHANGES_MD, render_changes(data, candidates))
    write_text_atomic(run_dir / DELTA_MD, render_delta(delta))
    return {"items": len(items), "new": sum(i["kind"] == "new" for i in items), "update": sum(i["kind"] == "update" for i in items),
            "delete": sum(i["kind"] == "delete" for i in items), "regression_delta": len(delta), "candidates": len(candidates)}


def render_changes(data: dict, candidates: list[dict]) -> str:
    lines = [f"# Test case changes: {data.get('issue') or data['run_id']}", "",
             "Accept all or name items; nothing reaches testomat.io before that (rule 6, gate 20).", ""]
    if not data["items"]:
        lines += [f"No changes: {data['no_changes_reason']}.", ""]
    else:
        lines += ["| # | Kind | Case | Title | Suite | testomat.io | Tags |", "| --- | --- | --- | --- | --- | --- | --- |"]
        for n, item in enumerate(data["items"], 1):
            lines.append(f"| {n} | {item['kind']} | {item['id']} | {item['title']} | {item['suite']} | "
                         f"{item.get('testomat_id') or '-'} | {', '.join(item['tags']) or '-'} |")
        lines.append("")
        for item in data["items"]:
            if item.get("diff"):
                lines += [f"## {item['id']} diff", "", "```diff", *item["diff"], "```", ""]
            if item.get("automation_followup"):
                lines += [f"- {item['id']}: automation to update after the change: `{item['automation_followup']}`", ""]
    lines += ["## Automation candidates", ""]
    lines += [f"- {c['id']}: {c['reason']} (decision: {c.get('decision') or 'pending'})" for c in candidates] or ["- None."]
    lines += ["", "## API tests to move into the project", ""]
    lines += [f"- `{p}`" for p in data["api_tests"]] or ["- None."]
    lines += ["", "## Requirement changes of this run", ""]
    lines += [f"- `{p}`" for p in data["requirement_changes"]] or ["- None."]
    return "\n".join(lines) + "\n"


def render_delta(delta: list[dict]) -> str:
    lines = ["# Regression delta", ""]
    lines += [f"- {d['change']}: {d['id']} {d['title']}" for d in delta] or ["No change to the regression set."]
    return "\n".join(lines) + "\n"


def decide(run_dir: Path, case_id: str, decision: str, by: str) -> dict:
    if decision not in DECISIONS:
        raise HarnessError(f"decision must be one of {sorted(DECISIONS)}")
    path = Path(run_dir) / CANDIDATES
    if not path.is_file():
        raise HarnessError("No automation candidates yet: python3 qa.py maintenance changes <run>")
    data = read_json(path)
    entry = next((c for c in data["candidates"] if c["id"] == case_id), None)
    if entry is None:
        raise HarnessError(f"{case_id} is not an automation candidate of this run")
    entry.update(decision=decision, decided_by=by, decided_at=iso())
    write_json_atomic(path, data)
    return entry


def check(run_dir: Path) -> list[str]:
    """Gate 19: what must exist before the task closes."""
    run_dir = Path(run_dir)
    problems = []
    for name in (CHANGES_MD, DELTA_MD, CHANGES_JSON):
        if not (run_dir / name).is_file():
            problems.append(f"{name} is missing: python3 qa.py maintenance changes <run>")
    if (run_dir / CHANGES_JSON).is_file():
        data = read_json(run_dir / CHANGES_JSON)
        if not data["items"] and not data.get("no_changes_reason"):
            problems.append("an empty change list needs its reason")
        for item in data["items"]:
            if item["kind"] == "update" and item.get("automation_followup") is None and item.get("automation") in {"full", "partial"}:
                problems.append(f"{item['id']}: an updated case with automation needs the flow to fix")
    if (run_dir / CANDIDATES).is_file():
        for candidate in read_json(run_dir / CANDIDATES)["candidates"]:
            if candidate.get("decision") not in DECISIONS:
                problems.append(f"{candidate['id']}: automation candidate without the tester's decision")
    return problems
