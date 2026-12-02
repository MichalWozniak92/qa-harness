"""Defects of the step 4 demo run (2026-12-01/02), one test group per defect of the fix list."""
import json
import time
from pathlib import Path

import pytest

from conftest import write_json
from exec_fakes import FakeMCP, done
from scripts import api_run, api_token, state
from test_api import API_PROFILE, HOST, FakePytest, _prepare, entry, har, jwt


# --- 1. state checks read only their own platform's traffic ---------------------------------------------

def test_captured_flows_are_limited_to_the_platform_and_account(tmp_path, monkeypatch):
    from scripts import api_pytest_plugin as plugin
    now = time.time()
    ios, android, other = jwt(now + 600, "ios-user"), jwt(now + 600, "android-user"), jwt(now + 600, "other-user")
    mcp = FakeMCP(har=har(entry("PATCH", token=ios, channel="app-ios", body={"orderUpdates": True}, started="2026-12-01T10:00:01Z"),
                          entry("PATCH", token=android, channel="app-android", body={"orderUpdates": False},
                                started="2026-12-01T10:00:02Z"),
                          entry("GET", token=other, channel="app-android", started="2026-12-01T10:00:03Z"),
                          entry("GET", channel="app-android", started="2026-12-01T10:00:04Z")))
    android_ref = api_token.subject_ref(api_token.jwt_claims(android))
    seen = plugin.flows_since("2026-12-01T10:00:00Z", HOST, mcp, {"X-Tenant-Channel": "app-android"}, android_ref)
    assert [(f["method"], f["request"]) for f in seen] == [("PATCH", {"orderUpdates": False}), ("GET", None)]
    ios_ref = api_token.subject_ref(api_token.jwt_claims(ios))
    assert [f["request"] for f in plugin.flows_since("2026-12-01T10:00:00Z", HOST, mcp, {"x-tenant-channel": "app-ios"}, ios_ref)] \
        == [{"orderUpdates": True}]
    assert len(plugin.flows_since("2026-12-01T10:00:00Z", HOST, mcp)) == 4  # no filter configured: everything
    monkeypatch.setenv("QA_API_BASE_URL", f"https://{HOST}")
    monkeypatch.setenv("QA_PLATFORM", "android")
    monkeypatch.setenv("QA_FLOW_HEADERS", json.dumps({"x-tenant-channel": "app-web"}))
    monkeypatch.setattr(plugin, "flows_since", lambda since, host, wanted=None, subject=None: [])
    with pytest.raises(pytest.skip.Exception, match="no captured traffic of android"):
        plugin.captured.__wrapped__()("PATCH", "/v1/me/notifications")


class SkippedPytest(FakePytest):
    def __call__(self, argv, **kwargs):
        self.argv, self.env = argv, kwargs.get("env")
        junit = next(a.split("=", 1)[1] for a in argv if a.startswith("--junitxml="))
        Path(junit).write_text('<testsuites><testsuite tests="1" failures="0" errors="0" skipped="1"><testcase name="t">'
                               '<skipped message="no captured traffic of android since x: turn the proxy on"/></testcase>'
                               "</testsuite></testsuites>")
        return done("1 skipped", 0)


def test_a_check_without_traffic_of_its_platform_is_blocked(deployed, api_run_dir):
    run = api_run_dir
    state.assign_account(run, "android", "customer A", deployed)
    _prepare(run, "test_l_aaaa02_state.py")
    token = jwt(time.time() + 600, "android-user")
    fake = SkippedPytest()
    result = api_run.check(run, "L-aaaa02", "android", root=deployed, runner=fake,
                           mcp_factory=FakeMCP(har=har(entry(token=token, channel="app-android"))))
    assert result["status"] == "BLOCKED" and "no captured traffic of android" in result["reason"]
    assert "debug proxy on" in result["unblock"]
    assert json.loads(fake.env["QA_FLOW_HEADERS"]) == {"x-tenant-channel": "app-android"}
    assert fake.env["QA_TOKEN_SUBJECT"] == api_token.subject_ref(api_token.jwt_claims(token))


