"""Build step 5: the dispatch loop as a script, retest mode, maintenance, publication to testomat.io, defect links and
the Verifier's order. Herdr, the model and testomat.io are replaced by fakes."""
import json
from datetime import timedelta
from pathlib import Path

import pytest

import qa
from conftest import write_json
from exec_fakes import FakeDevice
from scripts import (defect_link, devices, evidence_names, exec_drive, exec_queue, herdr_ctl, maintenance, qa_db, report_cli,
                     retest, state, testomat, testomat_publish, usage_report, verify_order)
from scripts.common import HarnessError, iso, now_utc, read_json


@pytest.fixture
def queued(exec_run, deployed):
    devices.reserve(exec_run, "android", None, deployed, FakeDevice())
    exec_queue.build_queue(exec_run, deployed)
    return exec_run


class FakePanes:
    """herdr_ctl stand-ins: prompt marks the batch running; wait returns `done` with a result the test prepared."""

    def __init__(self, run_dir, root, statuses=None, events=None):
        self.run_dir, self.root, self.prompted, self.started, self.cleared = run_dir, root, [], [], []
        self.statuses = statuses or {}
        self.events = list(events or [])
        self.notified = []

    def start(self, run_dir, role, root, herdr=None, retest=False):
        self.started.append((role, retest))
        state.add_pane(run_dir, {"role": role, "pane_id": f"p-{role}", "status": "open", "kind": "agent", "created_at": iso()}, root)
        return {"status": "started"}

    def clear(self, run_dir, role, root, herdr=None):
        self.cleared.append(role)
        return {"cleared": True}

    def prompt(self, run_dir, role, order_md, root, herdr=None):
        run = state.load(run_dir, "run.json", root)
        batch = next(b for b in run["batches"] if b.get("order") == order_md)
        state.update_batch(run_dir, batch["id"], {"status": "running", "started_at": iso()}, root)
        self.prompted.append(batch["id"])
        return {"status": "working"}

    def wait_any(self, run_dir, timeout_ms, root, herdr=None, roles=None):
        if self.events:
            return self.events.pop(0)
        run = state.load(run_dir, "run.json", root)
        batch = next(b for b in run["batches"] if b["status"] == "running")
        cases = []
        for case_id in batch["cases"]:
            status = self.statuses.get(case_id, "PASS")
            shot = run_dir / "screenshots" / f"{evidence_names.stem(case_id, run_dir.name, 'android', 'pass')}.png"
            shot.write_bytes(b"png" + case_id.encode())
            now = iso()
            attempts = [{"start": now, "end": now, "status": status}]
            if status == "FAIL":
                attempts.append({"start": now, "end": now, "status": "FAIL", "retry": True})
            cases.append({"id": case_id, "status": status, "executed_by": "agent", "attempts": attempts,
                          "evidence": [shot.relative_to(run_dir).as_posix()]})
        write_json(run_dir / batch["result"], {"schema_version": 1, "run_id": run_dir.name, "batch": int(batch["id"].split("-b")[1]),
                                              "executor": batch["executor"], "platform": batch["platform"],
                                              "device": {"name": "Pixel 7", "os_version": "17", "build": "1.0 (1)"},
                                              "cases": cases, "returned": [], "carry_over": [], "usage": {"minutes": 1}})
        return {"event": "done", "role": batch["executor"], "result": batch["result"], "result_exists": True}

    def notify(self, title, body, herdr=None):
        self.notified.append(title)
        return {"shown": True}


def _fake(monkeypatch, panes, exceeded=()):
    for name in ("start", "clear", "prompt", "wait_any", "notify"):
        monkeypatch.setattr(herdr_ctl, name, getattr(panes, name))
    monkeypatch.setattr(usage_report, "budget_check", lambda run_dir, root: ({}, list(exceeded)))


