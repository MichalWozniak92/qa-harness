"""Build step 3: automation index, Maestro runner, execution queue, orders (gate 21), merge with the ledger, status,
quick stop (gate 18) and interrupted batches."""
import json

import pytest

from conftest import set_profile, write_json
from exec_fakes import FakeDevice
from scripts import automation_index, devices, env_check, exec_queue, execution_ledger, maestro_run, state, validate_orders
from scripts.common import HarnessError, iso, read_json


@pytest.fixture
def reserved(exec_run, deployed):
    fake = FakeDevice()
    devices.reserve(exec_run, "android", None, deployed, fake)
    return fake


def test_automation_index_from_flow_headers(exec_run, deployed):
    index = automation_index.load(deployed)
    full, partial = index["entries"]["L-aaaa01"], index["entries"]["L-aaaa02"]
    assert full["status"] == "full" and full["path"] == "automation/maestro/flows/settings/toggles.yaml"
    assert full["prefix"] == ["automation/maestro/subflows/open_settings.yaml"]
    assert partial["continuation_step"] == 3 and partial["continuation_state"].startswith("Settings shows")
    assert automation_index.plan_differences(deployed, state.load(exec_run, "plan.json", deployed)) == []
    automation_index.mark_green(deployed, "L-aaaa01", "1.0.1 (22)")
    assert automation_index.build(deployed)["entries"]["L-aaaa01"]["last_green_build"] == "1.0.1 (22)"


def test_automation_index_rejects_bad_headers(deployed):
    bad = deployed / "automation/maestro/flows/x.yaml"
    bad.parent.mkdir(parents=True)
    bad.write_text("# qa-case: L-aaaa09\n# qa-automation: partial\nappId: x\n")
    with pytest.raises(HarnessError, match="continuation"):
        automation_index.build(deployed)
    bad.write_text("# qa-case: CASE-1\nappId: x\n")
    with pytest.raises(HarnessError, match="local case ID"):
        automation_index.build(deployed)
    bad.write_text("# qa-case: L-aaaa09\n# qa-automation: sometimes\n")
    with pytest.raises(HarnessError, match="full or partial"):
        automation_index.build(deployed)
    bad.write_text("# qa-case: L-aaaa09\n")
    (deployed / "automation/maestro/flows/y.yaml").write_text("# qa-case: L-aaaa09\n")
    with pytest.raises(HarnessError, match="two flows"):
        automation_index.build(deployed)
    with pytest.raises(HarnessError, match="missing"):
        automation_index.load(deployed / "nowhere")


def test_maestro_full_prefix_and_failure(exec_run, deployed, reserved):
    result = maestro_run.run(exec_run, "L-aaaa01", "android", False, deployed, reserved)
    assert result["status"] == "PASS" and (exec_run / result["junit"]).is_file() and result["report"]["tests"] == 1
    argv = next(c for c in reserved.calls if c[0] == "maestro")
    assert argv[argv.index("--udid") + 1] == "SERIAL123" and "APP_ID=com.fixture.shop.staging" in argv
    assert ["agent-device", "close", "--session", devices.agent_device_session(exec_run.name, "android")] in reserved.calls
    assert automation_index.lookup(deployed, "L-aaaa01")["last_green_build"] == "1.0.1 (22)"
    prefix = maestro_run.run(exec_run, "L-aaaa02", "android", True, deployed, reserved)
    assert prefix["mode"] == "prefix" and prefix["continuation_step"] == 3
    reserved.maestro_pass = False
    failed = maestro_run.run(exec_run, "L-aaaa01", "android", False, deployed, reserved)
    assert failed["status"] == "FAIL" and "Element not found" in failed["report"]["message"]
    with pytest.raises(HarnessError, match="only partial flows"):
        maestro_run.run(exec_run, "L-aaaa01", "android", True, deployed, reserved)
    with pytest.raises(HarnessError, match="partial: run it with --prefix"):
        maestro_run.run(exec_run, "L-aaaa02", "android", False, deployed, reserved)
    with pytest.raises(HarnessError, match="status none"):
        maestro_run.run(exec_run, "L-aaaa03", "android", False, deployed, reserved)
    assert maestro_run.parse_junit(exec_run / "missing.xml")["message"] == "no JUnit report"


