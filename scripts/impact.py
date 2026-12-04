"""impact.py: change impact between the last tested build and the build now (brief section 12, analysis of changes).

Without a model:

1. Commits: `--base` (default: the newest commit under test of another run of the project, i.e. the last tested build)
   to `--head` (default: this run's commit under test, else the application repository's HEAD); changed files from
   `git diff --name-only`.
2. Areas: each changed file maps to the areas whose `paths` in `config/areas.json` contain it (the code map's modules).
   Files no area covers are listed as "no mapping", and so are their cases' areas when the import graph names them.
3. Shared components: the import graph of the application (`code_deps.py`) gives every file that depends on a changed
   file; the areas of those dependents are impacted through the shared component (reason names it).
4. API contracts: OpenAPI files (JSON, or YAML with `openapi:`) and `payloads/contracts/` changed between the commits:
   added, removed and changed paths, with the API tests, Postman requests and cases that name each path.
5. Cases and defects: the project's cases of every impacted area (from the area's suite), their automation, and the
   open defects of the area from the database (`defects_by_area` by enriched area).

The proposal: a smoke set (P0 cases of directly changed areas) and a regression subset (cases tagged regression in every
impacted area), each case with its reason. `impact.json` and `impact.md` go to the run folder; the superagent shows them
at the start of a task and before a regression, the tester decides what runs.

Usage: python3 qa.py impact [<run>] [--base <rev>] [--head <rev>]
"""
from __future__ import annotations

import contextlib
import json
import re
import sqlite3
import subprocess
from pathlib import Path

from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic, write_text_atomic

OPENAPI_NAME = re.compile(r"(openapi|swagger)[^/]*\.(ya?ml|json)$", re.I)


def _git(repo: Path, *args, runner=subprocess.run, check: bool = True) -> str:
    proc = runner(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=120)
    if check and proc.returncode != 0:
        raise HarnessError(f"git {' '.join(args[:2])} failed: {(proc.stderr or proc.stdout).strip()[:300]}")
    return proc.stdout or ""


def areas(root: Path) -> dict[str, dict]:
    path = Path(root) / "config/areas.json"
    if not path.is_file():
        return {}
    data = read_json(path).get("areas") or {}
    if isinstance(data, list):
        data = {a.get("id"): a for a in data if a.get("id")}
    return {name: area for name, area in data.items() if isinstance(area, dict)}


def area_of(path: str, area_map: dict[str, dict]) -> list[str]:
    return sorted(name for name, area in area_map.items()
                  if any(path == p.rstrip("/") or path.startswith(p if p.endswith("/") else p + "/") or path == p
                         for p in area.get("paths") or []))


def last_tested_commit(root: Path, run_dir: Path | None, head: str) -> str | None:
    from scripts import profile as profile_mod, run_folder
    try:
        base = run_folder.artifact_root(root, profile_mod.load(root))
    except (HarnessError, KeyError, OSError, ValueError):
        return None
    found = []
    for path in Path(base).glob("task-*/*/build-provenance.json"):
        if run_dir is not None and path.parent.resolve() == Path(run_dir).resolve():
            continue
        for entry in (read_json(path).get("platforms") or {}).values():
            if entry.get("commit") and not str(entry["commit"]).startswith(head[:12]):
                found.append((path.parent.name, entry["commit"]))
    return max(found)[1] if found else None


def _openapi_paths(text: str, name: str) -> dict[str, str]:
    """Path -> its definition text (JSON, or YAML lines under `paths:`), enough to see added, removed and changed."""
    if not text:
        return {}
    if name.endswith(".json"):
        try:
            data = json.loads(text)
        except ValueError:
            return {}
        return {p: json.dumps(v, sort_keys=True) for p, v in (data.get("paths") or {}).items()}
    out, current, block, in_paths = {}, None, [], False
    for line in text.splitlines():
        if re.match(r"^paths:\s*$", line):
            in_paths = True
            continue
        if in_paths and re.match(r"^\S", line):
            in_paths = False
        if not in_paths:
            continue
        match = re.match(r"^  (['\"]?/[^:'\"]*['\"]?):\s*$", line)
        if match:
            if current:
                out[current] = "\n".join(block)
            current, block = match.group(1).strip("'\""), []
        elif current:
            block.append(line)
    if current:
        out[current] = "\n".join(block)
    return out


