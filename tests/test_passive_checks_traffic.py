"""Passive checks of traffic (Proxyman HAR exports) and application logs (brief section 10, build step 5)."""
import base64
import json
import subprocess
import sys

import pytest

from conftest import REPO
from scripts import passive_checks as pc
from scripts.common import HarnessError

HOST = "api.example.com"
TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJxYS1hIiwiZXhwIjo0MTAyNDQ0ODAwfQ.c2lnbmF0dXJlLXZhbHVlLXRlc3Qtb25seQ"
OTHER_TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJxYS1iIiwiZXhwIjo0MTAyNDQ0ODAxfQ.YW5vdGhlci1zaWduYXR1cmUtdmFsdWU"
BEARER = "Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MA"
AWS_KEY = "AKIAABCDEFGHIJKLMNOP"
EMAIL = "jane.doe@example.com"
PASSWORD = "Hunter22pass"
CARD = "4111 1111 1111 1111"
SECRETS = [TOKEN, OTHER_TOKEN, BEARER, AWS_KEY, EMAIL, PASSWORD, CARD, "4111111111111111", "600100200", "jane.doe"]


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if isinstance(text, str) else json.dumps(text), encoding="utf-8")
    return path


def entry(url, method="GET", status=200, body=None, headers=(), encoding=None):
    content = {"mimeType": "application/json", "size": 0}
    if body is not None:
        content["text"] = base64.b64encode(body.encode()).decode() if encoding == "base64" else body
        if encoding:
            content["encoding"] = encoding
    return {"request": {"method": method, "url": url, "headers": [], "queryString": [], "cookies": []},
            "response": {"status": status, "headers": [{"name": n, "value": v} for n, v in headers], "content": content}}


def har(path, *entries):
    return write(path, {"log": {"version": "1.2", "creator": {"name": "test"}, "entries": list(entries)}})


def leaks(text: str) -> list[str]:
    return [secret for secret in SECRETS if secret in text]


@pytest.fixture
def run(tmp_path):
    folder = tmp_path / "runs" / "task-QAT-1" / "20261202T100000Z-abcd"
    folder.mkdir(parents=True)
    return folder


@pytest.fixture
def root(tmp_path):
    """A harness root whose profile names the project hosts (env_dependencies check URL and api allowed_hosts)."""
    base = tmp_path / "qa"
    for name in ("project.defaults.json", "project.schema.json"):
        write(base / "config" / name, (REPO / "config" / name).read_text(encoding="utf-8"))
    write(base / "config/project.json", {
        "env_dependencies": [{"service": "Gateway", "environment": "staging", "mode": "real", "owner": "x",
                              "check": {"type": "http_get", "url": f"https://{HOST}/health"}}],
        "api": {"allowed_hosts": ["auth.example.com"]}})
    return base


def by(result, check=None, kind=None):
    return [f for f in result["findings"] if (check is None or f["check"] == check) and (kind is None or f["kind"] == kind)]


# --- traffic ---

def test_passive_checks_detect_a_token_in_a_url_in_test_traffic(run, root):
    """Definition of done, build step 5: a token in a URL of the test traffic on a project host is a finding."""
    har(run / f"artifacts/L-aaaa01/android/flows-{HOST}.har",
        entry(f"https://{HOST}/v1/orders/12345?access_token={TOKEN}&page=2"))
    result = pc.run_all(run, root)
    finding = by(result["traffic"], "secret_in_url")[0]
    assert finding["severity"] == "high" and finding["kind"] == "param:access_token" and finding["host"] == HOST
    assert finding["file"] == f"artifacts/L-aaaa01/android/flows-{HOST}.har" and finding["entry"] == 0
    assert finding["evidence"] == (f"artifacts/L-aaaa01/android/flows-{HOST}.har entries[0] GET "
                                   f"https://{HOST}/v1/orders/12345?access_token=eyJh…[{len(TOKEN)} chars]&page=2")
    assert finding["case"] == "L-aaaa01" and finding["platform"] == "android" and finding["cases"] == ["L-aaaa01"]
    assert len(finding["fingerprint"]) == 16 and finding["occurrences"] == 1
    report = (run / "passive-findings.md").read_text(encoding="utf-8")
    assert "| secret_in_url | high |" in report and finding["fingerprint"] in report and "## Traffic" in report
    assert not leaks(report) and not leaks(json.dumps(result))
    assert result["out"] == str(run / "passive-findings.md") and result["counts"]["by_severity"] == {"high": 1}


