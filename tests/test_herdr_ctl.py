"""Build step 3: herdr panes without a model: start, /clear by session ID, prompt by order file, wait-any over the event
socket or by polling, batch limits from outside the pane (rule 65), notifications with a plan B."""
import json
import os
import shutil
import socket
import tempfile
import threading
import time

import pytest

from conftest import write_json
from exec_fakes import FakeHerdr, herdr_client as herdr
from scripts import exec_queue, herdr_ctl, state
from scripts.common import HarnessError, iso


def test_check_and_start_arguments():
    assert herdr_ctl.check(herdr(FakeHerdr()))["protocol"] == 22
    with pytest.raises(HarnessError, match="differs from the pinned"):
        herdr_ctl.check(herdr(FakeHerdr(protocol=23)))
    with pytest.raises(HarnessError, match="Not inside herdr"):
        herdr_ctl.check(herdr_ctl.Herdr(runner=FakeHerdr(), env={}))
    args = herdr_ctl.claude_args("exec-android", "sonnet")
    assert args[:4] == ["--agent", "exec-android", "--model", "sonnet"] and "--strict-mcp-config" in args
    assert "project,local" in args and "Agent,WebFetch,WebSearch" in args
    assert herdr_ctl.Herdr(runner=FakeHerdr(), session="qa-test", env={}).argv("agent", "list") == ["herdr", "--session", "qa-test", "agent", "list"]


def test_start_clear_prompt_and_close(ordered, deployed):
    fake = FakeHerdr()
    h = herdr(fake)
    started = herdr_ctl.start(ordered, "exec-android", deployed, h)
    assert started["status"] == "started" and started["model"] == "sonnet"
    split = next(c for c in fake.calls if c[1:3] == ["pane", "split"])
    assert f"QA_RUN_DIR={ordered.resolve()}" in split and "QA_ROLE=exec-android" in split and "--no-focus" in split
    assert herdr_ctl.start(ordered, "exec-android", deployed, h)["status"] == "already running"
    assert herdr_ctl.start(ordered, "exec-android", deployed, h, retest=True)["status"] == "already running"
    cleared = herdr_ctl.clear(ordered, "exec-android", deployed, h, poll=0)
    assert cleared["cleared"] and cleared["session_id"] != "s-1"
    result = herdr_ctl.prompt(ordered, "exec-android", "orders/exec-android-b1.md", deployed, h, poll=0)
    assert result["status"] == "working" and fake.prompts[-1][1].endswith("orders/exec-android-b1.md")
    cache = json.loads(herdr_ctl.pane_cache(deployed, "exec-android").read_text())
    assert cache["batch_id"] == "android-b1" and cache["limits"]["tool_calls"] > 0
    batch = state.load(ordered, "run.json", deployed)["batches"][0]
    assert batch["status"] == "running" and batch["attempts"] == 1
    with pytest.raises(HarnessError, match="prompt only an idle pane"):
        herdr_ctl.prompt(ordered, "exec-android", "orders/exec-android-b1.md", deployed, h, poll=0)
    with pytest.raises(HarnessError, match="clear only an idle pane"):
        herdr_ctl.clear(ordered, "exec-android", deployed, h, poll=0)
    assert herdr_ctl.interrupt(ordered, "exec-android", deployed, h)["interrupted"]
    assert herdr_ctl.close(ordered, None, deployed, h) == ["exec-android"]
    assert state.load(ordered, "run.json", deployed)["panes"][0]["status"] == "closed"