@pytest.fixture
def api_run_dir(exec_run, deployed):
    from conftest import set_profile
    data = json.loads((deployed / "config/project.json").read_text())
    set_profile(deployed, api=API_PROFILE, modules=sorted(set(data["modules"]) | {"api"}))
    write_json(deployed / "config/test-accounts.local.json", {"accounts": [
        {"alias": "customer A", "identifier": "a@example.com", "role": "customer"},
        {"alias": "customer B", "identifier": "b@example.com", "role": "customer", "token_match": {"X-Tenant-Channel": "app-ios"}}]})
    return exec_run


# --- 2 and 10. herdr: limits only for a running batch; a finished script pane is closed --------------------

from exec_fakes import herdr_client as herdr_of  # noqa: E402


def test_an_idle_pane_of_a_finished_batch_is_never_limited(ordered, deployed):
    from exec_fakes import FakeHerdr
    from scripts import exec_queue, herdr_ctl
    from scripts.common import HarnessError
    fake = FakeHerdr()
    h = herdr_of(fake)
    h.socket_path = lambda: None
    herdr_ctl.start(ordered, "exec-android", deployed, h)
    herdr_ctl.prompt(ordered, "exec-android", "orders/exec-android-b1.md", deployed, h, poll=0)
    cache_path = herdr_ctl.pane_cache(deployed, "exec-android")
    cache = json.loads(cache_path.read_text())
    cache["prompted_at"] = "2026-01-01T00:00:00Z"
    write_json(cache_path, cache)
    state.update_batch(ordered, "android-b1", {"status": "done"}, deployed)  # merged
    fake.agents["exec-android"]["status"] = "idle"
    assert herdr_ctl.limit_exceeded(deployed, "exec-android", h, ordered) is None
    assert herdr_ctl.limit_exceeded(deployed, "exec-android", h) == "time limit " + str(cache["limits"]["minutes"]) + " min"
    assert herdr_ctl.wait_any(ordered, 60, deployed, h, poll=0.01)["event"] == "timeout"
    assert state.load(ordered, "run.json", deployed)["batches"][0]["status"] == "done"
    with pytest.raises(HarnessError, match="not running"):
        herdr_ctl._handle_limit(ordered, deployed, "exec-android", "time limit", h)
    with pytest.raises(HarnessError, match="nothing to finalize"):
        exec_queue.finalize(ordered, "android-b1", "batch_limit", "late", deployed)
    assert not any(c[1:3] == ["agent", "send-keys"] for c in fake.calls)


def test_a_finished_manual_script_pane_is_closed_in_the_run(ordered, deployed):
    from exec_fakes import FakeHerdr
    from scripts import exec_queue, herdr_ctl, manual_run
    for batch in ("android-b1", "android-b2"):
        state.update_batch(ordered, batch, {"status": "done"}, deployed)
    exec_queue.write_order(ordered, "android-b3", deployed)
    fake = FakeHerdr()
    h = herdr_of(fake)
    h.socket_path = lambda: None
    herdr_ctl.start_script(ordered, "exec-manual", "python3 qa.py manual x --batch android-b3", deployed, h, batch="android-b3")
    pane = next(p for p in state.load(ordered, "run.json", deployed)["panes"] if p["role"] == "exec-manual")
    assert pane["batch"] == "android-b3" and pane["status"] == "open"
    manual_run.done_marker(ordered / "results/exec-manual-android-b3.json").write_text("t")
    assert herdr_ctl.wait_any(ordered, 50, deployed, h, poll=0.01)["event"] == "done"
    pane = next(p for p in state.load(ordered, "run.json", deployed)["panes"] if p["role"] == "exec-manual")
    assert pane["status"] == "closed" and pane["closed_at"]
    assert any(c[1:3] == ["pane", "close"] for c in fake.calls)
    assert herdr_ctl.wait_any(ordered, 50, deployed, h, poll=0.01)["event"] == "none"
    assert herdr_ctl.close(ordered, None, deployed, h) == []  # nothing left to close at closure


# --- 3. repeat requests survive a rebuild until a newer result merges ---------------------------------------