def test_values_redacted_by_the_collector_still_count(run):
    har(run / f"artifacts/L-aaaa01/ios/flows-{HOST}.har",
        entry(f"https://{HOST}/v1/me?access_token=[REDACTED]&pinned=[REDACTED]&refreshToken=short"),
        entry(f"https://{HOST}/v1/me?token=abc&secret=&apiKey=null"))
    result = pc.run_traffic(run, None, [HOST])
    found = by(result, "secret_in_url")
    assert [(f["kind"], f["detail"]) for f in found] == [
        ("param:access_token", "`access_token` parameter carried a value in the URL (redacted by the collector)"),
        ("param:refresh_token", "`refreshToken` parameter carries a value in the URL")]
    assert "access_token=[REDACTED]" in found[0]["evidence"] and "pinned=[REDACTED]" in found[0]["evidence"]


def test_jwt_api_key_authorization_and_personal_data_in_the_url(run):
    har(run / f"artifacts/L-aaaa01/android/flows-{HOST}.har",
        entry(f"https://{HOST}/v1/session/{TOKEN}/refresh"),
        entry(f"https://{HOST}/v1/geo?key={AWS_KEY}&auth_header=Bearer%20{BEARER}"),
        entry(f"https://{HOST}/v1/users/{EMAIL}/profile?contact=jane.doe%40example.com"),
        entry(f"https://{HOST}/v1/lookup?phone=%2B48600100200&msisdn=600100200&ref=%2B48%20600%20100%20200"),
        entry(f"https://{HOST}/v1/assets/icon@2x.png?count=123456789&tel=12"))
    result = pc.run_traffic(run, None, [HOST])
    kinds = [(f["check"], f["kind"], f["entry"], f["detail"]) for f in result["findings"]]
    assert kinds == [
        ("secret_in_url", "jwt", 0, "JWT in the URL path"),
        ("secret_in_url", "api_key:aws_access_key", 1, "API key (aws_access_key) in the `key` parameter"),
        ("secret_in_url", "authorization", 1, "authorization value in the `auth_header` parameter"),
        ("personal_data_in_url", "email", 2, "e-mail address in the URL path"),
        ("personal_data_in_url", "email", 2, "e-mail address in the `contact` parameter"),
        ("personal_data_in_url", "phone", 3, "phone number in the `phone` parameter"),
        ("personal_data_in_url", "phone", 3, "phone number in the `msisdn` parameter"),
        ("personal_data_in_url", "phone", 3, "phone number in the `ref` parameter")]
    assert result["findings"][0]["url"] == f"https://{HOST}/v1/session/eyJh…[{len(TOKEN)} chars]/refresh"
    assert result["findings"][3]["url"] == f"https://{HOST}/v1/users/jane…[20 chars]/profile?contact=jane…[20 chars]"
    assert {f["severity"] for f in result["findings"][3:]} == {"medium"}
    assert not leaks(json.dumps(result)) and not leaks(pc.render_traffic_section(result))


def test_placeholders_of_accounts_and_codes_are_not_findings(run):
    har(run / f"artifacts/L-aaaa01/android/flows-{HOST}.har",
        entry(f"https://{HOST}/v1/login?email=[account:qa-a]&code=[code]&token=&password=%5Baccount%3Aqa-a%5D"),
        entry(f"https://{HOST}/v1/verify/[account:qa-b]?otp=%5Bcode%5D&session=***"))
    result = pc.run_traffic(run, None, [HOST])
    assert result["findings"] == [] and result["counts"]["checked_entries"] == 2


def test_plain_http_to_non_local_hosts(run):
    hosts = [HOST, "localhost", "127.0.0.1", "::1", "dev.local", "legacy.example.com", "203.0.113.7"]
    har(run / "artifacts/L-aaaa01/android/flows-mixed.har",
        entry(f"http://{HOST}/v1/ping"), entry(f"http://{HOST}/v1/pong"), entry("http://localhost:8080/x"),
        entry("http://127.0.0.1/x"), entry("http://[::1]:8080/x"), entry("http://dev.local/x"), entry("http://legacy.example.com/x"),
        entry("ws://203.0.113.7/socket"), entry(f"https://{HOST}/secure"), entry("http://api.example.com:bad/x"))
    result = pc.run_traffic(run, {"traffic": {"http_allowed_hosts": ["legacy.example.com"]}}, hosts)
    found = by(result, "plain_http")
    assert [(f["host"], f["kind"], f["occurrences"]) for f in found] == [(HOST, "http", 3), ("203.0.113.7", "ws", 1)]
    assert found[0]["severity"] == "high" and found[0]["detail"] == f"plain HTTP to {HOST}"


