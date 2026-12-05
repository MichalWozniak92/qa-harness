"""Maintenance at the end of a task (brief section 3, task loop step 6; rule 35; gate 19).

`changes` builds, without a model, the change list the tester accepts before anything reaches testomat.io:

- `testcase-changes.json` and its view `testcase-changes.md`: new, updated and retired cases (run drafts in
  `testcases/<suite>/<id>.test.md` against the project's `testcases/`, with a short diff and the testomat.io ID from
  `testcases/id-map.json`), "no changes" with the reason when there are none. A retired case comes from the plan's
  `retire` list (0.5.10) with its reason, the cases replacing it and the automation flows that cover it; it is deleted
  only by `qa.py testomat retire` with the tester's consent on its IDs;
- `regression-delta.md`: cases that gain or lose the `regression` tag;
- `automation-candidates.json`: candidates from the plan and from the ledger's rule of three, each waiting for the
  tester's decision (accepted, rejected, deferred); a candidate the tester decided in an earlier run of the project
  keeps that latest decision, marked with the run it comes from (`carried_from`, 0.5.10), and can be decided again;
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
RETIRED = "testomat-retired.json"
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


def _comparable(text: str) -> str:
    """A case file without the generic Pass/Fail line of files written before 0.5.9 (the published view never had it)."""
    lines = [l for l in text.strip().splitlines() if not testcase_files.PASS_LINE.match(l)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _project_platforms(case: dict, current: str, run_platforms: list[str]) -> dict:
    """An existing case keeps the project's platforms when the plan narrowed them only to the run's scope (a regression
    or task run on one platform is no change of the case); a platform the Planner dropped inside the run's scope stays."""
    project = testcase_files.parse(current, case["id"]).get("platforms") or []
    planned = case.get("platforms") or []
    dropped = set(project) - set(planned)
    if project and set(planned) <= set(project) and dropped and not dropped & set(run_platforms):
        return dict(case, platforms=list(project))
    return case


def _diff(before: str, after: str, limit: int = 24) -> list[str]:
    lines = [l for l in difflib.unified_diff(before.splitlines(), after.splitlines(), "testomat.io", "draft", lineterm="", n=0)
             if not l.startswith(("---", "+++", "@@"))]
    return lines[:limit] + ([f"... {len(lines) - limit} more lines"] if len(lines) > limit else [])


