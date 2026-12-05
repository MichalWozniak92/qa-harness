"""Build step 6, fixes after the first demo on the real project: Maestro losing the emulator is infrastructure (no ledger
row, never flaky, never an assertion), the automation agent restarts its own target, the target checks free space and
takes boot flags, app-data clearing flows stay off the shared phones, the change list ignores the run's platform scope
and the legacy Pass line, Postman path variables match any segment, a defect automated in mode automation is a fixed
defect candidate, the exec-auto order carries execution notes, tester notes and the fix commit, and message files are
not validated as orders."""
import contextlib
import json
import sqlite3

import pytest

from conftest import set_profile, write_json
from test_automation_agent import Machine, agent_run, done, write_flow  # noqa: F401 (fixture)
from scripts import (automation_agent as agent, automation_candidates as cand, automation_index, exec_queue, guards,
                     maestro_run, maintenance, mutation_probe as probe, postman_build, qa_db, state, testcase_files,
                     validate_written)
from scripts.common import HarnessError, read_json

LOST = "java.io.IOException: Command failed (host:transport:emulator-5554): device offline"


class LosingMachine(Machine):
    """Maestro loses the device on the runs `lost` says (no JUnit, a device offline message)."""

    def __init__(self, lost, **kwargs):
        super().__init__(**kwargs)
        self.lost, self.maestro_runs = lost, 0

    def __call__(self, argv, **kwargs):
        argv = [str(a) for a in argv]
        if argv[0] == "maestro" and "test" in argv:
            self.maestro_runs += 1
            if self.lost(self.maestro_runs):
                self.calls.append(argv)
                return done(LOST, 1)
        return super().__call__(argv, **kwargs)


def test_device_loss_is_infrastructure_not_an_assertion(tmp_path):
    junit, debug = tmp_path / "junit.xml", tmp_path / "debug"
    out = maestro_run.execute(lambda argv, **k: done(LOST, 1), ["maestro"], junit, debug, 10)
    assert out["infrastructure"] and not out["failure"]["in_assertion"] and out["failure"]["cause"] == "device offline"
    junit.write_text('<testsuites><testsuite tests="1" failures="1" errors="0"><testcase name="f"><failure message="'
                     "maestro.android.DeviceServerDiedException: Device server died during 'viewHierarchy'\"/></testcase>"
                     "</testsuite></testsuites>")
    died = maestro_run.execute(lambda argv, **k: done("", 1), ["maestro"], junit, debug, 10)
    assert died["infrastructure"] and died["failure"]["cause"] == "DeviceServerDiedException"
    junit.write_text('<testsuites><testsuite tests="1" failures="1" errors="0"><testcase name="f"><failure message="'
                     'Assertion is false: id: total is visible"/></testcase></testsuite></testsuites>')
    real = maestro_run.execute(lambda argv, **k: done("", 1), ["maestro"], junit, debug, 10)
    assert not real["infrastructure"] and real["failure"]["in_assertion"]


def test_an_executor_run_that_lost_the_phone_is_no_result(ordered, deployed):
    from exec_fakes import FakeDevice
    device, calls = FakeDevice(), {"n": 0}

    def first_lost(argv, **kwargs):
        if argv[0] == "maestro":
            calls["n"] += 1
            if calls["n"] == 1:
                return done(LOST, 1)
        return device(argv, **kwargs)
    result = maestro_run.run(ordered, "L-aaaa01", "android", root=deployed, runner=first_lost)
    assert result["status"] == "PASS" and not result["flaky"] and result["evidence"] and not result["infrastructure"]
    rows = [json.loads(l) for l in (ordered / "automation-runs.jsonl").read_text().splitlines()]
    assert len(rows) == 1 and not rows[0]["flaky"]
    lost = maestro_run.run(ordered, "L-aaaa01", "android", root=deployed, runner=lambda argv, **k:
                           done(LOST, 1) if argv[0] == "maestro" else device(argv, **k))
    assert lost["infrastructure"] and not lost["evidence"] and "infrastructure" in lost["note"]
    assert len((ordered / "automation-runs.jsonl").read_text().splitlines()) == 1  # no row for a lost device