@pytest.mark.parametrize("kind, body", [
    ("java", json.dumps({"error": "java.lang.NullPointerException\n\tat com.example.shop.CartService.total(CartService.kt:42)"})),
    ("java", 'Exception in thread "main" java.lang.IllegalStateException'),
    ("python", "Traceback (most recent call last):\n  File \"/srv/app/views.py\", line 12, in total\nKeyError: 'x'"),
    ("dotnet", "System.NullReferenceException: Object reference\n   at System.Linq.Enumerable.First(IEnumerable source)"),
    ("node", "TypeError: x is undefined\n    at Object.<anonymous> (/srv/app/index.js:3:9)"),
    ("node", "Error: boom\n    at handler (/srv/app/src/server.js:42:13)"),
    ("php", "PHP Fatal error: Uncaught Exception: boom\nStack trace:\n#0 {main}"),
    ("ruby", "NoMethodError\n/srv/app/models/cart.rb:12:in `total'"),
    ("go", "panic: runtime error\n\ngoroutine 1 [running]:"),
    ("sql", json.dumps({"message": "SQLSTATE[42000]: Syntax error or access violation"})),
    ("sql", "ERROR: syntax error at or near \"FROM\""),
])
def test_stack_traces_and_sql_errors_in_response_bodies(run, kind, body):
    har(run / f"artifacts/L-aaaa01/android/flows-{HOST}.har", entry(f"https://{HOST}/v1/cart", "POST", 500, body))
    found = by(pc.run_traffic(run, None, [HOST]), "stack_trace_in_response", kind)
    assert len(found) == 1 and found[0]["severity"] == "medium" and found[0]["method"] == "POST"
    assert "(status 500)" in found[0]["detail"] and found[0]["excerpt"]


def test_stack_trace_in_a_base64_body_and_in_saved_payloads(run):
    har(run / f"artifacts/L-aaaa01/ios/flows-{HOST}.har",
        entry(f"https://{HOST}/v1/a", body="Traceback (most recent call last):", encoding="base64"),
        entry(f"https://{HOST}/v1/b", body="not base64 !!", encoding="base64"))
    write(run / "payloads/real/L-aaaa01-state.json", '{\n  "ok": false,\n  "trace": "Exception in thread \\"main\\""\n}\n')
    result = pc.run_traffic(run, None, [HOST])
    assert [f["kind"] for f in by(result, "stack_trace_in_response")] == ["python", "java"]  # HAR evidence sorts first
    payload = by(result, kind="java")[0]
    assert payload["evidence"] == "payloads/real/L-aaaa01-state.json:3" and payload["entry"] is None
    assert result["counts"]["payload_files"] == 1
    assert "`payloads/real/L-aaaa01-state.json:3`" in pc.render_traffic_section(result)


def test_server_details_in_response_headers(run):
    har(run / f"artifacts/L-aaaa01/android/flows-{HOST}.har",
        entry(f"https://{HOST}/a", headers=[("Server", "nginx/1.18.0"), ("X-Powered-By", "PHP/8.1.2")]),
        entry(f"https://{HOST}/b", headers=[("Server", "nginx"), ("X-Powered-By", "Express"), ("X-AspNet-Version", "4.0.30319")]),
        entry(f"https://{HOST}/c", headers=[("server", "nginx/1.18.0")]))
    data = json.loads((run / f"artifacts/L-aaaa01/android/flows-{HOST}.har").read_text())
    data["log"]["entries"][2]["response"]["headers"].append("not a header")
    write(run / f"artifacts/L-aaaa01/android/flows-{HOST}.har", data)
    result = pc.run_traffic(run, None, [HOST])
    found = by(result, "server_version_header")
    assert [(f["kind"], f["excerpt"], f["occurrences"]) for f in found] == [
        ("server", "Server: nginx/1.18.0", 2), ("x-powered-by", "X-Powered-By: PHP/8.1.2", 1),
        ("x-aspnet-version", "X-AspNet-Version: 4.0.30319", 1)]
    assert {f["severity"] for f in found} == {"info"}
    config = {"traffic": {"header_exceptions": ["server: ^nginx/", "x-aspnet-version"],
                          "severity": {"server_version_header": "medium"}}}
    excepted = by(pc.run_traffic(run, config, [HOST]), "server_version_header")
    assert [(f["kind"], f["severity"]) for f in excepted] == [("x-powered-by", "medium")]