def _merge_pass(run, root, batch_id, case_id):
    from scripts import exec_queue
    from scripts.common import iso
    order = exec_queue.write_order(run, batch_id, root)
    now = iso()
    write_json(run / order["result_path"], {
        "schema_version": 1, "run_id": run.name, "batch": order["batch"], "executor": "exec-android", "platform": "android",
        "device": {"name": "Pixel 7", "os_version": "17", "build": "1.0.1 (22)"}, "returned": [], "carry_over": [], "usage": {},
        "cases": [{"id": c["id"], "status": "PASS", "executed_by": "agent", "evidence": ["screenshots/none.png"],
                   "attempts": [{"start": now, "end": now, "status": "PASS"}]} for c in order["cases"] if c["id"] == case_id]
        + [{"id": c["id"], "status": "NOT_RUN", "subtype": "batch_limit", "reason": "x", "executed_by": "agent", "evidence": [],
            "attempts": []} for c in order["cases"] if c["id"] != case_id]})
    return state.merge_result(run, run / order["result_path"], root)


def _queued(queue, case_id):
    return [b["id"] for b in queue if case_id in b["cases"] and b["status"] == "pending"]


def test_repeat_requests_are_kept_until_a_newer_result_merges(exec_run, deployed):
    from exec_fakes import FakeDevice
    from scripts import devices, exec_queue
    from scripts.common import HarnessError
    run = exec_run
    devices.reserve(run, "android", None, deployed, FakeDevice())
    exec_queue.build_queue(run, deployed)
    _merge_pass(run, deployed, "android-b1", "L-aaaa01")
    assert not _queued(exec_queue.build_queue(run, deployed), "L-aaaa01")
    first = exec_queue.build_queue(run, deployed, repeat=["L-aaaa01"], by="Tester")
    assert _queued(first, "L-aaaa01")
    requests = state.load(run, "run.json", deployed)["repeats"]
    assert [(r["case"], r["platform"], r["by"], r["cleared_at"]) for r in requests] == [("L-aaaa01", "android", "Tester", None)]
    rebuilt = exec_queue.build_queue(run, deployed)  # no --repeat this time
    assert _queued(rebuilt, "L-aaaa01")
    assert len(state.load(run, "run.json", deployed)["repeats"]) == 1  # asked again: still one request
    exec_queue.build_queue(run, deployed, repeat=["L-aaaa01:android"])
    assert len(state.load(run, "run.json", deployed)["repeats"]) == 1
    batch = _queued(exec_queue.build_queue(run, deployed), "L-aaaa01")[0]
    _merge_pass(run, deployed, batch, "L-aaaa01")
    cleared = state.load(run, "run.json", deployed)["repeats"][0]
    assert cleared["cleared_at"] and cleared["cleared_by"].startswith("results/exec-android-b")
    assert not _queued(exec_queue.build_queue(run, deployed), "L-aaaa01")
    exec_queue.build_queue(run, deployed, repeat=["L-aaaa01"])
    dropped = exec_queue.build_queue(run, deployed, drop=["L-aaaa01"], by="Tester")
    assert not _queued(dropped, "L-aaaa01")
    assert state.load(run, "run.json", deployed)["repeats"][-1]["cleared_by"] == "dropped by Tester"
    with pytest.raises(HarnessError, match="not in plan.json"):
        exec_queue.build_queue(run, deployed, repeat=["L-ffff99"])


def test_a_result_older_than_the_request_does_not_clear_it(exec_run, deployed):
    run = exec_run
    write_json(run / "x.json", {})
    request = {"case": "L-aaaa01", "platform": "android", "requested_at": "2026-12-02T10:00:00Z", "by": "t", "cleared_at": None,
               "cleared_by": None}
    holder = {"repeats": [dict(request)]}
    item = {"id": "L-aaaa01", "attempts": [{"start": "2026-12-02T09:59:00Z"}]}
    state._clear_repeats(holder, [item], "android", None, "results/x.json")
    assert holder["repeats"][0]["cleared_at"] is None
    state._clear_repeats(holder, [dict(item, attempts=[])], "android", {"started_at": "2026-12-02T10:05:00Z"}, "results/y.json")
    assert holder["repeats"][0]["cleared_by"] == "results/y.json"


# --- 4. session setup per target -------------------------------------------------------------------------