def test_start_blocked_by_trust_dialog_and_stalled_prompt(ordered, deployed):
    fake = FakeHerdr(start_error="agent_not_ready", screen="Is this a project you trust? Yes, I trust this folder")
    result = herdr_ctl.start(ordered, "exec-android", deployed, herdr(fake))
    assert result["status"] == "blocked" and "workspace trust" in result["reason"]
    with pytest.raises(HarnessError, match="not a pane role"):
        herdr_ctl.start(ordered, "planner", deployed, herdr(FakeHerdr()))
    stalled = FakeHerdr()
    stalled.after_prompt = "idle"
    h = herdr(stalled)
    herdr_ctl.start(ordered, "exec-android", deployed, h)
    monkey_deadline = time.monotonic
    try:
        herdr_ctl.time.monotonic = lambda: monkey_deadline() + 100
        with pytest.raises(HarnessError, match="prompt stalled"):
            herdr_ctl.prompt(ordered, "exec-android", "orders/exec-android-b1.md", deployed, h, poll=0)
    finally:
        herdr_ctl.time.monotonic = monkey_deadline
    with pytest.raises(HarnessError, match="not the order of a queued batch"):
        herdr_ctl.prompt(ordered, "exec-android", "orders/none.md", deployed, h, poll=0)


def test_start_script_pane_for_the_tester(ordered, deployed):
    fake = FakeHerdr()
    result = herdr_ctl.start_script(ordered, "exec-manual", "python3 qa.py manual x --batch android-b3", deployed, herdr(fake))
    assert result["status"] == "started"
    assert any(c[1:3] == ["pane", "run"] and c[-1].endswith("; exit") for c in fake.calls)
    with pytest.raises(HarnessError, match="Only exec-manual"):
        herdr_ctl.start_script(ordered, "exec-android", "x", deployed, herdr(fake))


def test_notify_falls_back_to_osascript():
    assert herdr_ctl.notify("QA", "pane needs you", herdr(FakeHerdr(shown=True))) == {"shown": True, "via": "herdr"}
    calls = []
    result = herdr_ctl.notify("QA", "pane needs you", herdr(FakeHerdr()), lambda argv, **kw: calls.append(argv) or
                              __import__("subprocess").CompletedProcess(argv, 0, "", ""))
    assert result["via"] == "osascript" and result["herdr_reason"] == "no_foreground_client" and calls[0][0] == "osascript"
    assert herdr_ctl.read_screen("exec-android", 10, herdr(FakeHerdr(screen="hello"))) == "hello"


def _started(ordered, deployed, fake):
    h = herdr(fake)
    h.socket_path = lambda: None
    herdr_ctl.start(ordered, "exec-android", deployed, h)
    herdr_ctl.prompt(ordered, "exec-android", "orders/exec-android-b1.md", deployed, h, poll=0)
    return h


def test_wait_any_by_polling(ordered, deployed):
    fake = FakeHerdr()
    h = _started(ordered, deployed, fake)
    fake.agents["exec-android"]["status"] = "blocked"
    assert herdr_ctl.wait_any(ordered, 1000, deployed, h, poll=0.01)["event"] == "blocked"
    fake.agents["exec-android"]["status"] = "idle"
    event = herdr_ctl.wait_any(ordered, 1000, deployed, h, poll=0.01)
    assert event == {"event": "done", "role": "exec-android", "status": "idle", "result": "results/exec-android-b1.json",
                     "result_exists": False}
    fake.agents["exec-android"]["status"] = "working"
    assert herdr_ctl.wait_any(ordered, 50, deployed, h, poll=0.01)["event"] == "timeout"
    del fake.agents["exec-android"]
    assert herdr_ctl.wait_any(ordered, 50, deployed, h, poll=0.01)["event"] == "exited"
    herdr_ctl.close(ordered, None, deployed, h)
    assert herdr_ctl.wait_any(ordered, 50, deployed, h)["event"] == "none"


def test_wait_any_enforces_the_batch_time_limit(ordered, deployed):
    fake = FakeHerdr()
    h = _started(ordered, deployed, fake)
    cache_path = herdr_ctl.pane_cache(deployed, "exec-android")
    cache = json.loads(cache_path.read_text())
    cache["prompted_at"] = "2026-01-01T00:00:00Z"
    write_json(cache_path, cache)
    event = herdr_ctl.wait_any(ordered, 1000, deployed, h, poll=0.01)
    assert event["event"] == "limit" and "time limit" in event["reason"]
    result = json.loads((ordered / "results/exec-android-b1.json").read_text())
    assert {c["status"] for c in result["cases"]} == {"NOT_RUN"} and result["cases"][0]["subtype"] == "batch_limit"
    assert state.load(ordered, "run.json", deployed)["batches"][0]["status"] == "interrupted"
    assert any(c[1:3] == ["agent", "send-keys"] and c[-1] == "ctrl+c" for c in fake.calls)


