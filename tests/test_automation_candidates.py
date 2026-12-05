"""Build step 6: the ledger's runner rows, flaky rate and quarantine (rule 50), candidates (rule 31) and maestro re-runs."""
import contextlib
import json
import sqlite3
import subprocess

import pytest

from conftest import set_profile, write_json
from scripts import (automation_candidates as cand, automation_index, execution_ledger as ledger, maestro_run, qa_db,
                     state)
from scripts.common import HarnessError


def runner_rows(case="L-aaaa01", outcomes="P"):
    """P pass, F fail, ~ flaky pass."""
    return [ledger.runner_row(case, "android", f"suite-{i}", "1.0 (1)", "FAIL" if o == "F" else "PASS", o == "~", "nightly",
                              "emulator", "automation/maestro/flows/settings/toggles.yaml", "a" * 16, f"junit/{i}.xml", 12.5,
                              f"2026-12-04T10:{i:02d}:00Z") for i, o in enumerate(outcomes)]


def verified(case, build, digest="b" * 16, status="PASS", run="r1", platform="android", at="2026-12-01T10:00:00Z"):
    return {"case_id": case, "executed_at": at, "build": build, "platform": platform, "executed_by": "agent", "status": status,
            "run_id": run, "steps_hash": digest, "verified": True, "status_source": "verifier"}


def test_quarantine_enters_after_three_flaky_and_leaves_after_three_green():
    state_ = ledger.quarantine_state(runner_rows(outcomes="P~P~F~"))
    assert state_["quarantine"] and state_["flaky_in_window"] == 3 and state_["since"] == "2026-12-04T10:05:00Z"
    assert not ledger.quarantine_state(runner_rows(outcomes="P~P~F~PPP"))["quarantine"]
    still = ledger.quarantine_state(runner_rows(outcomes="P~P~F~PP~P"))
    assert still["quarantine"] and still["green_streak"] == 1
    assert ledger.quarantine_state(runner_rows(outcomes="~~"), {"flaky_to_quarantine": 2})["quarantine"]
    assert ledger.quarantine_state([])["flaky_rate"] is None


def test_runner_rows_are_appended_once_and_feed_index_stats_and_db(exec_run, deployed):
    assert ledger.append(deployed, runner_rows(outcomes="~~~")) == 3
    assert ledger.append(deployed, runner_rows(outcomes="~~~")) == 0
    ledger.append(deployed, [verified("L-aaaa01", "1.0 (1)"), verified("L-aaaa01", "1.1 (2)", run="r2", at="2026-12-02T10:00:00Z"),
                             verified("L-aaaa01", "1.2 (3)", run="r3", at="2026-12-03T10:00:00Z")])
    changed = automation_index.refresh_quarantine(deployed)
    assert changed == [{"case_id": "L-aaaa01", "quarantine": True, "flaky_rate": 1.0}]
    entry = automation_index.lookup(deployed, "L-aaaa01")
    assert entry["quarantine"] and entry["flaky"] and automation_index.build(deployed)["entries"]["L-aaaa01"]["quarantine"]
    stats = ledger.stats(deployed)
    assert stats["runner_rows"] == 3 and stats["quarantine"][0]["case_id"] == "L-aaaa01"
    assert stats["candidates"][0]["builds"] == ["1.0 (1)", "1.1 (2)", "1.2 (3)"]  # runner rows never count for rule 31
    one = ledger.stats(deployed, "L-aaaa01")["case"]
    assert one["executions"] == 3 and one["automation"]["quarantine"] and one["last"]["build"] == "1.2 (3)"
    assert ledger.summary(deployed)["runner_rows"] == 3
    qa_db.init(deployed)
    assert ledger.sync_db(deployed, qa_db.db_path(deployed)) == 6
    with contextlib.closing(sqlite3.connect(qa_db.db_path(deployed))) as conn:
        assert conn.execute("SELECT COUNT(*), SUM(flaky) FROM automation_runs").fetchone() == (3, 3)
    result = qa_db.stats(deployed, {"stats_max_rows": 50}, "flaky_automations")
    assert result["rows"][0][:3] == ["L-aaaa01", 3, 3]
    with pytest.raises(HarnessError, match="invalid"):
        ledger.append(deployed, [dict(runner_rows()[0], status="MAYBE")])


