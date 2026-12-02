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

from test_herdr_ctl import ordered, herdr as herdr_of  # noqa: E402,F401  (fixture and helper)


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