def changes(run_dir: Path, root: Path = ROOT) -> dict:
    from scripts import automation_index, testomat
    run_dir = Path(run_dir).resolve()
    plan = read_json(run_dir / "plan.json")
    if plan["status"] != "accepted":
        raise HarnessError("The change list needs an accepted plan")
    id_map = testomat.id_map(root)
    index = automation_index.load(root, missing_ok=True).get("entries") or {}
    items, delta = [], []
    retiring = {r["id"]: r for r in plan.get("retire") or []}
    run_file = run_dir / "run.json"
    run_platforms = read_json(run_file).get("platforms") or [] if run_file.is_file() else []
    for case in plan["cases"]:
        if case["id"] in retiring:
            raise HarnessError(f"{case['id']} is both a planned case and retired; keep it in one list")
        case = _with_automation(case, index.get(case["id"]))
        project = Path(root) / "testcases" / testcase_files.slug(case["suite"]) / f"{case['id']}.test.md"
        current = project.read_text(encoding="utf-8") if project.is_file() else None
        if current is not None:
            case = _project_platforms(case, current, run_platforms)
        draft_path, draft = _draft(run_dir, case)
        if current is None:
            kind = "new"
        elif _comparable(current) != _comparable(draft):
            kind = "update"
        else:
            continue
        item = {"id": case["id"], "kind": kind, "suite": case["suite"], "title": case["title"],
                "draft": draft_path.relative_to(run_dir).as_posix(), "testomat_id": _testomat_id(id_map, case["id"]),
                "tags": sorted(_tags(draft)), "automation": case.get("automation") or "none"}
        if kind == "update":
            item["diff"] = _diff(_comparable(current), _comparable(draft))
            if case.get("automation") in {"full", "partial"}:
                item["automation_followup"] = case.get("automation_ref") or "the case's flow"
        items.append(item)
        before, after = _tags(current or ""), _tags(draft)
        if "regression" in after - before:
            delta.append({"id": case["id"], "change": "added", "title": case["title"]})
        elif "regression" in before - after:
            delta.append({"id": case["id"], "change": "removed", "title": case["title"]})
    project_cases = testcase_files.load_all(root) if retiring else {}
    for case_id, entry in retiring.items():
        found = project_cases.get(case_id)
        if found is None and case_id not in id_map:
            raise HarnessError(f"{case_id} is retired in the plan but is not a case of the project (testcases/, id-map.json)")
        current = Path(found["path"]).read_text(encoding="utf-8") if found and found.get("path") else ""
        flows = retire_flows(root, case_id, set(retiring), index)
        item = {"id": case_id, "kind": "retire", "suite": (found or {}).get("suite") or "-", "title": (found or {}).get("title") or "-",
                "testomat_id": _testomat_id(id_map, case_id), "tags": sorted(_tags(current)), "reason": entry["reason"],
                "replaced_by": entry.get("replaced_by") or [], "automation": (index.get(case_id) or {}).get("status") or "none",
                "flows": flows}
        items.append(item)
        if "regression" in _tags(current):
            delta.append({"id": case_id, "change": "removed", "title": item["title"]})
    from scripts import automation_candidates  # rule of three, regression, stability and exclusions (build step 6)
    candidates = automation_candidates.refresh(run_dir, root)["candidates"]
    api_tests = sorted(p.relative_to(run_dir).as_posix() for p in (run_dir / "automation/api").glob("test_*.py")) \
        if (run_dir / "automation/api").is_dir() else []
    requirement_changes = [n for n in ("requirements-changes-applied.md", "requirements-changes.md") if (run_dir / n).is_file()]
    web_tests = web_tests_of(run_dir)
    data = {"schema_version": 1, "run_id": plan["run_id"], "issue": plan.get("issue"), "generated_at": iso(), "items": items,
            "regression_delta": delta, "api_tests": api_tests, "web_tests": web_tests, "requirement_changes": requirement_changes,
            "no_changes_reason": None if items else "every planned case equals the project's version"}
    write_json_atomic(run_dir / CHANGES_JSON, data)
    write_text_atomic(run_dir / CHANGES_MD, render_changes(data, candidates))
    write_text_atomic(run_dir / DELTA_MD, render_delta(delta))
    return {"items": len(items), "new": sum(i["kind"] == "new" for i in items), "update": sum(i["kind"] == "update" for i in items),
            "retire": sum(i["kind"] == "retire" for i in items), "regression_delta": len(delta), "candidates": len(candidates),
            "carried_decisions": sum(1 for c in candidates if c.get("carried_from"))}


def web_tests_of(run_dir: Path) -> list[dict]:
    """Playwright tests the run generated (build step 7): a `generate` test moves into automation/playwright/ after gate 17
    and the tester's acceptance (`python3 qa.py web promote`); an `explore` test (`// qa-explore:`) stays in the run."""
    import re
    folder = Path(run_dir) / "automation/playwright/tests"
    found = []
    for path in sorted(folder.glob("**/*.spec.ts")) if folder.is_dir() else []:
        if path.name == "seed.spec.ts":
            continue
        text = path.read_text(encoding="utf-8")
        cases = re.findall(r"^\s*//\s*qa-case:\s*(L-[0-9a-f]{6,12})\b", text, re.M)
        gate_file = Path(run_dir) / f"automation-gate-{cases[0]}.json" if cases else None
        gate = read_json(gate_file).get("passed") if gate_file and gate_file.is_file() else None
        found.append({"test": path.relative_to(run_dir).as_posix(), "cases": cases,
                      "kind": "explore" if re.search(r"^\s*//\s*qa-(explore|charter):", text, re.M) else "generate",
                      "gate_17": gate})
    return found


def _testomat_id(id_map: dict, case_id: str) -> str | None:
    value = id_map.get(case_id)
    return value.get("id") if isinstance(value, dict) else value


def retire_flows(root: Path, case_id: str, retired: set[str], index: dict | None = None) -> list[dict]:
    """Automation flows that cover a retired case: each loses the case's `# qa-case:` line, and a flow left without
    a case of the project is removed (0.5.9: a prefix flow that served only a retired case was removed by hand)."""
    from scripts import automation_index
    index = index if index is not None else (automation_index.load(root, missing_ok=True).get("entries") or {})
    paths = sorted({e["path"] for cid, e in index.items() if cid == case_id and e.get("path")})
    flows = []
    for path in paths:
        others = sorted(cid for cid, e in index.items() if e.get("path") == path and cid not in retired)
        flows.append({"path": path, "action": "remove the case line" if others else "remove the flow",
                      "other_cases": others})
    return flows