def test_quarantined_automation_goes_to_the_agent_in_orders(ordered, deployed):
    ledger.append(deployed, runner_rows(outcomes="~~~"))
    automation_index.refresh_quarantine(deployed)
    from scripts import exec_queue
    exec_queue.build_queue(ordered, deployed)
    batch = next(b for b in state.load(ordered, "run.json", deployed)["batches"] if b["status"] == "pending")
    order = exec_queue.write_order(ordered, batch["id"], deployed)
    case = next(c for c in order["cases"] if c["id"] == "L-aaaa01")
    assert case["run_as"] == "agent" and "quarantine" in case["agent_reason"]


def test_maestro_reruns_a_failure_and_marks_a_pass_on_the_rerun_flaky(ordered, deployed):
    from exec_fakes import FakeDevice
    calls = {"n": 0}
    device = FakeDevice()

    def flaky(argv, **kwargs):
        if argv[0] == "maestro":
            calls["n"] += 1
            device.maestro_pass = calls["n"] > 1
        return device(argv, **kwargs)
    result = maestro_run.run(ordered, "L-aaaa01", "android", root=deployed, runner=flaky)
    assert result["status"] == "PASS" and result["flaky"] and not result["evidence"] and len(result["attempts"]) == 2
    assert result["junit"].endswith("-rerun.xml") and "flaky" in result["note"]
    rows = [json.loads(l) for l in (ordered / "automation-runs.jsonl").read_text().splitlines()]
    assert rows[0]["flaky"] and rows[0]["status_source"] == "runner" and rows[0]["suite"] == "task"
    failing = maestro_run.run(ordered, "L-aaaa01", "android", root=deployed, runner=FakeDevice(maestro_pass=False))
    assert failing["status"] == "FAIL" and failing["attempts"][-1]["failure"]["message"].startswith("Element not found")
    assert not failing["attempts"][-1]["failure"]["in_assertion"]


def test_failure_point_reads_commands_json(tmp_path):
    folder = tmp_path / "debug" / "flow"
    folder.mkdir(parents=True)
    (folder / "commands-(flow).json").write_text(json.dumps([
        {"command": {"tapOnElement": {}}, "metadata": {"status": "COMPLETED", "depth": 0, "sequenceNumber": 1}},
        {"command": {"assertConditionCommand": {}}, "metadata": {"status": "FAILED", "depth": 1, "sequenceNumber": 2,
                                                                  "error": {"message": "Assertion is false: Total"}}}]))
    point = maestro_run.failure_point(tmp_path / "debug")
    assert point["command"] == "assertConditionCommand" and point["in_assertion"] and point["source"] == "commands.json"
    assert maestro_run.failure_point(tmp_path / "none", "WARNING x\nAssertion is false: Total is visible")["in_assertion"]


def _plan_case(exec_run, deployed, **fields):
    plan = state.load(exec_run, "plan.json", deployed)
    plan["cases"][2].update({k: v for k, v in fields.items() if v is not None})
    for key in [k for k, v in fields.items() if v is None]:
        plan["cases"][2].pop(key, None)
    state.save(exec_run, "plan.json", plan, deployed)
    return plan["cases"][2]


