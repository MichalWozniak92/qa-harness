import json
import stat

import pytest

from conftest import answers, sample_plan_payload, write_answers, write_json
from scripts import init_project, run_folder, state
from scripts.common import HarnessError, iso, read_json


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_start_creates_a_complete_private_run_folder(run_dir, deployed):
    assert run_dir.parent.name == "task-QAT-123" and run_dir.parent.parent == (deployed / "runs").resolve()
    assert mode(run_dir) == 0o700
    for folder in run_folder.RUN_DIRS:
        assert (run_dir / folder).is_dir() and mode(run_dir / folder) == 0o700, folder
    for name in run_folder.STATE_FILES + ["usage.json", "task-QAT-123-test-plan.md"]:
        assert (run_dir / name).is_file() and mode(run_dir / name) == 0o600, name
    run = state.load(run_dir, "run.json", deployed)
    assert [s["id"] for s in run["steps"]] == ["scope", "prepare", "plan", "execute", "verify_report", "maintain", "close"]
    assert all(s["status"] == "pending" for s in run["steps"])
    assert run["platforms"] == ["ios", "android"] and run["environment"] == "staging"
    assert run["budget"]["limits"] == {"tokens": 4000000, "cost_usd": 25, "minutes": 240}
    assert run["harness_version"] == (deployed / "VERSION").read_text().strip()
    assert "No cases yet" in (run_dir / "task-QAT-123-test-plan.md").read_text()
    # Step 2: the tester read 500 minutes as his own pace; the view says whose time it is.
    assert "agent execution time" in (run_dir / "task-QAT-123-test-plan.md").read_text()


def test_start_refusals(deployed, tmp_path):
    from conftest import copy_core
    with pytest.raises(HarnessError, match="qa-init"):
        run_folder.create_run(copy_core(tmp_path / "template-only"), "QAT-1")
    for kwargs, message in [({"environment": "prod"}, "production"), ({"platforms": ["web"]}, "not enabled"),
                            ({"mode": "nope"}, "Unknown mode"), ({"mode": "retest"}, "parent"), ({"issue": None}, "issue key")]:
        args = {"issue": "QAT-1", **kwargs}
        with pytest.raises(HarnessError, match=message):
            run_folder.create_run(deployed, **args)
    run_folder.create_run(deployed, "QAT-2")
    with pytest.raises(HarnessError, match="already has an active run"):
        run_folder.create_run(deployed, "QAT-2")
    assert run_folder.create_run(deployed, "QAT-2", allow_parallel=True).is_dir()
    # Decision 2026-11-29: the profile budget is the lite budget; a full run gets 1.5 times each limit.
    full = run_folder.create_run(deployed, "QAT-3", mode="full")
    assert read_json(full / "run.json")["budget"]["limits"] == {"tokens": 6000000, "cost_usd": 37.5, "minutes": 360}


def test_start_needs_confirmed_policy_and_budget(template, tmp_path):
    unconfirmed = answers(ai_policy={"confirmed": False})
    init_project.apply(write_answers(tmp_path, unconfirmed), template)
    with pytest.raises(HarnessError, match="policy"):
        run_folder.create_run(template, "QAT-1")
    assert run_folder.create_run(template, None, mode="discovery").parent.name == "discovery"
    no_budget = answers(run_budget={"tokens": None, "cost_usd": 10, "minutes": 60})
    init_project.apply(write_answers(tmp_path, no_budget), template, change=True)
    with pytest.raises(HarnessError, match="run_budget"):
        run_folder.create_run(template, "QAT-1")
    assert run_folder.create_run(template, "QAT-1", mode="review").is_dir()


def test_retest_folder_and_resolve(deployed):
    parent = run_folder.create_run(deployed, "QAT-5")
    retest = run_folder.create_run(deployed, "QAT-5", mode="retest", parent_run_id=parent.name, allow_parallel=True)
    assert retest.name.startswith(f"retest_{parent.name}_")
    assert run_folder.resolve_run(deployed, str(retest)) == retest
    assert run_folder.resolve_run(deployed, retest.name.split("_")[-1]) == retest
    assert run_folder.resolve_run(deployed, "QAT-5") == retest
    with pytest.raises(HarnessError):
        run_folder.resolve_run(deployed, "NOPE-1")


