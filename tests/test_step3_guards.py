"""Build step 3 guard and usage changes: device command policy, images only shrunk, batch limits from the pane cache
with a token cap (decision 2026-11-30), pane session registration, status line rate limits, subscription limit stop."""
import json
import subprocess

import pytest

from scripts import claude_print, guards, usage_report
from scripts.common import iso, write_json_atomic


def bash(command, role_env=None, payload=None):
    data = {"tool_name": "Bash", "tool_input": {"command": command}, "session_id": "s1"}
    data.update(payload or {})
    return data, dict(role_env or {})


@pytest.mark.parametrize("command,env,denied", [
    ("agent-device press @e3 --settle", {}, "never steers devices"),
    ("adb shell input tap 1 1", {}, "never steers devices"),
    ("adb devices", {"QA_ROLE": "exec-android"}, "raw adb"),
    ("maestro test flow.yaml", {"QA_ROLE": "exec-android"}, "raw adb"),
    ("agent-device uninstall com.app", {"QA_ROLE": "exec-android"}, "installs, resets"),
    ("agent-device settings wifi off", {"QA_ROLE": "exec-android"}, "installs, resets"),
    ("python3 qa.py stop runs/x", {"QA_ROLE": "exec-android"}, "superagent and the tester"),
    ("python3 qa.py device proxy set runs/x --platform android", {"QA_ROLE": "exec-android"}, "superagent and the tester"),
])
def test_device_command_policy(deployed, command, env, denied):
    payload, env = bash(command, env)
    decision = guards.pre_tool_use(payload, deployed, env)
    assert decision is not None and decision.kind == "deny" and denied in decision.reason


@pytest.mark.parametrize("command", ["agent-device press @e3 --settle", "agent-device snapshot -i --session qa-r-android",
                                     "python3 qa.py device shot runs/x --platform android --case L-aaaa01 --label s1"])
def test_executors_may_drive_their_device(deployed, command):
    payload, env = bash(command, {"QA_ROLE": "exec-android"})
    assert guards.pre_tool_use(payload, deployed, env) is None


@pytest.mark.parametrize("command", ["python3 qa.py device network runs/x --platform android 2>&1 | tail -n 30",
                                     "agent-device open com.app --session s 2>&1; echo exit=$?",
                                     "python3 qa.py status runs/x && echo done", 'python3 qa.py exec skip r --reason "$(cat x)"',
                                     # step 5 demo: these ran sandboxed and found no test account in the registry
                                     'cd /p/qa && python3 qa.py device account runs/x --platform ios --alias "customer B"',
                                     'R=runs/x; python3 qa.py device account $R --platform ios --alias "customer B"',
                                     "cd /p/qa; agent-device snapshot -i --session s",
                                     "X=$(python3 qa.py budget runs/x)", "cd /p/qa && python3 /p/qa/qa.py api setup r"])
def test_excluded_commands_must_run_bare(deployed, command):
    for env in ({}, {"QA_ROLE": "exec-android"}):
        payload, env = bash(command, env)
        assert "Run python3 qa.py ... and agent-device ... alone" in guards.pre_tool_use(payload, deployed, env).reason


@pytest.mark.parametrize("command", ['grep -n "python3 qa.py device" README.md | head -5', "cd /p/qa",
                                     "ls runs/x && cat runs/x/run.json", "echo 'cd x && python3 qa.py status'"])
def test_a_mention_or_another_command_is_not_a_decorated_harness_call(deployed, command):
    payload, env = bash(command)
    decision = guards.pre_tool_use(payload, deployed, env)
    assert decision is None or "alone" not in (decision.reason or "")


def test_quoted_text_is_not_shell_syntax(deployed):
    payload, env = bash('python3 qa.py exec skip runs/x --platform android --case L-aaaa01 --reason "mocks (build step 8); later"')
    assert guards.pre_tool_use(payload, deployed, env) is None
    assert guards.unquoted("a 'b|c' \"d $(e)\"") == "a '' \"$\""