def test_validation_stops_on_a_lost_target_and_restart_brings_it_back(agent_run, deployed):
    agent.target(agent_run, "android", deployed, commit="c" * 40, runner=Machine(), popen=lambda *a, **k: None)
    write_flow(deployed)
    machine = LosingMachine(lambda n: n == 2)
    result = agent.validate(agent_run, "L-aaaa03", "android", deployed, runner=machine)
    assert result["infrastructure"] and not result["passed"] and result["consecutive_green"] == 1
    assert "automation restart" in result["next"] and machine.maestro_runs == 2
    rows = (agent_run / "automation-runs.jsonl").read_text().splitlines()
    assert len(rows) == 1  # the green run only
    run = agent.run_flow(agent_run, deployed / "automation/maestro/flows/settings/promotions.yaml", "android", "debug",
                         deployed, runner=LosingMachine(lambda n: True))
    assert run["infrastructure"] and "automation restart" in run["next"]
    with pytest.raises(HarnessError, match="running before the run"):
        agent.restart(agent_run, "android", deployed, runner=Machine())


class RestartMachine(Machine):
    def __init__(self, installed=True, stops=True, df=None):
        super().__init__(emulator_running=True)
        self.installed, self.stops, self.df = installed, stops, df

    def __call__(self, argv, **kwargs):
        argv = [str(a) for a in argv]
        if argv[0] == "adb" and "emu" in argv and "kill" in argv:
            self.calls.append(argv)
            self.emulator_running = not self.stops
            return done("OK")
        if argv[0] == "adb" and "pm" in argv and "path" in argv:
            self.calls.append(argv)
            return done("package:/data/app/base.apk\n" if self.installed else "")
        if argv[0] == "adb" and "df" in argv and self.df is not None:
            self.calls.append(argv)
            return done(self.df)
        return super().__call__(argv, **kwargs)


def _booted_target(agent_run, deployed, **profile):
    if profile:
        set_profile(deployed, automation={"targets": {"android": dict({"avd": "Pixel_8"}, **profile)}})
    machine = RestartMachine()
    machine.emulator_running = False
    started = []

    def popen(argv, **kwargs):
        started.append(argv)
        machine.emulator_running = True
    agent.target(agent_run, "android", deployed, commit="c" * 40, runner=machine, popen=popen)
    return machine, started


def test_restart_of_the_emulator_the_run_booted(agent_run, deployed):
    machine, started = _booted_target(agent_run, deployed, emulator_args=["-memory", "4096", "-gpu", "host"])
    assert started[0][-4:] == ["-memory", "4096", "-gpu", "host"]
    machine.installed = False
    started.clear()

    def popen(argv, **kwargs):
        started.append(argv)
        machine.emulator_running = True
    out = agent.restart(agent_run, "android", deployed, runner=machine, popen=popen, clock=iter(range(1000)).__next__,
                        sleep=lambda s: None)
    assert out["restarts"] == 1 and started and any(c[-3:-1] == ["install", "-r"] for c in machine.calls)
    assert read_json(agent.target_path(agent_run, "android"))["restarted_at"]
    stuck = RestartMachine(stops=False)
    with pytest.raises(HarnessError, match="did not stop"):
        agent.restart(agent_run, "android", deployed, runner=stuck, popen=popen, clock=iter(range(0, 1000, 30)).__next__,
                      sleep=lambda s: None)
    agent.release(agent_run, deployed, runner=machine)
    with pytest.raises(HarnessError, match="released"):
        agent.restart(agent_run, "android", deployed, runner=machine)
    set_profile(deployed, automation={"targets": {"android": {"avd": "Pixel_8", "emulator_args": ["-wipe-data"]}}})
    with pytest.raises(HarnessError, match="wipe"):
        agent._emulator_args(agent._android_cfg(deployed))


def test_the_target_refuses_an_emulator_without_space_and_shuts_it(agent_run, deployed):
    machine = RestartMachine(df="Filesystem 1K-blocks Used Available Use% Mounted on\n/dev/block/dm-48 6082144 5470000 "
                                "612144 90% /data\n")
    machine.emulator_running = False

    def popen(argv, **kwargs):
        machine.emulator_running = True
    with pytest.raises(HarnessError, match="597 MB free on /data"):
        agent.target(agent_run, "android", deployed, commit="c" * 40, runner=machine, popen=popen)
    assert any("kill" in c for c in machine.calls) and not agent.target_path(agent_run, "android").is_file()
    assert not state.load(agent_run, "run.json", deployed).get("locks")
    assert agent.free_data_mb(type("A", (), {"shell": lambda self, *a, **k: "garbage"})()) is None