def test_hosts_outside_the_project_are_skipped_and_counted(run):
    har(run / "artifacts/L-aaaa01/android/flows-shared.har",
        entry(f"https://other-project.example.net/v1?access_token={TOKEN}"), entry("http://other-project.example.net/x"),
        entry(f"https://{HOST}/v1/ok"), entry("about:blank"), "not an entry")
    result = pc.run_traffic(run, None, [HOST])
    assert result["findings"] == []
    assert result["counts"]["skipped_other_hosts"] == 4
    assert result["counts"]["checked_entries"] == 1 and result["counts"]["entries"] == 5
    report = pc.render_traffic_section(result)
    assert "other-project" not in report and "other hosts skipped 4" in report and "No findings." in report
    nothing = pc.run_traffic(run, None, [])
    assert nothing["counts"]["skipped_other_hosts"] == 5 and "no project hosts" in nothing["notes"][0]


def test_host_and_path_exceptions_subdomains_and_extra_hosts(run):
    har(run / "artifacts/L-aaaa01/android/flows-x.har",
        entry(f"https://cdn.{HOST}/img?token={TOKEN}"), entry(f"https://{HOST}/health?token={TOKEN}"),
        entry(f"https://auth.example.org/cb?code=abcdef12"), entry(f"https://{HOST}/v1?trace_token=abcdefgh"))
    config = {"traffic": {"include_subdomains": True, "ignore_paths": ["^/health"], "extra_hosts": ["auth.example.org"],
                          "allowed_params": ["traceToken"], "ignore_hosts": ["*.cdn.example.com"]}}
    result = pc.run_traffic(run, config, [HOST])
    assert [(f["host"], f["kind"]) for f in result["findings"]] == [(f"cdn.{HOST}", "param:token"),
                                                                     ("auth.example.org", "param:code")]
    assert result["counts"]["excepted_entries"] == 1 and result["hosts"] == ["api.example.com", "auth.example.org"]
    config["traffic"]["ignore_hosts"] = [f"*.{HOST}"]
    config["traffic"]["ignore_checks"] = ["secret_in_url"]
    result = pc.run_traffic(run, config, [HOST])
    assert result["findings"] == [] and result["counts"]["excepted_entries"] == 2


def test_old_layout_and_proxy_exports_are_found(run):
    har(run / f"artifacts/L-aaaa02/flows-{HOST}.har", entry(f"https://{HOST}/v1?id_token={TOKEN}"))
    har(run / "proxy/ios/evidence.har", entry(f"https://{HOST}/v2?id_token={OTHER_TOKEN}"))
    write(run / "artifacts/L-aaaa03/android/flows-broken.har", "{not json")
    write(run / "artifacts/L-aaaa03/android/flows-empty.har", {"log": {"entries": {}}})
    result = pc.run_traffic(run, None, [HOST])
    assert [f["file"] for f in result["files"]] == [f"artifacts/L-aaaa02/flows-{HOST}.har", "proxy/ios/evidence.har"]
    found = sorted((f["file"], f["case"], f["platform"]) for f in by(result, "secret_in_url"))
    assert found == [(f"artifacts/L-aaaa02/flows-{HOST}.har", "L-aaaa02", None), ("proxy/ios/evidence.har", None, "ios")]
    assert result["notes"] == ["artifacts/L-aaaa03/android/flows-broken.har: not a readable HAR file (JSONDecodeError); skipped",
                               "artifacts/L-aaaa03/android/flows-empty.har: not a readable HAR file (TypeError); skipped"]