def contract_changes(repo: Path, base: str, head: str, changed: list[str], root: Path, runner=subprocess.run) -> list[dict]:
    items = []
    for name in changed:
        if not OPENAPI_NAME.search(name):
            continue
        old = _git(repo, "show", f"{base}:{name}", runner=runner, check=False)
        new = _git(repo, "show", f"{head}:{name}", runner=runner, check=False)
        if new and "openapi" not in new[:2000].lower() and "swagger" not in new[:2000].lower():
            continue
        before, after = _openapi_paths(old, name), _openapi_paths(new, name)
        for path in sorted(set(before) | set(after)):
            change = "added" if path not in before else "removed" if path not in after else (
                "changed" if before[path] != after[path] else None)
            if change:
                items.append({"file": name, "path": path, "change": change, **_users_of(root, path)})
    return items


def _users_of(root: Path, api_path: str) -> dict:
    """API tests, Postman requests and cases that name an endpoint path (placeholders like {id} match any segment)."""
    pattern = re.compile(r"[^/\s\"']+".join(re.escape(part) for part in re.split(r"\{[^}]+\}", api_path)))
    found = {"api_tests": [], "postman": [], "cases": []}
    for key, folder, glob in (("api_tests", "automation/api", "*.py"), ("postman", "postman", "*.json"),
                              ("cases", "testcases", "*.test.md")):
        base = Path(root) / folder
        for path in sorted(base.rglob(glob)) if base.is_dir() else []:
            if pattern.search(path.read_text(encoding="utf-8", errors="replace")):
                found[key].append(path.stem.removesuffix(".test") if key == "cases" else path.relative_to(root).as_posix())
    return found


def _open_defects(root: Path, names: list[str]) -> dict[str, int]:
    from scripts import profile as profile_mod, qa_db
    path = qa_db.db_path(root)
    if not names or not path.is_file():
        return {}
    try:
        types = list(profile_mod.load(root).get("enrich_issue_types") or ["Bug"])
    except (HarnessError, OSError, ValueError):
        types = ["Bug"]
    with contextlib.closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as conn:
        rows = conn.execute(
            f"SELECT e.area, COUNT(*) FROM enrichment e JOIN jira_issues j ON j.key = e.key WHERE j.issue_type IN "
            f"({','.join('?' * len(types))}) AND LOWER(COALESCE(j.status_category, '')) != 'done' AND e.area IN "
            f"({','.join('?' * len(names))}) GROUP BY e.area", types + list(names)).fetchall()
    return {area: count for area, count in rows}


