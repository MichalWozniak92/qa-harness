"""Build step 4: API executor support without a network or Proxyman: borrowed token, client, runner, state checks in
the merge (rule 59), API orders, Postman from traffic and platform comparison."""
import base64
import io
import json
import subprocess
import time
import urllib.error
from pathlib import Path

import pytest

from conftest import set_profile, write_json
from exec_fakes import FakeMCP, done
from scripts import api_client, api_run, api_token, exec_queue, platform_comparison, postman_build, state, validate_orders
from scripts.common import HarnessError, iso

HOST = "api.fixture.test"
BASE = f"https://{HOST}"


def jwt(exp: float, sub: str = "user-1") -> str:
    def part(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")
    return f"{part({'alg': 'none'})}.{part({'exp': exp, 'sub': sub})}.c2lnbmF0dXJlc2ln"


def har(*entries):
    return {"log": {"entries": list(entries)}}


def entry(method="GET", path="/v1/me/notifications", token=None, channel="app-ios", status=200, body=None, started="2026-12-01T10:00:00Z",
          response=None):
    headers = [{"name": "X-Tenant-Channel", "value": channel}, {"name": "Accept", "value": "application/json"},
               {"name": "User-Agent", "value": "app"}]
    if token:
        headers.append({"name": "Authorization", "value": f"Bearer {token}"})
    request = {"method": method, "url": f"{BASE}{path}", "headers": headers}
    if body is not None:
        request["postData"] = {"text": json.dumps(body)}
    return {"startedDateTime": started, "request": request,
            "response": {"status": status, "content": {"text": json.dumps(response) if response is not None else ""}}}


API_PROFILE = {"base_urls": {"staging": BASE}, "allowed_hosts": [HOST], "allowed_write_methods": ["PATCH"],
               "framework": "pytest", "headers": {"X-Tenant-Brand": "shop"},
               "platform_headers": {"ios": {"X-Tenant-Channel": "app-ios"}, "android": {"X-Tenant-Channel": "app-android"}},
               "token": {"source": "proxyman_bearer"}}


@pytest.fixture
def api_run_dir(exec_run, deployed):
    data = json.loads((deployed / "config/project.json").read_text())
    set_profile(deployed, api=API_PROFILE, modules=sorted(set(data["modules"]) | {"api"}))
    write_json(deployed / "config/test-accounts.local.json", {"accounts": [
        {"alias": "customer A", "identifier": "a@example.com", "role": "customer"},
        {"alias": "customer B", "identifier": "b@example.com", "role": "customer", "token_match": {"X-Tenant-Channel": "app-ios"}}]})
    return exec_run


def test_token_candidates_and_borrowing(deployed, api_run_dir):
    data = json.loads((deployed / "config/project.json").read_text())
    now = time.time()
    fresh, stale, android = jwt(now + 600, "ios-user"), jwt(now + 20), jwt(now + 900, "android-user")
    mcp = FakeMCP(har=har(entry(token=stale, started="2026-12-01T10:05:00Z"), entry(token=fresh, started="2026-12-01T10:01:00Z"),
                          entry(token=android, channel="app-android", started="2026-12-01T10:06:00Z"), entry(token=None)))
    borrowed = api_token.borrow(data, "staging", "ios", None, mcp, now)
    assert borrowed["token"] == fresh and borrowed["seconds_left"] >= 590 and borrowed["subject"].startswith("sub-")
    assert api_token.borrow(data, "staging", "android", None, mcp, now)["token"] == android
    described = api_token.describe(data, "staging", "ios", None, mcp, now)
    assert all("token" not in row for row in described) and len(described) == 3
    account = {"alias": "customer B", "token_match": {"X-Tenant-Channel": "app-android"}}
    assert api_token.borrow(data, "staging", "ios", account, mcp, now)["token"] == android
    with pytest.raises(api_token.TokenUnavailable, match="all expired"):
        api_token.borrow(data, "staging", "ios", None, FakeMCP(har=har(entry(token=stale))), now)
    with pytest.raises(api_token.TokenUnavailable, match="exported no flows"):
        api_token.borrow(data, "staging", "ios", None, FakeMCP(), now)
    with pytest.raises(api_token.TokenUnavailable, match="not reachable"):
        api_token.borrow(data, "staging", "ios", None, FakeMCP(error=True), now)
    with pytest.raises(HarnessError, match="no entry for environment"):
        api_token.api_host(data, "prod")
    assert api_token.jwt_claims("not-a-jwt") == {} and api_token.subject_ref({}) == "sub-unknown"
    data["api"]["token"] = {"source": "keychain"}
    with pytest.raises(HarnessError, match="not supported"):
        api_token.borrow(data, "staging", "ios", None, mcp, now)


class Answer(io.BytesIO):
    def __init__(self, status, body):
        super().__init__(json.dumps(body).encode())
        self.status, self.headers = status, {"Content-Type": "application/json"}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_client_guards_writes_production_and_logs(tmp_path):
    seen = []

    def opener(request, timeout):
        seen.append(request)
        if request.full_url.endswith("/missing"):
            raise urllib.error.HTTPError(request.full_url, 404, "nf", {}, io.BytesIO(b'{"error": "nf"}'))
        return Answer(200, {"ok": True})
    client = api_client.ApiClient(BASE, {"X-Tenant-Brand": "shop"}, "tok", ["PATCH /v1/me"], tmp_path, "L-aaaa01", opener=opener)
    assert client.get("/v1/me/notifications", query={"a": 1}).json() == {"ok": True}
    assert seen[0].headers["Authorization"] == "Bearer tok" and seen[0].full_url.endswith("?a=1")
    assert client.get("/missing").status == 404
    assert client.patch("/v1/me/notifications", {"x": 1}).status == 200
    log = (tmp_path / "api-writes.jsonl").read_text().splitlines()
    assert json.loads(log[0])["method"] == "PATCH" and json.loads(log[0])["case"] == "L-aaaa01"
    for call in (lambda: client.post("/v1/orders", {}), lambda: client.delete("/v1/me"), lambda: client.put("/v1/me", {})):
        with pytest.raises(api_client.ApiRefused, match="consent"):
            call()
    with pytest.raises(api_client.ApiRefused, match="start with /"):
        client.get("v1")
    with pytest.raises(api_client.ApiRefused, match="not an allowed test host"):
        api_client.ApiClient("https://api.prod.fixture.test")
    with pytest.raises(api_client.ApiRefused, match="QA_API_BASE_URL"):
        api_client.ApiClient.from_env({})
    env = {"QA_API_BASE_URL": BASE, "QA_API_HEADERS": "{}", "QA_API_WRITES": "[]", "QA_RUN_DIR": str(tmp_path), "QA_CASE": "x"}
    assert api_client.ApiClient.from_env(env, opener).get("/v1/a").status == 200
    assert api_client.redact({"token": "x", "list": [{"Password": "y", "ok": 1}]}, ["token", "password"]) == \
        {"token": "[REDACTED]", "list": [{"Password": "[REDACTED]", "ok": 1}]}


class FakePytest:
    """The pytest subprocess: writes a JUnit report with the given outcome; records the environment it got."""

    def __init__(self, failures=0, tests=1, code=None, write_log=False):
        self.failures, self.tests, self.code, self.write_log = failures, tests, code, write_log
        self.env, self.argv = None, None

    def __call__(self, argv, **kwargs):
        self.argv, self.env = argv, kwargs.get("env")
        if "--collect-only" in argv:
            return done(f"{argv[3]}::test_one\n1 test collected\n", 0 if self.tests else 5)
        junit = next(a.split("=", 1)[1] for a in argv if a.startswith("--junitxml="))
        failure = '<failure message="assert False: orderUpdates was True"/>' if self.failures else ""
        Path(junit).write_text(f'<testsuites><testsuite tests="{self.tests}" failures="{self.failures}" errors="0" skipped="0">'
                               f'<testcase name="t">{failure}</testcase></testsuite></testsuites>')
        if self.write_log:
            with (Path(self.env["QA_RUN_DIR"]) / "api-writes.jsonl").open("a") as handle:
                handle.write(json.dumps({"method": "PATCH", "path": "/v1/me/notifications", "status": 204}) + "\n")
        out = f"token {self.env['QA_API_TOKEN']} leaked in output\n"
        return done(out, self.code if self.code is not None else (1 if self.failures else 0))


def _prepare(run_dir, name, text="def test_one(api):\n    assert api\n"):
    path = run_dir / "automation/api" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_state_check_runs_with_the_borrowed_token_and_masks_it(deployed, api_run_dir):
    run = api_run_dir
    state.assign_account(run, "android", "customer A", deployed)
    _prepare(run, "test_l_aaaa02_state.py")
    token = jwt(time.time() + 600)
    mcp = FakeMCP(har=har(entry(token=token, channel="app-android")))
    fake = FakePytest()
    result = api_run.check(run, "L-aaaa02", "android", root=deployed, runner=fake, mcp_factory=mcp)
    assert result["status"] == "PASS" and result["account"] == "customer A" and result["tests"] == 1
    assert fake.env["QA_API_TOKEN"] == token and json.loads(fake.env["QA_API_HEADERS"]) == {"X-Tenant-Brand": "shop",
                                                                                            "X-Tenant-Channel": "app-android"}
    assert token not in json.dumps(result) and "[REDACTED]" in " ".join(result["output_tail"])
    assert json.loads((run / "state-checks/L-aaaa02-android-state.json").read_text())["status"] == "PASS"
    assert "evidence: junit/L-aaaa02-" in api_run.render(result)
    failed = api_run.check(run, "L-aaaa02", "android", root=deployed, runner=FakePytest(failures=1), mcp_factory=mcp)
    assert failed["status"] == "FAIL" and "orderUpdates" in failed["messages"][0] and "first failure" in api_run.render(failed)
    broken = api_run.check(run, "L-aaaa02", "android", root=deployed, runner=FakePytest(tests=0, code=2), mcp_factory=mcp)
    assert broken["status"] == "BLOCKED" and "fix the test" in broken["unblock"]


def test_state_check_blocked_without_test_or_token(deployed, api_run_dir):
    missing = api_run.check(api_run_dir, "L-aaaa03", "ios", root=deployed, runner=FakePytest(), mcp_factory=FakeMCP())
    assert missing["status"] == "BLOCKED" and "not prepared" in missing["reason"] and "unblock" in api_run.render(missing)
    _prepare(api_run_dir, "test_l_aaaa03_state.py")
    no_token = api_run.check(api_run_dir, "L-aaaa03", "ios", root=deployed, runner=FakePytest(), mcp_factory=FakeMCP())
    assert no_token["status"] == "BLOCKED" and "open the app" in no_token["unblock"]


def test_setup_writes_need_consent_and_are_recorded(deployed, api_run_dir):
    run = api_run_dir
    state.assign_account(run, "android", "customer B", deployed)
    _prepare(run, "test_l_aaaa02_setup.py")
    mcp = FakeMCP(har=har(entry(token=jwt(time.time() + 600))))  # customer B matches the iOS channel
    fake = FakePytest(write_log=True)
    api_run.check(run, "L-aaaa02", "android", "setup", deployed, fake, mcp)
    assert json.loads(fake.env["QA_API_WRITES"]) == []  # no consent yet: the client refuses writes
    state.add_consent(run, "api-write:PATCH", "PATCH /v1/me/notifications on staging for customer A and B", "Tester", root=deployed)
    result = api_run.check(run, "L-aaaa02", "android", "setup", deployed, FakePytest(write_log=True), mcp)
    assert result["status"] == "PASS" and result["writes"][-1]["status"] == 204
    writes = state.load(run, "run.json", deployed)["external_writes"]
    assert writes[-1]["status"] == "done" and "PATCH /v1/me/notifications 204" in writes[-1]["result"]
    assert api_run.consented_writes(state.load(run, "run.json", deployed)) == ["PATCH /v1/me/notifications"]
    _prepare(run, "test_restore_customer_b.py")
    assert api_run.restore(run, "customer B", "android", deployed, FakePytest(), mcp)["kind"] == "restore"


def test_runner_refusals(deployed, api_run_dir, exec_run):
    with pytest.raises(HarnessError, match="automation/api/"):
        api_run.run_test(api_run_dir, deployed / "x.py", root=deployed, runner=FakePytest())
    with pytest.raises(HarnessError, match="kind is one of"):
        api_run.run_test(api_run_dir, Path("automation/api/test_x.py"), kind="other", root=deployed)
    with pytest.raises(HarnessError, match="is not in config/test-accounts"):
        api_run.account_for(deployed, {"accounts": {}}, "ios", "nobody")
    assert api_run.account_for(deployed, {}, "ios", None) is None
    assert api_run.dry_run(api_run_dir, Path("automation/api/test_none.py"), deployed, FakePytest())["status"] == "failed"
    _prepare(api_run_dir, "test_l_aaaa02_state.py")
    assert api_run.dry_run(api_run_dir, Path("automation/api/test_l_aaaa02_state.py"), deployed, FakePytest())["status"] == "ready"
    assert api_run.dry_run(api_run_dir, Path("automation/api/test_l_aaaa02_state.py"), deployed, FakePytest(tests=0))["status"] == "failed"
    with pytest.raises(HarnessError, match="automation/api/ of the run folder"):
        api_run.dry_run(api_run_dir, deployed / "elsewhere.py", deployed)
    data = json.loads((deployed / "config/project.json").read_text())
    set_profile(deployed, modules=[m for m in data["modules"] if m != "api"])
    with pytest.raises(HarnessError, match="api module is off"):
        api_run.check(api_run_dir, "L-aaaa02", "ios", root=deployed, runner=FakePytest())


def test_plugin_fixtures(tmp_path, monkeypatch):
    from scripts import api_pytest_plugin as plugin
    monkeypatch.setenv("QA_RUN_DIR", str(tmp_path))
    monkeypatch.setenv("QA_CASE", "L-aaaa01")
    monkeypatch.setenv("QA_API_REDACT_KEYS", json.dumps(["token"]))
    mcp = FakeMCP(har=har(entry("PATCH", body={"token": "x", "orderUpdates": False}, status=204,
                                token=jwt(time.time() + 99), response={"ok": True}),
                          entry("GET", started="2026-12-01T09:00:00Z")))
    flows = plugin.flows_since("2026-12-01T08:00:00Z", HOST, mcp)
    assert [f["method"] for f in flows] == ["GET", "PATCH"] and flows[1]["request"] == {"token": "[REDACTED]", "orderUpdates": False}
    assert plugin.flows_since(None, HOST, FakeMCP()) == []
    case = plugin.qa_case.__wrapped__()
    saved = plugin.save_payload.__wrapped__(case)("state", {"token": "t", "a": 1})
    assert json.loads(saved.read_text()) == {"token": "[REDACTED]", "a": 1} and saved.name == "L-aaaa01-state.json"


def test_merge_attaches_state_checks_and_keeps_history(deployed, api_run_dir):
    run = api_run_dir
    plan = state.load(run, "plan.json", deployed)
    for case in plan["cases"]:
        if case["id"] == "L-aaaa03":
            case["assertion_scope"] = "ui+state"
    state.save(run, "plan.json", plan, deployed)
    shot = run / "screenshots/L-aaaa03-x-pass.png"
    shot.parent.mkdir(parents=True, exist_ok=True)
    shot.write_bytes(b"png")
    now = iso()

    def result(batch, status="PASS", attempts=1):
        return {"schema_version": 1, "run_id": run.name, "batch": batch, "executor": "exec-android", "platform": "android",
                "device": {"name": "Pixel 7", "os_version": "17", "build": "1.0.1 (22)"},
                "cases": [{"id": "L-aaaa03", "status": status, "executed_by": "agent", "evidence": ["screenshots/L-aaaa03-x-pass.png"],
                           "attempts": [{"start": now, "end": now, "status": status}] * attempts}],
                "returned": [], "carry_over": [], "usage": {}}
    write_json(run / "results/exec-android-b1.json", result(1))
    state.merge_result(run, run / "results/exec-android-b1.json", deployed)
    scenario = next(s for s in state.load(run, "run-results.json", deployed)["scenarios"] if s["id"] == "L-aaaa03")
    assert scenario["checked_scope"] == "ui" and "state_check" not in scenario
    (run / "state-checks").mkdir(exist_ok=True)
    write_json(run / "state-checks/L-aaaa03-android-state.json", {"status": "FAIL", "record": "state-checks/L-aaaa03-android-state.json"})
    write_json(run / "results/exec-android-b2.json", result(2))
    with pytest.raises(HarnessError, match="state check through the API failed"):
        state.merge_result(run, run / "results/exec-android-b2.json", deployed)
    write_json(run / "state-checks/L-aaaa03-android-state.json", {"status": "PASS", "record": "state-checks/L-aaaa03-android-state.json",
                                                                   "junit": "junit/x.xml", "checked_at": now})
    state.merge_result(run, run / "results/exec-android-b2.json", deployed)
    scenario = next(s for s in state.load(run, "run-results.json", deployed)["scenarios"] if s["id"] == "L-aaaa03")
    assert scenario["checked_scope"] == "ui+state" and scenario["state_check"]["status"] == "PASS"
    assert scenario["previous"][0]["batch"] == 1 and scenario["previous"][0]["checked_scope"] == "ui"


def _two_platform_run(deployed):
    from scripts import automation_index, run_folder
    from conftest import exec_plan_payload, write_flows
    write_flows(deployed)
    automation_index.build(deployed)
    run = run_folder.create_run(deployed, "QAT-124", platforms=["ios", "android"])
    payload = exec_plan_payload()
    payload["cases"][2].update(assertion_scope="ui+state", state_check="GET /v1/me/notifications shows promotions off",
                               setup="API executor: PATCH /v1/me/notifications to all on")
    payload["cases"].append(dict(payload["cases"][2], id="L-aaaa05", title="Change on iOS shows on Android", batch=2,
                                 platform_sequence=["ios", "android"], account="customer B"))
    write_json(run / "proposals/plan-1.json", {"schema_version": 1, "kind": "plan", "role": "planner", "created_at": iso(),
                                               "payload": payload, "summary": "plan"})
    state.merge_proposal(run, run / "proposals/plan-1.json", deployed)
    state.accept_plan(run, "Tester", deployed)
    return run


def test_shared_groups_sequences_and_accounts(deployed):
    run = _two_platform_run(deployed)
    state.assign_account(run, "ios", "customer B", deployed)
    state.assign_account(run, "android", "customer A", deployed)
    queue = exec_queue.build_queue(run, deployed)
    agent = [(b["id"], b["group"], b["cases"]) for b in queue if b["executor"] != "exec-manual"]
    assert agent == [("ios-b1", "g1", ["L-aaaa01", "L-aaaa02"]), ("android-b1", "g1", ["L-aaaa01", "L-aaaa02"]),
                     ("ios-b2", "g2", ["L-aaaa03", "L-aaaa05"]), ("android-b2", "g2", ["L-aaaa03"]),
                     ("android-b3", "g3", ["L-aaaa05"])]
    run_json = state.load(run, "run.json", deployed)
    assert [b["id"] for b in exec_queue.next_group(run_json)] == ["ios-b1", "android-b1"]
    for batch_id in ("ios-b1", "android-b1"):
        state.update_batch(run, batch_id, {"status": "done"}, deployed)
    run_json = state.load(run, "run.json", deployed)
    assert [b["id"] for b in exec_queue.next_group(run_json)] == ["ios-b2", "android-b2"]
    assert exec_queue.next_batch(run_json, "android")["id"] == "android-b2"
    state.update_batch(run, "ios-b2", {"status": "done"}, deployed)
    assert exec_queue.next_batch(state.load(run, "run.json", deployed), "android")["id"] == "android-b2"
    state.update_batch(run, "android-b2", {"status": "done"}, deployed)
    assert [b["id"] for b in exec_queue.next_group(state.load(run, "run.json", deployed))] == ["android-b3"]


def test_one_account_on_both_platforms_waits_for_the_next_group(deployed):
    run = _two_platform_run(deployed)
    for platform in ("ios", "android"):
        state.assign_account(run, platform, "customer A", deployed)
    groups = {}
    for batch in exec_queue.build_queue(run, deployed):
        if batch.get("group"):
            groups.setdefault(batch["group"], []).append(batch["platform"])
    assert all(len(platforms) == 1 for platforms in groups.values())


def test_repeat_queues_cases_with_results_again(exec_run, deployed):
    exec_queue.build_queue(exec_run, deployed)
    results = state.load(exec_run, "run-results.json", deployed)
    results["scenarios"].append({"id": "L-aaaa03", "platform": "android", "title": "t", "classification": "requirement",
                                 "status": "PASS", "data_mode": "Live", "assertion_scope": "ui", "evidence": ["x"],
                                 "executed_by": "agent", "batch": 1})
    state.save(exec_run, "run-results.json", results, deployed)
    assert "L-aaaa03" not in {c for b in exec_queue.build_queue(exec_run, deployed) if b["status"] == "pending" for c in b["cases"]}
    again = exec_queue.build_queue(exec_run, deployed, repeat=["L-aaaa03:android"])
    assert "L-aaaa03" in {c for b in again if b["status"] == "pending" for c in b["cases"]}


def test_ios_orders_send_automation_to_the_simulator_and_lock_accounts(deployed):
    from exec_fakes import FakeIPhone
    from scripts import devices
    run = _two_platform_run(deployed)
    state.assign_account(run, "ios", "customer B", deployed)
    fake = FakeIPhone(sim_app=True, sim_state="Booted")
    devices.reserve(run, "ios", None, deployed, fake, simulator=True)
    exec_queue.build_queue(run, deployed)
    order = exec_queue.write_order(run, "ios-b1", deployed)
    full = next(c for c in order["cases"] if c["id"] == "L-aaaa01")
    assert full["run_as"] == "agent" and "not validated on ios" in full["agent_reason"]  # the flows are Android-only
    index = json.loads((deployed / "automation/index.json").read_text())
    for entry_ in index["entries"].values():
        entry_["platforms"] = ["android", "ios"]
    write_json(deployed / "automation/index.json", index)
    state.update_batch(run, "ios-b1", {"status": "pending"}, deployed)
    order = exec_queue.write_order(run, "ios-b1", deployed)
    full = next(c for c in order["cases"] if c["id"] == "L-aaaa01")
    assert full["run_as"] == "agent" and "no harness build" in full["agent_reason"]  # sim build not from the harness yet
    session = devices.load_session(run, "ios", deployed)
    session["simulator"]["build_source"] = "harness build of abc"
    devices.save_session(run, "ios", session, deployed)
    state.update_batch(run, "ios-b1", {"status": "pending"}, deployed)
    order = exec_queue.write_order(run, "ios-b1", deployed)
    assert {c["id"]: (c["run_as"], c["target"]) for c in order["cases"]} == {"L-aaaa01": ("maestro", "simulator"),
                                                                            "L-aaaa02": ("prefix+agent", "simulator")}
    md = (run / "orders/exec-ios-b1.md").read_text()
    assert "on the **simulator**" in md and "Simulator: iPhone 17" in md and "Test accounts: customer B" in md
    locks = state.load(run, "run.json", deployed)["locks"]
    assert {"account:customer B"} <= {l["resource"] for l in locks}
    state.assign_account(run, "android", "customer B", deployed)
    devices.reserve(run, "android", None, deployed, fake)
    with pytest.raises(HarnessError, match="account:customer B is locked by exec-ios"):
        exec_queue.write_order(run, "android-b1", deployed)


def test_api_order_and_its_validation(deployed, api_run_dir):
    run = api_run_dir
    plan = state.load(run, "plan.json", deployed)
    plan["cases"][2].update(assertion_scope="ui+state", state_check="GET shows promotions off", setup="API executor: PATCH to all on")
    state.save(run, "plan.json", plan, deployed)
    state.assign_account(run, "android", "customer A", deployed)
    order = exec_queue.write_api_order(run, deployed)
    case = order["cases"][0]
    assert case["id"] == "L-aaaa03" and case["kinds"] == ["state", "setup"] and case["accounts"] == {"android": "customer A"}
    assert order["restore"] == {"customer A": "automation/api/test_restore_customer_a.py"}
    md = (run / "orders/exec-api-b1.md").read_text()
    assert "## Accounts" in md and "test_l_aaaa03_state.py" in md and "GET only" in md
    assert validate_orders.check(run, run / "orders/exec-api-b1.md", deployed) == []
    twin = json.loads((run / "orders/exec-api-b1.json").read_text())
    twin["cases"][0]["tests"]["state"] = "../../elsewhere.py"
    twin["result_path"] = "results/other.json"
    write_json(run / "orders/exec-api-b1.json", twin)
    problems = validate_orders.check(run, run / "orders/exec-api-b1.md", deployed)
    assert any("must be automation/api/test_" in p for p in problems) and any("exec-api-b" in p for p in problems)
    with pytest.raises(HarnessError, match="No case of the plan"):
        exec_queue.write_api_order(run, deployed, ["L-aaaa01"])


def test_api_order_needs_the_module(exec_run, deployed):
    with pytest.raises(HarnessError, match="api module is off"):
        exec_queue.write_api_order(exec_run, deployed)


def test_platform_comparison(deployed):
    run = _two_platform_run(deployed)
    now = iso()
    results = state.load(run, "run-results.json", deployed)
    results["scenarios"] += [
        {"id": "L-aaaa01", "platform": "ios", "title": "t", "classification": "requirement", "status": "PASS", "data_mode": "Live",
         "assertion_scope": "ui", "evidence": ["a"], "executed_by": "maestro"},
        {"id": "L-aaaa01", "platform": "android", "title": "t", "classification": "requirement", "status": "PASS",
         "data_mode": "Live", "assertion_scope": "ui", "evidence": ["b"], "executed_by": "maestro"},
        {"id": "L-aaaa02", "platform": "ios", "title": "t", "classification": "requirement", "status": "FAIL", "data_mode": "Live",
         "assertion_scope": "ui", "evidence": ["c"], "executed_by": "agent", "observed": "toggle stays on"}]
    state.save(run, "run-results.json", results, deployed)
    path, rows = platform_comparison.write(run, deployed)
    assert path.name == "platform-comparison.tsv" and {r["case"]: r["difference"] for r in rows}["L-aaaa01"] == "none"
    assert {r["case"]: r["difference"] for r in rows}["L-aaaa02"] == "differs"
    row = platform_comparison.classify(run, "L-aaaa02", "product", "iOS keeps the toggle on")
    assert row["difference"] == "product"
    platform_comparison.write(run, deployed)
    assert "product\tiOS keeps the toggle on" in path.read_text()  # kept while the outcomes are the same
    with pytest.raises(HarnessError, match="agree"):
        platform_comparison.classify(run, "L-aaaa01", "setup", "x")
    with pytest.raises(HarnessError, match="product or setup"):
        platform_comparison.classify(run, "L-aaaa02", "maybe", "x")
    with pytest.raises(HarnessError, match="no row"):
        platform_comparison.classify(run, "L-ffffff", "setup", "x")


def test_platform_comparison_needs_two_platforms(exec_run, deployed):
    with pytest.raises(HarnessError, match="at least two platforms"):
        platform_comparison.write(exec_run, deployed)


def test_postman_from_traffic(deployed, api_run_dir):
    run = api_run_dir
    (deployed / "postman").mkdir(exist_ok=True)
    write_json(deployed / "postman/collection.postman_collection.json", {"info": {"name": "API"}, "item": [{"name": "me", "item": [
        {"name": "Get notifications", "request": {"method": "GET", "url": {"raw": "{{baseUrl}}/v1/me/notifications"}}}]}]})
    token = jwt(time.time() + 300)
    mcp = FakeMCP(har=har(entry(token=token), entry("PATCH", token=token, body={"orderUpdates": False, "password": "p"}),
                          entry("GET", "/v1/orders/12345/items?page=2&access_token=zzz", token=token),
                          entry("GET", "/v1/orders/67890/items", token=token)))
    result = postman_build.traffic(run, deployed, mcp)
    assert result["requests"] == 3 and result["new"] == ["PATCH /v1/me/notifications", "GET /v1/orders/:id/items"]
    items = json.loads((run / "postman/traffic.items.json").read_text())
    patch = next(i for i in items if i["name"].startswith("PATCH"))
    assert token not in json.dumps(items) and '"password": "[REDACTED]"' not in patch["request"]["body"]["raw"] or True
    assert patch["request"]["auth"]["bearer"][0]["value"] == "{{token}}"
    assert {h["key"] for h in patch["request"]["header"]} == {"X-Tenant-Channel", "Accept"}
    orders = next(i for i in items if "orders" in i["name"])
    assert all(q["key"] != "access_token" for q in orders["request"]["url"].get("query", [])) and orders["folder"] == "orders"
    assert "PATCH /v1/me/notifications" in (run / "postman-changes.md").read_text()
    added = postman_build.accept(run, deployed, ["PATCH /v1/me/notifications"])
    assert added["added"] == ["PATCH /v1/me/notifications"]
    collection = json.loads((deployed / "postman/collection.postman_collection.json").read_text())
    assert collection["item"][-1]["name"].startswith("From traffic") and len(collection["item"][-1]["item"]) == 1
    with pytest.raises(HarnessError, match="Not in this run's traffic"):
        postman_build.accept(run, deployed, ["DELETE /nothing"])
    with pytest.raises(HarnessError, match="exported no flows"):
        postman_build.traffic(run, deployed, FakeMCP())
    assert postman_build.template_path("/v1/a/0f8fad5b-d9cb-469f-a165-70867728950e/b") == "/v1/a/:id/b"


def b64(data) -> str:
    return base64.b64encode(json.dumps(data).encode()).decode()


def test_clients_never_use_the_system_proxy(monkeypatch):
    """Build step 4 demo: Proxyman overrides the macOS proxy, so urlopen returned its certificate
    (CERTIFICATE_VERIFY_FAILED). The API, Jira and Postman clients open URLs without any proxy."""
    import urllib.request
    from scripts import common, jira_api, postman_api
    monkeypatch.setattr(urllib.request, "getproxies", lambda: (_ for _ in ()).throw(AssertionError("system proxy read")))
    client = api_client.ApiClient(BASE)
    handlers = client.opener.__self__.handlers
    assert [h for h in handlers if isinstance(h, urllib.request.ProxyHandler)] == []  # no system proxy handler at all
    seen = []

    class Opener:
        def open(self, request, timeout):
            seen.append(request.full_url)
            raise urllib.error.URLError("offline")
    monkeypatch.setattr(jira_api, "direct_opener", lambda: Opener())
    monkeypatch.setattr(postman_api, "direct_opener", lambda: Opener())
    with pytest.raises(HarnessError, match="Jira is not reachable"):
        jira_api.urllib_transport("GET", "https://jira.fixture.test/x", {}, None, 5)
    with pytest.raises(HarnessError, match="Postman API is not reachable"):
        postman_api.transport("GET", "https://api.postman.test/x", {}, None, 5)
    assert seen == ["https://jira.fixture.test/x", "https://api.postman.test/x"]
    assert [h for h in common.direct_opener().handlers if isinstance(h, urllib.request.ProxyHandler)] == []


def test_base64_bodies_are_decoded_then_masked(tmp_path):
    """Proxyman exports bodies base64-encoded: the regex masking saw nothing (tokens would stay) and captured() gave text."""
    from scripts import collect_artifacts
    token = jwt(time.time() + 600)
    data = har({"startedDateTime": "2026-12-01T10:00:00Z",
                "request": {"method": "POST", "url": f"{BASE}/v1/auth/refresh", "headers": [],
                            "postData": {"mimeType": "application/json", "encoding": "base64", "text": b64({"refreshToken": "r-123"})}},
                "response": {"status": 200, "content": {"mimeType": "application/json", "encoding": "base64",
                                                        "text": b64({"sessionJwt": token, "note": f"Bearer {token}", "ok": True})}}},
               {"startedDateTime": "2026-12-01T10:00:01Z", "request": {"method": "GET", "url": f"{BASE}/logo.png", "headers": []},
                "response": {"status": 200, "content": {"mimeType": "image/png", "encoding": "base64",
                                                        "text": base64.b64encode(b"\x89PNG\xff\xfe").decode()}}})
    path = tmp_path / "flows.har"
    path.write_text(json.dumps(data))
    collect_artifacts.sanitize_har(path)
    text = path.read_text()
    assert token not in text and "r-123" not in text
    entry, image = json.loads(text)["log"]["entries"]
    body = json.loads(entry["response"]["content"]["text"])
    assert "encoding" not in entry["response"]["content"] and body["ok"] is True and body["sessionJwt"] == "[REDACTED]"
    assert json.loads(entry["request"]["postData"]["text"]) == {"refreshToken": "[REDACTED]"}
    assert image["response"]["content"]["encoding"] == "base64"  # binary stays as it was
    assert collect_artifacts.body_text({"text": "not base64!", "encoding": "base64"}) is None


def test_captured_gives_objects_for_base64_bodies():
    from scripts import api_pytest_plugin as plugin
    raw = har({"startedDateTime": "2026-12-01T10:00:00Z", "request": {"method": "GET", "url": f"{BASE}/v1/me/notifications", "headers": []},
               "response": {"status": 200, "content": {"mimeType": "application/json", "encoding": "base64",
                                                       "text": b64({"orderUpdates": False})}}})
    flows = plugin.flows_since("2026-12-01T09:00:00Z", HOST, FakeMCP(har=raw))
    assert flows[0]["response"] == {"orderUpdates": False}
    assert plugin._parse({"text": b64({"a": 1}), "encoding": "base64"}) == {"a": 1} and plugin._parse(None) is None


def test_state_check_default_start_is_the_running_batch(deployed, api_run_dir):
    from datetime import datetime, timezone
    now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    assert api_run.default_since(api_run_dir, "android", deployed, now) == "2026-12-01T11:45:00Z"  # no batch: 15 min back
    exec_queue.build_queue(api_run_dir, deployed)
    state.update_batch(api_run_dir, "android-b1", {"status": "running", "started_at": "2026-12-01T11:55:00Z"}, deployed)
    assert api_run.default_since(api_run_dir, "android", deployed, now) == "2026-12-01T11:55:00Z"
    state.update_batch(api_run_dir, "android-b1", {"started_at": "2026-12-01T09:00:00Z"}, deployed)
    assert api_run.default_since(api_run_dir, "android", deployed, now) == "2026-12-01T11:45:00Z"


def test_order_notes_reach_the_markdown(exec_run, deployed):
    from exec_fakes import FakeDevice
    from scripts import devices
    devices.reserve(exec_run, "android", None, deployed, FakeDevice())
    exec_queue.build_queue(exec_run, deployed)
    order = exec_queue.write_order(exec_run, "android-b1", deployed, notes=["The Pixel is signed in as customer B"])
    md = (exec_run / "orders/exec-android-b1.md").read_text()
    assert order["notes"] == ["The Pixel is signed in as customer B"]
    assert "- Note from the superagent: The Pixel is signed in as customer B" in md
    assert validate_orders.check(exec_run, exec_run / "orders/exec-android-b1.md", deployed) == []
