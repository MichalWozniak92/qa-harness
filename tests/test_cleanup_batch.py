"""Decision 2026-12-02 (step 4 demo): a cleanup-only executor batch brings one platform's device back to its state
before the run when the last agent batch did not finish its cleanup; account switches get their own tool calls."""
import json

import pytest

from conftest import set_profile, write_json
from exec_fakes import FakeDevice, FakeHerdr
from scripts import api_run, devices, exec_queue, execution_ledger, herdr_ctl, state, validate_orders
from scripts.common import HarnessError, read_json
from scripts.jsonschema_lite import validate

A, B = "customer A", "customer B"
IDS = {A: "qa+a@example.com", B: "qa+b@example.com"}


@pytest.fixture
def cleanup_run(exec_run, deployed):
    set_profile(deployed, platforms={"android": {"app_ids": {"staging": "com.fixture.shop.staging"}, "proxy_method": "app_debug_menu",
                                                 "debug": {"open": "tap the debug button", "proxy_setting": "proxy field and switch"}}})
    write_json(deployed / "config/test-accounts.local.json", {"accounts": [
        {"alias": A, "identifier": IDS[A], "role": "customer"}, {"alias": B, "identifier": IDS[B], "role": "customer"}]})
    devices.reserve(exec_run, "android", None, deployed, FakeDevice())
    state.assign_account(exec_run, "android", A, deployed)
    exec_queue.build_queue(exec_run, deployed)
    return exec_run


def _finish_agent_batches(run, root):
    for batch in state.load(run, "run.json", root)["batches"]:
        if batch["executor"] == "exec-android":
            state.update_batch(run, batch["id"], {"status": "done"}, root)


def _records(run):
    """A wrote through an API setup and its restore was BLOCKED; B was restored after its last write."""
    (run / "state-checks").mkdir(exist_ok=True)
    write_json(run / "state-checks/L-aaaa02-android-setup.json", {"kind": "setup", "account": A, "platform": "android",
                                                                  "status": "PASS", "checked_at": "2026-12-01T21:44:31Z",
                                                                  "writes": [{"method": "PATCH", "status": 204}]})
    write_json(run / "state-checks/L-aaaa02-ios-setup.json", {"kind": "setup", "account": B, "platform": "ios", "status": "PASS",
                                                              "checked_at": "2026-12-01T22:14:31Z", "writes": [{"method": "PATCH"}]})
    write_json(run / "state-checks/api-ios-restore.json", {"kind": "restore", "account": B, "platform": "ios", "status": "PASS",
                                                           "checked_at": "2026-12-02T09:01:55Z"})
    write_json(run / "state-checks/api-android-restore.json", {"kind": "restore", "account": A, "platform": "android",
                                                               "status": "BLOCKED", "checked_at": "2026-12-02T09:02:01Z"})
    (run / "state-checks/broken.json").write_text("{")
    write_json(run / "state-checks/no-account.json", {"kind": "setup", "writes": [{}]})


def test_cleanup_is_queued_after_the_agent_batches_and_survives_a_rebuild(cleanup_run, deployed):
    run = cleanup_run
    with pytest.raises(HarnessError, match="still has open executor batches"):
        exec_queue.queue_cleanup(run, "android", deployed)
    with pytest.raises(HarnessError, match="not a device platform"):
        exec_queue.queue_cleanup(run, "ios", deployed)
    _finish_agent_batches(run, deployed)
    before = state.load(run, "run.json", deployed)["batches"]
    batch = exec_queue.queue_cleanup(run, "android", deployed, note="android-b2 stopped in cleanup")
    numbers = [b["number"] for b in before if b["platform"] == "android"]
    groups = [int(b["group"][1:]) for b in before if b.get("group")]
    assert batch["kind"] == "cleanup" and batch["cases"] == [] and batch["number"] == max(numbers) + 1
    assert batch["id"] == f"android-b{batch['number']}" and int(batch["group"][1:]) == max(groups) + 1
    with pytest.raises(HarnessError, match="still has open executor batches"):
        exec_queue.queue_cleanup(run, "android", deployed)
    queue = exec_queue.build_queue(run, deployed, repeat=["L-aaaa01"])
    kept = [b for b in queue if b.get("kind") == "cleanup"]
    assert [b["id"] for b in kept] == [batch["id"]] and kept[0]["note"] == "android-b2 stopped in cleanup"
    repeated = [b for b in queue if "L-aaaa01" in b["cases"] and b["status"] == "pending"]
    assert repeated and int(kept[0]["group"][1:]) > max(int(b["group"][1:]) for b in repeated)
    assert len({b["id"] for b in queue}) == len(queue)
    assert "cleanup pending" in " ".join(exec_queue.status(run, deployed)["platforms"]["android"]["batches"])