def test_queue_orders_and_validation(exec_run, deployed, reserved):
    queue = exec_queue.build_queue(exec_run, deployed)
    assert [(b["id"], b["executor"], b["cases"]) for b in queue] == [
        ("android-b1", "exec-android", ["L-aaaa01", "L-aaaa02"]), ("android-b2", "exec-android", ["L-aaaa03"]),
        ("android-b3", "exec-manual", ["L-aaaa04"])]
    run = state.load(exec_run, "run.json", deployed)
    assert exec_queue.next_batch(run)["id"] == "android-b1"
    order = exec_queue.write_order(exec_run, "android-b1", deployed, carry=["Use the left tab"])
    assert {c["id"]: c["run_as"] for c in order["cases"]} == {"L-aaaa01": "maestro", "L-aaaa02": "prefix+agent"}
    assert order["session_setup"] and not order["cleanup"] and order["carry_over"] == ["Use the left tab"]
    assert order["limits"]["context_threshold_tokens"] == 150000 and order["limits"]["minutes"] >= 10
    md = (exec_run / "orders/exec-android-b1.md").read_text()
    assert "## Carry over" in md and "Use the left tab" in md and "continue from step 3" in md
    assert validate_orders.check(exec_run, exec_run / "orders/exec-android-b1.md", deployed) == []
    run = state.load(exec_run, "run.json", deployed)
    assert run["batches"][0]["status"] == "ordered" and run["batches"][0]["result"] == "results/exec-android-b1.json"
    assert exec_queue.write_order(exec_run, "android-b2", deployed)["session_setup"]  # nothing set up yet
    state.update_batch(exec_run, "android-b1", {"status": "done"}, deployed)
    write_json(exec_run / "logs/baseline-boot-android.json", {"checked_at": iso(), "status": "ok"})  # b1's session setup
    devices.note(exec_run, "android", "stay_on_while_plugged_in", "0", "2", by="script", root=deployed)
    last = exec_queue.write_order(exec_run, "android-b2", deployed)
    assert last["cleanup"] and not last["session_setup"] and last["setup_targets"] == []
    with pytest.raises(HarnessError, match="not in the queue"):
        exec_queue.write_order(exec_run, "android-b9", deployed)


def test_any_of_case_gets_one_random_option_per_run_and_execution_notes_stay_out_of_the_case_file(exec_run, deployed, reserved):
    """Tester, step 5: a behaviour that is the same for every toggle is one case ("any toggle"), a different toggle
    each time; executor details are not part of the case the tester reads."""
    from scripts import testcase_files, verify_order
    plan = state.load(exec_run, "plan.json", deployed)
    case = next(c for c in plan["cases"] if c["id"] == "L-aaaa03")
    options = ["Order updates", "Promotions & offers", "Celebration Reminders"]
    case.update(any_of={"name": "toggle", "options": options}, execution_notes="debug menu: proxy on before step 1")
    state.save(exec_run, "plan.json", plan, deployed)
    exec_queue.build_queue(exec_run, deployed)
    state.update_batch(exec_run, "android-b1", {"status": "done"}, deployed)
    order = exec_queue.write_order(exec_run, "android-b2", deployed)
    pick = next(c for c in order["cases"] if c["id"] == "L-aaaa03")["any_pick"]
    assert pick["option"] in options and pick == exec_queue.any_pick(exec_run.name, case, "android")
    md = (exec_run / "orders/exec-android-b2.md").read_text()
    assert f"Any toggle: use **{pick['option']}** in this run" in md and "Execution notes: debug menu" in md
    assert validate_orders.check(exec_run, exec_run / "orders/exec-android-b2.md", deployed) == []
    seen = {exec_queue.any_pick(f"2026120{n}T000000Z-000{n}", case, "android")["option"] for n in range(1, 10)}
    assert len(seen) > 1  # a different option across runs
    assert exec_queue.any_pick("r", {"id": "L-x"}, "ios") is None
    text = testcase_files.render(case)
    assert "debug menu" not in text and "Execution notes" not in text
    lines = verify_order._row_block(exec_run, {"id": "L-aaaa03", "platform": "android", "status": "PASS",
                                               "executed_by": "agent"}, case, {"result": "ok"}, run_id=exec_run.name)
    assert any(f"the order named **{pick['option']}**" in line for line in lines)


