"""Build step 3: qa.py command dispatch for devices, herdr, collector, environment, provenance and the manual pane.
The modules behind them are tested on their own; here they are replaced by stubs, so no device or herdr is touched."""
import json

import pytest

import qa
from scripts import exec_cli


@pytest.fixture
def cli(exec_run, deployed, monkeypatch):
    monkeypatch.setattr(qa, "ROOT", deployed)
    monkeypatch.setattr(exec_cli, "ROOT", deployed)
    return exec_run


def out(capsys):
    return capsys.readouterr().out


def test_device_commands(cli, monkeypatch, capsys):
    from scripts import android, devices, proxy_ctl
    run = str(cli)
    session = {"device": {"ref": "dev-1", "model": "Pixel 7", "os_version": "17"}, "build": {"version_name": "1"},
               "health": {"status": "ok"}, "proxy": {"method": "system"}, "released_at": "now", "cleanup": {"status": "done"}}
    monkeypatch.setattr(devices, "inventory", lambda platforms: [{"platform": "android", "ref": "dev-1", "state": "device",
                                                                   "kind": "physical", "model": "Pixel 7", "os_version": "17"}])
    assert qa.main(["device", "list"]) == 0 and "dev-1 device physical Pixel 7 Android 17" in out(capsys)
    monkeypatch.setattr(android, "list_devices", lambda runner=None: [{"ref": "dev-1", "serial": "S"}])
    from scripts import ios
    monkeypatch.setattr(ios, "list_physical", lambda runner=None: [{"ref": "dev-2", "udid": "U", "connected": True}])
    monkeypatch.setattr(devices, "health", lambda *a, **k: {"status": "failed", "checks": [{"name": "battery", "status": "failed",
                                                                                            "detail": "5%", "fix": "charge"}]})
    assert qa.main(["device", "health"]) == 3 and "fix: charge" in out(capsys)
    checked = []
    monkeypatch.setattr(devices, "health", lambda platform, serial, *a, **k: checked.append(serial) or {"status": "ok", "checks": []})
    monkeypatch.setattr(ios, "list_physical", lambda runner=None: [{"ref": "dev-2", "udid": "U", "connected": False, "reachable": True},
                                                                   {"ref": "dev-3", "udid": "V", "connected": False, "reachable": False}])
    assert qa.main(["device", "health"]) == 0 and checked == ["S", "U"]  # a reachable iPhone is checked (its tunnel raised)
    assert qa.main(["device", "health", "--device", "dev-3"]) == 0 and checked[-1] == "V"  # named: checked, layer reported
    assert qa.main(["device", "health", "--device", "dev-9"]) == 3 and "No device dev-9" in out(capsys)
    monkeypatch.setattr(android, "list_devices", lambda runner=None: [])
    monkeypatch.setattr(ios, "list_physical", lambda runner=None: [])
    assert qa.main(["device", "health"]) == 3 and "No device is connected" in out(capsys)
    monkeypatch.setattr(devices, "inventory", lambda platforms: [{"platform": "ios", "ref": "dev-2", "state": "available",
                                                                   "kind": "physical", "model": "iPhone 17", "os_version": "27.2"}])
    assert qa.main(["device", "list"]) == 0 and "tunnel comes up" in out(capsys)
    monkeypatch.setattr(devices, "reserve", lambda *a, **k: session)
    assert qa.main(["device", "reserve", run, "--platform", "android"]) == 0 and '"device": "dev-1"' in out(capsys)
    monkeypatch.setattr(devices, "release", lambda *a, **k: session)
    assert qa.main(["device", "release", run, "--platform", "android"]) == 0
    monkeypatch.setattr(devices, "stay_awake", lambda *a: {"key": "stay"})
    assert qa.main(["device", "stay-awake", run, "--platform", "android", "--on"]) == 0
    monkeypatch.setattr(devices, "boot_check", lambda *a: {"status": "failed"})
    assert qa.main(["device", "boot-check", run, "--platform", "android"]) == 3
    monkeypatch.setattr(devices, "shot", lambda *a, **k: cli / "screenshots/L-aaaa01-x-s1.png")
    assert qa.main(["device", "shot", run, "--platform", "android", "--case", "L-aaaa01", "--label", "s1"]) == 0
    assert out(capsys).strip().endswith("screenshots/L-aaaa01-x-s1.png")
    monkeypatch.setattr(devices, "tree", lambda *a, **k: cli / "a11y/L-aaaa01-x-pass.json")
    assert qa.main(["device", "tree", run, "--platform", "android", "--case", "L-aaaa01", "--label", "pass"]) == 0
    monkeypatch.setattr(devices, "record", lambda *a, **k: None)
    assert qa.main(["device", "record", run, "--platform", "android", "--case", "L-aaaa01", "stop"]) == 0
    assert "no recording file" in out(capsys)
    monkeypatch.setattr(proxy_ctl, "set_proxy", lambda *a, **k: {"status": "set"})
    assert qa.main(["device", "proxy", "set", run, "--platform", "android"]) == 0 and '"set"' in out(capsys)
    monkeypatch.setattr(proxy_ctl, "restore", lambda *a: None)
    assert qa.main(["device", "proxy", "restore", run, "--platform", "android"]) == 0 and '"restored": true' in out(capsys)
    monkeypatch.setattr(devices, "load_session", lambda *a: session)
    assert qa.main(["device", "proxy", "status", run, "--platform", "android"]) == 0
    monkeypatch.setattr(proxy_ctl, "confirm", lambda *a, **k: {"status": "restored"})
    assert qa.main(["device", "proxy-confirm", run, "--platform", "android", "--restored"]) == 0
    monkeypatch.setattr(proxy_ctl, "network_check", lambda *a: {"network": "QA-Net"})
    assert qa.main(["device", "network", run, "--platform", "android"]) == 0 and "QA-Net" in out(capsys)