def test_probe_and_defect_check_never_read_a_lost_device_as_a_verdict(agent_run, deployed, monkeypatch):
    from test_proxyman_rules import FakeProxyman
    agent.target(agent_run, "ios", deployed, commit="c" * 40, runner=Machine())
    write_flow(deployed)
    automation_index.build(deployed)
    state.add_consent(agent_run, "proxyman-rule", "mutation probe of L-aaaa03", "Tester", root=deployed)
    hit = [{"id": "1", "method": "GET", "host": "api.example.com", "path": "/v1/settings", "statusCode": 500,
            "tools": [{"ruleName": f"qa-{agent_run.name}-mut-l-aaaa03-ios", "toolName": "Map Local"}]}]
    out = probe.probe(agent_run, "L-aaaa03", "ios", deployed, runner=LosingMachine(lambda n: True),
                      mcp_factory=FakeProxyman(flows=hit))
    assert out["verdict"] == "inconclusive" and "lost the target" in out["detail"]
    agent.target(agent_run, "android", deployed, commit="c" * 40, runner=Machine(), popen=lambda *a, **k: None)
    monkeypatch.setattr(agent, "_install", lambda root, run_dir, platform, commit, runner: None)
    from scripts import build_sim
    monkeypatch.setattr(build_sim, "app_repo", lambda root: deployed)
    monkeypatch.setattr(build_sim, "_git", lambda runner, repo, *args, check=True: "e" * 40 if args[-1].endswith("^") else "f" * 40)
    proof = agent.defect_check(agent_run, "L-aaaa03", "android", "f" * 40, deployed, runner=LosingMachine(lambda n: n == 1))
    assert proof["verdict"] == "not_proven" and "lost the target during the before run" in proof["detail"]


def test_flows_that_clear_app_data_stay_off_the_shared_phone(exec_run, deployed):
    from exec_fakes import FakeDevice
    from scripts import devices
    flow = deployed / "automation/maestro/flows/settings/toggles.yaml"
    flow.write_text(flow.read_text().replace("---\n", "---\n- launchApp:\n    clearState: true\n", 1))
    sub = deployed / "automation/maestro/subflows/open_settings.yaml"
    entries = automation_index.build(deployed)["entries"]
    assert entries["L-aaaa01"]["clears_state"] and not entries["L-aaaa02"]["clears_state"]
    sub.write_text(sub.read_text() + "- clearState\n")
    assert automation_index.build(deployed)["entries"]["L-aaaa02"]["clears_state"]  # through runFlow
    sub.write_text(sub.read_text().replace("- clearState\n", ""))
    automation_index.build(deployed)
    devices.reserve(exec_run, "android", None, deployed, FakeDevice())
    exec_queue.build_queue(exec_run, deployed)
    exec_queue.write_order(exec_run, "android-b1", deployed)
    order = read_json(exec_run / "orders/exec-android-b1.json")
    case = next(c for c in order["cases"] if c["id"] == "L-aaaa01")
    assert case["run_as"] == "agent" and "clears the app data" in case["agent_reason"]
    with pytest.raises(HarnessError, match="never a shared phone"):
        maestro_run.run(exec_run, "L-aaaa01", "android", root=deployed, runner=FakeDevice())