def test_order_validator_catches_violations(exec_run, deployed, reserved):
    exec_queue.build_queue(exec_run, deployed)
    exec_queue.write_order(exec_run, "android-b1", deployed)
    md, twin = exec_run / "orders/exec-android-b1.md", exec_run / "orders/exec-android-b1.json"
    order = json.loads(twin.read_text())
    order["cases"][0]["run_as"] = "agent"
    order["cases"][1].update(continuation_state=None)
    order["cases"][1]["executor"] = "tester"
    twin.write_text(json.dumps(order))
    md.write_text(md.read_text() + "\n## Conversation\n\nThe tester said yesterday...\n")
    problems = validate_orders.check(exec_run, md, deployed)
    assert any("full automation but runs as agent" in p for p in problems)
    assert any("sections must be exactly" in p for p in problems)
    assert any("tester's case in an agent order" in p for p in problems)
    order["cases"][0].update(run_as="agent", agent_reason="Maestro cannot reach the native dialog")
    order["cases"][1].update(executor="agent", continuation_state=None, run_as="prefix+agent")
    twin.write_text(json.dumps(order))
    problems = validate_orders.check(exec_run, md, deployed)
    assert not any("full automation" in p for p in problems) and any("partial without prefix" in p for p in problems)
    order["result_path"] = "elsewhere/x.json"
    twin.write_text(json.dumps(order))
    assert any("results/" in p for p in validate_orders.check(exec_run, md, deployed))
    twin.write_text("{}")
    assert validate_orders.check(exec_run, md, deployed)[0].startswith("json:")
    assert "JSON twin" in validate_orders.check(exec_run, exec_run / "orders/none.md", deployed)[0]


def test_plan_index_difference_needs_the_tester(exec_run, deployed, reserved):
    (deployed / "automation/maestro/flows/settings/toggles.yaml").unlink()
    automation_index.build(deployed)
    exec_queue.build_queue(exec_run, deployed)
    with pytest.raises(HarnessError, match="re-accepts the plan"):
        exec_queue.write_order(exec_run, "android-b1", deployed)
    plan = state.reopen_plan(exec_run, "Tester", "automation index changed", deployed)
    assert plan["status"] == "proposed"
    with pytest.raises(HarnessError, match="Only an accepted"):
        state.reopen_plan(exec_run, "Tester", "again", deployed)
    proposal = automation_index.propose_plan(deployed, exec_run)
    assert proposal == {"proposal": "proposals/plan-2.json", "changed": ["L-aaaa01"]}
    state.merge_proposal(exec_run, exec_run / proposal["proposal"], deployed)
    revised = {c["id"]: c for c in state.load(exec_run, "plan.json", deployed)["cases"]}
    assert revised["L-aaaa01"]["automation"] == "none" and "automation_ref" not in revised["L-aaaa01"]
    assert revised["L-aaaa02"]["continuation_step"] == 3
    state.accept_plan(exec_run, "Tester", deployed)
    assert automation_index.plan_differences(deployed, state.load(exec_run, "plan.json", deployed)) == []



def _result(run_dir, batch=1, cases=None, executor="exec-android", returned=()):
    return {"schema_version": 1, "run_id": run_dir.name, "batch": batch, "executor": executor, "platform": "android",
            "device": {"name": "Pixel 7", "os_version": "17", "build": "1.0.1 (22)"}, "cases": cases or [],
            "returned": list(returned), "carry_over": ["App left on Settings"], "usage": {"minutes": 3}}


def _case(case_id, status="PASS", by="agent", evidence=None, attempts=None):
    now = iso()
    return {"id": case_id, "status": status, "executed_by": by, "evidence": evidence if evidence is not None else [],
            "attempts": attempts or [{"start": now, "end": now, "status": status}]}