def test_session_setup_is_decided_per_target(tmp_path):
    from scripts import exec_queue
    run = tmp_path
    (run / "logs").mkdir()
    session = {"reserved_at": "2026-12-01T10:00:00Z", "settings": [],
               "proxy": {"method": "app_debug_menu", "status": "set"}}
    write_json(run / "logs/baseline-boot-ios-sim.json", {"checked_at": "2026-12-01T10:05:00Z", "status": "ok"})
    assert exec_queue.setup_targets(run, session, "ios", {"simulator"}) == []
    assert exec_queue.setup_targets(run, session, "ios", {"simulator", "phone"}) == ["phone"]  # sim batches came first
    write_json(run / "logs/baseline-boot-ios.json", {"checked_at": "2026-12-01T10:30:00Z", "status": "ok"})
    assert exec_queue.setup_targets(run, session, "ios", {"phone"}) == []  # a fresh pane on a set-up phone: none
    assert exec_queue.setup_targets(run, dict(session, proxy={"method": "app_debug_menu", "status": "restored"}), "ios",
                                    {"phone"}) == ["phone"]
    assert exec_queue.setup_targets(run, dict(session, reserved_at="2026-12-01T11:00:00Z"), "ios", {"phone"}) == ["phone"]
    write_json(run / "logs/baseline-boot-android.json", {"checked_at": "2026-12-01T10:30:00Z", "status": "ok"})
    android = dict(session, proxy={"method": "system", "status": "set"})
    assert exec_queue.setup_targets(run, android, "android", {"phone"}) == ["phone"]  # stay-awake is off
    awake = dict(android, settings=[{"key": "stay_on_while_plugged_in", "restored": False}])
    assert exec_queue.setup_targets(run, awake, "android", {"phone"}) == []
    base = {"batch_id": "ios-b4", "executor": "exec-ios", "platform": "ios", "device_session": "device-session-ios.json",
            "app_id": "app", "build": "1 (1)", "agent_device_session": "s", "cases": [], "carry_over": [], "result_path": "results/x.json",
            "limits": {"minutes": 1, "tool_calls": 1, "cost_usd": 1, "context_threshold_pct": 60, "context_threshold_tokens": 1},
            "cleanup": False, "proxy": {"method": "app_debug_menu", "instructions": "open the debug menu"}}
    phone = exec_queue.render_order(dict(base, session_setup=True, setup_targets=["phone"]))
    assert "device boot-check" in phone and "sim-boot-check" not in phone and "stay-awake" in phone
    sim = exec_queue.render_order(dict(base, session_setup=True, setup_targets=["simulator"]))
    assert "sim-boot-check" in sim and "device boot-check" not in sim
    legacy = exec_queue.render_order(dict(base, session_setup=True))  # an order written before setup_targets
    assert "device boot-check" in legacy
    assert "every target of this batch is set up" in exec_queue.render_order(dict(base, session_setup=False, setup_targets=[]))


def test_a_later_batch_on_a_target_that_lost_its_setup_gets_it_again(exec_run, deployed):
    from exec_fakes import FakeDevice
    from scripts import devices, exec_queue
    from scripts.common import iso
    devices.reserve(exec_run, "android", None, deployed, FakeDevice())
    exec_queue.build_queue(exec_run, deployed)
    write_json(exec_run / "logs/baseline-boot-android.json", {"checked_at": iso(), "status": "ok"})
    devices.note(exec_run, "android", "stay_on_while_plugged_in", "0", "2", by="script", root=deployed)
    assert not exec_queue.write_order(exec_run, "android-b1", deployed)["session_setup"]
    devices.note(exec_run, "android", "stay_on_while_plugged_in", None, None, restored=True, root=deployed)  # a cleanup ran
    order = exec_queue.write_order(exec_run, "android-b1", deployed)
    assert order["session_setup"] and order["setup_targets"] == ["phone"]


# --- 5. api restore without --platform -------------------------------------------------------------------