def test_steps_status_consents_and_failed_fixes(run_dir, deployed):
    step = state.set_step(run_dir, "scope", "in_progress", root=deployed)
    assert step["started_at"]
    step = state.set_step(run_dir, "scope", "done", "platforms confirmed", "plan.json", deployed)
    assert step["finished_at"] and step["outputs"] == ["plan.json"] and step["note"] == "platforms confirmed"
    with pytest.raises(HarnessError):
        state.set_step(run_dir, "nope", "done", root=deployed)
    with pytest.raises(HarnessError):
        state.set_step(run_dir, "scope", "great", root=deployed)
    state.set_status(run_dir, "paused", deployed)
    with pytest.raises(HarnessError):
        state.set_status(run_dir, "gone", deployed)
    entry = state.add_consent(run_dir, "subagent:helper", "one-off helper", "Tester", "asked in chat", deployed)
    run = state.load(run_dir, "run.json", deployed)
    assert entry["id"] == "C1" and state.has_consent(run, "subagent:helper") and run["revision"] > 1
    assert state.failed_fix(run_dir, deployed) == 1 and state.failed_fix(run_dir, deployed) == 2


def test_the_close_step_closes_the_run_and_its_consents(run_dir, deployed):
    from scripts import guards, run_folder
    state.add_consent(run_dir, "testomatio-publish", "all", "Tester", root=deployed)
    assert guards.consented(deployed, "testomatio-publish")
    state.set_step(run_dir, "close", "in_progress", root=deployed)
    assert state.load(run_dir, "run.json", deployed)["status"] == "active"
    state.set_step(run_dir, "close", "done", root=deployed)
    assert state.load(run_dir, "run.json", deployed)["status"] == "closed"
    assert not guards.consented(deployed, "testomatio-publish")  # a closed run's consents no longer count
    assert run_folder.create_run(deployed, "QAT-123") != run_dir  # the next run of the ticket can start
    state.set_status(run_dir, "active", deployed)  # the tester reopens it: other steps change, the run stays open
    state.set_step(run_dir, "maintain", "done", root=deployed)
    assert state.load(run_dir, "run.json", deployed)["status"] == "active"


def test_a_run_without_a_close_step_closes_when_every_step_is_done_or_skipped(deployed):
    # 0.5.8: discovery runs never closed, so their consents kept counting for the guard
    from scripts import guards
    run = run_folder.create_run(deployed, mode="discovery")
    state.add_consent(run, "static-analysis-refresh", "code map", "Tester", root=deployed)
    steps = [s["id"] for s in state.load(run, "run.json", deployed)["steps"]]
    for step in steps[:-1]:
        state.set_step(run, step, "skipped" if step == "integrations" else "done", root=deployed)
    state.set_step(run, steps[-1], "failed", root=deployed)
    assert state.load(run, "run.json", deployed)["status"] == "active"  # a failed step waits for the tester
    assert guards.consented(deployed, "static-analysis-refresh")
    state.set_step(run, steps[-1], "done", root=deployed)
    assert state.load(run, "run.json", deployed)["status"] == "closed"
    assert not guards.consented(deployed, "static-analysis-refresh")
    review = run_folder.create_run(deployed, "QAT-9", mode="review")
    for step in ["scope", "requirements_review"]:
        state.set_step(review, step, "done", root=deployed)
    assert state.load(review, "run.json", deployed)["status"] == "active"
    state.set_step(review, "registry", "skipped", root=deployed)
    assert state.load(review, "run.json", deployed)["status"] == "closed"


def test_a_refresh_discovery_run_starts_with_the_unused_steps_skipped(deployed):
    run_dir = run_folder.create_run(deployed, mode="discovery", refresh=True)
    steps = {s["id"]: s for s in state.load(run_dir, "run.json", deployed)["steps"]}
    skipped = read_json(deployed / "config/run-steps.json")["refresh_skipped"]
    assert skipped and all(steps[s]["status"] == "skipped" and "--refresh" in steps[s]["note"] for s in skipped)
    assert all(steps[s]["finished_at"] for s in skipped)
    assert {s for s, v in steps.items() if v["status"] == "pending"} == set(steps) - set(skipped)
    for step in set(steps) - set(skipped):
        state.set_step(run_dir, step, "done", root=deployed)
    assert state.load(run_dir, "run.json", deployed)["status"] == "closed"
    with pytest.raises(HarnessError, match="discovery"):
        run_folder.create_run(deployed, "QAT-1", refresh=True)


def test_external_writes_are_planned_before_they_run(run_dir, deployed):
    with pytest.raises(HarnessError, match="never planned"):
        state.external_write(run_dir, "k1", status="done", root=deployed)
    with pytest.raises(HarnessError, match="needs"):
        state.external_write(run_dir, "k1", root=deployed)
    state.external_write(run_dir, "k1", "app", "create order", "staging", root=deployed)
    again = state.external_write(run_dir, "k1", "app", "create order", "staging", root=deployed)
    assert again["status"] == "planned"
    done = state.external_write(run_dir, "k1", status="done", result="order 77", root=deployed)
    assert done["status"] == "done" and done["result"] == "order 77" and done["done_at"]