def test_fingerprints_are_stable_across_runs_and_cases(tmp_path):
    first, second = tmp_path / "run-1", tmp_path / "run-2"
    har(first / f"artifacts/L-aaaa01/android/flows-{HOST}.har", entry(f"https://{HOST}/v1/orders/111?access_token={TOKEN}"))
    har(second / f"artifacts/L-bbbb02/ios/flows-{HOST}.har", entry(f"https://{HOST}/v1/orders/987654?access_token={OTHER_TOKEN}"))
    write(first / "artifacts/L-aaaa01/ios/simulator-log.txt",
          f"2026-12-02 10:00:01.123456+0100 Default Shop: request 17 Authorization: Bearer {BEARER}\n")
    write(second / "artifacts/L-bbbb02/ios/simulator-log.txt",
          f"2026-12-03 11:30:45.000001+0100 Default Shop: request 942 Authorization: Bearer {BEARER[::-1]}\n")
    for check in (lambda run: pc.run_traffic(run, None, [HOST]), lambda run: pc.run_logs(run)):
        one, two = check(first)["findings"], check(second)["findings"]
        assert len(one) == len(two) == 1 and one[0]["fingerprint"] == two[0]["fingerprint"]


def test_rejected_findings_are_suppressed_and_counted(run, root):
    har(run / f"artifacts/L-aaaa01/android/flows-{HOST}.har",
        entry(f"https://{HOST}/v1?access_token={TOKEN}", headers=[("Server", "nginx/1.18.0")]))
    write(run / "artifacts/L-aaaa01/ios/device-log.txt", f"2026-12-02 10:00:01 Default Shop: user {EMAIL}\n")
    first = pc.run_all(run, root)
    rejected = [by(first["traffic"], "server_version_header")[0]["fingerprint"], first["logs"]["findings"][0]["fingerprint"]]
    write(root / "docs/rejected-findings.jsonl", "".join(json.dumps({"fingerprint": f, "reason": "accepted"}) + "\n"
                                                         for f in rejected))
    second = pc.run_all(run, root)
    assert [f["check"] for f in second["traffic"]["findings"]] == ["secret_in_url"] and second["logs"]["findings"] == []
    assert second["traffic"]["counts"]["suppressed"] == 1 and second["logs"]["counts"]["suppressed"] == 1
    assert second["counts"]["suppressed"] == 2
    assert "suppressed as rejected: 1" in (run / "passive-findings.md").read_text(encoding="utf-8")


# --- logs ---

APP_PID, OTHER_PID = "4242", "777"


def logcat(pid, tag, message, level="I"):
    return f"         1796160340.790  {pid}  {pid} {level} {tag}: {message}"


def test_secrets_and_personal_data_in_application_logs(run):
    write(run / "device-session-android.json", {"build": {"app_id": "com.example.shop"}})
    lines = [
        "--------- beginning of main",
        logcat("1000", "ActivityManager", f"Start proc {APP_PID}:com.example.shop/u0a307 for activity"),
        logcat(APP_PID, "flutter", f"Authorization: Bearer {BEARER}"),
        logcat(APP_PID, "flutter", f'body {{"email":"{EMAIL}","password":"{PASSWORD}"}}'),
        logcat(APP_PID, "OkHttp", f"login password={PASSWORD} ok"),
        logcat(APP_PID, "Keys", "-----BEGIN RSA PRIVATE KEY-----"),
        logcat(APP_PID, "Maps", f"key {AWS_KEY}"),
        logcat(APP_PID, "Pay", f"card {CARD} accepted"),
        logcat(APP_PID, "Pay", "not a card 4111 1111 1111 1112, id 4111111111111 at 1733081617123"),
        logcat(APP_PID, "flutter", "{phone: 600100200, contact: +48 600 100 200}"),
        logcat(APP_PID, "flutter", "asset icon@2x.png and 0123456789abcdef0123456789abcdef@com.vendor.SpeechImpl"),
        logcat(APP_PID, "flutter", "signed in as [account:qa-a] with code [code], password=*** token=[REDACTED]"),
        logcat(APP_PID, "flutter", f"session {{accessToken: {TOKEN}}}"),
        logcat(OTHER_PID, "Gms", f"account {EMAIL} password={PASSWORD}"),
    ]
    write(run / "artifacts/L-aaaa01/android/logcat.txt", "\n".join(lines) + "\n")
    write(run / "artifacts/L-aaaa01/android/crash.txt", logcat("5151", "AndroidRuntime", "Process: com.example.shop, PID: 5151")
          + "\n" + logcat("5151", "AndroidRuntime", f"user {EMAIL}") + "\n")
    write(run / "artifacts/L-aaaa01/ios/simulator-log.txt", f"2026-12-02 10:00:01.123456+0100 Default Shop: jwt {TOKEN}\n")
    result = pc.run_logs(run)
    kinds = sorted((f["kind"], f["file"].rsplit("/", 1)[-1], f["line"]) for f in result["findings"])
    assert kinds == [("api_key:aws_access_key", "logcat.txt", 7), ("bearer", "logcat.txt", 3), ("card", "logcat.txt", 8),
                     ("email", "crash.txt", 2), ("email", "logcat.txt", 4), ("field:access_token", "logcat.txt", 13),
                     ("jwt", "simulator-log.txt", 1), ("password", "logcat.txt", 4), ("password", "logcat.txt", 5),
                     ("phone", "logcat.txt", 10), ("private_key", "logcat.txt", 6)]
    checks = {f["kind"]: (f["check"], f["severity"]) for f in result["findings"]}
    assert checks["card"] == ("card_number_in_log", "high") and checks["email"] == ("personal_data_in_log", "medium")
    assert checks["bearer"] == ("secret_in_log", "high")
    phone = by(result, kind="phone")[0]
    assert phone["evidence"] == "artifacts/L-aaaa01/android/logcat.txt:10" and phone["platform"] == "android"
    assert result["counts"]["skipped_lines"] == 3 and result["counts"]["checked_lines"] == 14
    bearer = by(result, kind="bearer")[0]
    assert bearer["excerpt"] == f"I flutter: Authorization: Bearer Zm9v…[{len(BEARER)} chars]"
    report = pc.render_logs_section(result)
    assert "| secret_in_log | high | `artifacts/L-aaaa01/android/logcat.txt:3` | bearer token in a log line |" in report
    assert not leaks(report) and not leaks(json.dumps(result))