def test_stop_and_plan_reopening_belong_to_the_superagent(deployed):
    for command in ("python3 qa.py stop runs/x", "python3 qa.py state reopen-plan runs/x --by T --reason r",
                    "python3 qa.py state budget-limits runs/x --by T --cost-usd 9"):
        payload, env = bash(command)
        assert guards.pre_tool_use(payload, deployed, env) is None
        assert guards.pre_tool_use(payload, deployed, {"QA_ROLE": "exec-ios"}).kind == "deny"


def test_images_reach_a_model_only_prepared(deployed):
    shot = "runs/task-QAT-1/r1/screenshots/L-aaaa01-r1-s1.png"
    read = {"tool_name": "Read", "tool_input": {"file_path": str(deployed / shot)}, "session_id": "s1"}
    assert "never views screenshots" in guards.pre_tool_use(read, deployed, {}).reason
    assert "image prep" in guards.pre_tool_use(read, deployed, {"QA_ROLE": "exec-android"}).reason
    prepped = {"tool_name": "Read", "tool_input": {"file_path": str(deployed / "runs/task-QAT-1/r1/prepped/L-aaaa01-r1-s1.png")},
               "session_id": "s2"}
    assert guards.pre_tool_use(prepped, deployed, {"QA_ROLE": "exec-android"}) is None
    design = {"tool_name": "Read", "tool_input": {"file_path": str(deployed / "docs/design.png")}, "session_id": "s3"}
    assert guards.pre_tool_use(design, deployed, {}) is None


def test_batch_limits_come_from_the_pane_cache_with_a_token_cap(deployed):
    (deployed / ".cache/panes").mkdir(parents=True)
    write_json_atomic(deployed / ".cache/panes/exec-android.json", {"limits": {"tool_calls": 100, "context_threshold_pct": 60,
                                                                               "context_threshold_tokens": 150000}})
    env = {"QA_ROLE": "exec-android"}
    assert guards.pane_limits(deployed, env)["tool_calls"] == 100
    (deployed / ".cache/context").mkdir(parents=True)
    write_json_atomic(deployed / ".cache/context/big.json", {"used_percentage": 16, "context_window_size": 1_000_000,
                                                              "context_tokens": 160_000})
    payload = {"tool_name": "Read", "tool_input": {"file_path": "x"}, "session_id": "big"}
    decision = guards.pre_tool_use(payload, deployed, env)
    assert decision.kind == "deny" and "160000 tokens >= 150000" in decision.reason
    env_override = dict(env, QA_MAX_TOOL_CALLS="1", QA_CONTEXT_THRESHOLD_PCT="90", QA_CONTEXT_THRESHOLD_TOKENS="900000")
    assert guards.pane_limits(deployed, env_override) == {"tool_calls": 1, "context_threshold_pct": 90.0,
                                                          "context_threshold_tokens": 900000}
    result_write = {"tool_name": "Write", "tool_input": {"file_path": "/x/results/exec-android-b2.json"}}
    assert guards._writes_result(result_write["tool_name"], result_write["tool_input"])
    assert guards._writes_result("Write", {"file_path": "/x/results/exec-manual-android-b3.json"})


def test_context_from_the_transcript_when_no_metrics(deployed, tmp_path):
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 10, "cache_read_input_tokens": 200_000}}}) + "\n")
    pct, tokens = guards._context_usage({"session_id": "none", "transcript_path": str(transcript)}, deployed, {})
    assert tokens == 200_010 and round(pct, 1) == 20.0
    assert guards._context_usage({"session_id": "none"}, deployed, {}) == (None, None)