def test_no_cleanup_batch_after_the_device_is_released(cleanup_run, deployed):
    _finish_agent_batches(cleanup_run, deployed)
    devices.release(cleanup_run, "android", deployed, force=True)
    with pytest.raises(HarnessError, match="was released"):
        exec_queue.queue_cleanup(cleanup_run, "android", deployed)


def test_cleanup_order_comes_from_the_records_without_identifiers(cleanup_run, deployed):
    run = cleanup_run
    _records(run)
    devices.note(run, "android", "account", A, B, root=deployed)
    devices.note(run, "android", "condition:dark_mode", "light", "dark", by="script", root=deployed)
    devices.note(run, "android", "notification_toggles", "on,on,on", "on,off,on", root=deployed)
    devices.note(run, "android", "debug_switch", "off", "on", root=deployed)
    devices.note(run, "android", "debug_switch", None, None, restored=True, root=deployed)
    _finish_agent_batches(run, deployed)
    batch = exec_queue.queue_cleanup(run, "android", deployed, note=f"stopped while {IDS[B]} was signed out")
    order = exec_queue.write_order(run, batch["id"], deployed)
    items = order["cleanup_items"]
    assert order["kind"] == "cleanup" and order["cases"] == [] and order["cleanup"] and order["session_setup"]
    assert [s["key"] for s in items["settings"]] == ["condition:dark_mode", "notification_toggles"]
    assert items["accounts"] == [{"before": A, "after": B}] and order["accounts"] == [A]
    assert items["api_restores"] == [{"account": A, "test": "automation/api/test_restore_customer_a.py", "prepared": False}]
    assert order["limits"]["minutes"] == 15 and order["limits"]["tool_calls"] == 60
    md = (run / order["result_path"].replace("results/", "orders/").replace(".json", ".md")).read_text()
    assert validate_orders.check(run, run / f"orders/exec-android-b{batch['number']}.md", deployed) == []
    run_path = order["run_path"]
    assert f'python3 qa.py device account {run_path} --platform android --alias "{A}"' in md
    assert f"python3 qa.py device note {run_path} --platform android --key account --restored" in md
    assert f'python3 qa.py api restore {run_path} --account "{A}" --platform android' in md and "not prepared" in md
    assert f"python3 qa.py device condition {run_path} --platform android dark_mode --restore" in md
    assert "set it back to `on,on,on`" in md and "debug_switch" not in md
    assert f"python3 qa.py device proxy-confirm {run_path} --platform android --restored" in md
    assert f"python3 qa.py device stay-awake {run_path} --platform android --off" in md and "agent-device close" in md
    assert "Proxy (app_debug_menu) for the API restore only" in md and "no boot check" in md
    assert exec_queue.PERMISSIONS in md and "logout" not in md and "No cases: a cleanup-only batch" in md
    text = md + json.dumps(read_json(run / f"orders/exec-android-b{batch['number']}.json"))
    assert not any(identifier in text for identifier in IDS.values()) and "[account:customer B]" in text
    assert any(l["resource"] == f"account:{A}" for l in state.load(run, "run.json", deployed)["locks"])


def test_cleanup_order_with_nothing_left_and_unknown_account(cleanup_run, deployed):
    run = cleanup_run
    devices.note(run, "android", "account", "unknown", B, root=deployed)
    _finish_agent_batches(run, deployed)
    batch = exec_queue.queue_cleanup(run, "android", deployed)
    order = exec_queue.write_order(run, batch["id"], deployed)
    md = (run / f"orders/exec-android-b{batch['number']}.md").read_text()
    assert order["accounts"] == [] and "outside the run's registry" in md and "API restore" not in md
    assert devices.run_aliases(run, ["android"]) == {A}  # "unknown" is never an alias to sign in
    devices.note(run, "android", "account", None, None, restored=True, root=deployed)
    state.update_batch(run, batch["id"], {"status": "pending"}, deployed)
    md = exec_queue.render_order(exec_queue.write_order(run, batch["id"], deployed))
    assert "nothing else to restore" in md


