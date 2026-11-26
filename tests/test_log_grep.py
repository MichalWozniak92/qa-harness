"""Log grep before the model (role Log triage): catalogue, normalisation, dedup, context, cap, redaction."""
import json

import pytest

from scripts import log_grep
from scripts.common import HarnessError

LOGCAT = """11-26 14:03:22.101  1234  1250 I ActivityManager: Start proc com.shop.app
11-26 14:03:22.123  1234  1250 E AndroidRuntime: FATAL EXCEPTION: main
11-26 14:03:22.124  1234  1250 E AndroidRuntime: java.lang.IllegalStateException: cart is null
11-26 14:03:22.125  1234  1250 E AndroidRuntime:     at com.shop.cart.CartActivity.onCreate(CartActivity.kt:42)
11-26 14:04:01.000  1234  1250 I ActivityManager: ANR in com.shop.app (com.shop.app/.MainActivity)
"""

APP = """2026-11-26T10:00:00.1234567Z INFO start session 9f1c2d3e-1111-2222-3333-444455556666
2026-11-26T10:00:01Z ERROR POST /cart/discount HTTP/1.1 422 for order 1001
2026-11-26T10:00:02Z ERROR POST /cart/discount HTTP/1.1 422 for order 1002
2026-11-26T10:00:03Z ERROR POST /cart/discount HTTP/1.1 500 for order 1003
[10:00:04] flutter: [ERROR:flutter/runtime/dart_vm_initializer.cc(41)] Unhandled Exception: SocketException: Failed host lookup
2026-11-26T10:00:05Z WARN request timed out after 30000 ms
2026-11-26T10:00:06Z ERROR login failed for ann@client-mail.com token=abcd1234secret
2026-11-26T10:00:07Z DEBUG pointer 0x7ffee4b1c2a0 freed, hash 3f2a9c1d7e0b4455
"""

CI = """##[group]Run flutter test
FAILURE: Build failed with an exception.
* What went wrong:
Execution failed for task ':app:compileDebugKotlin'.
xcodebuild: error: Unable to find a destination matching the provided destination specifier
** BUILD FAILED **
Expected: 3 Actual: 2 Failed assertion: line 12 pos 7: 'items.length == 3'
"""


@pytest.fixture
def run(tmp_path):
    folder = tmp_path / "run"
    (folder / "logs").mkdir(parents=True)
    for name, text in (("logcat.txt", LOGCAT), ("app.log", APP), ("ci.log", CI)):
        (folder / "logs" / name).write_text(text)
    return folder


def by_pattern(result):
    found = {}
    for s in result["signatures"]:
        found.setdefault(s["pattern"], []).append(s)
    return found


def test_catalogue_covers_mobile_flutter_http_and_ci(run):
    result = log_grep.scan([run / "logs/logcat.txt", run / "logs/app.log", run / "logs/ci.log"], run)
    found = by_pattern(result)
    for pattern in ("android_crash", "anr", "http_error", "dart_unhandled", "timeout", "build_failure", "assertion", "error"):
        assert pattern in found, pattern
    assert [f["path"] for f in result["files"]] == ["logs/logcat.txt", "logs/app.log", "logs/ci.log"]
    assert result["files"][0] == {"path": "logs/logcat.txt", "lines": 5, "matched_lines": 4}
    assert result["signatures"][0]["pattern"] == "android_crash"  # severity order
    assert not result["truncated"] and result["total_signatures"] == len(result["signatures"])


