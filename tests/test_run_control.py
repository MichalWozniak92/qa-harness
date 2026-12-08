"""Build step 3: the kill switch (qa.py stop), resumption with a state check first (rule 60), cleanup (gate 12),
and the step 3 commands through qa.py."""
import json

import pytest

import qa
from conftest import set_profile, write_json
from exec_fakes import FakeDevice, FakeHerdr, FakeMCP
from scripts import devices, exec_queue, herdr_ctl, proxy_ctl, run_control, state


@pytest.fixture
def running(exec_run, deployed):
    set_profile(deployed, platforms={"android": {"app_ids": {"staging": "com.fixture.shop.staging"}, "proxy_method": "app_debug_menu"}})
    device = FakeDevice()
    devices.reserve(exec_run, "android", None, deployed, device)
    devices.stay_awake(exec_run, "android", True, deployed, device)
    proxy_ctl.set_proxy(exec_run, "android", deployed, device)
    proxy_ctl.confirm(exec_run, "android", "off", "192.168.1.10:9090", root=deployed)
    exec_queue.build_queue(exec_run, deployed)
    exec_queue.write_order(exec_run, "android-b1", deployed)
    fake = FakeHerdr()
    h = herdr_ctl.Herdr(runner=fake, env={"HERDR_ENV": "1", "HERDR_PANE_ID": "w1:p1"})
    h.socket_path = lambda: None
    herdr_ctl.start(exec_run, "exec-android", deployed, h)
    herdr_ctl.prompt(exec_run, "exec-android", "orders/exec-android-b1.md", deployed, h, poll=0)
    return exec_run, device, fake, h


def test_stop_asks_the_executor_to_clean_up_then_closes_and_lists_leftovers(running, deployed):
    run_dir, device, fake, h = running
    run_id = run_dir.name
    mcp = FakeMCP(rules=[{"id": "1", "name": f"qa-{run_id}-mock", "rule_type": "maplocal"}])
    state.record(run_dir, {"key": "order-1", "type": "order", "case_id": "L-aaaa03", "environment": "staging", "id": "77",
                           "state": "created"}, deployed)
    entry = run_control.stop(run_dir, "Tester", deployed, h, runner=device, mcp_factory=mcp, wait_ms=200)
    assert any(p[1].startswith("STOP. Do not start another case") for p in fake.prompts)
    assert "closed pane exec-android" in entry["actions"] and f"deleted Proxyman rule qa-{run_id}-mock" in entry["actions"]
    assert any("debug menu" in item for item in entry["leftovers"]) and any("order 77" in item for item in entry["leftovers"])
    run = state.load(run_dir, "run.json", deployed)
    assert run["status"] == "stopped" and run["stop"]["by"] == "Tester" and run["batches"][0]["status"] == "interrupted"
    assert device.settings["stay_on_while_plugged_in"] == "0" and run["locks"] == []
    assert "LEFT FOR THE TESTER" in run_control.leftovers_text(entry)


def test_hard_stop_skips_the_cleanup_prompt(running, deployed):
    run_dir, device, fake, h = running
    entry = run_control.stop(run_dir, "Tester", deployed, h, hard=True, runner=device, mcp_factory=FakeMCP(), wait_ms=50)
    assert not any(p[1].startswith("STOP.") for p in fake.prompts) and "interrupted exec-android" in entry["actions"]


def test_resume_lists_cleanup_before_repeats(running, deployed):
    run_dir, device, fake, h = running
    write_json(run_dir / "results/exec-android-b1.json", {"partial": True})
    state.external_write(run_dir, "jira-comment", "jira", "comment", "QAT-123", root=deployed)
    state.record(run_dir, {"key": "order-1", "type": "order", "case_id": "L-aaaa03", "environment": "staging"}, deployed)
    del fake.agents["exec-android"]
    report = run_control.resume(run_dir, deployed, h, device)
    actions = "\n".join(report["actions"])
    assert actions.index("cleanup android first") < actions.index("android-b1: finalise")
    assert "start exec-android again" in actions and "jira-comment" in actions and "marker qa-" in actions
    assert state.load(run_dir, "run.json", deployed)["panes"][0]["status"] == "lost"
    assert "Actions in order" in run_control.render_resume(report)
    unplugged = FakeDevice(state="offline")
    unplugged.calls = []
    report = run_control.resume(run_dir, deployed, h, lambda argv, **kw: __import__("subprocess").CompletedProcess(argv, 0, "List of devices attached\n", ""))
    assert report["actions"][0].startswith("reconnect the android device")