def test_restore_takes_the_platform_of_the_run_account(deployed, api_run_dir):
    from scripts.common import HarnessError
    run = api_run_dir
    state.assign_account(run, "android", "customer A", deployed)
    _prepare(run, "test_restore_customer_a.py")
    mcp = FakeMCP(har=har(entry(token=jwt(time.time() + 600), channel="app-android")))
    fake = FakePytest()
    result = api_run.restore(run, "customer A", None, deployed, fake, mcp)
    assert result["platform"] == "android" and result["status"] == "PASS"
    assert json.loads(fake.env["QA_API_HEADERS"])["X-Tenant-Channel"] == "app-android"
    run_json = state.load(run, "run.json", deployed)
    with pytest.raises(HarnessError, match="run account of no platform; give --platform"):
        api_run.resolve_platform(run_json, {"api": API_PROFILE}, "customer B", None)
    with pytest.raises(HarnessError, match="run account of android, ios; give --platform"):
        api_run.resolve_platform({"accounts": {"android": "customer A", "ios": "customer A"}}, {"api": API_PROFILE}, "customer A", None)
    with pytest.raises(HarnessError, match="no account or platform was given"):
        api_run.resolve_platform(run_json, {"api": API_PROFILE}, None, None)
    assert api_run.resolve_platform(run_json, {"api": {}}, None, None) is None  # no platform headers: nothing to add
    assert api_run.resolve_platform(run_json, {"api": API_PROFILE}, "customer B", "ios") == "ios"


# --- 6. restore records list what they wrote; release counts notes the restore covered -----------------------

def test_restore_record_lists_the_written_fields(deployed, api_run_dir, monkeypatch):
    from scripts import api_client
    run = api_run_dir
    monkeypatch.setenv("QA_API_STATE_FIELDS", json.dumps(["orderUpdates", "promotions"]))
    monkeypatch.setenv("QA_API_REDACT_KEYS", json.dumps(["token"]))
    assert api_client.written_fields({"orderUpdates": True, "promotions": False, "other": 1, "nested": {"a": 1}}) == \
        {"orderUpdates": True, "promotions": False}
    monkeypatch.setenv("QA_API_STATE_FIELDS", "[]")
    from scripts import account_mask
    load = account_mask.load
    monkeypatch.setattr(account_mask, "load", lambda root=None: load(deployed))  # the pytest process reads its own root
    assert api_client.written_fields({"orderUpdates": True, "refreshToken": "x", "nested": {}, "note": "a@example.com"}) == \
        {"orderUpdates": True, "note": "[account:customer A]"} and api_client.written_fields(["x"]) == {}

    class WritingPytest(FakePytest):
        def __call__(self, argv, **kwargs):
            out = super().__call__(argv, **kwargs)
            with (Path(self.env["QA_RUN_DIR"]) / "api-writes.jsonl").open("a") as handle:
                handle.write(json.dumps({"method": "PATCH", "path": "/v1/me/notifications", "status": 204,
                                         "fields": {"orderUpdates": True, "promotions": True}}) + "\n")
            return out
    state.assign_account(run, "android", "customer A", deployed)
    state.add_consent(run, "api-write:PATCH", "PATCH /v1/me/notifications on staging for customer A", "Tester", root=deployed)
    _prepare(run, "test_restore_customer_a.py")
    mcp = FakeMCP(har=har(entry(token=jwt(time.time() + 600), channel="app-android")))
    result = api_run.restore(run, "customer A", None, deployed, WritingPytest(), mcp)
    assert result["restored"] == {"orderUpdates": True, "promotions": True}
    assert json.loads((run / result["record"]).read_text())["restored"] == result["restored"]