def test_change_list_ignores_the_run_scope_platforms_and_the_legacy_pass_line(exec_run, deployed):
    plan = state.load(exec_run, "plan.json", deployed)
    case = maintenance._with_automation(dict(plan["cases"][2], platforms=["android"]), None)
    path = testcase_files.write_case(deployed, dict(case, platforms=["ios", "android"]))
    path.write_text(path.read_text().rstrip("\n") + "\n\n**Pass:** the expected result is observed exactly. **Fail:** anything else.\n")
    plan["cases"][2]["platforms"] = ["android"]
    state.save(exec_run, "plan.json", plan, deployed)
    maintenance.changes(exec_run, deployed)
    items = {i["id"]: i for i in read_json(exec_run / maintenance.CHANGES_JSON)["items"]}
    assert case["id"] not in items
    assert "- **Platforms:** ios, android" in (exec_run / "testcases").joinpath(path.parent.name, path.name).read_text()
    plan["cases"][2]["title"] = plan["cases"][2]["title"] + " again"
    state.save(exec_run, "plan.json", plan, deployed)
    maintenance.changes(exec_run, deployed)
    item = {i["id"]: i for i in read_json(exec_run / maintenance.CHANGES_JSON)["items"]}[case["id"]]
    assert item["kind"] == "update" and not any("Platforms" in l or "Pass:" in l for l in item["diff"])
    run = read_json(exec_run / "run.json")
    narrowed = maintenance._project_platforms(dict(case, platforms=["android"]), path.read_text(), ["ios", "android"])
    assert narrowed["platforms"] == ["android"] and run["platforms"] == ["android"]  # dropped inside the scope: a change


def test_postman_path_variables_match_any_segment():
    existing = {"item": [{"name": "stores", "item": [{"request": {"method": "GET", "url": {"raw": "{{baseUrl}}/v1/stores/:storeId"}}},
                                                     {"request": {"method": "GET", "url": "{{baseUrl}}/v1/orders/{{orderId}}/items"}}]}]}
    items = [{"request": {"method": "GET", "url": {"raw": "{{baseUrl}}/v1/stores/XYZ001"}}},
             {"request": {"method": "GET", "url": {"raw": "{{baseUrl}}/v1/orders/77/items"}}},
             {"request": {"method": "POST", "url": {"raw": "{{baseUrl}}/v1/stores/XYZ001"}}},
             {"request": {"method": "GET", "url": {"raw": "{{baseUrl}}/v1/stores/XYZ001/hours"}}}]
    new = postman_build.diff(existing, items)
    assert [(i["request"]["method"], i["request"]["url"]["raw"]) for i in new] == [
        ("POST", "{{baseUrl}}/v1/stores/XYZ001"), ("GET", "{{baseUrl}}/v1/stores/XYZ001/hours")]


def test_a_defect_automated_in_mode_automation_is_a_fixed_defect_candidate(exec_run, deployed):
    run = read_json(exec_run / "run.json")
    write_json(exec_run / "run.json", dict(run, mode="automation"))
    plan = state.load(exec_run, "plan.json", deployed)
    plan["cases"][2].update(automation_candidate=True, labels=["QAT-123"])
    state.save(exec_run, "plan.json", plan, deployed)
    item = next(c for c in cand.find(deployed, exec_run)["proposed"] + cand.find(deployed, exec_run)["not_proposed"]
                if c["id"] == "L-aaaa03")
    assert item["fixed_defect"] is None  # no Jira type known: no claim
    qa_db.init(deployed)
    with contextlib.closing(sqlite3.connect(qa_db.db_path(deployed))) as conn, conn:
        conn.execute("INSERT INTO jira_issues(key, issue_type, status, status_category, created_at, updated_at, title, "
                     "content_hash) VALUES ('QAT-123', 'Bug', 'Done', 'Done', 'x', 'x', 't', 'h')")
    found = cand.find(deployed, exec_run)
    item = next(c for c in found["proposed"] + found["not_proposed"] if c["id"] == "L-aaaa03")
    assert item["fixed_defect"] == {"key": "QAT-123"} and "verifies the fixed defect QAT-123 (rule 57)" in item["reasons"]
    write_json(exec_run / "run.json", dict(run, mode="task"))
    found = cand.find(deployed, exec_run)
    assert next(c for c in found["proposed"] + found["not_proposed"] if c["id"] == "L-aaaa03")["fixed_defect"] is None