def test_google_api_key_in_ios_logs_is_low_and_on_android_high(run):
    key = "AIza" + "B" * 35
    write(run / "artifacts/L-aaaa01/ios/simulator-log.txt", f"2026-12-02 10:00:01.123456+0100 Default Shop: maps key {key}\n")
    write(run / "artifacts/L-aaaa01/android/logcat.txt", logcat("32", "Maps", f"key {key}") + "\n")
    result = pc.run_logs(run, {"logs": {"app_tags": []}})
    severities = {f["platform"]: f["severity"] for f in result["findings"] if f["kind"] == "api_key:google_api_key"}
    assert severities == {"ios": "low", "android": "high"}  # tester's decision 2026-12-04
    assert result["counts"]["by_severity"] == {"high": 1, "low": 1}
    custom = pc.run_logs(run, {"logs": {"app_tags": [], "kind_severity": {"api_key:google_api_key": "medium"}}})
    assert {f["severity"] for f in custom["findings"]} == {"medium", "low"}


def test_logcat_without_an_identified_app_process_is_checked_whole(run):
    write(run / "artifacts/L-aaaa01/android/logcat.txt",
          logcat("31", "System", "boot") + "\n" + logcat("32", "Shop", f"user {EMAIL}") + "\n")
    result = pc.run_logs(run, {"logs": {"app_tags": []}})
    assert [f["kind"] for f in result["findings"]] == ["email"]
    assert result["notes"] == ["artifacts/L-aaaa01/android/logcat.txt: the app's process was not identified (no Start "
                               "proc line, crash Process: line or app tag); every line was checked"]
    everything = pc.run_logs(run, {"logs": {"app_only": False, "ignore_lines": ["System"]}})
    assert everything["notes"] == [] and everything["counts"]["skipped_lines"] == 1


def test_log_config_exceptions(run):
    write(run / "artifacts/L-aaaa01/ios/device-log.txt",
          f"2026-12-02 10:00:01 Default Shop: user {EMAIL} pass {PASSWORD} password=ab phone: 12345678\n")
    config = {"logs": {"ignore_email_domains": ["example.com"], "password_fields": [], "secret_fields": [],
                       "severity": {"personal_data_in_log": "info"}}}
    assert pc.run_logs(run, config)["findings"] == []
    assert [f["kind"] for f in pc.run_logs(run)["findings"]] == ["email"]


# --- report file ---

