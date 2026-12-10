"""Build step 3: environment and account readiness before the first batch (gate 31) and build provenance (gate 2)."""
import json
import ssl
import urllib.error
import urllib.request

import pytest

from conftest import set_profile
from exec_fakes import FakeDevice
from scripts import devices, env_check, provenance, state
from scripts.common import HarnessError


def deps(*items):
    return [dict({"service": "Gateway", "environment": "staging", "mode": "real", "owner": "Backend team",
                  "check": {"type": "http_get", "url": "https://gateway.staging.example.com/health"}}, **item) for item in items]


def test_services_accounts_and_blocked_cases(exec_run, deployed):
    set_profile(deployed, env_dependencies=deps({}, {"service": "Payments", "mode": "unavailable", "areas": ["checkout"],
                                                     "check": {"type": "none"}},
                                                {"service": "Push", "mode": "proxyman_mock", "check": {"type": "none"}},
                                                {"service": "Collection", "check": {"type": "postman_request", "request": "Health"}},
                                                {"service": "Prod", "check": {"type": "http_get", "url": "https://api.production.example.com/health"}}),
                production_markers=["production"])
    (deployed / "config/test-accounts.local.json").write_text(json.dumps({"accounts": [
        {"alias": "member", "identifier": "qa.member@example.com", "role": "member", "environment": "staging"},
        {"alias": "unused", "identifier": "other@example.com", "role": "admin"}]}))
    seen = []
    report = env_check.check(exec_run, deployed, getter=lambda url, headers: seen.append(url) or 200)
    status = {s["service"]: s["status"] for s in report["services"]}
    assert status == {"Gateway": "ok", "Payments": "failed", "Push": "skipped", "Collection": "skipped", "Prod": "skipped"}
    assert seen == ["https://gateway.staging.example.com/health"]  # GET only, never a production host (rule 8)
    assert report["blocked_cases"] == []  # Payments blocks only checkout cases
    assert report["accounts"][0]["alias"] == "member" and len(report["accounts"][0]["cases"]) == 4
    assert "No case is blocked" in env_check.render(report)


def test_a_failed_service_blocks_its_cases_before_the_batch(exec_run, deployed):
    set_profile(deployed, env_dependencies=deps({}))
    report = env_check.check(exec_run, deployed, getter=lambda url, headers: 503)
    assert report["services"][0]["status"] == "failed" and len(report["blocked_cases"]) == 4
    assert "Backend team" in report["blocked_cases"][0]["unblock"]
    assert env_check.apply(exec_run, report, deployed)["preset"] == 4
    scenarios = state.load(exec_run, "run-results.json", deployed)["scenarios"]
    assert {s["status"] for s in scenarios} == {"BLOCKED"} and all("Unblock:" in s["reason"] for s in scenarios)
    assert {s.get("preset_source") for s in scenarios} == {"envcheck"}

    def boom(url, headers):
        raise OSError("connection refused")
    report = env_check.check(exec_run, deployed, getter=boom)
    assert report["services"][0]["detail"].startswith("GET failed: OSError")
    assert env_check.apply(exec_run, report, deployed) == {"preset": 4, "lifted": [], "kept": []}  # re-preset, idempotent


def test_a_rerun_lifts_the_presets_of_a_dependency_that_answers_now(exec_run, deployed):
    set_profile(deployed, env_dependencies=deps({}))
    env_check.apply(exec_run, env_check.check(exec_run, deployed, getter=lambda url, headers: 503), deployed)
    outcome = env_check.apply(exec_run, env_check.check(exec_run, deployed, getter=lambda url, headers: 200), deployed)
    assert outcome["preset"] == 0
    assert sorted(item["id"] for item in outcome["lifted"]) == ["L-aaaa01", "L-aaaa02", "L-aaaa03", "L-aaaa04"]
    assert state.load(exec_run, "run-results.json", deployed)["scenarios"] == []
    audit = [m for m in state.load(exec_run, "run.json", deployed)["merges"] if m["source"] == "env-check.json"]
    assert len(audit) == 4 and all(m["note"].startswith("gate 31 preset lifted:") for m in audit)
    assert "Gateway is unavailable" in audit[0]["note"]