def _socket_path(name: str) -> str:
    """A socket in a fresh folder of the session's temporary directory: the clone's commit hook ran in Claude Code's
    sandbox, which refused a bind in /tmp itself (step 7 demo B); short enough for macOS's 104-byte socket paths."""
    base = tempfile.gettempdir()
    folder = tempfile.mkdtemp(prefix="qh", dir=base if len(base) < 70 else "/tmp")
    return os.path.join(folder, f"{name}.sock")


def _bound(path: str) -> socket.socket:
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server.bind(path)
    except PermissionError:  # a sandbox may refuse any local socket; the suite outside it runs the test
        server.close()
        shutil.rmtree(os.path.dirname(path), ignore_errors=True)
        pytest.skip("this sandbox refuses binding a local socket")
    server.listen(1)
    return server


def test_wait_any_reads_the_event_socket(ordered, deployed, tmp_path):
    fake = FakeHerdr()
    path = _socket_path("events")
    server = _bound(path)

    def serve():
        conn, _ = server.accept()
        conn.recv(65536)
        conn.sendall(b'{"id":"qa-wait","result":{"type":"subscription_started"}}\n')
        time.sleep(0.1)
        pane = fake.agents["exec-android"]["pane"]
        conn.sendall(json.dumps({"event": "pane.agent_status_changed", "data": {"pane_id": pane, "agent_status": "working"}}).encode() + b"\n")
        conn.sendall(json.dumps({"event": "pane.agent_status_changed", "data": {"pane_id": pane, "agent_status": "done"}}).encode() + b"\n")
        time.sleep(0.2)
        conn.close()
    try:
        h = herdr(fake, HERDR_SOCKET_PATH=path)
        herdr_ctl.start(ordered, "exec-android", deployed, h)
        herdr_ctl.prompt(ordered, "exec-android", "orders/exec-android-b1.md", deployed, h, poll=0)
        threading.Thread(target=serve, daemon=True).start()
        event = herdr_ctl.wait_any(ordered, 3000, deployed, h, poll=0.5)
        assert event["event"] == "done" and event["status"] == "done"
    finally:
        server.close()
        shutil.rmtree(os.path.dirname(path), ignore_errors=True)


def test_wait_any_ignores_the_idle_event_of_a_merged_batch(ordered, deployed):
    """Step 5 demo: after a merge the pane goes done -> idle; that event must not report the merged batch again."""
    fake = FakeHerdr()
    path = _socket_path("idle")
    server = _bound(path)

    def serve():
        conn, _ = server.accept()
        conn.recv(65536)
        conn.sendall(b'{"id":"qa-wait","result":{"type":"subscription_started"}}\n')
        time.sleep(0.1)
        pane = fake.agents["exec-android"]["pane"]
        conn.sendall(json.dumps({"event": "pane.agent_status_changed", "data": {"pane_id": pane, "agent_status": "idle"}}).encode() + b"\n")
        time.sleep(0.6)
        conn.close()
    try:
        h = herdr(fake, HERDR_SOCKET_PATH=path)
        herdr_ctl.start(ordered, "exec-android", deployed, h)
        herdr_ctl.prompt(ordered, "exec-android", "orders/exec-android-b1.md", deployed, h, poll=0)
        fake.agents["exec-android"]["status"] = "working"
        state.update_batch(ordered, "android-b1", {"status": "done"}, deployed)  # merged by the drive
        threading.Thread(target=serve, daemon=True).start()
        assert herdr_ctl.wait_any(ordered, 500, deployed, h, poll=0.1)["event"] == "timeout"
    finally:
        server.close()
        shutil.rmtree(os.path.dirname(path), ignore_errors=True)


