"""Build step 3: environment and account readiness before the first batch (gate 31) and build provenance (gate 2)."""
import json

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
    report = env_check.check(exec_run, deployed, getter=lambda url: seen.append(url) or 200)
    status = {s["service"]: s["status"] for s in report["services"]}
    assert status == {"Gateway": "ok", "Payments": "failed", "Push": "skipped", "Collection": "skipped", "Prod": "skipped"}
    assert seen == ["https://gateway.staging.example.com/health"]  # GET only, never a production host (rule 8)
    assert report["blocked_cases"] == []  # Payments blocks only checkout cases
    assert report["accounts"][0]["alias"] == "member" and len(report["accounts"][0]["cases"]) == 4
    assert "No case is blocked" in env_check.render(report)


def test_a_failed_service_blocks_its_cases_before_the_batch(exec_run, deployed):
    set_profile(deployed, env_dependencies=deps({}))
    report = env_check.check(exec_run, deployed, getter=lambda url: 503)
    assert report["services"][0]["status"] == "failed" and len(report["blocked_cases"]) == 4
    assert "Backend team" in report["blocked_cases"][0]["unblock"]
    assert env_check.apply(exec_run, report, deployed) == 4
    scenarios = state.load(exec_run, "run-results.json", deployed)["scenarios"]
    assert {s["status"] for s in scenarios} == {"BLOCKED"} and all("Unblock:" in s["reason"] for s in scenarios)

    def boom(url):
        raise OSError("connection refused")
    assert env_check.check(exec_run, deployed, getter=boom)["services"][0]["detail"].startswith("GET failed: OSError")
    assert env_check.apply(exec_run, {"blocked_cases": []}, deployed) == 0


def test_http_get_reads_the_status(monkeypatch):
    import urllib.error

    class Response:
        status = 204

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(env_check.urllib.request, "urlopen", lambda request, timeout: Response())
    assert env_check.http_get("https://x.example.com") == 204

    def refuse(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 404, "missing", {}, None)
    monkeypatch.setattr(env_check.urllib.request, "urlopen", refuse)
    assert env_check.http_get("https://x.example.com") == 404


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
