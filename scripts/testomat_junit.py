"""testomat_junit.py: automation results into testomat.io, only for regression runs (brief sections 9 and 10).

Results of tasks stay in the reports and the ledger; testomat.io gets runs with results only for regression (the
"Regression" plan's checklist and its automated part in one run). This wrapper:

1. refuses a run that is not in mode `regression` and a run without the tester's consent `testomatio-junit`;
2. copies the JUnit reports and writes the testomat.io ID of each case into its test case (`name` gets `@T<id>`, a
   `<property name="ID">` is added), from `automation/index.json` (flow -> cases) and `testcases/id-map.json`, so the
   results attach to the published cases instead of creating new tests; a flow whose cases have no testomat.io ID is
   left out and listed;
3. runs `@testomatio/reporter xml` with the project key in the child environment only (masked in the output), the run
   title from the run, artifacts off, and records the write in `run.json` `external_writes` before and after (rule 60);
4. reads the created run back through the MCP server (`runs get`) and records `verified` or `failed`.

Usage: python3 qa.py testomat junit <run> --suite <suite summary folder> | --junit <file> ... [--title "<title>"]
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

from scripts import automation_index, testomat
from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic

REPORTER = "@testomatio/reporter@2.26.0"
# Reporter 2.25.0 and 2.26.0 print "Report ID: <id>" and ".../report/<id>"; older ones printed ".../runs/<id>". The ID is the run's.
RUN_URL = re.compile(r"(?:/runs?/|/report/|Report ID:\s*)([0-9a-f]{8})\b")


def _flow_cases(root: Path) -> dict[str, list[str]]:
    flows: dict[str, list[str]] = {}
    for case, entry in (automation_index.load(root, missing_ok=True).get("entries") or {}).items():
        flows.setdefault(Path(entry["path"]).stem, []).append(case)
    return flows


def tag_reports(root: Path, run_dir: Path, files: list[Path], case_of: dict[Path, str] | None = None) -> dict:
    """Copies of the reports with the testomat.io ID of each case; returns the copies and the flows left out."""
    id_map = testomat.id_map(root)
    flows = _flow_cases(root)
    out_dir = Path(run_dir) / "junit-testomat"
    out_dir.mkdir(parents=True, exist_ok=True)
    tagged, missing = [], []
    for path in files:
        tree = ET.parse(path)
        changed = False
        for case in tree.getroot().iter("testcase"):
            ids = [case_of[path]] if case_of and path in case_of else \
                flows.get(Path(case.get("classname") or case.get("name") or "").stem) or \
                next((v for k, v in flows.items() if k in (case.get("name") or "") or k in str(path)), [])
            testomat_ids = [id_map.get(c) for c in ids if id_map.get(c)]
            if not testomat_ids:
                missing.append({"report": path.name, "test": case.get("name"), "cases": ids})
                continue
            test_id = testomat_ids[0] if testomat_ids[0].startswith("@T") else "@T" + testomat.api_id(testomat_ids[0])
            if test_id not in (case.get("name") or ""):
                case.set("name", f"{case.get('name')} {test_id}".strip())
            props = case.find("properties")
            if props is None:
                props = ET.SubElement(case, "properties")
            if not any(p.get("name") == "ID" for p in props.findall("property")):
                ET.SubElement(props, "property", {"name": "ID", "value": test_id})
            changed = True
        if changed:
            target = out_dir / f"{len(tagged) + 1:03d}-{path.name}"
            tree.write(target, encoding="utf-8", xml_declaration=True)
            tagged.append(target)
    return {"files": tagged, "left_out": missing}


def send(run_dir: Path, files: list[Path], root: Path = ROOT, title: str | None = None, case_of: dict[Path, str] | None = None,
         runner=subprocess.run, cred_runner=None, mcp_factory=None) -> dict:
    from scripts import profile as profile_mod, state
    run_dir, root = Path(run_dir).resolve(), Path(root)
    run = state.load(run_dir, "run.json", root)
    if run.get("mode") != "regression":
        raise HarnessError("Automation results go to testomat.io only from a regression run (brief section 10); a task's "
                           "results stay in its report and the ledger")
    if not state.has_consent(run, "testomatio-junit"):
        raise HarnessError("No consent testomatio-junit in run.json: ask the tester, then python3 qa.py state consent <run> "
                           "--action testomatio-junit --scope \"<suite>\" --by <tester> (rule 6, gate 20)")
    if not files:
        raise HarnessError("No JUnit reports to send")
    data = profile_mod.load(root)
    tagged = tag_reports(root, run_dir, [Path(f) for f in files], case_of)
    if not tagged["files"]:
        raise HarnessError("None of the reports names a case with a testomat.io ID; publish the cases first")
    title = title or f"Regression {run.get('issue') or run['run_id']} automation"
    key = f"{run['run_id']}:junit:{len(run.get('external_writes', []))}"
    state.external_write(run_dir, key, "testomatio", "junit-import", "project", root=root)
    project, token = testomat.credentials(data, cred_runner)
    env = dict(os.environ, TESTOMATIO=token, TESTOMATIO_TITLE=title, TESTOMATIO_DISABLE_ARTIFACTS="1")
    pattern = str(Path(tagged["files"][0]).parent / "*.xml")
    proc = runner(["npx", "-y", REPORTER, "xml", pattern], cwd=str(run_dir), env=env, capture_output=True, text=True,
                  timeout=600)
    mask = lambda s: (s or "").replace(token, "[REDACTED:token]")
    output = mask(proc.stdout) + mask(proc.stderr)
    match = RUN_URL.search(output)
    run_id = match.group(1) if match else None
    outcome = {"title": title, "reports": [p.name for p in tagged["files"]], "left_out": tagged["left_out"],
               "returncode": proc.returncode, "testomat_run": run_id, "project": project, "sent_at": iso()}
    if proc.returncode != 0 or not run_id:
        state.external_write(run_dir, key, status="failed", result=f"reporter exit {proc.returncode}, run id {run_id}", root=root)
        outcome.update(verified=False, output=output[-1500:])
    else:
        outcome.update(_read_back(data, run_id, mcp_factory))
        state.external_write(run_dir, key, status="verified" if outcome["verified"] else "done",
                             result=f"testomat.io run {run_id}", root=root)
    write_json_atomic(run_dir / "testomat-junit.json", outcome)
    return outcome


def _read_back(data: dict, run_id: str, mcp_factory=None) -> dict:
    factory = mcp_factory or (lambda: testomat.mcp(data, "read"))
    try:
        with factory() as client:
            answer = client.call("runs", {"command": "get", "run_id": run_id})
    except (HarnessError, OSError) as exc:
        return {"verified": False, "read_back": f"the run could not be read: {str(exc)[:200]}"}
    error = testomat.api_error(answer)
    if error:
        return {"verified": False, "read_back": error}
    body = answer.get("data") or {}
    body = body.get("data") or body
    attrs = body.get("attributes") if isinstance(body, dict) else None
    return {"verified": True, "read_back": json.dumps(attrs or body, ensure_ascii=False)[:600]}


def files_from_suite(folder: Path) -> tuple[list[Path], dict[Path, str]]:
    """The main group's last report per flow from a `qa.py suite` folder, with the case each report belongs to."""
    summary = read_json(Path(folder) / "summary.json")
    files, case_of = [], {}
    for item in summary["results"]:
        if item["group"] != "main":
            continue
        path = Path(folder) / item["junit"]
        files.append(path)
        case_of[path] = item["case_id"]
    return files, case_of