def analyze(root: Path = ROOT, run_dir: Path | None = None, base: str | None = None, head: str | None = None,
            runner=subprocess.run, graph: dict | None = None) -> dict:
    from scripts import automation_index, build_sim, code_deps, testcase_files
    root = Path(root)
    repo = build_sim.app_repo(root)
    if head is None and run_dir is not None and (Path(run_dir) / "build-provenance.json").is_file():
        head = next((e["commit"] for e in (read_json(Path(run_dir) / "build-provenance.json").get("platforms") or {}).values()
                     if e.get("commit")), None)
    head = _git(repo, "rev-parse", "--verify", f"{head or 'HEAD'}^{{commit}}", runner=runner).strip()
    base = base or last_tested_commit(root, run_dir, head)
    if not base:
        raise HarnessError("No earlier tested commit is known: give --base <rev> (the commit of the last tested build)")
    base = _git(repo, "rev-parse", "--verify", f"{base}^{{commit}}", runner=runner).strip()
    changed = [l for l in _git(repo, "diff", "--name-only", f"{base}..{head}", runner=runner).splitlines() if l.strip()]
    area_map = areas(root)
    direct: dict[str, list[str]] = {}
    unmapped = []
    for path in changed:
        names = area_of(path, area_map)
        if not names:
            unmapped.append(path)
        for name in names:
            direct.setdefault(name, []).append(path)
    shared: dict[str, list[dict]] = {}
    sources = [p for p in changed if Path(p).suffix in code_deps.LANGUAGES]
    if sources:
        graph = graph if graph is not None else code_deps.scan(repo)
        for item in code_deps.impact(graph, sources)["components"]:
            own = set(area_of(item["component"], area_map))
            dependents = {name for rel in item["transitive_dependents"] for name in area_of(rel, area_map)} - own
            for name in sorted(dependents):
                shared.setdefault(name, []).append({"component": item["component"], "dependents": len(item["transitive_dependents"])})
    contracts = contract_changes(repo, base, head, changed, root, runner)
    cases = testcase_files.load_all(root)
    index = automation_index.load(root, missing_ok=True).get("entries") or {}
    impacted = sorted(set(direct) | set(shared))
    suite_area = {(area.get("suite") or "").lower(): name for name, area in area_map.items()}
    by_area: dict[str, list[dict]] = {}
    for case_id, case in cases.items():
        name = suite_area.get((case.get("suite") or "").lower())
        if name in impacted:
            by_area.setdefault(name, []).append({"id": case_id, "title": case.get("title"), "priority": case.get("priority"),
                                                 "regression": "regression" in (case.get("labels") or []),
                                                 "automation": (index.get(case_id) or {}).get("status") or "none"})
    contract_cases = {c for item in contracts for c in item["cases"]}
    smoke, subset = [], []
    for name in impacted:
        why = (f"area {name} changed ({', '.join(direct[name][:3])}{'...' if len(direct[name]) > 3 else ''})" if name in direct
               else f"shared component {shared[name][0]['component']} changed and {name} depends on it")
        for case in by_area.get(name, []):
            if case["priority"] == "P0" and name in direct:
                smoke.append(dict(case, reason=why))
            if case["regression"] or case["id"] in contract_cases:
                subset.append(dict(case, reason=why if case["regression"] else "names a changed API path"))
    for case_id in sorted(contract_cases - {c["id"] for c in subset}):
        case = cases.get(case_id) or {}
        subset.append({"id": case_id, "title": case.get("title"), "priority": case.get("priority"), "regression": False,
                       "automation": (index.get(case_id) or {}).get("status") or "none", "reason": "names a changed API path"})
    defects = _open_defects(root, impacted)
    result = {"schema_version": 1, "generated_at": iso(), "base": base, "head": head, "changed_files": len(changed),
              "areas": [{"area": name, "direct": direct.get(name, []), "through_shared": shared.get(name, []),
                         "cases": len(by_area.get(name, [])), "open_defects": defects.get(name)} for name in impacted],
              "unmapped": unmapped, "contracts": contracts, "smoke": smoke, "regression_subset": subset,
              "limitations": (["the import graph is the application's working tree, not the head commit"] if sources else [])
              + (["no project database: open defects per area unknown"] if not defects and impacted else [])}
    if run_dir is not None:
        write_json_atomic(Path(run_dir) / "impact.json", result)
        write_text_atomic(Path(run_dir) / "impact.md", render(result))
    return result


def render(result: dict) -> str:
    lines = [f"# Change impact {result['base'][:12]}..{result['head'][:12]}", "",
             f"{result['changed_files']} changed files; {len(result['areas'])} impacted areas; {len(result['unmapped'])} files "
             "without a mapping. The tester decides what runs (rules 22 and 29).", "",
             "## Impacted areas", "", "| Area | Changed files | Through a shared component | Cases | Open defects |",
             "| --- | --- | --- | --- | --- |"]
    for area in result["areas"]:
        lines.append(f"| {area['area']} | {len(area['direct'])} | "
                     f"{', '.join(s['component'] for s in area['through_shared'][:2]) or '-'} | {area['cases']} | "
                     f"{area['open_defects'] if area['open_defects'] is not None else 'unknown'} |")
    if result["contracts"]:
        lines += ["", "## Changed API contracts", ""]
        lines += [f"- {c['change']} `{c['path']}` ({c['file']}): API tests {', '.join(c['api_tests']) or 'none'}; Postman "
                  f"{', '.join(c['postman']) or 'none'}; cases {', '.join(c['cases']) or 'none'}" for c in result["contracts"]]
    lines += ["", "## Proposed smoke", ""]
    lines += [f"- {c['id']} {c['title']} ({c['automation']}): {c['reason']}" for c in result["smoke"]] or ["- None."]
    lines += ["", "## Proposed regression subset", ""]
    lines += [f"- {c['id']} {c['title']} ({c['automation']}): {c['reason']}" for c in result["regression_subset"]] or ["- None."]
    if result["unmapped"]:
        lines += ["", "## No mapping", "", "Files no area of `config/areas.json` covers (their cases are not proposed):", ""]
        lines += [f"- `{p}`" for p in result["unmapped"][:30]]
    if result["limitations"]:
        lines += ["", "## Limitations", ""] + [f"- {l}" for l in result["limitations"]]
    return "\n".join(lines) + "\n"