def test_the_order_carries_notes_the_fix_commit_and_the_restart(agent_run, deployed):
    agent.target(agent_run, "android", deployed, commit="c" * 40, runner=Machine(), popen=lambda *a, **k: None)
    plan = state.load(agent_run, "plan.json", deployed)
    plan["cases"][2]["execution_notes"] = "The consent banner shows on the first start; Deny has no id of its own."
    state.save(agent_run, "plan.json", plan, deployed)
    state.add_tester_note(agent_run, "The emulator's data partition is 8 GB.", "Tester", platform="android", root=deployed)
    run = read_json(agent_run / "run.json")
    run["tester_notes"].append({"text": "The iPhone is on iOS 27.", "by": "Tester", "at": "2026-12-04T10:00:00Z",
                                "platform": "ios"})
    write_json(agent_run / "run.json", run)
    accepted = read_json(agent_run / "automation-candidates.json")
    for item in accepted["candidates"]:
        if item["id"] == "L-aaaa03":
            item["fixed_defect"] = {"key": "QAT-9"}
    write_json(agent_run / "automation-candidates.json", accepted)
    out = agent.order(agent_run, ["L-aaaa03"], "android", deployed, fix_commit="1a2b3c4d")
    text = (agent_run / out["order"]).read_text()
    assert "Execution notes (Planner" in text and "Deny has no id" in text
    assert "data partition is 8 GB" in text and "iOS 27" not in text
    assert "'# qa-fixed-defect: QAT-9 fix=1a2b3c4d'" in text and "automation restart" in text and "image prep" in text
    assert "clearState: true" in text and agent.check_order(text) == []


def test_message_files_are_not_orders_and_the_agent_may_restart(deployed, tmp_path):
    later = dict((p.pattern, v) for p, v in validate_written.LATER)
    pattern = next(p for p in validate_written.LATER if p[1] == "scripts/validate_orders.py")[0]
    assert pattern.search("/runs/x/orders/exec-auto-android-b3.md") and pattern.search("/runs/x/orders/exec-android-b12.md")
    assert not pattern.search("/runs/x/orders/exec-auto-msg-1.md") and not pattern.search("/runs/x/orders/exec-android-msg-2.md")
    assert later
    decision = guards.check_automation("Bash", {"command": "python3 qa.py automation restart runs/x --platform android"},
                                       deployed, str(deployed), "pane:exec-auto")
    assert decision is None
    refused = guards.check_automation("Bash", {"command": "python3 qa.py automation target runs/x --platform android"},
                                      deployed, str(deployed), "pane:exec-auto")
    assert refused is not None



def test_a_software_rendering_emulator_gets_a_warning(agent_run, deployed):
    log = deployed / ".cache/emulator.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("INFO | GPU Renderer=[Apple M3 Pro]\n")
    offset = agent._log_offset(deployed)
    assert agent.render_warning(deployed, offset) is None
    machine = RestartMachine()
    machine.emulator_running = False

    def popen(argv, **kwargs):
        with log.open("a") as handle:
            handle.write("INFO | GPU Renderer=[ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (LLVM 10.0.0)))]\n")
        machine.emulator_running = True
    record = agent.target(agent_run, "android", deployed, commit="c" * 40, runner=machine, popen=popen)
    assert "-gpu host" in record["warnings"][0]


FLOW_AAA = ("# qa-case: L-aaaa03\nappId: x\n---\n# Arrange\n- launchApp\n- runFlow: ../../subflows/open.yaml\n"
            "- extendedWaitUntil:\n    visible:\n      id: list\n# Act\n- tapOn:\n    id: save\n# Assert\n"
            "- assertVisible:\n    id: saved\n- assertNotVisible:\n    id: error\n")


def _commands(debug, failing_seq):
    """Maestro's commands.json for FLOW_AAA: pseudo commands, launchApp, a subflow (2 inner commands), the wait, the
    tap and the two final assertions; `failing_seq` failed."""
    names = [("defineVariablesCommand", 0), ("applyConfigurationCommand", 0), ("launchAppCommand", 0), ("runFlowCommand", 0),
             ("tapOnElement", 1), ("assertConditionCommand", 1), ("assertConditionCommand", 0), ("tapOnElement", 0),
             ("assertConditionCommand", 0), ("assertConditionCommand", 0)]
    items = [{"command": {name: {}}, "metadata": {"status": "FAILED" if seq == failing_seq else "COMPLETED", "depth": depth,
                                                  "sequenceNumber": seq, "error": {"message": "Assertion is false"}
                                                  if seq == failing_seq else None}}
             for seq, (name, depth) in enumerate(names)]
    folder = debug / "flow"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "commands.json").write_text(json.dumps(items))