def test_created_records_are_idempotent(run_dir, deployed):
    state.record(run_dir, {"key": "order-1", "type": "order", "case_id": "L-1a2b3c", "environment": "staging"}, deployed)
    entry = state.record(run_dir, {"key": "order-1", "id": "77", "state": "created"}, deployed)
    assert entry["marker"].startswith("qa-") and entry["state"] == "created"
    entry = state.record(run_dir, {"key": "order-1", "cleanup": "deleted"}, deployed)
    assert entry["cleanup_at"]
    assert len(state.read_records(run_dir, deployed)) == 1
    with pytest.raises(HarnessError):
        state.record(run_dir, {"key": "bad", "type": "order", "case_id": "nope", "environment": "x"}, deployed)


def test_locks_conflict_across_runs(run_dir, deployed):
    other = run_folder.create_run(deployed, "QAT-9")
    state.lock_resource(run_dir, "iphone-1", "device", "exec-ios", deployed)
    state.lock_resource(run_dir, "iphone-1", "device", "exec-ios", deployed)  # same holder: no duplicate
    assert len(state.load(run_dir, "run.json", deployed)["locks"]) == 1
    with pytest.raises(HarnessError, match="locked by exec-ios"):
        state.lock_resource(other, "iphone-1", "device", "exec-ios", deployed)
    state.unlock_resource(run_dir, "iphone-1", deployed)
    state.lock_resource(other, "iphone-1", "device", "exec-ios", deployed)


def _accepted_plan(run_dir, deployed):
    write_json(run_dir / "proposals/plan-1.json", {"schema_version": 1, "kind": "plan", "role": "planner",
                                                   "created_at": iso(), "payload": sample_plan_payload(), "summary": "first plan"})
    outcome = state.merge_proposal(run_dir, run_dir / "proposals/plan-1.json", deployed)
    assert outcome == {"target": "plan.json", "cases": 1}
    assert "L-1a2b3c" in (run_dir / "task-QAT-123-test-plan.md").read_text()
    state.accept_plan(run_dir, "Tester", deployed)


def _result(run_dir, status="FAIL", **case):
    attempts = [{"start": iso(), "end": iso(), "status": status, "first_failure_step": "2"}]
    if status == "FAIL":  # an agent FAIL carries its one retry (brief section 8, build step 3)
        attempts.append({"start": iso(), "end": iso(), "status": "FAIL", "retry": True})
    item = {"id": "L-1a2b3c", "status": status, "executed_by": "agent", "evidence": ["L-1a2b3c-x.png"], "attempts": attempts}
    item.update(case)
    return {"schema_version": 1, "run_id": run_dir.name, "batch": 1, "executor": "exec-ios", "platform": "ios",
            "device": {"name": "iPhone", "os_version": "27.0", "build": "1.2 (45)"}, "cases": [item],
            "returned": [], "carry_over": ["Use the staging account"], "usage": {"tool_calls": 12}}


def test_plan_result_and_verifier_merge(run_dir, deployed):
    write_json(run_dir / "results/exec-ios.json", _result(run_dir))
    with pytest.raises(HarnessError, match="accepted plan"):
        state.merge_result(run_dir, run_dir / "results/exec-ios.json", deployed)
    _accepted_plan(run_dir, deployed)
    with pytest.raises(HarnessError, match="already accepted"):
        state.merge_proposal(run_dir, run_dir / "proposals/plan-1.json", deployed)
    with pytest.raises(HarnessError, match="Only a proposed"):
        state.accept_plan(run_dir, "Tester", deployed)
    outcome = state.merge_result(run_dir, "results/exec-ios.json", deployed)
    assert outcome["merged"] == 1 and outcome["carry_over"] == ["Use the staging account"]
    results = state.load(run_dir, "run-results.json", deployed)
    scenario = results["scenarios"][0]
    assert scenario["status"] == "FAIL" and scenario["requirement_id"] == "QAT-123-AC1" and not scenario["final"]
    run = state.load(run_dir, "run.json", deployed)
    assert run["first_failure"]["case_id"] == "L-1a2b3c" and run["merges"][-1]["target"] == "run-results.json"
    write_json(run_dir / "proposals/verify-1.json", {"schema_version": 1, "kind": "status", "role": "verifier", "created_at": iso(),
                                                     "base_revision": results["revision"],
                                                     "payload": {"updates": [{"id": "L-1a2b3c", "platform": "ios", "status": "INCONCLUSIVE",
                                                                              "subtype": "clarification_needed", "reason": "AC unclear", "final": True}]}})
    assert state.merge_proposal(run_dir, run_dir / "proposals/verify-1.json", deployed)["updates"] == 1
    scenario = state.load(run_dir, "run-results.json", deployed)["scenarios"][0]
    assert scenario["status"] == "INCONCLUSIVE" and scenario["final"] and scenario["status_source"] == "verifier"
    with pytest.raises(HarnessError, match="Stale"):
        state.merge_proposal(run_dir, run_dir / "proposals/verify-1.json", deployed)
    with pytest.raises(HarnessError, match="final status"):
        state.merge_result(run_dir, run_dir / "results/exec-ios.json", deployed)