def test_drive_runs_the_groups_and_stops_at_the_testers_batch(queued, deployed, monkeypatch):
    panes = FakePanes(queued, deployed)
    _fake(monkeypatch, panes)
    seen = []
    outcome = exec_drive.drive(queued, deployed, passive=lambda run_dir, root: seen.append(run_dir))
    assert outcome["stop"] == "manual_batch" and outcome["batches"] == ["android-b3"]
    assert panes.prompted == ["android-b1", "android-b2"] and panes.started == [("exec-android", False)]
    assert panes.cleared == ["exec-android"] and len(seen) == 2 and len(outcome["merged"]) == 2
    log = [json.loads(line) for line in (queued / "orders/drive-log.jsonl").read_text().splitlines()]
    assert [e["event"] for e in log].count("merged") == 2 and log[-1]["event"] == "stop"
    assert '"stop": "manual_batch"' in exec_drive.render(outcome)


def test_a_platform_drive_waiting_for_another_platforms_group_says_so(both_run, deployed, monkeypatch):
    """A deployment's report of 2026-12-06: `exec drive --platform android` stopped at once with `queue_empty` while
    its next batch waited behind a running iOS batch of the earlier shared group."""
    state.update_batch(both_run, "ios-b1", {"status": "running"}, deployed)
    state.update_batch(both_run, "android-b1", {"status": "done"}, deployed)
    panes = FakePanes(both_run, deployed)
    _fake(monkeypatch, panes)
    outcome = exec_drive.drive(both_run, deployed, platforms=["android"])
    assert outcome["stop"] == "group_waiting" and outcome["waiting_for"] == ["ios-b1"]
    assert outcome["batches"] == ["android-b2", "android-b3"] and "without --platform" in outcome["detail"]
    assert panes.prompted == []
    state.update_batch(both_run, "ios-b1", {"status": "done"}, deployed)
    state.update_batch(both_run, "ios-b2", {"status": "cancelled"}, deployed)
    state.update_batch(both_run, "android-b2", {"status": "done"}, deployed)
    state.update_batch(both_run, "ios-b3", {"status": "done"}, deployed)
    assert exec_drive.drive(both_run, deployed, platforms=["android"])["stop"] == "manual_batch"
    state.update_batch(both_run, "android-b3", {"status": "done"}, deployed)
    assert exec_drive.drive(both_run, deployed, platforms=["android"])["stop"] == "queue_empty"


def test_drive_merges_a_result_once_when_the_pane_reports_it_twice(queued, deployed, monkeypatch):
    panes = FakePanes(queued, deployed)
    original, first = panes.wait_any, []

    def twice(*args, **kwargs):
        if len(first) == 1:  # the pane's done -> idle after the merge: the same result again
            first.append("again")
            return dict(first[0])
        event = original(*args, **kwargs)
        if not first:
            first.append(event)
        return event
    panes.wait_any = twice
    _fake(monkeypatch, panes)
    outcome = exec_drive.drive(queued, deployed)
    assert outcome["stop"] == "manual_batch" and len(outcome["merged"]) == len(set(outcome["merged"])) == 2
    log = [json.loads(line) for line in (queued / "orders/drive-log.jsonl").read_text().splitlines()]
    assert [e["event"] for e in log].count("already_merged") == 1
    merges = [m["source"] for m in state.load(queued, "run.json", deployed)["merges"] if m["source"].startswith("results/")]
    assert len(merges) == len(set(merges))