def test_signatures_are_normalised_and_deduplicated_keeping_http_codes(run):
    result = log_grep.scan([run / "logs/app.log"], run)
    http = by_pattern(result)["http_error"]
    assert [(s["count"], s["first"]["line"]) for s in http] == [(2, 2), (1, 4)]
    assert http[0]["signature"] == "ERROR POST /cart/discount HTTP/<n>.<n> 422 for order <n>"
    assert "500" in http[1]["signature"]
    assert http[0]["first"]["file"] == "logs/app.log" and http[0]["first"]["text"].startswith("2026-11-26T10:00:01Z")
    debug = log_grep.normalise("2026-11-26T10:00:07Z pointer 0x7ffee4b1c2a0 hash 3f2a9c1d7e0b4455 id 9f1c2d3e-1111-2222-3333-444455556666")
    assert debug == "pointer <hex> hash <hex> id <uuid>"
    assert log_grep.normalise("Nov 26 14:03:22 GET /a 503 Service Unavailable") == "GET /a 503 Service Unavailable"
    assert log_grep.normalise("[10:00:04] retry 3 of 5, code: 404") == "retry <n> of <n>, code: 404"


def test_context_lines_and_redaction(run):
    result = log_grep.scan([run / "logs/logcat.txt", run / "logs/app.log"], run, context=2)
    crash = by_pattern(result)["android_crash"][0]
    assert crash["first"]["line"] == 2 and crash["signature"] == "<n> <n> E AndroidRuntime: FATAL EXCEPTION: main"
    assert [c["line"] for c in crash["first"]["context"]] == [1, 3, 4]
    secret = [s for s in result["signatures"] if "login failed" in s["signature"]][0]
    assert "ann@client-mail.com" not in json.dumps(secret) and "abcd1234secret" not in json.dumps(secret)
    assert "[REDACTED:email]" in secret["first"]["text"]
    none = log_grep.scan([run / "logs/app.log"], context=0)
    assert all(s["first"]["context"] == [] for s in none["signatures"])
    assert none["files"][0]["path"].endswith("logs/app.log")  # no run folder: the path as given


def test_cap_and_truncation(run):
    lines = "\n".join(f"ERROR widget{chr(97 + i)} failed" for i in range(10))
    (run / "logs/many.log").write_text(lines + "\n" + "ERROR long " + "x" * 5000 + "\n")
    result = log_grep.scan([run / "logs/many.log"], run, max_signatures=3)
    assert len(result["signatures"]) == 3 and result["truncated"] and result["total_signatures"] == 11
    long = log_grep.scan([run / "logs/many.log"], run)["signatures"][-1]
    assert len(long["first"]["text"]) <= log_grep.MAX_TEXT + 3 and len(long["signature"]) <= log_grep.MAX_SIGNATURE
    assert "more signatures" in log_grep.render_text(result)
    with pytest.raises(HarnessError):
        log_grep.scan([run / "logs/many.log"], max_signatures=0)


def test_refuses_raw_tracker_data_local_and_missing_files(run):
    (run / "source/raw").mkdir(parents=True)
    (run / "source/raw/issue.json").write_text("{}")
    with pytest.raises(HarnessError, match="rule 51"):
        log_grep.scan([run / "source/raw/issue.json"])
    (run / ".local").mkdir()
    (run / ".local/db.log").write_text("ERROR x")
    with pytest.raises(HarnessError, match="rule 51"):
        log_grep.scan([run / ".local/db.log"])
    with pytest.raises(HarnessError, match="not found"):
        log_grep.scan([run / "logs/none.log"])
    assert log_grep.classify("all good") is None and log_grep._display(run / "x", run.parent / "other") == (run / "x").as_posix()


def test_cli_text_json_and_out(run, capsys):
    assert log_grep.main(["--file", str(run / "logs/app.log"), "--run", str(run)]) == 0
    out = capsys.readouterr().out
    assert "logs/app.log: 8 lines" in out and "http_error" in out
    assert log_grep.main(["--file", str(run / "logs/app.log"), "--file", str(run / "logs/ci.log"), "--json", "--max", "2"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert len(data["signatures"]) == 2 and data["truncated"] is True
    target = run / "logs/grep.json"
    assert log_grep.main(["--file", str(run / "logs/ci.log"), "--out", str(target)]) == 0
    assert "signatures ->" in capsys.readouterr().out and json.loads(target.read_text())["files"]
    assert log_grep.main(["--file", str(run / "logs/none.log")]) == 2 and "not found" in capsys.readouterr().err