def test_pane_sessions_are_registered_and_counted(exec_run, deployed, tmp_path):
    env = {"QA_ROLE": "exec-android", "QA_RUN_DIR": str(exec_run)}
    transcript = tmp_path / "s-7.jsonl"
    transcript.write_text(json.dumps({"type": "assistant", "timestamp": iso(), "message": {
        "id": "m", "model": "claude-sonnet-5-5", "usage": {"input_tokens": 100, "output_tokens": 50}}}) + "\n")
    assert guards.session_start({"session_id": "s-7", "transcript_path": str(transcript), "source": "clear"}, deployed, env)is None
    assert guards.register_pane_session({"session_id": "x"}, deployed, {"QA_ROLE": "exec-android", "QA_RUN_DIR": "/tmp"}) is None
    sessions = usage_report.pane_sessions(exec_run)
    assert sessions == [{"role": "exec-android", "session_id": "s-7", "kind": "pane", "transcript": str(transcript)}]
    projects = tmp_path / "projects"
    slug = usage_report.project_slug_dir(str(deployed.resolve()), projects)
    slug.mkdir(parents=True)
    (slug / "s-7.jsonl").write_text(transcript.read_text() + json.dumps({"type": "user", "message": {"content": exec_run.name}}) + "\n")
    report = usage_report.collect(exec_run, deployed, projects)
    assert report["roles"]["exec-android"]["tokens"] == 150 and "superagent" not in report["roles"]
    assert guards.session_start({"source": "fork"})["continue"] is False


def test_status_line_keeps_tokens_and_rate_limits(deployed):
    line = guards.statusline({"session_id": "abc", "model": {"display_name": "Sonnet"}, "cost": {"total_cost_usd": 0.5},
                              "context_window": {"used_percentage": 12, "context_window_size": 1_000_000,
                                                 "current_usage": {"input_tokens": 10, "cache_read_input_tokens": 90}},
                              "rate_limits": {"five_hour": {"used_percentage": 85, "resets_at": "17:00"}}}, deployed)
    assert line.startswith("Sonnet · ctx 12%")
    metrics = json.loads((deployed / ".cache/context/abc.json").read_text())
    assert metrics["context_tokens"] == 100 and metrics["rate_limits"]["five_hour"]["used_percentage"] == 85
    assert usage_report.subscription_limits(deployed)["five_hour"]["used_percentage"] == 85
    assert "five_hour 85% used, resets 17:00" in usage_report.limit_warning(deployed)
    assert usage_report.limit_warning(deployed, threshold=90) is None


def test_print_jobs_stop_at_the_subscription_limit():
    def limited(argv, **kw):
        return subprocess.CompletedProcess(argv, 1, json.dumps({"is_error": True, "result": "Claude AI usage limit reached|1796050000"}), "")
    with pytest.raises(claude_print.UsageLimitError, match="1796050000"):
        claude_print.run("haiku", "x", "y", None, 0.1, runner=limited)

    def no_json(argv, **kw):
        return subprocess.CompletedProcess(argv, 1, "", "API Error: rate_limit_error")
    with pytest.raises(claude_print.UsageLimitError):
        claude_print.run("haiku", "x", "y", None, 0.1, runner=no_json)

    def other(argv, **kw):
        return subprocess.CompletedProcess(argv, 1, json.dumps({"is_error": True, "result": "tool failed", "subtype": "error_during_execution"}), "")
    assert claude_print.run("haiku", "x", "y", None, 0.1, runner=other).subtype == "error_during_execution"


def test_post_write_validation_covers_batch_results_and_executor_orders(exec_run, deployed):
    from scripts import validate_written
    bad = exec_run / "results/exec-android-b2.json"
    bad.write_text(json.dumps({"schema_version": 1}))
    assert any("missing required" in e for e in validate_written.validate(bad, deployed))
    manual = exec_run / "results/exec-manual-android-b3.json"
    manual.write_text("{}")
    assert validate_written.validate(manual, deployed)
    role_order = exec_run / "orders/requirements-1.md"
    role_order.write_text("# Order requirements-1\n")
    assert validate_written.validate(role_order, deployed) == []  # hand-written role orders are not executor orders
    exec_order = exec_run / "orders/exec-android-b1.md"
    exec_order.write_text("# Order\n")
    assert validate_written.validate(exec_order, deployed)  # validate_orders.py runs as a file and reports the twin