def test_merge_writes_no_ledger_rows_and_enforces_the_retry(exec_run, deployed, reserved):
    exec_queue.build_queue(exec_run, deployed)
    exec_queue.write_order(exec_run, "android-b1", deployed)
    shot = exec_run / "screenshots/L-aaaa01-x-pass.png"
    shot.write_bytes(b"png")
    single_fail = _case("L-aaaa02", "FAIL", evidence=["screenshots/L-aaaa01-x-pass.png"])
    write_json(exec_run / "results/exec-android-b1.json", _result(exec_run, cases=[_case("L-aaaa01", by="maestro",
                                                                  evidence=["screenshots/L-aaaa01-x-pass.png"]), single_fail]))
    with pytest.raises(HarnessError, match="needs one retry"):
        state.merge_result(exec_run, exec_run / "results/exec-android-b1.json", deployed)
    now = iso()
    retried_pass = dict(single_fail, status="PASS", attempts=[{"start": now, "end": now, "status": "FAIL"},
                                                             {"start": now, "end": now, "status": "PASS", "retry": True}])
    write_json(exec_run / "results/exec-android-b1.json", _result(exec_run, cases=[retried_pass]))
    with pytest.raises(HarnessError, match="does not erase the failure"):
        state.merge_result(exec_run, exec_run / "results/exec-android-b1.json", deployed)
    missing = _case("L-aaaa02", "PASS", evidence=["screenshots/none.png"])
    write_json(exec_run / "results/exec-android-b1.json", _result(exec_run, cases=[
        _case("L-aaaa01", by="maestro", evidence=["screenshots/L-aaaa01-x-pass.png"]), missing]))
    outcome = state.merge_result(exec_run, exec_run / "results/exec-android-b1.json", deployed)
    # since build step 5 the ledger row follows the Verifier's final status, never the executor merge
    assert outcome["ledger_rows"] == 0 and outcome["downgraded_no_evidence"] == ["L-aaaa02"]
    results = {s["id"]: s for s in state.load(exec_run, "run-results.json", deployed)["scenarios"]}
    assert results["L-aaaa02"]["status"] == "INCONCLUSIVE" and results["L-aaaa02"]["subtype"] == "no_evidence"
    assert results["L-aaaa01"]["timing"]["attempts"] == 1
    assert execution_ledger.read(deployed) == []
    assert state.load(exec_run, "run.json", deployed)["batches"][0]["status"] == "done"
    assert execution_ledger.candidates(deployed) == []
    assert state.merge_result(exec_run, exec_run / "results/exec-android-b1.json", deployed)["ledger_rows"] == 0


def test_rule_of_three_counts_only_verified_rows_on_distinct_builds(deployed):
    builds = [("1", "ios", True), ("1", "android", True), ("2", "ios", True), ("4", "ios", False)]
    rows = [{"case_id": "L-bbbb01", "executed_at": iso(), "build": b, "platform": p, "executed_by": "agent", "status": "PASS",
             "run_id": f"r{n}", "steps_hash": "abcdef123456", "verified": v, "batch": 1} for n, (b, p, v) in enumerate(builds)]
    execution_ledger.append(deployed, rows)
    assert execution_ledger.candidates(deployed) == []
    execution_ledger.append(deployed, [dict(rows[0], build="3", run_id="r9")])
    assert execution_ledger.candidates(deployed)[0]["builds"] == ["1", "2", "3"]
    assert execution_ledger.summary(deployed)["unverified"] == 1
    with pytest.raises(HarnessError, match="ledger row"):
        execution_ledger.append(deployed, [{"case_id": "x"}])


def test_finalize_preset_status_and_quick_stop(exec_run, deployed, reserved):
    exec_queue.build_queue(exec_run, deployed)
    exec_queue.write_order(exec_run, "android-b1", deployed)
    shot = exec_run / "screenshots/L-aaaa02-x-s1.png"
    shot.write_bytes(b"png")
    now = iso()
    write_json(exec_run / "results/exec-android-b1.json", _result(exec_run, cases=[
        _case("L-aaaa02", "FAIL", evidence=["screenshots/L-aaaa02-x-s1.png"],
              attempts=[{"start": now, "end": now, "status": "FAIL"}, {"start": now, "end": now, "status": "FAIL", "retry": True}])]))
    result = exec_queue.finalize(exec_run, "android-b1", "batch_limit", "time limit", deployed)
    assert [c["status"] for c in result["cases"]] == ["FAIL", "NOT_RUN"]
    state.merge_result(exec_run, exec_run / "results/exec-android-b1.json", deployed)
    assert exec_queue.quick_stop(exec_run, "android-b1", deployed)[0].startswith("L-aaaa02 (P0)")
    assert exec_queue.quick_stop(exec_run, "android-b9", deployed) == []
    assert state.preset_results(exec_run, "android", [{"id": "L-aaaa03", "status": "NOT_RUN", "subtype": "out_of_scope",
                                                       "reason": "needs build step 8 mocks"}], deployed) == 1
    run = state.load(exec_run, "run.json", deployed)
    assert next(b for b in run["batches"] if b["id"] == "android-b2")["status"] == "cancelled"
    with pytest.raises(HarnessError, match="unblock"):
        state.preset_results(exec_run, "android", [{"id": "L-aaaa04", "status": "BLOCKED", "reason": "x"}], deployed)
    with pytest.raises(HarnessError, match="executed result"):
        state.preset_results(exec_run, "android", [{"id": "L-aaaa02", "status": "NOT_RUN", "reason": "x"}], deployed)
    report = exec_queue.status(exec_run, deployed)
    android = report["platforms"]["android"]
    assert android["counts"]["FAIL"] == 1 and android["counts"]["NOT_RUN"] == 2 and android["remaining"] == 1
    text = exec_queue.render_status(report)
    assert "| android | 4 | 0 | 1 |" in text and "android-b3 exec-manual pending" in text
    with pytest.raises(HarnessError, match="has no order"):
        exec_queue.finalize(exec_run, "android-b3", "batch_limit", "x", deployed)


