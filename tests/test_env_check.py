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


def test_provenance_needs_a_reserved_device(exec_run, deployed):
    with pytest.raises(HarnessError, match="No device is reserved"):
        provenance.resolve(exec_run, "android", deployed)