def test_candidates_by_rule_of_three_regression_and_fixed_defect(exec_run, deployed, monkeypatch):
    case = _plan_case(exec_run, deployed, labels=["regression"])
    plan = state.load(exec_run, "plan.json", deployed)
    plan["cases"][3]["automation_candidate"] = True  # the tester's case: excluded
    state.save(exec_run, "plan.json", plan, deployed)
    digest = ledger.steps_hash(case)
    ledger.append(deployed, [verified(case["id"], b, digest, run=f"r{i}") for i, b in enumerate(["1 (1)", "2 (2)", "3 (3)"])])
    found = cand.find(deployed, exec_run)
    item = next(c for c in found["proposed"] if c["id"] == case["id"])
    assert any(r.startswith("rule of three") for r in item["reasons"]) and any("regression" in r for r in item["reasons"])
    assert item["level"] == "ui" and item["stability"]["checks"][-1]["ok"] is True
    assert "L-aaaa01" not in {c["id"] for c in found["proposed"]}  # full automation already
    assert next(c for c in found["not_proposed"] if c["id"] == "L-aaaa04")["why_not"].startswith("a tester's case")
    plan = state.load(exec_run, "plan.json", deployed)
    plan["retest"] = {"parent_run_id": "20261201T100000Z-abcd", "items": [{"case": "L-aaaa02", "platform": "android", "retest_of": "QAT-9", "reason": "fixed"}]}
    state.save(exec_run, "plan.json", plan, deployed)
    monkeypatch.setattr(cand, "_run_passes", lambda run_dir: {"L-aaaa02"})
    fixed = next(c for c in cand.find(deployed, exec_run)["proposed"] if c["id"] == "L-aaaa02")
    assert fixed["fixed_defect"] == {"key": "QAT-9"} and fixed["current_automation"] == "partial"


def test_exclusions_and_stability_keep_cases_out(exec_run, deployed):
    _plan_case(exec_run, deployed, automation_candidate=True, title="VoiceOver reads each toggle")
    item = next(c for c in cand.find(deployed, exec_run)["not_proposed"] if c["id"] == "L-aaaa03")
    assert "screen reader" in item["why_not"]
    _plan_case(exec_run, deployed, title="Turning Promotions off saves it", automation_exclusion="one-off check")
    assert "excluded by the plan" in next(c for c in cand.find(deployed, exec_run)["not_proposed"] if c["id"] == "L-aaaa03")["why_not"]
    _plan_case(exec_run, deployed, automation_exclusion=None, basis="QAT-123-AC1")
    from scripts import requirements_registry
    monkey = {"QAT-123-AC1": {"status": "ASSUMPTION"}}
    original = requirements_registry.all_requirements
    requirements_registry.all_requirements = lambda root: monkey
    try:
        item = next(c for c in cand.find(deployed, exec_run)["not_proposed"] if c["id"] == "L-aaaa03")
    finally:
        requirements_registry.all_requirements = original
    assert "QAT-123-AC1 ASSUMPTION" in item["why_not"]
    qa_db.init(deployed)
    with contextlib.closing(sqlite3.connect(qa_db.db_path(deployed))) as conn, conn:
        conn.execute("INSERT INTO jira_issues(key, issue_type, status, status_category, created_at, updated_at, title, "
                     "content_hash) VALUES ('QAT-123', 'Story', 'In Progress', 'In Progress', 'x', 'x', 't', 'h')")
    item = next(c for c in cand.find(deployed, exec_run)["not_proposed"] if c["id"] == "L-aaaa03")
    assert "not done: QAT-123" in item["why_not"] and "python3 qa.py sync" in item["why_not"]


def test_views_changed_since_the_last_execution_block_a_candidate(exec_run, deployed, monkeypatch):
    case = _plan_case(exec_run, deployed, labels=["regression"])
    ledger.append(deployed, [verified(case["id"], "1 (1)", ledger.steps_hash(case), run="old-run")])
    write_json(deployed / "config/areas.json", {"schema_version": 1, "areas": {"settings": {"suite": "settings",
                                                                                           "paths": ["lib/settings/"]}}})
    monkeypatch.setattr(cand, "_run_commit", lambda root, run_id, platform: "1111111")
    monkeypatch.setattr(cand, "_current_commit", lambda run_dir, root: "2222222")
    monkeypatch.setattr(cand, "_changed_views", lambda root, old, new, paths, runner=None: ["lib/settings/view.dart"])
    item = next(c for c in cand.find(deployed, exec_run)["not_proposed"] if c["id"] == case["id"])
    assert "views unchanged since the last execution: 1 changed" in item["why_not"]
    monkeypatch.setattr(cand, "_changed_views", lambda root, old, new, paths, runner=None: [])
    assert case["id"] in {c["id"] for c in cand.find(deployed, exec_run)["proposed"]}