def test_limits_cleanup_profile_and_account_switches(cleanup_run, deployed):
    run = state.load(cleanup_run, "run.json", deployed)
    agent = {"executor": "exec-android"}
    cases = [{"account": B}, {"account": B}, {"account": "customer C"}]
    base = exec_queue._limits(run, {}, agent, cases, current_account=B)["tool_calls"]
    assert base == 30 + 40 * 3 + 30
    assert exec_queue._limits(run, {}, agent, cases, current_account=A)["tool_calls"] == 30 + 40 * 3 + 60
    assert exec_queue._limits(run, {"exec": {"account_switch_tool_calls": 10}}, agent, cases, A)["tool_calls"] == 30 + 120 + 20
    assert exec_queue._limits(run, {}, {"executor": "exec-manual"}, cases, A)["tool_calls"] == 30 + 120
    assert exec_queue._limits(run, {"batch_limits": {"tool_calls": 99}}, agent, cases, A)["tool_calls"] == 99
    cleanup = {"executor": "exec-android", "kind": "cleanup"}
    assert {k: exec_queue._limits(run, {}, cleanup, [])[k] for k in ("minutes", "tool_calls")} == {"minutes": 15.0, "tool_calls": 60}
    assert exec_queue._limits(run, {"exec": {"cleanup_limits": {"tool_calls": 80}}}, cleanup, [])["tool_calls"] == 80
    # an order after a switch: the device shows B, the cases use the run account A
    devices.note(cleanup_run, "android", "account", A, B, root=deployed)
    order = exec_queue.write_order(cleanup_run, "android-b1", deployed)
    assert order["limits"]["tool_calls"] == 30 + 40 * len(order["cases"]) + 30 and exec_queue.PERMISSIONS in \
        exec_queue.render_order(order)


def _cleanup_result(run, number, **extra):
    data = {"schema_version": 1, "run_id": run.name, "batch": number, "executor": "exec-android", "platform": "android",
            "device": {"name": "Pixel 7", "os_version": "17", "build": "1.0.1 (22)"}, "kind": "cleanup", "cases": [],
            "returned": [], "carry_over": [f"Pixel signed in as {A}"], "usage": {"minutes": 4},
            "cleanup": {"restored": [{"key": "account", "before": A, "now": A, "why": "signed in with the mailbox code"}],
                        "leftovers": [{"key": f"api_restore:{A}", "why": "no valid session token"}]}}
    data.update(extra)
    return data


def test_cleanup_result_merges_without_touching_cases(cleanup_run, deployed):
    run = cleanup_run
    schema = read_json(deployed / "config/exec-result.schema.json")
    case = {"id": "L-aaaa01", "status": "PASS", "executed_by": "agent", "evidence": [], "attempts": []}
    assert validate(_cleanup_result(run, 9, cases=[case]), schema) and validate(_cleanup_result(run, 9, cleanup=None), schema)
    assert validate(_cleanup_result(run, 9), schema) == []
    _finish_agent_batches(run, deployed)
    batch = exec_queue.queue_cleanup(run, "android", deployed)
    exec_queue.write_order(run, batch["id"], deployed)
    rows = len(execution_ledger.read(deployed))
    scenarios = state.load(run, "run-results.json", deployed)["scenarios"]
    path = run / f"results/exec-android-b{batch['number']}.json"
    write_json(path, _cleanup_result(run, batch["number"]))
    outcome = state.merge_result(run, path, deployed)
    assert outcome["kind"] == "cleanup" and outcome["ledger_rows"] == 0 and outcome["restored"] == 1
    assert outcome["carry_over"] == [f"Pixel signed in as {A}"]
    assert state.load(run, "run-results.json", deployed)["scenarios"] == scenarios
    assert len(execution_ledger.read(deployed)) == rows
    after = next(b for b in state.load(run, "run.json", deployed)["batches"] if b["id"] == batch["id"])
    assert after["status"] == "done" and after["note"] == f"cleanup: 1 restored, 1 left for the tester (api_restore:{A})"
    assert not any(l["kind"] == "account" for l in state.load(run, "run.json", deployed)["locks"])
    assert exec_queue.quick_stop(run, batch["id"], deployed) == []
    other = run / "results/exec-android-b1.json"
    write_json(other, _cleanup_result(run, 1))
    state.update_batch(run, "android-b1", {"result": "results/exec-android-b1.json"}, deployed)
    with pytest.raises(HarnessError, match="belongs to a cleanup batch"):
        state.merge_result(run, other, deployed)