def test_report_is_idempotent_and_keeps_the_localization_section(run, root, tmp_path, capsys):
    har(run / f"artifacts/L-aaaa01/android/flows-{HOST}.har", entry(f"https://{HOST}/v1?access_token={TOKEN}"))
    app = tmp_path / "app"
    write(app / "lib/l10n/app_en.arb", {"title": "Cart", "extra": "Extra"})
    write(app / "lib/l10n/app_pl.arb", {"title": "Koszyk"})
    report = run / "passive-findings.md"
    assert pc.main(["localization", "--repo", str(app), "--out", str(report)]) == 0
    pc.run_all(run, root)
    once = report.read_text(encoding="utf-8")
    pc.run_all(run, root)
    assert report.read_text(encoding="utf-8") == once
    assert once.index("## Traffic") < once.index("## Application logs") < once.index("## Localization")
    assert "| missing_key | high | `lib/l10n/app_pl.arb` | pl | `extra` |" in once and once.count("# Passive findings") == 1
    assert pc.main(["localization", "--repo", str(app), "--out", str(report)]) == 0
    assert report.read_text(encoding="utf-8") == once  # localization again keeps the traffic and log sections
    capsys.readouterr()


def test_report_written_before_sections_keeps_its_localization_part(run, root):
    legacy = ("# Passive findings\n\nStatic checks of localization files, run without a model. Every finding is a "
              "hypothesis: the tester confirms it before it becomes a defect.\n\nCatalogs: 1; files: 2; findings: 1 (high 1); "
              "suppressed as rejected: 0.\n\n| Check | Severity | File | Language | Key | Detail |\n| --- | --- | --- | --- "
              "| --- | --- |\n| missing_key | high | `a.arb` | pl | `x` | gone |\n\n## Notes\n\n- note\n")
    write(run / "passive-findings.md", legacy)
    pc.run_all(run, root)
    text = (run / "passive-findings.md").read_text(encoding="utf-8")
    assert "## Localization\n\nCatalogs: 1" in text and "| missing_key | high | `a.arb` |" in text and "### Notes" in text
    assert "Static checks of localization files, run without a model." not in text
    write(run / "passive-findings.md", "Hand-written notes\n")
    pc.run_all(run, root)
    text = (run / "passive-findings.md").read_text(encoding="utf-8")
    assert "<!-- passive:previous -->\nHand-written notes\n<!-- /passive:previous -->" in text
    write(run / "passive-findings.md", "")
    assert pc.read_sections(run / "passive-findings.md") == {}


# --- configuration and CLI ---

@pytest.mark.parametrize("config, message", [
    ({"traffic": []}, "`traffic` must be an object"),
    ({"traffic": {"hosts": []}}, "unknown keys in `traffic`: hosts"),
    ({"traffic": {"include_subdomains": "yes"}}, "must be true or false"),
    ({"traffic": {"min_secret_length": -1}}, "non-negative integer"),
    ({"traffic": {"extra_hosts": "api"}}, "list of non-empty strings"),
    ({"traffic": {"stack_trace_patterns": {"x": 1}}}, "object of strings"),
    ({"traffic": {"stack_trace_patterns": {"x": "("}}}, "invalid regex `traffic.stack_trace_patterns.x`"),
    ({"traffic": {"ignore_paths": ["("]}}, "invalid regex in `traffic.ignore_paths`"),
    ({"traffic": {"header_exceptions": ["server: ("]}}, "invalid regex in `traffic.header_exceptions`"),
    ({"traffic": {"ignore_checks": ["nope"]}}, "unknown checks in `traffic`: nope"),
    ({"traffic": {"severity": {"plain_http": "urgent"}}}, "values must be one of high, medium, low, info"),
    ({"logs": {"severity": {"plain_http": "high"}}}, "unknown checks in `logs`: severity.plain_http"),
    ([], "must be an object"),
])
def test_config_errors(run, config, message):
    with pytest.raises(HarnessError, match=message):
        pc.run_traffic(run, config, [HOST]) if "logs" not in config else pc.run_logs(run, config)


def test_a_project_switches_a_pattern_off_and_errors_for_missing_folders(run, tmp_path):
    har(run / f"artifacts/L-aaaa01/android/flows-{HOST}.har", entry(f"https://{HOST}/x", body="goroutine 7 [running]:"))
    assert by(pc.run_traffic(run, None, [HOST]), kind="go")
    assert pc.run_traffic(run, {"traffic": {"stack_trace_patterns": {"go": None}}}, [HOST])["findings"] == []
    for check in (lambda: pc.run_traffic(tmp_path / "none"), lambda: pc.run_logs(tmp_path / "none"),
                  lambda: pc.run_all(tmp_path / "none")):
        with pytest.raises(HarnessError, match="run folder not found"):
            check()