def test_session_cost_reads_the_pane_transcript(deployed, tmp_path, monkeypatch):
    from scripts import usage_report
    folder = tmp_path / "projects"
    monkeypatch.setattr(usage_report, "project_slug_dir", lambda cwd, projects=None: folder)
    folder.mkdir()
    (folder / "s-9.jsonl").write_text(json.dumps({"type": "assistant", "timestamp": iso(), "message": {
        "id": "m1", "model": "claude-sonnet-5-5", "usage": {"input_tokens": 1_000_000, "output_tokens": 0}}}) + "\n")
    assert herdr_ctl._session_cost(deployed, "s-9") == pytest.approx(2.0)
    assert herdr_ctl._session_cost(deployed, None) == 0.0 and herdr_ctl._session_cost(deployed, "nope") == 0.0


def test_wait_any_sees_the_manual_script_finish(ordered, deployed):
    from scripts import manual_run
    state.update_batch(ordered, "android-b1", {"status": "done"}, deployed)
    state.update_batch(ordered, "android-b2", {"status": "done"}, deployed)
    exec_queue.write_order(ordered, "android-b3", deployed)
    fake = FakeHerdr()
    h = herdr(fake)
    h.socket_path = lambda: None
    herdr_ctl.start_script(ordered, "exec-manual", "python3 qa.py manual x --batch android-b3", deployed, h)
    assert herdr_ctl.wait_any(ordered, 50, deployed, h, poll=0.01)["event"] == "timeout"
    result = ordered / "results/exec-manual-android-b3.json"
    manual_run.done_marker(result).write_text("t")
    event = herdr_ctl.wait_any(ordered, 50, deployed, h, poll=0.01)
    assert event["event"] == "done" and event["role"] == "exec-manual" and not event["result_exists"]


def test_wait_any_reports_a_blocked_pane_once_and_waits_for_the_other(ordered, deployed):
    """Build step 4: while the tester answers in a blocked pane, the other executor keeps working and wait-any waits
    for it instead of returning the same blocked event again."""
    fake = FakeHerdr()
    h = herdr(fake)
    herdr_ctl.start(ordered, "exec-android", deployed, h)
    herdr_ctl.start(ordered, "exec-ios", deployed, h)
    herdr_ctl.prompt(ordered, "exec-android", "orders/exec-android-b1.md", deployed, h, poll=0)  # its batch runs
    fake.agents["exec-android"]["status"] = "working"
    fake.agents["exec-ios"]["status"] = "blocked"
    assert herdr_ctl.wait_any(ordered, 1000, deployed, h, poll=0.01) == {
        "event": "blocked", "role": "exec-ios", "status": "blocked", "result": None, "result_exists": False}
    assert next(p for p in state.load(ordered, "run.json", deployed)["panes"] if p["role"] == "exec-ios")["blocked_since"]
    assert herdr_ctl.wait_any(ordered, 60, deployed, h, poll=0.01)["event"] == "timeout"  # not the same event again
    fake.agents["exec-android"]["status"] = "idle"
    assert herdr_ctl.wait_any(ordered, 1000, deployed, h, poll=0.01)["role"] == "exec-android"
    fake.agents["exec-android"]["status"] = "working"
    fake.agents["exec-ios"]["status"] = "working"  # the tester answered
    assert herdr_ctl.wait_any(ordered, 60, deployed, h, poll=0.01)["event"] == "timeout"
    assert next(p for p in state.load(ordered, "run.json", deployed)["panes"] if p["role"] == "exec-ios")["blocked_since"] is None
    fake.agents["exec-ios"]["status"] = "blocked"  # blocked again later: reported again
    assert herdr_ctl.wait_any(ordered, 1000, deployed, h, poll=0.01)["role"] == "exec-ios"