def test_merge_rejects_invalid_and_foreign_inputs(run_dir, deployed):
    _accepted_plan(run_dir, deployed)
    write_json(run_dir / "results/exec-ios.json", _result(run_dir, status="PASS", evidence=[]))
    with pytest.raises(HarnessError, match="invalid"):
        state.merge_result(run_dir, run_dir / "results/exec-ios.json", deployed)
    write_json(run_dir / "results/exec-ios.json", _result(run_dir, status="BLOCKED", reason="phone offline"))
    with pytest.raises(HarnessError, match="unblock"):
        state.merge_result(run_dir, run_dir / "results/exec-ios.json", deployed)
    write_json(run_dir / "results/exec-ios.json", _result(run_dir, id="L-ffffff"))
    with pytest.raises(HarnessError, match="not in plan.json"):
        state.merge_result(run_dir, run_dir / "results/exec-ios.json", deployed)
    foreign = _result(run_dir)
    foreign["run_id"] = "other"
    write_json(run_dir / "results/exec-ios.json", foreign)
    with pytest.raises(HarnessError, match="another run"):
        state.merge_result(run_dir, run_dir / "results/exec-ios.json", deployed)
    write_json(run_dir / "orders.json", _result(run_dir))
    with pytest.raises(HarnessError, match="directly in results/"):
        state.merge_result(run_dir, run_dir / "orders.json", deployed)
    web = _result(run_dir)
    web.update(platform="web", executor="exec-web")
    write_json(run_dir / "results/exec-web.json", web)
    with pytest.raises(HarnessError, match="not planned for web"):
        state.merge_result(run_dir, run_dir / "results/exec-web.json", deployed)
    write_json(run_dir / "proposals/bad.json", {"schema_version": 1, "kind": "status", "role": "verifier", "created_at": iso(),
                                                "payload": {"updates": [{"id": "L-1a2b3c", "platform": "android", "status": "PASS"}]}})
    with pytest.raises(HarnessError, match="no executor result"):
        state.merge_proposal(run_dir, run_dir / "proposals/bad.json", deployed)
    write_json(run_dir / "proposals/bad.json", {"schema_version": 1, "kind": "status", "role": "verifier", "created_at": iso(),
                                                "payload": {"updates": [{"id": "L-1a2b3c", "platform": "ios", "status": "OK"}]}})
    with pytest.raises(HarnessError, match="invalid"):
        state.merge_proposal(run_dir, run_dir / "proposals/bad.json", deployed)


def test_plan_proposal_must_follow_the_oracle_rules(run_dir, deployed):
    payload = sample_plan_payload()
    payload["cases"][0]["basis"] = "src/Cart.swift:42"
    write_json(run_dir / "proposals/plan.json", {"schema_version": 1, "kind": "plan", "role": "planner", "created_at": iso(), "payload": payload})
    with pytest.raises(HarnessError, match="plan.json is invalid"):
        state.merge_proposal(run_dir, run_dir / "proposals/plan.json", deployed)
    payload = sample_plan_payload()
    payload["cases"][0]["automation"] = "partial"
    write_json(run_dir / "proposals/plan.json", {"schema_version": 1, "kind": "plan", "role": "planner", "created_at": iso(), "payload": payload})
    with pytest.raises(HarnessError, match="automation_ref"):
        state.merge_proposal(run_dir, run_dir / "proposals/plan.json", deployed)


