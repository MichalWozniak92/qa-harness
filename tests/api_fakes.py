"""Shared stand-ins for the API executor tests: HAR entries with bearer tokens, the API profile, the pytest subprocess
and a prepared test file (build step 4). No real identifier or token appears here."""
import base64
import json
from pathlib import Path

from exec_fakes import done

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


def prepare_test(run_dir, name, text="def test_one(api):\n    assert api\n"):
    path = run_dir / "automation/api" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path