def earlier_decisions(root: Path, run_dir: Path) -> dict[str, dict]:
    """The tester's latest decision on each automation candidate in the project's other runs, with its run."""
    from scripts import profile as profile_mod, run_folder
    latest: dict[str, dict] = {}
    try:
        base = run_folder.artifact_root(root, profile_mod.load(root))
    except (HarnessError, KeyError):
        base = Path(run_dir).resolve().parents[1]
    for path in sorted(Path(base).glob("*/*/" + CANDIDATES)):
        if path.parent.resolve() == Path(run_dir).resolve():
            continue
        try:
            candidates = read_json(path).get("candidates") or []
        except (HarnessError, ValueError, OSError):
            continue
        for candidate in candidates:
            if candidate.get("decision") not in DECISIONS or not candidate.get("decided_at"):
                continue
            seen = latest.get(candidate["id"])
            if seen is None or candidate["decided_at"] > seen["decided_at"]:
                latest[candidate["id"]] = dict(candidate, carried_from=candidate.get("carried_from") or path.parent.name)
    return latest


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
        retired = [i for i in data["items"] if i["kind"] == "retire"]
        if retired:
            lines += ["## Retired cases", "",
                      "Deleted in testomat.io only after the tester names their IDs (consent testomatio-delete), then "
                      "removed from `testcases/`, `id-map.json` (kept in `testcases/retired.json`) and the automation index.", ""]
            for item in retired:
                lines.append(f"- {item['id']} ({item.get('testomat_id') or 'not in testomat.io'}): {item['reason']}"
                             + (f"; replaced by {', '.join(item['replaced_by'])}" if item.get("replaced_by") else ""))
                lines += [f"  - automation: {f['action']} `{f['path']}`" + (f" (still covers {', '.join(f['other_cases'])})"
                                                                            if f["other_cases"] else "") for f in item["flows"]]
            lines.append("")
        for item in data["items"]:
            if item.get("diff"):
                lines += [f"## {item['id']} diff", "", "```diff", *item["diff"], "```", ""]
            if item.get("automation_followup"):
                lines += [f"- {item['id']}: automation to update after the change: `{item['automation_followup']}`", ""]
    lines += ["## Automation candidates", ""]
    lines += [f"- {c['id']}: {c['reason']} (decision: {c.get('decision') or 'pending'}"
              + (f", carried from run {c['carried_from']}" if c.get("carried_from") else "") + ")" for c in candidates] or ["- None."]
    lines += ["", "## API tests to move into the project", ""]
    lines += [f"- `{p}`" for p in data["api_tests"]] or ["- None."]
    lines += ["", "## Playwright tests to move into the project", ""]
    lines += [f"- `{w['test']}` ({', '.join(w['cases']) or 'no qa-case line'}): "
              + ("run-only evidence of an exploration, stays in the run" if w["kind"] == "explore" else
                 "gate 17 " + {True: "passed: python3 qa.py web promote after acceptance", False: "failed",
                               None: "not run yet"}[w["gate_17"]])
              for w in data.get("web_tests") or []] or ["- None."]
    lines += ["", "## Requirement changes of this run", ""]
    lines += [f"- `{p}`" for p in data["requirement_changes"]] or ["- None."]
    return "\n".join(lines) + "\n"


def render_delta(delta: list[dict]) -> str:
    lines = ["# Regression delta", ""]
    lines += [f"- {d['change']}: {d['id']} {d['title']}" for d in delta] or ["No change to the regression set."]
    return "\n".join(lines) + "\n"


def decide(run_dir: Path, case_id: str, decision: str, by: str) -> dict:
    from scripts import automation_candidates
    return automation_candidates.decide(run_dir, case_id, decision, by)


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
    if (run_dir / CHANGES_JSON).is_file():
        retired = read_json(run_dir / RETIRED) if (run_dir / RETIRED).is_file() else {"cases": {}}
        for item in read_json(run_dir / CHANGES_JSON)["items"]:
            if item["kind"] == "retire" and (retired["cases"].get(item["id"]) or {}).get("status") != "retired":
                problems.append(f"{item['id']}: retired in the plan but not deleted: python3 qa.py testomat retire <run> "
                                "after the tester names its ID, or take it out of the plan's retire list")
    return problems