def test_exec_herdr_and_other_commands(cli, monkeypatch, capsys):
    from scripts import (collect_artifacts, env_check, exec_queue, herdr_ctl, maestro_run, manual_run, provenance, run_control)
    run = str(cli)
    monkeypatch.setattr(exec_queue, "write_order", lambda *a: {"result_path": "results/exec-android-b1.json", "cases": [
        {"id": "L-aaaa01", "run_as": "maestro"}], "limits": {}, "session_setup": True, "cleanup": False})
    assert qa.main(["exec", "order", run, "android-b1"]) == 0 and "orders/exec-android-b1.md" in out(capsys)
    assert qa.main(["exec", "next", run]) == 0
    monkeypatch.setattr(maestro_run, "run", lambda *a: {"case_id": "L-aaaa01", "mode": "full", "status": "FAIL", "junit": "j",
                                                        "debug_output": "d", "report": {}, "continuation_step": None,
                                                        "continuation_state": None})
    assert qa.main(["exec", "maestro", run, "--case", "L-aaaa01", "--platform", "android"]) == 3
    calls = []
    for name in ("check", "start", "start_script", "clear", "prompt", "wait_any", "interrupt", "close", "notify", "read_screen"):
        monkeypatch.setattr(herdr_ctl, name, lambda *a, _n=name, **k: calls.append(_n) or ({"ok": _n} if _n != "read_screen" else "screen"))
    for argv in (["check"], ["notify", "QA", "--body", "x"], ["read", "exec-android"], ["start", run, "exec-android"],
                 ["start-manual", run, "--batch", "android-b3"], ["clear", run, "exec-android"],
                 ["prompt", run, "exec-android", "--order", "orders/exec-android-b1.md"], ["wait-any", run, "--timeout-ms", "5"],
                 ["interrupt", run, "exec-android", "--hard"], ["close", run]):
        assert qa.main(["herdr", *argv]) == 0
    assert calls == ["check", "notify", "read_screen", "start", "start_script", "clear", "prompt", "wait_any", "interrupt", "close"]
    monkeypatch.setattr(run_control, "stop", lambda *a, **k: {"at": "t", "by": "Tester", "actions": [], "leftovers": ["x"]})
    assert qa.main(["stop", run]) == 3 and "LEFT FOR THE TESTER: x" in out(capsys)
    monkeypatch.setattr(run_control, "cleanup_check", lambda *a: [])
    assert qa.main(["cleanup-check", run]) == 0 and "cleanup complete" in out(capsys)
    monkeypatch.setattr(collect_artifacts, "collect", lambda *a, **k: {"crash": False, "error_lines": [], "files": [], "flows": {}})
    assert qa.main(["collect", run, "--case", "L-aaaa01", "--platform", "android", "--start", "s", "--end", "e"]) == 0
    monkeypatch.setattr(collect_artifacts, "prune", lambda *a: {"kept": "all"})
    assert qa.main(["collect", run, "--case", "L-aaaa01", "--platform", "android", "--prune", "--status", "PASS"]) == 0
    monkeypatch.setattr(env_check, "check", lambda *a: {"environment": "staging", "checked_at": "t", "services": [], "accounts": [],
                                                        "blocked_cases": []})
    monkeypatch.setattr(env_check, "apply", lambda *a: {"preset": 0, "lifted": [{"id": "L-aaaa01", "platform": "android"}],
                                                        "kept": [{"id": "L-aaaa02", "platform": "android", "status": "PASS"}]})
    assert qa.main(["envcheck", run, "--apply"]) == 0
    text = out(capsys)
    assert "gate 31" in text and "lifted L-aaaa01 on android" in text and "qa.py exec plan" in text
    assert "kept L-aaaa02 on android: it already has PASS" in text
    monkeypatch.setattr(provenance, "resolve", lambda *a: {"label": "1.0.1 (22)", "status": "stated"})
    assert qa.main(["provenance", run, "--platform", "android", "--commit", "abc", "--by", "Tester"]) == 0
    assert json.loads(out(capsys))["status"] == "stated"
    monkeypatch.setattr(manual_run, "run", lambda *a: {})
    assert qa.main(["manual", run, "--batch", "android-b3"]) == 0
    assert qa.main(["ledger", "sync"]) == 0