def test_release_counts_account_notes_a_later_restore_covered(exec_run, deployed):
    from exec_fakes import FakeDevice
    from scripts import devices
    run = exec_run
    devices.reserve(run, "android", None, deployed, FakeDevice())
    devices.note(run, "android", "notifications:order_updates", "off", "on", account="customer A", field="orderUpdates", root=deployed)
    devices.note(run, "android", "notifications:promotions", "off", "on", account="customer A", field="promotions", root=deployed)
    devices.note(run, "android", "notifications:digest", "on", "off", account="customer A", root=deployed)
    devices.note(run, "android", "debug_switch", "off", "on", root=deployed)
    devices.note(run, "android", "notifications:other", "on", "off", account="customer B", root=deployed)
    (run / "state-checks").mkdir(exist_ok=True)
    write_json(run / "state-checks/api-android-restore-customer_a.json", {
        "kind": "restore", "account": "customer A", "status": "PASS", "checked_at": "2999-01-01T00:00:00Z",
        "record": "state-checks/api-android-restore-customer_a.json", "restored": {"orderUpdates": True, "promotions": False}})
    write_json(run / "state-checks/api-ios-restore-customer_b.json", {"kind": "restore", "account": "customer B", "status": "BLOCKED",
                                                                      "checked_at": "2999-01-01T00:00:00Z"})
    session = devices.release(run, "android", deployed, FakeDevice())
    cleanup = session["cleanup"]
    assert cleanup["status"] == "incomplete" and not session["released_at"]
    assert [l.split(":")[0] for l in cleanup["leftovers"]] == ["debug_switch", "notifications"]  # B was not restored
    assert "notifications:other" in cleanup["leftovers"][1]
    order, promo, digest = cleanup["info"]
    assert "before 'off', restored orderUpdates=true (the note's before was an intermediate value" in order
    assert "before 'off', restored promotions=false" in promo and "intermediate" not in promo
    assert "restored orderUpdates=true, promotions=false" in digest
    entries = {e["key"]: e for e in devices.load_session(run, "android", deployed)["settings"]}
    assert entries["notifications:order_updates"]["restored"] and entries["notifications:order_updates"]["restored_by"].startswith("API restore")
    assert not entries["notifications:other"]["restored"]


# --- 7. the proxy tunnel is not a request ----------------------------------------------------------------

def test_postman_traffic_skips_the_proxy_tunnel_and_requests_without_a_path():
    from scripts import postman_build
    entries = [{"startedDateTime": "2026-12-01T10:00:00Z", "request": {"method": "CONNECT", "url": f"https://{HOST}:443/", "headers": []}},
               {"startedDateTime": "2026-12-01T10:00:01Z", "request": {"method": "GET", "url": f"https://{HOST}", "headers": []}},
               {"startedDateTime": "2026-12-01T10:00:02Z", "request": {"method": "BREW", "url": f"https://{HOST}/v1/x", "headers": []}},
               {"startedDateTime": "2026-12-01T10:00:03Z", "request": {"url": f"https://{HOST}/v1/y", "headers": []}},
               entry("PATCH", body={"orderUpdates": True}, started="2026-12-01T10:00:04Z")]
    items = postman_build.from_har(entries, HOST, set())
    assert [i["request"]["method"] for i in items] == ["PATCH"]


# --- 8. the tester's cases run their API setup from the exec-manual pane ------------------------------------

def test_the_tester_runs_the_api_setup_with_a_key(exec_run, deployed, monkeypatch):
    from exec_fakes import FakeDevice
    from scripts import collect_artifacts, devices, exec_queue, manual_run
    from test_collect_and_manual import Proc
    plan = state.load(exec_run, "plan.json", deployed)
    for case in plan["cases"]:
        if case["id"] == "L-aaaa04":
            case["setup"] = "API executor: PATCH /v1/me/notifications with all three switches on"
    state.save(exec_run, "plan.json", plan, deployed)
    fake = FakeDevice()
    monkeypatch.setattr(collect_artifacts.time, "time", lambda: fake.epoch)
    devices.reserve(exec_run, "android", None, deployed, fake)
    exec_queue.build_queue(exec_run, deployed)
    for batch in ("android-b1", "android-b2"):
        state.update_batch(exec_run, batch, {"status": "done"}, deployed)
    order = exec_queue.write_order(exec_run, "android-b3", deployed)
    assert order["cases"][0]["api_setup"]
    md = (exec_run / "orders/exec-manual-android-b3.md").read_text()
    assert "press `a` in the exec-manual pane" in md and "turn the proxy on" in md
    outcomes = iter([{"status": "BLOCKED", "reason": "no valid session token", "unblock": "open the app with the proxy on",
                      "record": "state-checks/L-aaaa04-android-setup.json"},
                     {"status": "PASS", "record": "state-checks/L-aaaa04-android-setup.json"}])
    calls = []

    def api_setup(run_dir, case_id, platform, root, runner):
        calls.append((case_id, platform))
        return next(outcomes)
    answers = iter(["a", "a", "c", "p"])
    out = []
    result = manual_run.run(exec_run, "android-b3", deployed, prompt_fn=lambda text: next(answers), out=out.append,
                            runner=fake, popen=Proc, api_setup=api_setup)
    assert calls == [("L-aaaa04", "android")] * 2
    assert any("API setup BLOCKED: no valid session token; unblock: open the app with the proxy on" in line for line in out)
    assert any(line.startswith("API setup PASS") for line in out) and any("press a before step 1" in line for line in out)
    case = result["cases"][0]
    assert case["status"] == "PASS" and "API setup BLOCKED" in case["observed"] and "API setup PASS" in case["observed"]