def test_requests_risk_sessions_budget_and_summary(run_dir, deployed):
    write_json(run_dir / "requests/provenance.json", {"schema_version": 1, "role": "provenance", "reason": "two candidate builds",
                                                      "inputs": ["build-provenance.json"], "outputs": ["build-provenance.json"],
                                                      "requested_by": "provenance.py", "created_at": iso(), "status": "open"})
    assert [name for name, _ in state.list_requests(run_dir, deployed)] == ["provenance.json"]
    state.resolve_request(run_dir, "provenance.json", "done", "tester picked build 45", deployed)
    assert state.list_requests(run_dir, deployed) == []
    with pytest.raises(HarnessError):
        state.resolve_request(run_dir, "provenance.json", "maybe", "x", deployed)
    entry = state.accept_risk(run_dir, "Android checkout not run", ["L-1a2b3c"], ["android"], "Tester", "https://jira/x", deployed)
    assert entry["scope"]["platforms"] == ["android"]
    state.add_session(run_dir, "superagent", "s-1", "main", "/tmp/t.jsonl", deployed)
    state.add_session(run_dir, "superagent", "s-1", "main", root=deployed)
    assert len(state.load(run_dir, "run.json", deployed)["sessions"]) == 1
    exceeded = state.set_budget_usage(run_dir, {"tokens": 5_000_000, "cost_usd": 1.0, "minutes": 10.0,
                                                "measured_at": iso(), "source": "transcripts"}, deployed)
    assert exceeded == ["tokens"]
    text = state.summary(run_dir, deployed)
    assert "EXCEEDED" in text and "Plan: empty" in text
    assert json.loads(state.to_json({"a": 1})) == {"a": 1}
    assert read_json(run_dir / "risk-acceptance.json")["revision"] == 2


GATEWAY_DOWN = {"status": "BLOCKED", "reason": "Gateway is unavailable (GET failed: URLError: CERTIFICATE_VERIFY_FAILED)",
                "unblock": "Gateway answers its check; owner: Backend team"}


def test_lift_removes_only_env_check_presets_and_logs_each(exec_run, deployed):
    state.preset_results(exec_run, "android", [dict(GATEWAY_DOWN, id="L-aaaa01")], deployed)  # before 0.2.5: unmarked
    state.preset_results(exec_run, "android", [dict(GATEWAY_DOWN, id="L-aaaa02")], deployed, source="envcheck")
    state.preset_results(exec_run, "android", [dict(GATEWAY_DOWN, id="L-aaaa03")], deployed, source="envcheck")
    state.preset_results(exec_run, "android", [{"id": "L-aaaa04", "status": "BLOCKED", "reason": "Device farm is down",
                                                "unblock": "farm answers"}], deployed)
    results = {s["id"]: s for s in state.load(exec_run, "run-results.json", deployed)["scenarios"]}
    assert results["L-aaaa02"]["preset_source"] == "envcheck" and "preset_source" not in results["L-aaaa01"]

    lifted = state.lift_presets(exec_run, {"L-aaaa03"}, ["Gateway"], deployed)  # L-aaaa03 is still blocked
    assert [(item["id"], item["platform"]) for item in lifted] == [("L-aaaa01", "android"), ("L-aaaa02", "android")]
    remaining = {s["id"]: s for s in state.load(exec_run, "run-results.json", deployed)["scenarios"]}
    assert set(remaining) == {"L-aaaa03", "L-aaaa04"}  # a BLOCKED for another reason stays
    audit = [m for m in state.load(exec_run, "run.json", deployed)["merges"] if m["source"] == "env-check.json"]
    assert [m["target"] for m in audit] == ["run-results.json", "run-results.json"]
    assert audit[0]["note"].startswith("gate 31 preset lifted: L-aaaa01 on android") and "Gateway is unavailable" in audit[0]["note"]
    assert state.lift_presets(exec_run, {"L-aaaa03"}, ["Gateway"], deployed) == []  # nothing left to lift, no write


def test_lift_spares_other_preset_statuses_and_a_reused_preset(exec_run, deployed):
    state.preset_results(exec_run, "android", [{"id": "L-aaaa01", "status": "NOT_RUN", "subtype": "out_of_scope",
                                                "reason": "Gateway is unavailable in this run"}], deployed)
    state.preset_results(exec_run, "android", [dict(GATEWAY_DOWN, id="L-aaaa02")], deployed, source="envcheck")
    # The tester's later skip of the same case replaces the env check preset and its mark.
    state.preset_results(exec_run, "android", [dict(GATEWAY_DOWN, id="L-aaaa02", reason="Tester: out of reach")], deployed)
    assert state.lift_presets(exec_run, set(), ["Gateway"], deployed) == []
    assert len(state.load(exec_run, "run-results.json", deployed)["scenarios"]) == 2
    with pytest.raises(HarnessError, match="preset source"):
        state.preset_results(exec_run, "android", [dict(GATEWAY_DOWN, id="L-aaaa03")], deployed, source="guess")