def test_only_a_failure_in_the_assert_section_is_a_failure_of_the_final_assertion(tmp_path):
    assert maestro_run.assert_section_start(FLOW_AAA) == 4
    assert maestro_run.assert_section_start("appId: x\n---\n- launchApp\n- assertVisible: x\n") is None
    for seq, final in ((6, False), (5, False), (8, True), (9, True)):
        debug = tmp_path / f"d{seq}"
        _commands(debug, seq)
        point = maestro_run.failure_point(debug, flow_text=FLOW_AAA)
        assert point["in_assertion"] and point["in_final_assertion"] is final, seq
        assert point["section"] == ("assert" if final else "before the assert section")
    plain = maestro_run.failure_point(tmp_path / "d8")
    assert plain["in_assertion"] and "in_final_assertion" not in plain


def test_probe_and_proof_ignore_an_assertion_of_the_way_there(agent_run, deployed, monkeypatch):
    from test_proxyman_rules import FakeProxyman
    agent.target(agent_run, "ios", deployed, commit="c" * 40, runner=Machine())
    write_flow(deployed)
    automation_index.build(deployed)
    state.add_consent(agent_run, "proxyman-rule", "mutation probe of L-aaaa03", "Tester", root=deployed)
    arrange = {"command": "assertConditionCommand", "message": "Assertion is false", "in_assertion": True,
               "in_final_assertion": False, "section": "before the assert section"}
    monkeypatch.setattr(agent, "run_flow", lambda *a, **k: {"passed": False, "junit": "j.xml", "failure": dict(arrange),
                                                           "started": "2026-12-04T10:00:00Z", "ended": "2026-12-04T10:01:00Z"})
    hit = [{"id": "1", "method": "GET", "host": "api.example.com", "path": "/v1/settings", "statusCode": 500,
            "tools": [{"ruleName": f"qa-{agent_run.name}-mut-l-aaaa03-ios", "toolName": "Map Local"}]}]
    out = probe.probe(agent_run, "L-aaaa03", "ios", deployed, mcp_factory=FakeProxyman(flows=hit))
    assert out["verdict"] == "failed_elsewhere" and "'# Assert' section" in out["detail"]
    monkeypatch.setattr(agent, "_install", lambda root, run_dir, platform, commit, runner: None)
    from scripts import build_sim
    monkeypatch.setattr(build_sim, "app_repo", lambda root: deployed)
    monkeypatch.setattr(build_sim, "_git", lambda runner, repo, *args, check=True: "e" * 40 if args[-1].endswith("^") else "f" * 40)
    runs = iter([{"passed": False, "junit": "b.xml", "failure": dict(arrange)}, {"passed": True, "junit": "a.xml"}])
    monkeypatch.setattr(agent, "run_flow", lambda *a, **k: next(runs))
    proof = agent.defect_check(agent_run, "L-aaaa03", "ios", "f" * 40, deployed)
    assert proof["verdict"] == "not_proven" and "does not reach its final assertion" in proof["detail"]


def test_gate_17_needs_the_assert_section(exec_run, deployed):
    from scripts import automation_lint
    from test_automation_lint import _gate_setup
    entry = _gate_setup(exec_run, deployed)
    flow = deployed / entry["path"]
    flow.write_text(flow.read_text().replace("# Assert", "# Then"))
    automation_index.build(deployed)
    result = automation_lint.gate(exec_run, "L-aaaa05", deployed, runner=lambda argv, **k: done("OK"), guard_diff="")
    check = next(c for c in result["checks"] if c["check"] == "assert section")
    assert not check["ok"] and "'# Assert'" in check["detail"]


def test_an_old_commit_without_the_env_template_takes_the_working_copy_one(tmp_path):
    from scripts import build_sim
    repo, tree = tmp_path / "repo", tmp_path / "tree"
    repo.mkdir()
    tree.mkdir()
    (repo / ".env.example").write_text("API_URL=placeholder\n")
    records, secrets = build_sim._env_files({"env_files": [{"path": ".env.staging", "template": ".env.example"}]}, repo, tree,
                                            runner=lambda argv, **k: done("", 1))
    assert (tree / ".env.staging").read_text() == "API_URL=placeholder\n" and secrets == []
    assert "working copy" in records[0]["source"]