def test_an_order_with_a_code_word_next_to_a_number_stays_valid(exec_run, deployed, reserved):
    # Decision 2026-12-03: the carry-over "Discount code ..." followed the limits and the code masking replaced the token threshold
    exec_queue.build_queue(exec_run, deployed)
    order = exec_queue.write_order(exec_run, "android-b1", deployed, carry=["Discount code SAVE20 was removed"])
    assert isinstance(order["limits"]["context_threshold_tokens"], int)
    assert order["carry_over"][-1] == "Discount code SAVE20 was removed"


def test_tester_notes_reach_every_later_order(exec_run, deployed, reserved):
    # Decision 2026-12-03: exec drive writes its orders without --note, so a discount code the tester gave never reached them
    notes = state.add_tester_note(exec_run, "Discount code on staging: SAVE20 (20% off)", "Tester", root=deployed)
    state.add_tester_note(exec_run, "The iPhone keeps its proxy", "Tester", platform="android", root=deployed)
    assert [n["text"] for n in notes] == ["Discount code on staging: SAVE20 (20% off)"]
    exec_queue.build_queue(exec_run, deployed)
    order = exec_queue.write_order(exec_run, "android-b1", deployed, notes=["one batch only"])
    assert order["notes"] == ["one batch only", "From the tester (Tester): Discount code on staging: SAVE20 (20% off)",
                              "From the tester (Tester): The iPhone keeps its proxy"]
    assert "SAVE20" in (exec_run / "orders/exec-android-b1.md").read_text()
    with pytest.raises(HarnessError, match="not a platform of this run"):
        state.add_tester_note(exec_run, "x", "Tester", platform="ios", root=deployed)
    with pytest.raises(HarnessError, match="one-time code"):
        state.add_tester_note(exec_run, "the sign-in code 482913", "Tester", root=deployed)
    with pytest.raises(HarnessError, match="needs text"):
        state.add_tester_note(exec_run, "  ", "Tester", root=deployed)


def test_returned_cases_go_back_into_the_queue(exec_run, deployed, reserved):
    exec_queue.build_queue(exec_run, deployed)
    exec_queue.write_order(exec_run, "android-b1", deployed)
    write_json(exec_run / "results/exec-android-b1.json", _result(exec_run, returned=[{"id": "L-aaaa01", "reason": "tooling"},
                                                                                       {"id": "L-aaaa02", "reason": "tooling"}]))
    state.update_batch(exec_run, "android-b1", {"status": "running"}, deployed)
    assert [b["id"] for b in exec_queue.build_queue(exec_run, deployed)] == ["android-b1", "android-b2", "android-b3"]
    state.merge_result(exec_run, exec_run / "results/exec-android-b1.json", deployed)
    queue = exec_queue.build_queue(exec_run, deployed)
    assert [(b["id"], b["status"], b["cases"]) for b in queue][:2] == [("android-b1", "interrupted", ["L-aaaa01", "L-aaaa02"]),
                                                                      ("android-b2", "pending", ["L-aaaa01", "L-aaaa02"])]
    order = exec_queue.write_order(exec_run, "android-b2", deployed)
    assert order["session_setup"] and order["carry_over"] == ["App left on Settings"]