def test_drive_stops_on_a_critical_failure_a_block_and_the_budget(queued, deployed, monkeypatch):
    panes = FakePanes(queued, deployed, statuses={"L-aaaa02": "FAIL"})
    _fake(monkeypatch, panes)
    outcome = exec_drive.drive(queued, deployed, passive=lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    assert outcome["stop"] == "quick_stop" and outcome["critical"][0].startswith("L-aaaa02")
    assert "passive_checks_failed" in (queued / "orders/drive-log.jsonl").read_text()
    panes.events = [{"event": "blocked", "role": "exec-android"}]
    state.update_batch(queued, "android-b2", {"status": "running"}, deployed)
    assert exec_drive.drive(queued, deployed)["stop"] == "blocked" and panes.notified
    _fake(monkeypatch, panes, exceeded=["cost_usd"])
    assert exec_drive.drive(queued, deployed)["stop"] == "budget"


def test_drive_stops_without_a_result_on_requests_on_timeouts_and_exits(queued, deployed, monkeypatch):
    panes = FakePanes(queued, deployed, events=[{"event": "done", "role": "exec-android", "result": "results/none.json"}])
    _fake(monkeypatch, panes)
    assert exec_drive.drive(queued, deployed)["stop"] == "no_result"
    ticks = iter([0, 0, 10_000, 10_000])
    panes.events = [{"event": "timeout"}]
    assert exec_drive.drive(queued, deployed, minutes=1, clock=lambda: next(ticks))["stop"] == "timeout"
    panes.events = [{"event": "exited", "role": "exec-android"}]
    assert exec_drive.drive(queued, deployed)["stop"] == "exited"
    write_json(queued / "requests/r1.json", {"schema_version": 1, "role": "exec-api", "reason": "P0 check", "inputs": [],
                                            "outputs": [], "requested_by": "verifier", "created_at": iso(), "status": "open"})
    assert exec_drive.drive(queued, deployed)["requests"] == ["r1.json"]


def test_drive_reports_a_refused_merge_and_an_order_it_cannot_write(queued, deployed, monkeypatch):
    panes = FakePanes(queued, deployed, statuses={"L-aaaa02": "FAIL"})
    original = panes.wait_any

    def single_fail(*args, **kwargs):
        event = original(*args, **kwargs)
        data = read_json(queued / event["result"])
        for case in data["cases"]:
            case["attempts"] = case["attempts"][:1]
        write_json(queued / event["result"], data)
        return event
    panes.wait_any = single_fail
    _fake(monkeypatch, panes)
    outcome = exec_drive.drive(queued, deployed)
    assert outcome["stop"] == "merge_refused" and "retry" in outcome["detail"]
    monkeypatch.setattr(exec_queue, "write_order", lambda *a, **k: (_ for _ in ()).throw(HarnessError("gate 21")))
    state.update_batch(queued, "android-b1", {"status": "done"}, deployed)
    assert exec_drive.drive(queued, deployed)["stop"] == "order_refused"


def _final(run_dir, deployed, status="PASS"):
    shot = run_dir / "screenshots" / f"{evidence_names.stem('L-aaaa03', run_dir.name, 'android', 'pass')}.png"
    shot.write_bytes(b"png")
    tree = run_dir / "a11y" / f"{shot.stem}.json"
    write_json(tree, {"captured_at": iso(), "case_id": "L-aaaa03", "platform": "android", "build": "1.0.1 (22)",
                      "tree": {"data": {"nodes": [{"type": "android.widget.Switch", "label": "Order updates"}]}}})
    now = iso(now_utc() - timedelta(seconds=10))
    later = iso(now_utc() + timedelta(seconds=10))
    write_json(run_dir / "results/exec-android-b1.json", {
        "schema_version": 1, "run_id": run_dir.name, "batch": 1, "executor": "exec-android", "platform": "android",
        "device": {"name": "Pixel 7", "os_version": "17", "build": "1.0.1 (22)"}, "returned": [], "carry_over": [],
        "usage": {"minutes": 1}, "cases": [{"id": "L-aaaa03", "status": status, "executed_by": "agent",
                                            "attempts": [{"start": now, "end": later, "status": status}],
                                            "evidence": [shot.relative_to(run_dir).as_posix(), tree.relative_to(run_dir).as_posix()]}]})
    state.merge_result(run_dir, run_dir / "results/exec-android-b1.json", deployed)


def test_verifier_order_names_the_state_check_record_of_a_row(exec_run, deployed):
    """First project, 2026-12-05: the API end-state check of a P0 PASS (gate 8) ran after the row merged; its record in
    state-checks/ was not in the Verifier's order."""
    _final(exec_run, deployed)
    (exec_run / "state-checks").mkdir(exist_ok=True)
    write_json(exec_run / "state-checks/L-aaaa03-android-state.json", {
        "case": "L-aaaa03", "platform": "android", "kind": "state", "test": "automation/api/test_l_aaaa03_state.py",
        "checked_at": iso(), "record": "state-checks/L-aaaa03-android-state.json", "status": "PASS", "tests": 2,
        "failures": 0, "errors": 0})
    text = (exec_run / verify_order.build(exec_run, deployed)["order"]).read_text()
    assert "`state-checks/L-aaaa03-android-state.json`: PASS, 2 tests, 0 failures" in text


def test_verifier_order_lists_rows_with_the_script_check(exec_run, deployed):
    with pytest.raises(HarnessError, match="Nothing to verify"):
        verify_order.build(exec_run, deployed)
    _final(exec_run, deployed)
    built = verify_order.build(exec_run, deployed)
    text = (exec_run / built["order"]).read_text()
    assert built["rows"] == 1 and "Evidence check (script, gate 27): ok" in text and "base_revision" in text
    assert "Switch 'Order updates'" in text and built["proposal"].endswith("status-verifier-1.json")
    assert verify_order.build(exec_run, deployed, {("L-aaaa03", "android")})["order"].endswith("verifier-2.md")


def test_verifier_order_prepares_the_images_of_undecided_and_failed_rows(exec_run, deployed):
    """Step 5 demo: the Verifier's own `cd ...; python3 qa.py image prep` ran in the sandbox, where sips cannot write."""
    from types import SimpleNamespace
    shot = exec_run / "screenshots" / "L-aaaa03-x-android-s2.png"
    shot.write_bytes(b"png")
    calls = []
    ok = lambda argv, **kw: calls.append(argv) or SimpleNamespace(returncode=0, stdout="", stderr="")
    row = {"id": "L-aaaa03", "platform": "android", "status": "FAIL", "evidence": [shot.relative_to(exec_run).as_posix(),
                                                                                    "a11y/tree.json"]}
    prepared, failed = verify_order._prepare_images(exec_run, row, {"result": "ok"}, ok)
    assert prepared == ["prepped/L-aaaa03-x-android-s2.png"] and failed == [] and calls[0][0] == "sips"
    assert verify_order._prepare_images(exec_run, dict(row, status="PASS"), {"result": "ok"}, ok) == ([], [])
    bad = lambda argv, **kw: SimpleNamespace(returncode=1, stdout="", stderr="Cannot write to file")
    prepared, failed = verify_order._prepare_images(exec_run, dict(row, status="PASS"), {"result": "undecided"}, bad)
    assert prepared == [] and "Cannot write to file" in failed[0]
    lines = verify_order._row_block(exec_run, dict(row, executed_by="agent"), {}, {"result": "undecided"},
                                    (["prepped/a.png"], ["screenshots/b.png: sips failed"]))
    assert "- Prepared images (view these): `prepped/a.png`" in lines and any("Image not prepared" in l for l in lines)


def test_retest_imports_final_rows_and_marks_the_retested_row(exec_run, deployed):
    _final(exec_run, deployed)
    write_json(exec_run / "proposals/s1.json", {"schema_version": 1, "kind": "status", "role": "verifier", "created_at": iso(),
                                                "payload": {"updates": [{"id": "L-aaaa03", "platform": "android", "status": "INCONCLUSIVE",
                                                                         "subtype": "no_evidence", "reason": "x", "final": True}]}})
    state.merge_proposal(exec_run, exec_run / "proposals/s1.json", deployed)
    with pytest.raises(HarnessError, match="L-<hex>:<platform>"):
        retest.parse_items(["L-aaaa03"])
    with pytest.raises(HarnessError, match="at least one row"):
        retest.parse_items([])
    with pytest.raises(HarnessError, match="not in the parent plan"):
        retest.start(deployed, str(exec_run), [("L-ffff99", "android")], "fix")
    run_dir = retest.start(deployed, str(exec_run), [("L-aaaa02", "android")], "false FAIL",
                           retest.parse_of(["L-aaaa02:android=QAT-9"]))
    assert run_dir.name.startswith(f"retest_{exec_run.name}_")
    plan = state.load(run_dir, "plan.json", deployed)
    assert plan["status"] == "proposed" and [c["id"] for c in plan["cases"]] == ["L-aaaa02"]
    assert plan["retest"]["items"][0]["retest_of"] == "QAT-9" and plan["cases"][0]["platforms"] == ["android"]
    results = state.load(run_dir, "run-results.json", deployed)
    imported = [s for s in results["scenarios"] if s.get("imported_from")]
    assert [s["id"] for s in imported] == ["L-aaaa03"] and imported[0]["final"] and imported[0]["evidence"] == []
    assert state.load(run_dir, "run.json", deployed)["mode"] == "retest"


def test_retest_brings_a_parent_row_without_a_final_status_so_the_verdict_keeps_its_requirement(exec_run, deployed):
    """Step 5 demo: a row the retest left out (it waited for a tool) vanished from the retest's verdict."""
    from scripts import verification
    _final(exec_run, deployed)
    results = state.load(exec_run, "run-results.json", deployed)
    results["scenarios"].append({"id": "L-aaaa04", "platform": "android", "title": "t", "classification": "requirement",
                                 "requirement_id": "QAT-123-AC9", "status": "BLOCKED", "reason": "needs a proxy rule",
                                 "executed_by": "agent", "data_mode": "Live", "assertion_scope": "ui", "evidence": [], "final": False})
    state.save(exec_run, "run-results.json", results, deployed)
    run_dir = retest.start(deployed, str(exec_run), [("L-aaaa03", "android")], "evidence from another platform")
    results = state.load(run_dir, "run-results.json", deployed)
    row = next(s for s in results["scenarios"] if s["id"] == "L-aaaa04")
    assert row["imported_from"] == exec_run.name and row["final"] is False and row["status"] == "BLOCKED"
    assert "L-aaaa04 android BLOCKED" in results["limitations"][-1]
    verdict = verification.compute_verdict(results, state.load(run_dir, "plan.json", deployed),
                                            state.load(run_dir, "run.json", deployed))
    assert verdict["requirements"]["QAT-123-AC9"] == "BLOCKED" and verdict["status"] != "PASS"
    assert any("L-aaaa04 android" in r for r in verdict["reasons"])
    cases = {c["id"]: c for c in state.load(run_dir, "plan.json", deployed)["cases"]}
    refused, _, _ = verification.check_update(run_dir, results, cases, {"id": "L-aaaa04", "platform": "android",
                                                                        "status": "PASS"}, "tester", run_dir.name, deployed)
    assert "can only decide it as one of" in refused[0]
    decided, block, _ = verification.check_update(run_dir, results, cases, {
        "id": "L-aaaa04", "platform": "android", "status": "NOT_RUN", "subtype": "out_of_scope",
        "reason": "the proxy rule arrives later", "final": True}, "tester", run_dir.name, deployed)
    assert decided == [] and block["by"] == "tester"


def test_maintenance_takes_the_automation_status_from_the_index_and_rewrites_a_stale_draft(exec_run, deployed):
    """Step 5 demo: the Planner's drafts said automation:none for cases that got a Maestro flow during execution."""
    from scripts import testcase_files
    plan = state.load(exec_run, "plan.json", deployed)
    case = next(c for c in plan["cases"] if c["id"] == "L-aaaa01")
    stale = dict(case, automation="none", labels=["regression", "automation:none"], setup="first draft setup")
    stale.pop("automation_ref", None)
    testcase_files.write_case(exec_run, stale)  # the Planner's draft from before the flow existed
    case.update(labels=["regression", "automation:none"], automation="none")
    case.pop("automation_ref", None)
    state.save(exec_run, "plan.json", plan, deployed)
    maintenance.changes(exec_run, deployed)
    item = next(i for i in read_json(exec_run / "testcase-changes.json")["items"] if i["id"] == "L-aaaa01")
    assert item["automation"] == "full" and "automation:full" in item["tags"] and "automation:none" not in item["tags"]
    draft = (exec_run / item["draft"]).read_text()
    assert "**Automation:** full" in draft and "flows/settings/toggles.yaml" in draft and "first draft setup" not in draft
    other = next(i for i in read_json(exec_run / "testcase-changes.json")["items"] if i["id"] == "L-aaaa03")
    assert [t for t in other["tags"] if t.startswith("automation:")] == [f"automation:{other['automation']}"]


def test_maintenance_change_list_candidates_and_gate_19(exec_run, deployed):
    assert maintenance.check(exec_run)[0].startswith("testcase-changes.md is missing")
    summary = maintenance.changes(exec_run, deployed)
    assert summary["new"] == 4 and summary["candidates"] == 0
    data = read_json(exec_run / "testcase-changes.json")
    assert {i["kind"] for i in data["items"]} == {"new"} and (exec_run / "regression-delta.md").is_file()
    assert maintenance.check(exec_run) == []
    plan = state.load(exec_run, "plan.json", deployed)
    plan["cases"][2]["automation_candidate"] = True  # a case without automation (a full one is never a candidate)
    state.save(exec_run, "plan.json", plan, deployed)
    from scripts import testcase_files
    case = plan["cases"][1]
    project = deployed / "testcases" / testcase_files.slug(case["suite"]) / f"{case['id']}.test.md"
    project.parent.mkdir(parents=True, exist_ok=True)
    project.write_text(testcase_files.render(dict(case, title="Older title")))
    maintenance.changes(exec_run, deployed)
    data = read_json(exec_run / "testcase-changes.json")
    update = next(i for i in data["items"] if i["kind"] == "update")
    assert update["diff"] and update["automation_followup"]
    assert "pending" in (exec_run / "testcase-changes.md").read_text()
    assert "without the tester's decision" in maintenance.check(exec_run)[0]
    assert maintenance.decide(exec_run, "L-aaaa03", "accepted", "Tester")["decision"] == "accepted"
    with pytest.raises(HarnessError, match="decision must be"):
        maintenance.decide(exec_run, "L-aaaa03", "maybe", "Tester")
    with pytest.raises(HarnessError, match="not an automation candidate"):
        maintenance.decide(exec_run, "L-ffff01", "accepted", "Tester")
    assert maintenance.check(exec_run) == []


class FakeCheckTests:
    """check-tests stand-in: push writes test IDs into the files; pull writes what was pushed."""

    def __init__(self):
        self.pushed, self.calls, self.updated = {}, [], []

    def __call__(self, argv, **kwargs):
        import re
        import subprocess
        self.calls.append(argv[3])
        folder = Path(argv[argv.index("-d") + 1])
        if argv[3] == "push":
            n = 0
            for path in folder.glob("**/*.test.md"):  # the real default without --files
                text = path.read_text()
                def add(match):  # like check-tests: a block with an ID updates that test, one without gets a new ID
                    nonlocal n
                    if match.group(1):
                        self.updated.append(match.group(1).strip()[4:])
                        return match.group(0)
                    n += 1
                    return match.group(0).replace("<!-- test", f"<!-- test\nid: @T{n:08x}", 1)
                text = re.sub(r"<!-- test\n(id: @T[0-9a-f]+\n)?", lambda m: add(m), text)
                text = text.replace("<!-- suite -->", "<!-- suite\nid: @S0000000a\n-->", 1)
                path.write_text(text)
                self.pushed[path.name] = text
        else:
            folder.mkdir(parents=True, exist_ok=True)
            for name, text in self.pushed.items():
                (folder / name).write_text(text)
        return subprocess.CompletedProcess(argv, 0, "ok", "")


def test_publish_needs_acceptance_holds_back_conflicts_and_reads_back(exec_run, deployed, monkeypatch):
    monkeypatch.setattr(testomat, "credentials", lambda data, runner=None, target="project": ("proj", "tstmt_x"))
    maintenance.changes(exec_run, deployed)
    with pytest.raises(HarnessError, match="No acceptance"):
        testomat_publish.publish(exec_run, deployed)
    state.add_consent(exec_run, "testomatio-publish", "L-aaaa01,L-ffff09", "Tester", None, deployed)
    with pytest.raises(HarnessError, match="not on the change list"):
        testomat_publish.publish(exec_run, deployed)
    state.add_consent(exec_run, "testomatio-publish", "all", "Tester", None, deployed)
    fake = FakeCheckTests()
    outcome = testomat_publish.publish(exec_run, deployed, runner=fake)
    assert outcome["verified"] and len(outcome["published"]) == 4 and outcome["target"] == "project"
    assert fake.calls == ["push", "pull"]
    id_map = json.loads((deployed / "testcases/id-map.json").read_text())
    assert set(id_map) == set(outcome["published"])
    run = state.load(exec_run, "run.json", deployed)
    assert run["external_writes"][-1]["status"] == "verified"
    assert any((deployed / "testcases").rglob("L-aaaa01.test.md"))
    # 0.5.9: testomat.io gets the published view; the project's case file keeps the harness fields
    pushed = "\n".join(fake.pushed.values())
    assert "**Basis:**" in pushed and "**Technique:**" not in pushed and "**Executor:**" not in pushed
    assert "**Pass:**" not in pushed and "### Steps" in pushed
    project_file = next((deployed / "testcases").rglob("L-aaaa01.test.md")).read_text()
    assert "**Technique:**" in project_file and "**Executor:**" in project_file


def test_an_update_keeps_its_testomat_id(exec_run, deployed, monkeypatch):
    """0.5.9: an updated case is pushed with its testomat.io ID in the test block, so check-tests updates it in place;
    before, every update became a new test next to the old one (found on the first project's rework publication)."""
    from scripts import profile as profile_mod
    monkeypatch.setattr(testomat, "credentials", lambda data, runner=None, target="project": ("proj", "tstmt_x"))
    maintenance.changes(exec_run, deployed)
    state.add_consent(exec_run, "testomatio-publish", "all", "Tester", None, deployed)
    fake = FakeCheckTests()
    first = testomat_publish.publish(exec_run, deployed, runner=fake)
    ids = json.loads((deployed / "testcases/id-map.json").read_text())
    project_file = next((deployed / "testcases").rglob("L-aaaa01.test.md"))
    project_file.write_text(project_file.read_text().replace("### Expected result\n\n", "### Expected result\n\nOlder text. ", 1))
    testomat.pull(profile_mod.load(deployed), exec_run / "testomat-baseline", runner=fake)
    changes = maintenance.changes(exec_run, deployed)
    assert changes["update"] == 1 and changes["new"] == 0
    second = testomat_publish.publish(exec_run, deployed, runner=fake)
    assert second["verified"] and second["published"] == ["L-aaaa01"] and fake.updated == [ids["L-aaaa01"]]
    assert json.loads((deployed / "testcases/id-map.json").read_text())["L-aaaa01"] == ids["L-aaaa01"]
    assert len(first["published"]) == 4


def test_a_push_that_creates_nothing_promotes_nothing(exec_run, deployed, monkeypatch):
    """Step 5 demo: check-tests pushed no file (a .md name outside its default glob) and exited 0; the drafts must not
    become the project's cases."""
    import subprocess
    monkeypatch.setattr(testomat, "credentials", lambda data, runner=None, target="project": ("proj", "tstmt_x"))
    maintenance.changes(exec_run, deployed)
    state.add_consent(exec_run, "testomatio-publish", "all", "Tester", None, deployed)
    calls = []

    def nothing(argv, **kwargs):
        calls.append(argv)
        Path(argv[argv.index("-d") + 1]).mkdir(parents=True, exist_ok=True)
        return subprocess.CompletedProcess(argv, 0, "Found 0 tests in 0 files", "")
    outcome = testomat_publish.publish(exec_run, deployed, runner=nothing)
    assert not outcome["verified"] and outcome["published"] == [] and len(outcome["missing_ids"]) == 4
    assert not (deployed / "testcases").exists()
    assert all(p.name.endswith(".test.md") for p in (exec_run / "testomat-push").rglob("*.md"))
    write = state.load(exec_run, "run.json", deployed)["external_writes"][-1]
    assert write["status"] == "failed" and "Found 0 tests" in write["result"]


def test_sandbox_publication_and_deletion(exec_run, deployed, monkeypatch):
    from conftest import set_profile
    set_profile(deployed, testomatio={"project_id": "p", "publish_target": "sandbox"})
    monkeypatch.setattr(testomat, "credentials", lambda data, runner=None, target="project": ("sb", "tstmt_x"))
    maintenance.changes(exec_run, deployed)
    state.add_consent(exec_run, "testomatio-publish", "L-aaaa01", "Tester", None, deployed)
    outcome = testomat_publish.publish(exec_run, deployed, runner=FakeCheckTests())
    assert outcome["target"] == "sandbox" and outcome["published"] == ["L-aaaa01"]
    assert not (deployed / "testcases/id-map.json").exists() and (exec_run / "testomat-sandbox-ids.json").is_file()

    class Client:
        calls = []
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def call(self, name, args):
            self.calls.append((name, args["command"]))
            assert not str(args.get("test_id") or args.get("suite_id")).startswith("@")  # 0.5.9: bare IDs only
            if args["command"] == "get":
                return {"is_error": False, "data": {"error": "not found", "status": 404}}
            return {"is_error": False, "data": {}}
    result = testomat_publish.delete_sandbox(exec_run, deployed, client_factory=Client)
    assert result["still_present"] == [] and ("suites", "delete") in Client.calls
    set_profile(deployed, testomatio={"project_id": "p", "publish_target": "project"})
    with pytest.raises(HarnessError, match="only for the sandbox"):
        testomat_publish.delete_sandbox(exec_run, deployed)
    assert testomat.service({}, "sandbox") == "testomat-sandbox" and testomat.publish_target({}) == "project"


def test_defect_link_and_suggest(exec_run, deployed, monkeypatch):
    _final(exec_run, deployed, status="PASS")
    qa_db.init(deployed)
    manifest = exec_run / "defect-handoff" / "attachment-manifest.json"
    write_json(manifest, {"attachments": [{"scenario": "L-aaaa03", "filename": "a.png"}]})
    linked = defect_link.link(exec_run, "L-aaaa03", "android", "QAT-50", "Tester", deployed)
    assert linked["manifest_entries"] == 1 and linked["defect_links_rows"] == 1
    assert read_json(manifest)["attachments"][0]["jira_key"] == "QAT-50"
    (exec_run / "defect-handoff" / "bug-draft.md").write_text("# Settings: toggle resets after reopening\n")
    import contextlib
    import sqlite3
    with contextlib.closing(sqlite3.connect(qa_db.db_path(deployed))) as conn, conn:
        conn.execute("INSERT INTO jira_issues (key, issue_type, status, reporter, created_at, updated_at, title, content_hash) "
                     "VALUES ('QAT-51', 'Bug', 'To Do', 'acc-1', '2099-01-01', '2099-01-01', 'Settings toggle resets after reopening', 'h')")
    found = defect_link.suggest(exec_run, deployed, reporter="acc-1", sync=False)
    assert found[0]["candidates"][0]["key"] == "QAT-51" and "QAT-51" in defect_link.render(found)
    assert defect_link.render([]) == "No defect drafts in this run."


def test_cli_dispatch(exec_run, deployed, monkeypatch, capsys):
    monkeypatch.setattr(qa, "ROOT", deployed)
    monkeypatch.setattr(report_cli, "ROOT", deployed)
    run = str(exec_run)
    assert qa.main(["maintenance", "changes", run]) == 0
    assert qa.main(["maintenance", "check", run]) == 0
    _final(exec_run, deployed)
    assert qa.main(["verify", "check", run]) == 0 and "Evidence check" in capsys.readouterr().out
    assert qa.main(["verify", "order", run]) == 0 and "verifier-1.md" in capsys.readouterr().out
    assert qa.main(["state", "verdict", run, "--draft"]) == 0 and "Verdict (gate 10)" in capsys.readouterr().out
    assert qa.main(["defect", "link", run, "--case", "L-aaaa03", "--platform", "android", "--key", "QAT-5", "--by", "T"]) == 0
    from scripts import daily, retest_queue, handoff_check
    monkeypatch.setattr(daily, "main", lambda argv, root=None: 0)
    monkeypatch.setattr(retest_queue, "main", lambda argv, root=None: 0)
    monkeypatch.setattr(handoff_check, "main", lambda argv, root=None: 0)
    assert qa.main(["daily"]) == 0 and qa.main(["retest", "queue", "--json"]) == 0 and qa.main(["handoff-check", run]) == 0
    assert qa.main(["retest", "start", run, "--case", "L-ffff99:android", "--reason", "x"]) == 2