def test_mask_and_helpers():
    assert pc.mask("abcdefghijklmnop") == "abcd…[16 chars]" and pc.mask("abcdefg") == "a…[7 chars]"
    assert pc.mask("ab") == "…[2 chars]"
    assert pc._norm_param("accessToken") == "access_token" and pc._norm_param("X-Api-Key") == "x_api_key"
    assert pc._path_template("/v1/orders/12345/items/3f2a9c1e-0b7d-4e55-9a51-2c1d8e7f6a40/x") == "/v1/orders/{id}/items/{id}/x"
    assert pc._card("4111111111111111") and not pc._card("4111111111111") and pc._card("3782 822463 10005")
    assert not pc._card("4111-1111 1111-1111") and pc._card("5555 5555 5555 4444") and not pc._card("5555555555554")
    assert pc._card("6011111111111117") and not pc._card("1234567812345670") and not pc._card("30569309025904")
    assert pc._card("3056 930902 5904") and not pc._email_ok("0123456789abcdef01", "example.com", [])
    assert pc._case_platform("logs/logcat.txt") == (None, "android") and pc._case_platform("x/device-log.txt") == (None, "ios")
    assert pc._is_local("::1", []) and not pc._is_local("203.0.113.7", []) and pc._is_local("app.localhost", ["*.localhost"])
    assert pc._is_local("172.16.5.4", []) and not pc._is_local("2001:db8::1", [])


def test_cli(run, root, capsys):
    har(run / f"artifacts/L-aaaa01/android/flows-{HOST}.har", entry(f"https://{HOST}/v1?access_token={TOKEN}"))
    write(run / "artifacts/L-aaaa01/ios/device-log.txt", f"2026-12-02 10:00:01 Default Shop: user {EMAIL}\n")
    assert pc.main(["traffic", "--run", str(run), "--host", HOST, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["check"] == "traffic" and data["counts"]["findings"] == 1 and not (run / "passive-findings.md").exists()
    assert pc.main(["traffic", "--run", str(run), "--root", str(root)]) == 0
    assert capsys.readouterr().out.strip() == str(run / "passive-findings.md")
    out = run / "reports" / "logs.md"
    assert pc.main(["logs", "--run", str(run), "--root", str(root), "--out", str(out)]) == 0
    assert capsys.readouterr().out.strip() == str(out) and "## Application logs" in out.read_text(encoding="utf-8")
    assert pc.main(["run", "--run", str(run), "--root", str(root), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["check"] == "run" and data["counts"]["findings"] == 2 and not leaks(json.dumps(data))
    assert pc.main(["run", "--run", str(run), "--root", str(root)]) == 0
    assert capsys.readouterr().out.strip() == str(run / "passive-findings.md")
    write(root / "config/passive-checks.json", {"traffic": {"ignore_checks": ["secret_in_url"]}})
    assert pc.main(["run", "--run", str(run), "--root", str(root), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["findings"] == 1
    assert pc.main(["logs", "--run", str(run / "missing")]) == 2
    assert "Error: run folder not found" in capsys.readouterr().err
    assert pc.main(["traffic", "--run", str(run), "--config", str(run / "nope.json")]) == 2
    assert "Error: config file not found" in capsys.readouterr().err


def test_cli_as_script(run, root):
    har(run / f"artifacts/L-aaaa01/android/flows-{HOST}.har", entry(f"https://{HOST}/v1?access_token={TOKEN}"))
    proc = subprocess.run([sys.executable, str(REPO / "scripts" / "passive_checks.py"), "run", "--run", str(run),
                           "--root", str(root), "--json"], capture_output=True, text=True)
    assert proc.returncode == 0 and json.loads(proc.stdout)["traffic"]["counts"]["findings"] == 1
    assert TOKEN not in proc.stdout and TOKEN not in (run / "passive-findings.md").read_text(encoding="utf-8")


def test_default_rules_compile():
    assert set(pc._traffic_settings(None)["stack_trace_patterns"]) == set(pc.STACK_TRACE_PATTERNS)
    assert len(pc._log_detectors(pc._log_settings({}))) > 10