def test_carry_over_gathers_every_earlier_batch_of_the_executor(exec_run):
    # First demo: a tip from batch 6 (how to open the debug menu) was gone by batch 9, since only the previous batch's
    # carry_over reached the order.
    def batch(number, executor="exec-android", result=True):
        name = f"exec-{'manual-android' if executor == 'exec-manual' else 'android'}-b{number}.json"
        return {"id": f"android-b{number}", "platform": "android", "executor": executor, "number": number,
                "result": f"results/{name}" if result else None}
    run = {"batches": [batch(1), batch(2), batch(3, "exec-manual"), batch(4), batch(5, result=False)]}
    (exec_run / "results").mkdir(exist_ok=True)
    for number, executor, carry in ((1, "exec-android", ["Open the debug menu at 540,1200", "App left on Settings"]),
                                    (2, "exec-android", ["App left on Settings", "Use the left tab"]),
                                    (3, "exec-manual", ["Tester note"])):
        write_json(exec_run / run["batches"][number - 1]["result"], {"carry_over": carry})
    assert exec_queue.earlier_carry_over(exec_run, run, run["batches"][4]) == [
        "Open the debug menu at 540,1200", "App left on Settings", "Use the left tab"]  # batch 4 has no result file
    assert exec_queue.earlier_carry_over(exec_run, run, run["batches"][0]) == []


def test_manual_batch_waits_for_agent_batches_and_budget_limits(exec_run, deployed, reserved):
    exec_queue.build_queue(exec_run, deployed)
    for batch in ("android-b1", "android-b2"):
        state.update_batch(exec_run, batch, {"status": "done"}, deployed)
    assert exec_queue.next_batch(state.load(exec_run, "run.json", deployed))["id"] == "android-b3"
    budget = state.set_budget_limits(exec_run, "Tester", cost_usd=40.0, minutes=300, root=deployed)
    assert budget["limits"]["cost_usd"] == 40.0
    assert state.load(exec_run, "run.json", deployed)["consents"][-1]["action"] == "budget-limits"
    assert exec_queue.minutes_between("2026-11-30T10:00:00Z", "2026-11-30T10:30:00Z") == 30
    with pytest.raises(HarnessError, match="not in the queue"):
        state.update_batch(exec_run, "android-b9", {}, deployed)


GATEWAY = {"service": "Gateway", "environment": "staging", "mode": "real", "owner": "Backend team",
           "check": {"type": "http_get", "url": "https://gateway.staging.example.com/health"}}


def test_executed_results_and_executor_blocked_are_never_lifted(exec_run, deployed, reserved):
    set_profile(deployed, env_dependencies=[GATEWAY])
    exec_queue.build_queue(exec_run, deployed)
    exec_queue.write_order(exec_run, "android-b1", deployed)
    (exec_run / "screenshots/L-aaaa01-x-pass.png").write_bytes(b"png")
    executor_blocked = dict(_case("L-aaaa02", "BLOCKED"), reason="Gateway is unavailable (spinner never ends)",
                            unblock="Gateway answers; owner: Backend team")
    write_json(exec_run / "results/exec-android-b1.json", _result(exec_run, cases=[
        _case("L-aaaa01", by="maestro", evidence=["screenshots/L-aaaa01-x-pass.png"]), executor_blocked]))
    state.merge_result(exec_run, exec_run / "results/exec-android-b1.json", deployed)
    assert state.lift_presets(exec_run, set(), ["Gateway"], deployed) == []
    # The dependency fails again: env check presets only the cases without a result and keeps the executor's.
    down = env_check.check(exec_run, deployed, getter=lambda url, headers: 503)
    outcome = env_check.apply(exec_run, down, deployed)
    assert outcome["preset"] == 2 and sorted(k["id"] for k in outcome["kept"]) == ["L-aaaa01", "L-aaaa02"]
    results = {s["id"]: s for s in state.load(exec_run, "run-results.json", deployed)["scenarios"]}
    assert results["L-aaaa01"]["status"] == "PASS" and results["L-aaaa02"]["reason"].startswith("Gateway is unavailable (spinner")
    up = env_check.apply(exec_run, env_check.check(exec_run, deployed, getter=lambda url, headers: 200), deployed)
    assert sorted(item["id"] for item in up["lifted"]) == ["L-aaaa03", "L-aaaa04"]
    assert {s["id"] for s in state.load(exec_run, "run-results.json", deployed)["scenarios"]} == {"L-aaaa01", "L-aaaa02"}