def test_the_api_key_on_a_case_without_api_setup(exec_run, deployed, monkeypatch):
    from exec_fakes import FakeDevice
    from scripts import collect_artifacts, devices, exec_queue, manual_run
    from scripts.common import HarnessError
    from test_collect_and_manual import Proc
    fake = FakeDevice()
    monkeypatch.setattr(collect_artifacts.time, "time", lambda: fake.epoch)
    devices.reserve(exec_run, "android", None, deployed, fake)
    exec_queue.build_queue(exec_run, deployed)
    for batch in ("android-b1", "android-b2"):
        state.update_batch(exec_run, batch, {"status": "done"}, deployed)
    exec_queue.write_order(exec_run, "android-b3", deployed)
    answers = iter(["a", "s", "not today"])
    out = []
    manual_run.run(exec_run, "android-b3", deployed, prompt_fn=lambda text: next(answers), out=out.append, runner=fake,
                   popen=Proc, api_setup=lambda *a: (_ for _ in ()).throw(HarnessError("never called")))
    assert "This case has no API setup." in out


def test_the_api_key_reports_a_refused_setup(exec_run, deployed, monkeypatch):
    from scripts import manual_run
    from scripts.common import HarnessError
    monkeypatch.setattr(api_run, "check", lambda *a, **k: (_ for _ in ()).throw(HarnessError("The api module is off")))
    with pytest.raises(HarnessError, match="api module is off"):
        manual_run._api_setup(exec_run, "L-aaaa04", "android", deployed, None)


# --- 9. one-time codes: a fresh code, typed slowly, checked before submitting ----------------------------

def test_sign_in_procedure_asks_for_a_fresh_code():
    root = Path(__file__).resolve().parents[1]
    auth = (root / ".claude/skills/qa-exec-mobile/references/auth.md").read_text()
    for phrase in ["note the time", "request the code in the app", "received after the noted time", "up to 2 minutes",
                   "--delay-ms", "holds every digit before you submit", "the code goes only into the app's field"]:
        assert phrase in auth, phrase
    from scripts import exec_queue
    steps = exec_queue._cleanup_steps({"platform": "android", "proxy": {}, "cleanup_items": {
        "settings": [], "accounts": [{"before": "customer A", "after": "customer B"}], "api_restores": []}})
    assert any("request a new code first" in s and "references/auth.md step 3" in s for s in steps)


# --- noticed after the fix list: panes are updated by pane_id when it is known --------------------------------

def test_a_pane_update_with_its_pane_id_touches_only_that_pane(ordered, deployed):
    from exec_fakes import FakeHerdr
    from scripts import herdr_ctl
    h = herdr_of(FakeHerdr())
    first = herdr_ctl.start_script(ordered, "exec-manual", "python3 qa.py manual x --batch android-b3", deployed, h, batch="android-b3")
    second = herdr_ctl.start_script(ordered, "exec-manual", "python3 qa.py manual x --batch android-b3", deployed, h, batch="android-b3")
    panes = {p["pane_id"]: p["status"] for p in state.load(ordered, "run.json", deployed)["panes"]}
    assert panes == {first["pane_id"]: "lost", second["pane_id"]: "open"}  # one open pane per role (add_pane)
    assert state.update_pane(ordered, "exec-manual", {"blocked_since": None}, deployed, pane_id=first["pane_id"]) is None
    assert state.update_pane(ordered, "exec-manual", {"status": "closed"}, deployed, pane_id=second["pane_id"])["status"] == "closed"