def test_resume_raises_the_iphone_tunnel_and_names_why_it_cannot_reach_the_phone(exec_run, deployed):
    from exec_fakes import FakeIPhone
    devices.reserve(exec_run, "ios", None, deployed, FakeIPhone())
    h = herdr_ctl.Herdr(runner=FakeHerdr(), env={"HERDR_ENV": "1", "HERDR_PANE_ID": "w1:p1"})
    h.socket_path = lambda: None
    reachable = FakeIPhone(connected=False, reachable=True)
    report = run_control.resume(exec_run, deployed, h, reachable)
    assert not any(a.startswith("reconnect") for a in report["actions"]) and reachable.connected
    report = run_control.resume(exec_run, deployed, h, FakeIPhone(connected=False))
    assert report["actions"][0].startswith("reconnect the ios device") and "cable: " in report["actions"][0]
    assert "data cable" in report["actions"][0]


def test_cleanup_check_gate_12(running, deployed):
    run_dir, device, fake, h = running
    problems = run_control.cleanup_check(run_dir, deployed, FakeMCP())
    assert any("still reserved" in p for p in problems) and any("pane exec-android" in p for p in problems)
    proxy_ctl.confirm(run_dir, "android", restored=True, root=deployed)
    devices.release(run_dir, "android", deployed, device)
    herdr_ctl.close(run_dir, None, deployed, h)
    assert run_control.cleanup_check(run_dir, deployed, FakeMCP()) == []
    assert run_control.cleanup_check(run_dir, deployed, FakeMCP(error=True))  # Proxyman unreachable: listed for the tester


def test_qa_cli_step3_commands(running, deployed, monkeypatch, capsys):
    run_dir, device, fake, h = running
    monkeypatch.setattr(qa, "ROOT", deployed)
    from scripts import exec_cli
    monkeypatch.setattr(exec_cli, "ROOT", deployed)
    assert qa.main(["status", str(run_dir)]) == 0 and "| android |" in capsys.readouterr().out
    assert qa.main(["exec", "plan", str(run_dir)]) == 0 and "android-b2" in capsys.readouterr().out
    assert qa.main(["exec", "validate", str(run_dir), "orders/exec-android-b1.md"]) == 0
    assert "gate 21" in capsys.readouterr().out
    assert qa.main(["exec", "skip", str(run_dir), "--platform", "android", "--case", "L-aaaa03", "--reason", "build step 8"]) == 0
    assert json.loads(capsys.readouterr().out) == {"preset": 1}
    assert qa.main(["exec", "quick-stop", str(run_dir), "android-b1"]) == 0
    assert qa.main(["automation", "index"]) == 0 and '"L-aaaa01": "full"' in capsys.readouterr().out
    assert qa.main(["automation", "diff", str(run_dir)]) == 0 and capsys.readouterr().out.strip() == "[]"
    assert qa.main(["ledger", "summary"]) == 0 and '"rows": 0' in capsys.readouterr().out
    assert qa.main(["state", "budget-limits", str(run_dir), "--by", "Tester", "--cost-usd", "30"]) == 0
    assert '"cost_usd": 30.0' in capsys.readouterr().out
    assert qa.main(["device", "note", str(run_dir), "--platform", "android", "--key", "pref:x", "--before", "on", "--after", "off"]) == 0
    assert qa.main(["exec", "finalize", str(run_dir), "android-b1", "--reason", "stopped"]) == 0
    capsys.readouterr()
    assert qa.main(["image", "prep", str(run_dir), "missing.png"]) == 2
    from scripts import image_prep
    seen = []
    monkeypatch.setattr(image_prep, "prep", lambda run, source, *a: seen.append(source) or run / "prepped/x.png")
    shot = run_dir / "screenshots/L-aaaa01-x-s1.png"
    shot.write_bytes(b"png")
    relative_to_root = str(shot.relative_to(deployed))
    assert qa.main(["image", "prep", str(run_dir), relative_to_root]) == 0 and seen[-1] == deployed / relative_to_root
    assert qa.main(["image", "prep", str(run_dir), "screenshots/L-aaaa01-x-s1.png"]) == 0 and seen[-1] == shot
    capsys.readouterr()
    qa.main(["validate", "testcases", run_dir.name])  # a run ID resolves to the run folder (the validator uses the real root)
    assert "No such file" not in capsys.readouterr().err
    monkeypatch.setattr(run_control, "resume", lambda run, root: {"run_id": "r", "status": "stopped", "stop": None,
                                                                   "facts": [], "actions": ["cleanup android first"]})
    assert qa.main(["resume", str(run_dir)]) == 0 and "1. cleanup android first" in capsys.readouterr().out