def test_queue_follows_the_plans_execution_order_inside_a_batch(deployed):
    from conftest import exec_plan_payload, write_flows
    from scripts import run_folder

    write_flows(deployed)
    automation_index.build(deployed)
    run = run_folder.create_run(deployed, "QAT-124", platforms=["android"])
    payload = dict(exec_plan_payload(), execution_order=["L-aaaa03", "L-aaaa02", "L-aaaa01"])
    write_json(run / "proposals/plan-1.json", {"schema_version": 1, "kind": "plan", "role": "planner", "created_at": iso(),
                                               "payload": payload, "summary": "plan"})
    state.merge_proposal(run, run / "proposals/plan-1.json", deployed)
    state.accept_plan(run, "Tester", deployed)
    queue = exec_queue.build_queue(run, deployed)
    # A chained batch runs in the plan's order, not by ID; batch numbers still decide the groups.
    assert [(b["id"], b["cases"]) for b in queue if b["executor"] == "exec-android"] == [
        ("android-b1", ["L-aaaa02", "L-aaaa01"]), ("android-b2", ["L-aaaa03"])]


def test_build_queue_picks_lifted_cases_again(exec_run, deployed):
    set_profile(deployed, env_dependencies=[GATEWAY])
    exec_queue.build_queue(exec_run, deployed)
    env_check.apply(exec_run, env_check.check(exec_run, deployed, getter=lambda url, headers: 503), deployed)
    assert [b for b in exec_queue.build_queue(exec_run, deployed) if b["status"] == "pending"] == []  # all preset BLOCKED
    env_check.apply(exec_run, env_check.check(exec_run, deployed, getter=lambda url, headers: 200), deployed)
    pending = [b for b in exec_queue.build_queue(exec_run, deployed) if b["status"] == "pending"]
    assert sorted(c for b in pending for c in b["cases"]) == ["L-aaaa01", "L-aaaa02", "L-aaaa03", "L-aaaa04"]
    assert [b["id"] for b in pending] == ["android-b4", "android-b5", "android-b6"]  # after the cancelled b1-b3


def test_execution_needs_an_accepted_plan(run_dir, deployed):
    with pytest.raises(HarnessError, match="accepted plan"):
        exec_queue.build_queue(run_dir, deployed)


def test_blocked_before_any_try_and_mocked_data_merge(exec_run, deployed, reserved):
    exec_queue.build_queue(exec_run, deployed)
    exec_queue.write_order(exec_run, "android-b1", deployed)
    shot = exec_run / "screenshots/L-aaaa01-x-pass.png"
    shot.write_bytes(b"png")
    now = iso()
    blocked = {"id": "L-aaaa02", "status": "BLOCKED", "executed_by": "agent", "attempts": [], "evidence": [],
               "reason": "the HTTP 500 rule is not prepared", "unblock": "a qa- Proxyman rule (build step 8)"}
    mocked = dict(_case("L-aaaa01", by="maestro", evidence=["screenshots/L-aaaa01-x-pass.png"]), data_mode="Mocked FE")
    mocked["attempts"][0]["first_failure_step"] = 2
    write_json(exec_run / "results/exec-android-b1.json", _result(exec_run, cases=[mocked, blocked]))
    outcome = state.merge_result(exec_run, exec_run / "results/exec-android-b1.json", deployed)
    assert outcome["ledger_rows"] == 0
    scenarios = {s["id"]: s for s in state.load(exec_run, "run-results.json", deployed)["scenarios"]}
    assert scenarios["L-aaaa01"]["data_mode"] == "Mocked FE" and "timing" not in scenarios["L-aaaa02"]
    empty_pass = _case("L-aaaa01", evidence=["screenshots/L-aaaa01-x-pass.png"])
    empty_pass["attempts"] = []
    write_json(exec_run / "results/exec-android-b1.json", _result(exec_run, cases=[empty_pass]))
    with pytest.raises(HarnessError, match="fewer than 1"):
        state.merge_result(exec_run, exec_run / "results/exec-android-b1.json", deployed)


def test_preset_of_a_ui_state_case_has_no_state_check(exec_run, deployed):
    """Build step 4 demo: `qa.py exec skip` on a ui+state case failed (a state check block pasted into the presets). A
    status decided before any execution has no state check and no checked scope."""
    plan = state.load(exec_run, "plan.json", deployed)
    plan["cases"][2]["assertion_scope"] = "ui+state"
    state.save(exec_run, "plan.json", plan, deployed)
    count = state.preset_results(exec_run, "android", [{"id": plan["cases"][2]["id"], "status": "NOT_RUN",
                                                        "subtype": "out_of_scope", "reason": "Proxyman rules in build step 8"}],
                                 deployed)
    scenario = next(s for s in state.load(exec_run, "run-results.json", deployed)["scenarios"] if s["id"] == plan["cases"][2]["id"])
    assert count == 1 and scenario["status"] == "NOT_RUN" and "state_check" not in scenario and "checked_scope" not in scenario


