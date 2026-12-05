"""Build step 6: suites (suite.py), change impact (impact.py), the regression plan, the release readiness report, the
JUnit import into testomat.io, recording frames as evidence of a brief message, and the drive's automation stops."""
import json
import subprocess
from pathlib import Path

import pytest

from conftest import set_profile, write_flows, write_json
from scripts import (automation_index, execution_ledger as ledger, exec_drive, frames, impact, regression_plan,
                     release_readiness, state, suite, testcase_files, testomat, testomat_junit)
from scripts.common import HarnessError


def done(stdout="", code=0, stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def maestro(results):
    """A Maestro double: results is a list of booleans consumed per call."""
    def run(argv, **kwargs):
        out = Path(argv[argv.index("--output") + 1])
        out.parent.mkdir(parents=True, exist_ok=True)
        passed = results.pop(0) if results else True
        out.write_text(f'<testsuites><testsuite tests="1" failures="{0 if passed else 1}" errors="0"><testcase name="toggles">'
                       + ("" if passed else '<failure message="Assertion is false"/>') + "</testcase></testsuite></testsuites>")
        return done("", 0 if passed else 1)
    return run


def project_cases(root):
    for case_id, labels, priority in (("L-aaaa01", ["regression"], "P1"), ("L-aaaa03", ["regression"], "P0"),
                                      ("L-aaaa05", [], "P2")):
        testcase_files.write_case(root, {"id": case_id, "suite": "settings", "title": f"Case {case_id}", "priority": priority,
                                         "labels": labels, "basis": "QAT-123-AC1", "platforms": ["android", "ios"],
                                         "steps": ["Open Settings"], "expected": "Settings shows the toggles"})


def test_nightly_runs_regression_flows_and_quarantine_apart(exec_run, deployed):
    flow = deployed / "automation/maestro/flows/settings/toggles.yaml"
    flow.write_text(flow.read_text().replace("appId: ${APP_ID}\n", "appId: ${APP_ID}\ntags:\n  - regression\n", 1))
    entries = automation_index.build(deployed)["entries"]
    assert entries["L-aaaa01"]["suites"] == ["nightly", "rc"] and entries["L-aaaa02"]["suites"] == []
    set_profile(deployed, platforms={"android": {"app_ids": {"staging": "com.example.app"}}})
    dry = suite.run(deployed, "nightly", "android", device="emulator-5554", dry_run=True)
    assert [i["case_id"] for i in dry["main"]] == ["L-aaaa01"] and "dry run" in suite.render(dry)
    summary = suite.run(deployed, "nightly", "android", device="emulator-5554", runner=maestro([False, True]))
    assert summary["verdict"] == "FAIL" and summary["counts"]["flaky"] == 1 and summary["ledger_rows"] == 1
    assert Path(summary["folder"], "summary.md").is_file() and "flaky" in suite.render(summary)
    for _ in range(2):
        suite.run(deployed, "nightly", "android", device="emulator-5554", runner=maestro([False, True]))
    assert automation_index.lookup(deployed, "L-aaaa01")["quarantine"]
    moved = suite.run(deployed, "nightly", "android", device="emulator-5554", run_dir=exec_run, runner=maestro([]))
    assert moved["verdict"] == "NOT_RUN" and moved["counts"]["quarantine_runs"] == 1
    assert json.loads((exec_run / "suite-runs.json").read_text())["suites"] == [moved["folder"]]
    for _ in range(2):
        last = suite.run(deployed, "nightly", "android", device="emulator-5554", runner=maestro([]))
    assert last["quarantine_changes"][0]["quarantine"] is False and not automation_index.lookup(deployed, "L-aaaa01")["quarantine"]
    again = suite.run(deployed, "nightly", "android", device="emulator-5554", runner=maestro([]))
    assert again["verdict"] == "PASS" and testomat_junit.files_from_suite(Path(again["folder"]))[1]
    with pytest.raises(HarnessError, match="--device"):
        suite.run(deployed, "nightly", "android", runner=maestro([]))
    with pytest.raises(HarnessError, match="Suites"):
        suite.select(deployed, "weekly", "android")


def _app_repo(tmp_path, monkeypatch):
    from scripts import build_sim
    repo = tmp_path / "app"
    (repo / "lib/settings").mkdir(parents=True)
    (repo / "lib/shared").mkdir(parents=True)
    git = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q", "-b", "main")
    (repo / "lib/shared/theme.dart").write_text("class Theme {}\n")
    (repo / "lib/settings/view.dart").write_text("import 'package:app/shared/theme.dart';\nclass View {}\n")
    (repo / "pubspec.yaml").write_text("name: app\n")
    (repo / "openapi.yaml").write_text("openapi: 3.0.0\npaths:\n  /v1/settings:\n    get:\n      summary: a\n")
    git("add", "-A")
    git("-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    (repo / "lib/shared/theme.dart").write_text("class Theme { int v = 2; }\n")
    (repo / "openapi.yaml").write_text("openapi: 3.0.0\npaths:\n  /v1/settings:\n    get:\n      summary: b\n  /v1/orders/{id}:\n    get: {}\n")
    (repo / "README.md").write_text("x\n")
    git("add", "-A")
    git("-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "change")
    monkeypatch.setattr(build_sim, "app_repo", lambda root: repo)
    return repo, base


def test_impact_maps_areas_shared_components_and_contracts(exec_run, deployed, tmp_path, monkeypatch):
    repo, base = _app_repo(tmp_path, monkeypatch)
    write_json(deployed / "config/areas.json", {"schema_version": 1, "areas": {
        "settings": {"suite": "settings", "paths": ["lib/settings/"]}, "theme": {"suite": "theme", "paths": ["lib/shared/"]}}})
    project_cases(deployed)
    (deployed / "testcases/settings/L-aaaa05.test.md").write_text(
        (deployed / "testcases/settings/L-aaaa05.test.md").read_text() + "\nState check: GET /v1/orders/123\n")
    graph = {"files": {"lib/settings/view.dart": {"imports": ["lib/shared/theme.dart"]}, "lib/shared/theme.dart": {"imports": []}}}
    from scripts import code_deps
    monkeypatch.setattr(code_deps, "scan", lambda repo: {"files": {"lib/settings/view.dart": ["lib/shared/theme.dart"],
                                                                   "lib/shared/theme.dart": []}, "edges": {}})
    monkeypatch.setattr(code_deps, "impact", lambda g, comps, rules=None: {"components": [
        {"component": "lib/shared/theme.dart", "transitive_dependents": ["lib/settings/view.dart"]}]})
    result = impact.analyze(deployed, exec_run, base=base)
    names = {a["area"]: a for a in result["areas"]}
    assert names["settings"]["through_shared"][0]["component"] == "lib/shared/theme.dart" and names["theme"]["direct"]
    assert {c["path"]: c["change"] for c in result["contracts"]} == {"/v1/orders/{id}": "added", "/v1/settings": "changed"}
    assert next(c for c in result["contracts"] if c["path"] == "/v1/orders/{id}")["cases"] == ["L-aaaa05"]
    subset = {c["id"]: c["reason"] for c in result["regression_subset"]}
    assert set(subset) == {"L-aaaa01", "L-aaaa03", "L-aaaa05"} and "shared component" in subset["L-aaaa01"]
    assert "README.md" in result["unmapped"] and (exec_run / "impact.md").is_file()
    assert "## Changed API contracts" in impact.render(result)
    with pytest.raises(HarnessError, match="--base"):
        impact.analyze(deployed, None)
    assert graph


def test_a_regression_plan_explains_the_tickets_acs_it_leaves_out(deployed):
    """First project, 2026-12-05: `regression plan --only` left the ticket's other ACs without a case or a reason, so
    validate testcases refused the plan (gate 14) until uncovered_ac was written by hand."""
    from scripts import run_folder, validate_testcases
    (deployed / "requirements").mkdir(exist_ok=True)
    write_json(deployed / "requirements/QAT-210.json", {"schema_version": 1, "source_key": "QAT-210", "source_type": "jira",
                                                        "requirements": [{"id": f"QAT-210-AC{n}", "status": "accepted"}
                                                                         for n in (1, 2, 3)]})
    for case_id, basis in (("L-bbbb01", "QAT-210-AC1"), ("L-bbbb02", "QAT-210-AC2")):
        testcase_files.write_case(deployed, {"id": case_id, "suite": "settings", "title": f"Case {case_id}", "priority": "P1",
                                             "labels": ["regression"], "basis": basis, "platforms": ["android"],
                                             "steps": ["Open Settings"], "expected": "Settings shows the toggles"})
    run = run_folder.create_run(deployed, "QAT-210", "regression", platforms=["android"])
    proposal = regression_plan.propose(run, deployed, only=["L-bbbb01"])
    state.merge_proposal(run, run / proposal["proposal"], deployed)
    plan = state.load(run, "plan.json", deployed)
    assert [u["id"] for u in plan.get("uncovered_ac", [])] == ["QAT-210-AC2", "QAT-210-AC3"]
    assert not [e for e in validate_testcases.validate(run, deployed)["errors"] if "gate 14" in e]


def test_regression_plan_and_release_readiness(deployed, tmp_path):
    from scripts import run_folder
    project_cases(deployed)
    write_flows(deployed)
    flow = deployed / "automation/maestro/flows/settings/toggles.yaml"
    flow.write_text(flow.read_text().replace("appId: ${APP_ID}\n", "appId: ${APP_ID}\ntags:\n  - regression\n", 1)
                    .replace("# qa-automation: full\n", "# qa-automation: full\n# qa-platforms: android\n"))
    automation_index.build(deployed)
    run = run_folder.create_run(deployed, "QAT-200", "regression", platforms=["android"])
    proposal = regression_plan.propose(run, deployed)
    assert proposal["automated"] == 1 and proposal["checklist"] == 1
    scope = json.loads((run / "regression-scope.json").read_text())
    assert scope["automated"][0]["id"] == "L-aaaa01" and scope["checklist"][0]["id"] == "L-aaaa03"
    state.merge_proposal(run, run / proposal["proposal"], deployed)
    assert state.load(run, "plan.json", deployed)["cases"][0]["technique"] == "regression checklist"
    with pytest.raises(HarnessError, match="impact.json"):
        regression_plan.propose(run, deployed, use_impact=True)
    write_json(run / "impact.json", {"base": "a" * 40, "head": "b" * 40, "areas": [{"area": "settings"}],
                                     "regression_subset": [{"id": "L-aaaa03", "reason": "area settings changed"}]})
    assert regression_plan.propose(run, deployed, use_impact=True, include=["L-aaaa05"])["checklist"] == 2
    assert regression_plan.propose(run, deployed, only=["L-aaaa03"])["automated"] == 0
    with pytest.raises(HarnessError, match="Not in the regression set"):
        regression_plan.propose(run, deployed, only=["L-aaaa05"])
    task = run_folder.create_run(deployed, "QAT-201", platforms=["android"])
    with pytest.raises(HarnessError, match="mode regression"):
        regression_plan.propose(task, deployed)
    set_profile(deployed, critical_paths=[{"path": "Settings", "failure_impact": "x", "weight": "high", "areas": ["settings"]}])
    write_json(deployed / "config/areas.json", {"schema_version": 1, "areas": {"settings": {"suite": "settings", "paths": []}}})
    summary = {"suite": "rc", "platform": "android", "build": "1.0 (1)", "results": [
        {"case_id": "L-aaaa01", "group": "main", "status": "PASS", "flaky": False, "junit": "junit/x.xml"}]}
    folder = tmp_path / "suite"
    folder.mkdir()
    write_json(folder / "summary.json", summary)
    write_json(run / "suite-runs.json", {"suites": [str(folder)]})
    report = release_readiness.build(run, deployed)
    text = (run / "release-readiness.md").read_text()
    assert report["critical_paths"] == 1 and "| Settings | high | INCOMPLETE |" in text and "L-aaaa01 android PASS" in text
    assert "<table>" in (run / "release-readiness.html").read_text() and "decision belongs to the tester" in text

    class Print:
        text, cost_usd = "Two cases ran.", 0.01
    built = release_readiness.build(run, deployed, summary=True, runner=None) if False else None
    from scripts import claude_print
    original = claude_print.run
    claude_print.run = lambda *a, **k: Print()
    try:
        assert release_readiness.build(run, deployed, summary=True)["summary_cost_usd"] == 0.01
    finally:
        claude_print.run = original
    assert "## Business summary" in (run / "release-readiness.md").read_text() and built is None


def test_junit_import_tags_reports_and_needs_a_regression_run_and_consent(deployed, tmp_path, monkeypatch):
    from scripts import run_folder
    run = run_folder.create_run(deployed, "QAT-300", "regression", platforms=["android"])
    (deployed / "testcases").mkdir(exist_ok=True)
    write_json(deployed / "testcases/id-map.json", {"L-aaaa01": "@T1ad0f469"})
    report = run / "junit" / "L-aaaa01-1.xml"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text('<testsuites><testsuite tests="1"><testcase name="toggles"/></testsuite></testsuites>')
    with pytest.raises(HarnessError, match="testomatio-junit"):
        testomat_junit.send(run, [report], deployed)
    state.add_consent(run, "testomatio-junit", "rc suite", "Tester", root=deployed)
    monkeypatch.setattr(testomat, "credentials", lambda data, runner=None, target="project": ("proj", "tstmt_secret"))
    seen = {}

    def reporter(argv, **kwargs):
        seen.update(argv=argv, env=kwargs["env"])
        return done("Report created: https://app.testomat.io/projects/proj/runs/abcd1234 token tstmt_secret")

    class FakeMcp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def call(self, name, args):
            return {"is_error": False, "data": {"data": {"attributes": {"status": "passed", "tests": 1}}}}
    outcome = testomat_junit.send(run, [report], deployed, case_of={report: "L-aaaa01"}, runner=reporter, mcp_factory=FakeMcp)
    assert outcome["verified"] and outcome["testomat_run"] == "abcd1234" and seen["env"]["TESTOMATIO_TITLE"].startswith("Regression")
    tagged = (run / "junit-testomat" / "001-L-aaaa01-1.xml").read_text()
    assert "@T1ad0f469" in tagged and 'name="ID"' in tagged and "tstmt_secret" not in json.dumps(outcome)
    writes = state.load(run, "run.json", deployed)["external_writes"]
    assert writes[-1]["status"] == "verified" and writes[-1]["action"] == "junit-import"
    failed = testomat_junit.send(run, [report], deployed, case_of={report: "L-aaaa01"}, runner=lambda a, **k: done("boom", 1),
                                 mcp_factory=FakeMcp)
    assert not failed["verified"]
    with pytest.raises(HarnessError, match="testomat.io ID"):
        testomat_junit.send(run, [report], deployed, case_of={report: "L-ffff01"}, runner=reporter)
    task = run_folder.create_run(deployed, "QAT-301", platforms=["android"])
    with pytest.raises(HarnessError, match="regression run"):
        testomat_junit.send(task, [report], deployed)


def test_junit_import_reads_the_run_id_of_reporter_2_25_report_lines(deployed, monkeypatch):
    from scripts import run_folder
    run = run_folder.create_run(deployed, "QAT-302", "regression", platforms=["android"])
    (deployed / "testcases").mkdir(exist_ok=True)
    write_json(deployed / "testcases/id-map.json", {"L-aaaa01": "@T1ad0f469"})
    report = run / "junit" / "L-aaaa01-1.xml"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text('<testsuites><testsuite tests="1"><testcase name="toggles"/></testsuite></testsuites>')
    state.add_consent(run, "testomatio-junit", "rc suite", "Tester", root=deployed)
    monkeypatch.setattr(testomat, "credentials", lambda data, runner=None, target="project": ("proj", "tstmt_secret"))
    output = ("[TESTOMATIO] 📊 Report created. Report ID: 717c2362\n"
              "[TESTOMATIO] ✅ Successfully uploaded 1 tests\n"
              "[TESTOMATIO] 📊 Report URL: https://app.testomat.io/projects/proj/report/717c2362\n")
    asked = {}

    class FakeMcp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def call(self, name, args):
            asked.update(args)
            return {"is_error": False, "data": {"data": {"attributes": {"status": "passed", "tests": 1}}}}
    outcome = testomat_junit.send(run, [report], deployed, case_of={report: "L-aaaa01"},
                                  runner=lambda argv, **k: done(output), mcp_factory=FakeMcp)
    assert outcome["testomat_run"] == "717c2362" and outcome["verified"] and asked["run_id"] == "717c2362"
    assert state.load(run, "run.json", deployed)["external_writes"][-1]["status"] == "verified"


def test_frames_of_a_recording_count_as_evidence_of_a_brief_message(tmp_path):
    run = tmp_path / "run"
    (run / "recordings").mkdir(parents=True)
    recording = run / "recordings" / "L-aaaa01-r-android-recording.mp4"
    recording.write_bytes(b"mp4")

    def ffmpeg(argv, **kwargs):
        pattern = argv[-1]
        for n in (1, 2):
            Path(pattern % n).write_bytes(b"jpg")
        return done("")
    ocr = lambda paths: {paths[0]: {"lines": [{"text": "Settings"}]},
                         paths[1]: {"lines": [{"text": "Couldn't update your notification settings."}]}}
    result = frames.extract(run, "L-aaaa01", "android", "recordings/L-aaaa01-r-android-recording.mp4", 4.0, ffmpeg, ocr)
    assert result["frames"] == 2 and result["with_text"] == 2
    data = json.loads((run / result["ocr"]).read_text())
    assert frames.texts_in(data)["Couldn't update your notification settings."] == 0.25
    with pytest.raises(HarnessError, match="not a recording"):
        frames.extract(run, "L-aaaa01", "android", "recordings/none.mp4", runner=ffmpeg, ocr=ocr)
    from scripts import validate_evidence
    notes = []
    seen = validate_evidence._frame_texts(run, [run / result["ocr"]], None, notes)
    assert "Settings" in seen and notes == []


def test_drive_stops_for_candidates_automation_results_and_a_large_context(exec_run, deployed, monkeypatch):
    from scripts import automation_candidates, herdr_ctl
    monkeypatch.setattr(exec_drive, "superagent_context", lambda run_dir, root: 250_000)
    out = exec_drive._stop(exec_run, deployed, "queue_empty", [])
    assert "250k tokens" in out["fresh_session"]
    plan = state.load(exec_run, "plan.json", deployed)
    plan["cases"][2]["automation_candidate"] = True
    state.save(exec_run, "plan.json", plan, deployed)
    assert automation_candidates.pending(exec_run, deployed)[0]["id"] == "L-aaaa03"
    run = state.load(exec_run, "run.json", deployed)
    state.set_batches(exec_run, run.get("batches", []) + [{"id": "ios-b9", "platform": "ios", "number": 9, "executor": "exec-auto",
                                                           "cases": ["L-aaaa03"], "status": "running", "order": "orders/a.md",
                                                           "result": "results/exec-auto-ios-b9.json"}], deployed)
    monkeypatch.setattr(herdr_ctl, "wait_any", lambda *a, **k: {"event": "done", "role": "exec-auto",
                                                                "result": "results/exec-auto-ios-b9.json"})
    monkeypatch.setattr(exec_drive, "_dispatch", lambda *a, **k: None)
    from scripts import exec_queue, usage_report
    monkeypatch.setattr(usage_report, "budget_check", lambda run_dir, root: ({}, []))
    monkeypatch.setattr(exec_queue, "next_group", lambda run: [{"id": "android-b1", "executor": "exec-android", "platform": "android"}])
    outcome = exec_drive.drive(exec_run, deployed, herdr=object(), minutes=1, passive=lambda *a: None)
    assert outcome["stop"] == "automation_result" and outcome["result"] == "results/exec-auto-ios-b9.json"
    assert exec_drive.superagent_context(exec_run, deployed) is None or isinstance(exec_drive.superagent_context(exec_run, deployed), int)


def test_superagent_context_reads_the_newest_status_line_of_a_non_pane_session(exec_run, deployed):
    from scripts.common import iso
    folder = deployed / ".cache/context"
    folder.mkdir(parents=True, exist_ok=True)
    write_json(folder / "pane-1.json", {"context_tokens": 99_000, "updated_at": iso()})
    write_json(folder / "main.json", {"context_tokens": 210_000, "updated_at": iso()})
    (exec_run / "pane-sessions.jsonl").write_text(json.dumps({"role": "exec-android", "session_id": "pane-1"}) + "\n")
    assert exec_drive.superagent_context(exec_run, deployed) == 210_000
    assert ledger.read(deployed) == []