def test_the_fix_parent_installs_over_a_newer_build(agent_run, deployed):
    from scripts import android
    agent.target(agent_run, "android", deployed, commit="c" * 40, runner=Machine(), popen=lambda *a, **k: None)
    calls = []

    def adb(argv, **kwargs):
        argv = [str(a) for a in argv]
        calls.append(argv)
        if "install" in argv and "-d" in argv:
            return done("", 1, "Failure [INSTALL_FAILED_VERSION_DOWNGRADE]")
        return done("Success")
    agent._install(deployed, agent_run, "android", "e" * 40, adb)
    tail = [c[c.index("emulator-5554") + 1:] for c in calls if c[0] == "adb"]
    assert tail[0][:3] == ["install", "-r", "-d"] and tail[1][0] == "uninstall" and tail[2][0] == "install"
    assert android  # imported for the Adb wrapper the install uses


def test_the_order_names_the_result_inside_the_run_folder(agent_run, deployed):
    agent.target(agent_run, "android", deployed, commit="c" * 40, runner=Machine(), popen=lambda *a, **k: None)
    out = agent.order(agent_run, ["L-aaaa03"], "android", deployed)
    text = (agent_run / out["order"]).read_text()
    run_ref = agent_run.relative_to(deployed).as_posix()
    assert f"`{run_ref}/{out['result']}`" in text


def test_wait_any_reports_a_pane_that_finished_with_a_message_outside_its_batch(ordered, deployed):
    from exec_fakes import FakeHerdr, herdr_client
    from scripts import herdr_ctl
    fake = FakeHerdr()
    h = herdr_client(fake)
    h.socket_path = lambda: None
    herdr_ctl.start(ordered, "exec-android", deployed, h)
    herdr_ctl.pane_cache(deployed, "exec-android").unlink(missing_ok=True)  # no batch of its own is running
    pane = read_json(ordered / "run.json")["panes"][-1]
    state.update_pane(ordered, "exec-android", {"messages": [{"file": "orders/exec-android-msg-1.md", "sent_at": "x",
                                                              "status_before": "idle", "status_after": "working"}]},
                      deployed, pane["pane_id"])
    fake.agents["exec-android"]["status"] = "idle"
    event = herdr_ctl.wait_any(ordered, 1000, deployed, h, poll=0.01)
    assert event == {"event": "message_done", "role": "exec-android", "status": "idle", "file": "orders/exec-android-msg-1.md"}
    assert read_json(ordered / "run.json")["panes"][-1]["messages"][-1]["settled_at"]
    assert herdr_ctl.wait_any(ordered, 50, deployed, h, poll=0.01)["event"] == "timeout"  # reported once


def test_the_target_finds_the_commit_again_after_a_release(agent_run, deployed):
    (agent_run / "build-provenance.json").unlink(missing_ok=True)
    with pytest.raises(HarnessError, match="commit under test is unknown"):
        agent._commit(agent_run, "android", None)
    write_json(agent_run / "app-code.json", {"commit": "a" * 40})
    assert agent._commit(agent_run, "android", None) == "a" * 40
    agent.target(agent_run, "android", deployed, commit="d" * 40, runner=Machine(), popen=lambda *a, **k: None)
    agent.release(agent_run, deployed, runner=Machine())
    assert agent._commit(agent_run, "android", None) == "d" * 40


def test_apk_builds_leave_no_gradle_daemon_and_pass_the_env(tmp_path, monkeypatch):
    from scripts import build_apk, build_sim
    env = build_apk.build_env({"GRADLE_OPTS": "-Xmx2g", "PATH": "/bin"})
    assert env["GRADLE_OPTS"] == "-Xmx2g -Dorg.gradle.daemon=false -Dkotlin.compiler.execution.strategy=in-process"
    assert build_apk.build_env({})["GRADLE_OPTS"].startswith("-Dorg.gradle.daemon=false")
    seen = {}

    def runner(argv, **kwargs):
        seen.update(kwargs)
        return done("built")
    build_sim._run_logged(runner, ["flutter", "build", "apk"], tmp_path, tmp_path / "build.log", 10, env)
    assert seen["env"]["GRADLE_OPTS"].endswith("in-process") and seen["cwd"] == str(tmp_path)