def test_a_case_never_tried_merges_without_executed_by(exec_run, deployed, reserved):
    """0.5.10: an executor returned BLOCKED cases it never started without executed_by; the merge refused them."""
    exec_queue.build_queue(exec_run, deployed)
    exec_queue.write_order(exec_run, "android-b1", deployed)
    blocked = {"id": "L-aaaa02", "status": "BLOCKED", "reason": "setup not doable: the Proxyman rule is missing",
               "unblock": "create the rule", "attempts": [], "evidence": []}
    write_json(exec_run / "results/exec-android-b1.json", _result(exec_run, cases=[blocked]))
    state.merge_result(exec_run, exec_run / "results/exec-android-b1.json", deployed)
    row = next(s for s in state.load(exec_run, "run-results.json", deployed)["scenarios"] if s["id"] == "L-aaaa02")
    assert row["status"] == "BLOCKED" and row["executed_by"] == "agent"
    tried = dict(_case("L-aaaa02", "FAIL"), executed_by=None)
    tried.pop("executed_by")
    from scripts.jsonschema_lite import validate
    schema = read_json(deployed / "config/exec-result.schema.json")
    assert any("executed_by" in e for e in validate(_result(exec_run, cases=[tried]), schema))


def _batches(run_dir, root):
    return [(b["id"], b.get("group"), b["status"], b["cases"]) for b in state.load(run_dir, "run.json", root)["batches"]]


def test_rebuilding_one_platform_keeps_the_other_platforms_pending_batches(both_run, deployed):
    """A deployment's report of 2026-12-06: `exec plan --platform android --repeat ...` dropped the pending iOS batches
    from run.json; a plain `exec plan` brought them back."""
    before = _batches(both_run, deployed)
    assert [(i, g) for i, g, _, _ in before] == [("ios-b1", "g1"), ("android-b1", "g1"), ("ios-b2", "g2"), ("android-b2", "g2"),
                                                 ("ios-b3", None), ("android-b3", None)]
    state.update_batch(both_run, "ios-b1", {"status": "running"}, deployed)
    state.update_batch(both_run, "android-b1", {"status": "done"}, deployed)
    exec_queue.build_queue(both_run, deployed, ["android"], repeat=["L-aaaa03:android"])
    after = {i: (g, st, c) for i, g, st, c in _batches(both_run, deployed)}
    assert after["ios-b2"] == ("g2", "pending", ["L-aaaa03"]) and after["ios-b3"] == (None, "pending", ["L-aaaa04"])
    # Android's rebuilt groups start right after the running group, beside the kept iOS group, not behind it
    assert after["android-b2"][:2] == ("g2", "pending") and after["android-b3"][:2] == ("g3", "pending")
    assert sorted(i for i in after if i.startswith("ios")) == ["ios-b1", "ios-b2", "ios-b3"]
    assert exec_queue.next_batch(state.load(both_run, "run.json", deployed)) is None  # g2 waits for the running ios-b1
    state.update_batch(both_run, "ios-b1", {"status": "done"}, deployed)
    run = state.load(both_run, "run.json", deployed)
    assert {b["id"] for b in exec_queue.next_group(run)} == {"ios-b2", "android-b2"}


def test_a_rebuilt_platform_never_shares_a_group_with_another_platforms_account(both_run, deployed):
    run = state.load(both_run, "run.json", deployed)
    run["accounts"] = {"ios": "customer A", "android": "customer A"}  # one account on both phones (rule 39)
    state.save(both_run, "run.json", run, deployed)
    exec_queue.build_queue(both_run, deployed)
    full = _batches(both_run, deployed)
    assert {g for i, g, _, _ in full if i.startswith("ios") and g} & {g for i, g, _, _ in full if i.startswith("android") and g} == set()
    state.update_batch(both_run, "ios-b1", {"status": "running"}, deployed)
    exec_queue.build_queue(both_run, deployed, ["android"])
    kept = {g for i, g, st, _ in _batches(both_run, deployed) if i.startswith("ios") and st == "pending" and g}
    rebuilt = {g for i, g, st, _ in _batches(both_run, deployed) if i.startswith("android") and st == "pending" and g}
    assert kept and rebuilt and not kept & rebuilt