def test_decisions_rejection_returns_after_a_change_and_pending_announces_once(exec_run, deployed):
    _plan_case(exec_run, deployed, automation_candidate=True)
    pending = cand.pending(exec_run, deployed)
    assert [c["id"] for c in pending] == ["L-aaaa03"] and cand.pending(exec_run, deployed) == []
    cand.decide(exec_run, "L-aaaa03", "rejected", "Tester")
    data = cand.refresh(exec_run, deployed)
    assert data["candidates"][0]["decision"] == "rejected" and data["rejected_unchanged"][0]["id"] == "L-aaaa03"
    data["candidates"][0]["steps_hash"] = "0" * 16  # the rejected version of the case had other steps
    (exec_run / "automation-candidates.json").write_text(json.dumps(data))
    assert cand.refresh(exec_run, deployed)["candidates"][0]["decision"] is None
    cand.decide(exec_run, "L-aaaa03", "accepted", "Tester")
    assert [c["id"] for c in cand.accepted(exec_run)] == ["L-aaaa03"]
    assert cand.mark(exec_run, "L-aaaa03", implemented="now")["implemented"] == "now"
    assert "L-aaaa03" in cand.render(cand.refresh(exec_run, deployed, project=True))
    with pytest.raises(HarnessError, match="decision must be"):
        cand.decide(exec_run, "L-aaaa03", "maybe", "Tester")
    with pytest.raises(HarnessError, match="not an automation candidate"):
        cand.mark(exec_run, "L-ffff01")
    json.loads(cand.to_json({"a": 1}))


def test_cli_automation_and_ledger_commands(exec_run, deployed, monkeypatch, capsys):
    from scripts import exec_cli
    monkeypatch.setattr(exec_cli, "ROOT", deployed)
    _plan_case(exec_run, deployed, automation_candidate=True)
    import argparse
    parser = argparse.ArgumentParser()
    exec_cli.register(parser.add_subparsers(dest="command"))
    def run(*argv):
        args = parser.parse_args(list(argv))
        return args.handler(args)
    assert run("automation", "candidates", str(exec_run)) == 0 and "L-aaaa03" in capsys.readouterr().out
    assert run("automation", "decide", str(exec_run), "--case", "L-aaaa03", "--decision", "deferred", "--by", "Tester") == 0
    assert run("ledger", "stats") == 0 and '"runner_rows": 0' in capsys.readouterr().out
    assert run("automation", "lint", "--no-syntax") in (0, 3)
    with pytest.raises(HarnessError, match="needs the run"):
        run("automation", "gate")
    with pytest.raises(HarnessError, match="exactly one --case"):
        run("automation", "gate", str(exec_run))
    with pytest.raises(HarnessError, match="--platform"):
        run("automation", "target", str(exec_run))
    set_profile(deployed, automation={"validation_runs": 2})
    assert subprocess is not None


def test_a_flow_implemented_in_this_run_stays_a_candidate_until_the_commit(exec_run, deployed):
    """Step 6 demo (2026-12-05): the agent's flow made the index `full`, the next refresh dropped the accepted candidate and
    `automation merge` refused it ("is not an automation candidate of this run")."""
    plan = state.load(exec_run, "plan.json", deployed)
    case = next(c for c in plan["cases"] if c["id"] == "L-aaaa01")
    case["automation_candidate"] = True
    state.save(exec_run, "plan.json", plan, deployed)
    assert automation_index.lookup(deployed, "L-aaaa01")["status"] == "full"
    assert "L-aaaa01" not in {c["id"] for c in cand.find(deployed, exec_run)["proposed"]}  # automated before this run
    write_json(exec_run / "results" / "exec-auto-android-b1.json",
               {"cases": [{"id": "L-aaaa01", "status": "implemented"}, {"id": "L-aaaa02", "status": "returned"}]})
    item = next(c for c in cand.find(deployed, exec_run)["proposed"] if c["id"] == "L-aaaa01")
    assert item["current_automation"] == "full"
    cand.refresh(exec_run, deployed)
    cand.decide(exec_run, "L-aaaa01", "accepted", "Tester")
    cand.refresh(exec_run, deployed)  # the index stays `full`: the decision survives
    assert cand.mark(exec_run, "L-aaaa01", implemented="now")["decision"] == "accepted"
