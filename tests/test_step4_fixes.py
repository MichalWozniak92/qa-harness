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