def test_tls_interception_behind_a_system_proxy_is_reported_not_blocked(exec_run, deployed):
    set_profile(deployed, env_dependencies=deps({}))

    def intercepted(url, headers):
        raise urllib.error.URLError(ssl.SSLCertVerificationError(
            1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed certificate in certificate chain"))
    report = env_check.check(exec_run, deployed, getter=intercepted, proxy_for=lambda url: "http://127.0.0.1:9090")
    service = report["services"][0]
    assert service["status"] == "intercepted" and report["blocked_cases"] == []
    assert "127.0.0.1:9090" in service["detail"] and "SSL Proxying" in service["detail"]
    assert "intercepted" in env_check.render(report)
    assert env_check.apply(exec_run, report, deployed)["preset"] == 0
    # The same TLS error without a system proxy is a real failure of the service.
    report = env_check.check(exec_run, deployed, getter=intercepted, proxy_for=lambda url: None)
    assert report["services"][0]["status"] == "failed" and len(report["blocked_cases"]) == 4


TENANT = {"X-Tenant-Brand": "shop", "X-Tenant-Market": "uk", "X-Tenant-Channel": "app-android"}


def test_a_check_sends_the_headers_from_the_profile(exec_run, deployed):
    set_profile(deployed, env_dependencies=deps({"check": {"type": "http_get", "url": "https://gateway.staging.example.com/v1/auth/config",
                                                           "headers": TENANT}}))
    sent = []
    report = env_check.check(exec_run, deployed, getter=lambda url, headers: sent.append(headers) or 200)
    assert sent == [TENANT] and report["services"][0]["status"] == "ok"
    set_profile(deployed, env_dependencies=deps({}))
    sent.clear()
    env_check.check(exec_run, deployed, getter=lambda url, headers: sent.append(headers) or 200)
    assert sent == [{}]


@pytest.mark.parametrize("name", ["Authorization", "Proxy-Authorization", "Cookie", "X-Api-Key", "X-Session-Token", "client_secret"])
def test_a_check_never_sends_credential_headers(exec_run, deployed, name):
    set_profile(deployed, env_dependencies=deps({"check": {"type": "http_get", "url": "https://gateway.staging.example.com/health",
                                                           "headers": dict(TENANT, **{name: "value"})}}))
    sent = []
    report = env_check.check(exec_run, deployed, getter=lambda url, headers: sent.append(url) or 200)
    service = report["services"][0]
    assert sent == [] and service["status"] == "skipped" and "rule 9" in service["detail"] and name in service["detail"]
    assert report["blocked_cases"] == []


def test_http_get_reads_the_status_without_the_system_proxy(monkeypatch):
    class Response:
        status = 204

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class Opener:
        def __init__(self, outcome):
            self.outcome = outcome

        def open(self, request, timeout):
            self.request = request
            if isinstance(self.outcome, Exception):
                raise self.outcome
            return self.outcome

    def system_proxy_used(*a, **kw):
        raise AssertionError("urlopen goes through the system proxy")
    monkeypatch.setattr(env_check.urllib.request, "urlopen", system_proxy_used)
    opener = Opener(Response())
    monkeypatch.setattr(env_check, "direct_opener", lambda: opener)
    assert env_check.http_get("https://x.example.com", TENANT) == 204
    sent = {name.lower(): value for name, value in opener.request.header_items()}
    assert sent == {"user-agent": "qa-harness-env-check", "x-tenant-brand": "shop", "x-tenant-market": "uk",
                    "x-tenant-channel": "app-android"}
    assert opener.request.get_method() == "GET"
    assert env_check.http_get("https://x.example.com") == 204
    monkeypatch.setattr(env_check, "direct_opener",
                        lambda: Opener(urllib.error.HTTPError("https://x.example.com", 404, "missing", {}, None)))
    assert env_check.http_get("https://x.example.com") == 404


def test_the_direct_opener_ignores_proxy_settings(monkeypatch):
    for name in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9090")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    assert urllib.request.getproxies()["https"] == "http://127.0.0.1:9090"  # the environment names a proxy
    def proxies(opener):
        return [h.proxies for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler) and h.proxies]
    assert proxies(urllib.request.build_opener())  # the default opener (urlopen) would use it
    assert proxies(env_check.direct_opener()) == []
    assert env_check.system_proxy("https://gateway.staging.example.com/health") == "http://127.0.0.1:9090"


def _reserved(run, root):
    devices.reserve(run, "android", None, root, FakeDevice())


def test_provenance_from_github_actions(exec_run, deployed):
    _reserved(exec_run, deployed)
    set_profile(deployed, provenance_sources=[{"type": "github_actions", "id": "org/app:Android", "platforms": ["android"]},
                                              {"type": "firebase_app_distribution", "id": "app-1"}])
    runs = [{"run_number": 22, "head_sha": "abc123", "name": "Android build", "display_title": "Release", "conclusion": "success"},
            {"run_number": 21, "head_sha": "def456", "name": "Android build", "display_title": "x", "conclusion": "success"}]
    entry = provenance.resolve(exec_run, "android", deployed, runner=FakeDevice(runs=runs))
    assert entry["status"] == "verified" and entry["commit"] == "abc123" and entry["commit_source"] == "github_actions"
    assert "firebase_app_distribution is not checked" in entry["note"]
    data = json.loads((exec_run / "build-provenance.json").read_text())
    assert data["platforms"]["android"]["label"] == "1.0.1 (22)"


def test_provenance_ambiguous_unverified_and_stated(exec_run, deployed):
    _reserved(exec_run, deployed)
    set_profile(deployed, provenance_sources=[{"type": "github_actions", "id": "org/app"}])
    runs = [{"run_number": 22, "head_sha": "abc123", "name": "a", "display_title": "1.0.1 22"},
            {"run_number": 40, "head_sha": "fff999", "name": "b", "display_title": "1.0.1 build 22"}]
    entry = provenance.resolve(exec_run, "android", deployed, runner=FakeDevice(runs=runs))
    assert entry["status"] == "ambiguous" and len(entry["candidates"]) == 2
    request = json.loads((exec_run / "requests/provenance-android.json").read_text())
    assert request["role"] == "provenance" and request["status"] == "open"
    set_profile(deployed, provenance_sources=[])
    assert provenance.resolve(exec_run, "android", deployed, runner=FakeDevice())["status"] == "unverified"
    stated = provenance.resolve(exec_run, "android", deployed, stated_commit="deadbeef", stated_by="Tester", runner=FakeDevice())
    assert stated["status"] == "stated" and stated["commit_source"] == "stated_by_tester"
    build_only = provenance.resolve(exec_run, "android", deployed, stated_build="23", stated_by="Tester", runner=FakeDevice())
    assert build_only["status"] == "stated" and build_only["build_number"] == "23"
    failing = FakeDevice()
    failing.runs = None
    set_profile(deployed, provenance_sources=[{"type": "github_actions", "id": "org/app"}])

    def gh_down(argv, **kw):
        if argv[0] == "gh":
            return __import__("subprocess").CompletedProcess(argv, 1, "", "HTTP 404")
        return failing(argv, **kw)
    assert "gh api failed" in provenance.resolve(exec_run, "android", deployed, runner=gh_down)["note"]


# --- Codemagic (0.7.5): the REST API v3 shapes from its OpenAPI schema, through a fake transport -----------------------

def cm_build(index, commit, workflow="android-release", status="finished", app="app-1"):
    return {"id": f"b-{index}-{workflow}", "app_id": app, "index": index, "status": status, "created_at": "2026-12-09T10:00:00Z",
            "workflow": {"id": workflow, "name": workflow.title(), "source": "file"},
            "commit": {"hash": commit, "message": "x", "author_name": None, "author_email": None, "avatar_url": None, "url": None}}


class FakeCodemagic:
    def __init__(self, pages=None, status=200):
        self.pages, self.status, self.calls = pages or [], status, []

    def __call__(self, method, url, headers, timeout):
        assert method == "GET" and headers["x-auth-token"] == "cm-token"  # the keychain value, cleaned
        self.calls.append(url)
        if self.status != 200:
            return self.status, {"detail": "Authentication is missing or invalid", "errors": [], "status_code": self.status}
        page = self.pages[len(self.calls) - 1] if len(self.calls) <= len(self.pages) else []
        cursor = f"c{len(self.calls)}" if len(self.calls) < len(self.pages) else None
        return 200, {"cursor": cursor, "data": page, "page_size": 100}


def with_keychain(device):
    def runner(argv, **kw):
        if argv[0] == "/usr/bin/security":
            return __import__("subprocess").CompletedProcess(argv, 0, "cm-token\r\n", "")
        return device(argv, **kw)
    return runner


CM = {"type": "codemagic", "id": "app-1", "team_id": "team-1", "platforms": ["android"]}


def test_codemagic_exact_match_reads_builds_of_the_app(exec_run, deployed):
    _reserved(exec_run, deployed)  # version 1.0.1, build 22
    set_profile(deployed, provenance_sources=[dict(CM, workflow_id="android-release")])
    api = FakeCodemagic([[cm_build(23, "c23"), cm_build(22, "abc123"), cm_build(22, "zzz", workflow="ios-release")],
                         [cm_build(21, "c21")]])
    entry = provenance.resolve(exec_run, "android", deployed, runner=with_keychain(FakeDevice()), transport=api)
    assert entry["status"] == "verified" and entry["commit"] == "abc123" and entry["commit_source"] == "codemagic"
    assert entry["candidates"][0]["build_id"] == "b-22-android-release" and entry["label"] == "1.0.1 (22)"
    assert api.calls[0].startswith("https://codemagic.io/api/v3/teams/team-1/builds?")
    assert "app_id=app-1" in api.calls[0] and "workflow_id=android-release" in api.calls[0] and "page_size=100" in api.calls[0]
    assert "cursor=c1" in api.calls[1] and len(api.calls) == 2  # the answer's cursor pages until it is null


def test_codemagic_match_with_a_build_number_offset(exec_run, deployed):
    _reserved(exec_run, deployed)  # codemagic.yaml: --build-number=$(($BUILD_NUMBER + 10)), so build 22 is index 12
    set_profile(deployed, provenance_sources=[dict(CM, build_number_offset=10)])
    api = FakeCodemagic([[cm_build(22, "wrong"), cm_build(12, "off123")]])
    entry = provenance.resolve(exec_run, "android", deployed, runner=with_keychain(FakeDevice()), transport=api)
    assert entry["status"] == "verified" and entry["commit"] == "off123" and entry["candidates"][0]["run_number"] == 12
    assert provenance.match_codemagic([cm_build(12, "x")], "not-a-number", "app-1", 10) == []
    assert provenance.match_codemagic([cm_build(12, "x", app="other")], "22", "app-1", 10) == []


def test_codemagic_no_match_ambiguous_match_and_401(exec_run, deployed):
    _reserved(exec_run, deployed)
    set_profile(deployed, provenance_sources=[CM])
    none = provenance.resolve(exec_run, "android", deployed, runner=with_keychain(FakeDevice()),
                              transport=FakeCodemagic([[cm_build(30, "c30")]]))
    assert none["status"] == "unverified" and none["candidates"] == [] and not (exec_run / "requests/provenance-android.json").exists()
    two = FakeCodemagic([[cm_build(22, "aaa111"), cm_build(22, "bbb222", workflow="android-qa")]])  # no workflow_id
    entry = provenance.resolve(exec_run, "android", deployed, runner=with_keychain(FakeDevice()), transport=two)
    assert entry["status"] == "ambiguous" and {c["commit"] for c in entry["candidates"]} == {"aaa111", "bbb222"}
    request = json.loads((exec_run / "requests/provenance-android.json").read_text())
    assert request["role"] == "provenance" and request["status"] == "open"
    denied = provenance.resolve(exec_run, "android", deployed, runner=with_keychain(FakeDevice()), transport=FakeCodemagic(status=401))
    assert denied["status"] == "unverified" and "Codemagic answered 401" in denied["note"] and "cm-token" not in denied["note"]
    set_profile(deployed, provenance_sources=[{"type": "codemagic", "id": "app-1"}])
    assert "team_id is missing" in provenance.resolve(exec_run, "android", deployed, runner=with_keychain(FakeDevice()),
                                                      transport=FakeCodemagic())["note"]
    with pytest.raises(HarnessError, match="HTTP 403: Authentication"):
        provenance.codemagic_builds({"project_slug": "fixture-shop"}, CM, with_keychain(FakeDevice()), FakeCodemagic(status=403))


def test_preflight_reads_codemagic_only_with_a_codemagic_source(deployed, monkeypatch):
    from scripts import preflight
    assert preflight.check_codemagic({"provenance_sources": [{"type": "github_actions", "id": "org/app"}]}) is None
    seen = []
    monkeypatch.setattr(provenance, "codemagic_builds", lambda data, source, **kw: seen.append((source["id"], kw)) or [])
    status, detail = preflight.check_codemagic({"provenance_sources": [CM]})
    assert status == "ok" and "1 Codemagic source" in detail and seen == [("app-1", {"pages": 1, "page_size": 1})]
    checks = {"codemagic": preflight.CHECKS["codemagic"]}
    assert "codemagic" not in preflight.run(deployed, checks=checks)["services"]  # no Codemagic source in this project
    set_profile(deployed, provenance_sources=[CM])
    assert preflight.run(deployed, checks=checks)["services"]["codemagic"]["status"] == "ok"


def test_provenance_needs_a_reserved_device(exec_run, deployed):
    with pytest.raises(HarnessError, match="No device is reserved"):
        provenance.resolve(exec_run, "android", deployed)