def test_finalize_of_a_cleanup_batch_writes_leftovers(cleanup_run, deployed):
    run = cleanup_run
    _records(run)
    devices.note(run, "android", "account", A, B, root=deployed)
    devices.note(run, "android", "condition:dark_mode", "light", "dark", by="script", root=deployed)
    from scripts import proxy_ctl
    proxy_ctl.confirm(run, "android", "off", "10.0.0.2:9090", root=deployed)
    _finish_agent_batches(run, deployed)
    batch = exec_queue.queue_cleanup(run, "android", deployed)
    exec_queue.write_order(run, batch["id"], deployed)
    path = run / f"results/exec-android-b{batch['number']}.json"
    write_json(path, _cleanup_result(run, batch["number"], cleanup={"restored": [{"key": "condition:dark_mode", "now": "light",
                                                                                   "why": "restored"}], "leftovers": []}))
    result = exec_queue.finalize(run, batch["id"], "batch_limit", "tool-call limit reached", deployed)
    keys = [item["key"] for item in result["cleanup"]["leftovers"]]
    assert result["kind"] == "cleanup" and result["cases"] == [] and keys == ["account", f"api_restore:{A}", "proxy"]
    assert all(item["why"] == "tool-call limit reached" for item in result["cleanup"]["leftovers"])
    path.unlink()
    fresh = exec_queue.finalize(run, batch["id"], "batch_limit", "pane closed", deployed)
    assert [i["key"] for i in fresh["cleanup"]["leftovers"]][:2] == ["condition:dark_mode", "account"]


def test_herdr_prompts_a_cleanup_order(cleanup_run, deployed):
    _finish_agent_batches(cleanup_run, deployed)
    batch = exec_queue.queue_cleanup(cleanup_run, "android", deployed)
    exec_queue.write_order(cleanup_run, batch["id"], deployed)
    fake = FakeHerdr()
    h = herdr_ctl.Herdr(runner=fake, env={"HERDR_ENV": "1", "HERDR_PANE_ID": "w1:p1"})
    herdr_ctl.start(cleanup_run, "exec-android", deployed, h)
    order_md = f"orders/exec-android-b{batch['number']}.md"
    assert herdr_ctl.prompt(cleanup_run, "exec-android", order_md, deployed, h, poll=0)["status"] == "working"
    cache = json.loads(herdr_ctl.pane_cache(deployed, "exec-android").read_text())
    assert cache["batch_id"] == batch["id"] and cache["limits"]["tool_calls"] == 60


def test_api_restore_only_for_accounts_of_the_run(cleanup_run, deployed):
    with pytest.raises(HarnessError, match="not a test account of this run"):
        api_run.restore(cleanup_run, "stranger", "android", deployed)
    pane = read_json(deployed / "config/claude/pane-settings.json")
    assert "Bash(python3 qa.py api restore:*)" in pane["permissions"]["allow"]


def test_cleanup_order_carries_only_the_last_result(cleanup_run, deployed):
    run = cleanup_run
    batches = [b for b in state.load(run, "run.json", deployed)["batches"] if b["executor"] == "exec-android"]
    for number, batch in enumerate(batches, 1):
        path = f"results/exec-android-b{batch['number']}.json"
        write_json(run / path, {"carry_over": [f"tip of batch {number}", "the code 482913 was typed"]})
        state.update_batch(run, batch["id"], {"status": "done", "result": path}, deployed)
    batch = exec_queue.queue_cleanup(run, "android", deployed)
    order = exec_queue.write_order(run, batch["id"], deployed, carry=["from the superagent"])
    assert order["carry_over"] == [f"tip of batch {len(batches)}", "the code [code] was typed", "from the superagent"]


def test_restore_records_are_kept_per_account(cleanup_run, deployed):
    import time
    from api_fakes import API_PROFILE, FakePytest, entry, har, jwt, prepare_test as _prepare
    from exec_fakes import FakeMCP
    run = cleanup_run
    data = json.loads((deployed / "config/project.json").read_text())
    set_profile(deployed, api=API_PROFILE, modules=sorted(set(data["modules"]) | {"api"}))
    mcp = FakeMCP(har=har(entry(token=jwt(time.time() + 600), channel="app-android")))
    for alias in (A, B):
        _prepare(run, f"test_restore_{api_run.slug(alias)}.py")
    first = api_run.restore(run, A, "android", deployed, FakePytest(), mcp)
    devices.note(run, "android", "account", B, A, root=deployed)  # B becomes an account of the run (before the switch)
    second = api_run.restore(run, B, "android", deployed, FakePytest(), mcp)
    assert first["record"] == "state-checks/api-android-restore-customer_a.json"
    assert second["record"] == "state-checks/api-android-restore-customer_b.json"
    assert (run / first["record"]).is_file() and (run / second["record"]).is_file() and first["junit"] != second["junit"]