def test_a_nearly_full_swap_warns_at_the_target(agent_run, deployed):
    full = lambda argv, **k: done("total = 24576.00M  used = 23650.00M  free = 926.00M  (encrypted)")
    assert "23.1 of 24.0 GB" in agent.host_memory_warning(full)
    assert agent.host_memory_warning(lambda argv, **k: done("total = 24576.00M  used = 2048.00M  free = 22528.00M")) is None
    assert agent.host_memory_warning(lambda argv, **k: done("")) is None

    class Swapping(Machine):
        def __call__(self, argv, **kwargs):
            if argv[:2] == ["sysctl", "-n"]:
                return full(argv)
            return super().__call__(argv, **kwargs)
    record = agent.target(agent_run, "android", deployed, commit="c" * 40, runner=Swapping(), popen=lambda *a, **k: None)
    assert any("swap" in w for w in record["warnings"])


def test_an_emulator_needs_no_developer_options():
    from exec_fakes import FakeDevice
    from scripts import devices
    phone = FakeDevice()
    phone.settings["development_settings_enabled"] = "0"

    def emulator(argv, **kwargs):
        argv = [str(a).replace("emulator-5554", "SERIAL123") for a in argv]
        out = phone(argv, **kwargs)
        if argv[:2] == ["adb", "devices"]:
            out = done((out.stdout or "").replace("SERIAL123", "emulator-5554"))
        return out
    result = devices.health("android", "emulator-5554", {}, emulator, repair=False)
    check = next(c for c in result["checks"] if c["name"] == "developer mode")
    assert check["status"] == "ok" and "emulator" in check["detail"]

def test_the_automation_agent_may_write_a_mocked_body_of_its_run(deployed):
    """First project, 2026-12-05: a narrowed mutation rule needs a body in payloads/mocked/ of the run; the guard
    refused the automation agent's write and the superagent had to write the body."""
    body = {"file_path": str(deployed / "runs/task-QAT-1/r1/payloads/mocked/filtered.json"), "content": "{}"}
    assert guards.check_automation("Write", body, deployed, str(deployed), "pane:exec-auto") is None
    other = {"file_path": str(deployed / "runs/task-QAT-1/r1/plan.json"), "content": "{}"}
    assert guards.check_automation("Write", other, deployed, str(deployed), "pane:exec-auto") is not None
    outside_runs = {"file_path": str(deployed / "docs/payloads/mocked/filtered.json"), "content": "{}"}
    assert guards.check_automation("Write", outside_runs, deployed, str(deployed), "pane:exec-auto") is not None


def test_only_the_automation_agent_writes_flows(deployed):
    """The mocked-body change of 2026-12-05 nested the executors' rule inside the automation agent's branch: the agent
    was refused its own flows and the executors were allowed to write them (rule 31)."""
    flow = {"file_path": str(deployed / "automation/maestro/flows/search/no_results.yaml"), "content": "appId: x\n"}
    assert guards.check_automation("Write", flow, deployed, str(deployed), "pane:exec-auto") is None
    for executor in ("pane:exec-android", "pane:exec-ios"):
        assert guards.check_automation("Write", flow, deployed, str(deployed), executor) is not None
    review = {"file_path": str(deployed / "runs/task-QAT-1/r1/automation-review.md"), "content": "ok"}
    assert guards.check_automation("Write", review, deployed, str(deployed), "subagent:automation-reviewer") is None
    assert guards.check_automation("Write", flow, deployed, str(deployed), "subagent:automation-reviewer") is not None


def test_a_design_review_proposal_is_checked_against_its_own_schema(deployed):
    """Build step 7 demo: the post-write hook checked proposals/design-review-1.json against the generic proposal
    envelope and refused a valid file."""
    ROOT = deployed
    run = deployed / "runs" / "task-QAT-1" / "r1"
    good = run / "proposals" / "design-review-1.json"
    good.parent.mkdir(parents=True)
    good.write_text(json.dumps({"schema_version": 1, "order": "orders/figma-compare-1.md", "screens": [
        {"pair": "L-de5100__checkout__empty__ios", "verdict": "matches", "differences": []}]}))
    generic = run / "proposals" / "plan-1.json"
    generic.write_text(good.read_text())
    assert validate_written.validate(generic, ROOT)  # the generic envelope refuses it, as the hook did
    assert validate_written.validate(good, ROOT) == []
    good.write_text(json.dumps({"schema_version": 1, "order": "orders/figma-compare-1.md", "screens": [],
                                "kind": "plan"}))
    assert any("design-review-1.json" in p for p in validate_written.validate(good, ROOT))
