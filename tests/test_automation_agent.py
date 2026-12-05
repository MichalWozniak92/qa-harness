"""Build step 6: the automation agent's target, orders, runs, merge, review, fixed-defect proof (automation_agent.py),
the mutation probe (mutation_probe.py), the APK build (build_apk.py), guards and drive stops for exec-auto."""
import json
import subprocess
from pathlib import Path

import pytest

from conftest import set_profile, write_json
from test_proxyman_rules import FakeProxyman
from scripts import (automation_agent as agent, automation_candidates as cand, automation_index, build_apk, build_sim,
                     guards, mutation_probe as probe, state)
from scripts.common import HarnessError

SIM_LIST = {"devices": {"com.apple.CoreSimulator.SimRuntime.iOS-27-0": [
    {"udid": "SIM-EXEC", "name": "iPhone 17", "state": "Booted", "isAvailable": True},
    {"udid": "SIM-AUTO", "name": "iPhone 16", "state": "Shutdown", "isAvailable": True}]}}


def done(stdout="", code=0, stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


class Machine:
    """simctl, adb, emulator, maestro, git and build commands of the automation agent's world."""

    def __init__(self, maestro=None, emulator_running=True):
        self.calls, self.maestro = [], maestro or (lambda argv: True)
        self.emulator_running = emulator_running

    def __call__(self, argv, **kwargs):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        if argv[:3] == ["xcrun", "simctl", "list"]:
            return done(json.dumps(SIM_LIST))
        if argv[:2] == ["xcrun", "simctl"]:
            return done("")
        if argv[0] == "adb":
            if argv[1:2] == ["devices"] or "devices" in argv[1:3]:
                return done("List of devices attached\nemulator-5554\tdevice\n" if self.emulator_running else "List of devices attached\n")
            if "emu" in argv and "avd" in argv:
                return done("Pixel_8\nOK\n")
            if "getprop" in argv:
                return done("1\n")
            if "dumpsys" in argv:
                return done("versionName=1.0.2\nversionCode=23 minSdk=24\n")
            return done("")
        if argv[0] == "maestro":
            if "hierarchy" in argv:
                return done("WARNING\n" + json.dumps({"attributes": {"resource-id": "nav_profile", "text": "Account"},
                                                      "children": [{"attributes": {"accessibilityText": "Settings"}}]}))
            out = Path(argv[argv.index("--output") + 1])
            out.parent.mkdir(parents=True, exist_ok=True)
            passed = self.maestro(argv)
            out.write_text(f'<testsuites><testsuite tests="1" failures="{0 if passed else 1}" errors="0"><testcase name="f">'
                           + ("" if passed else '<failure message="Assertion is false: &quot;Total&quot; is visible"/>')
                           + "</testcase></testsuite></testsuites>")
            return done("ok", 0 if passed else 1)
        if argv[0] == "git":
            if "rev-parse" in argv:
                ref = argv[-1].split("^")[0]
                return done(("b" * 40 if ref.endswith("^") or argv[-1].endswith("^") else (ref + "0" * 40)[:40]) + "\n")
            return done("")
        return done("")


@pytest.fixture
def agent_run(exec_run, deployed, monkeypatch):
    set_profile(deployed, automation={"targets": {"ios": {"simulator": "iPhone 16"}, "android": {"avd": "Pixel_8"}},
                                      "proxy_on_subflow": "subflows/proxy_on.yaml"},
                platforms={"ios": {"app_ids": {"staging": "com.example.app"}},
                           "android": {"app_ids": {"staging": "com.example.app"}}})
    monkeypatch.setattr(build_sim, "build", lambda root, run_dir=None, commit=None, runner=None, rebuild=False: {
        "commit": (commit or "c" * 40), "scheme": "app", "app": "App.app", "version": "1.0.2", "build_number": "23"})
    monkeypatch.setattr(build_apk, "build", lambda root, run_dir=None, commit=None, runner=None, rebuild=False: {
        "commit": (commit or "c" * 40), "apk": "app.apk"})
    plan = state.load(exec_run, "plan.json", deployed)
    plan["cases"][2]["automation_candidate"] = True
    state.save(exec_run, "plan.json", plan, deployed)
    cand.refresh(exec_run, deployed)
    cand.decide(exec_run, "L-aaaa03", "accepted", "Tester")
    return exec_run


def write_flow(root, text=None):
    path = root / "automation/maestro/flows/settings/promotions.yaml"
    path.write_text(text or ("# qa-case: L-aaaa03\n# qa-automation: full\n# qa-platforms: android, ios\n"
                             "# qa-mutation: status 500 GET https://api.example.com/v1/settings*\nappId: ${APP_ID}\n"
                             "tags:\n  - regression\n---\n- launchApp\n- runFlow: ../../subflows/open_settings.yaml\n"
                             "- assertVisible:\n    id: promotions\n"))
    (root / "automation/maestro/subflows/proxy_on.yaml").write_text("appId: ${APP_ID}\n---\n- tapOn:\n    id: debug\n"
                                                                     "- assertVisible:\n    id: proxy\n")
    return path


def test_target_order_validate_merge_and_release(agent_run, deployed):
    machine = Machine()
    record = agent.target(agent_run, "ios", deployed, commit="c" * 40, runner=machine)
    assert record["udid"] == "SIM-AUTO" and record["booted_by_run"] and record["build"]["commit"] == "c" * 40
    assert any(c[:2] == ["xcrun", "simctl"] and "SIM-AUTO" in c and "boot" in c[2] for c in machine.calls)
    android = agent.target(agent_run, "android", deployed, commit="c" * 40, runner=machine, popen=lambda *a, **k: None)
    assert android["udid"] == "emulator-5554" and not android["booted_by_run"] and android["build"]["version"] == "1.0.2"
    with pytest.raises(HarnessError, match="Not accepted"):
        agent.order(agent_run, ["L-aaaa01"], "ios", deployed)
    out = agent.order(agent_run, ["L-aaaa03"], "ios", deployed)
    text = (agent_run / out["order"]).read_text()
    assert "## Cases" in text and "Expected result (the only source of assertions" in text and agent.check_order(text) == []
    batch = next(b for b in state.load(agent_run, "run.json", deployed)["batches"] if b["executor"] == "exec-auto")
    assert batch["status"] == "ordered" and batch["result"] == out["result"]
    from scripts import exec_queue
    assert exec_queue.next_batch(state.load(agent_run, "run.json", deployed)) is None or \
        exec_queue.next_batch(state.load(agent_run, "run.json", deployed))["executor"] != "exec-auto"
    write_flow(deployed)
    result = agent.validate(agent_run, "L-aaaa03", "ios", deployed, runner=machine)
    assert result["passed"] and result["consecutive_green"] == 3
    flaky = Machine(maestro=lambda argv: len([c for c in flaky.calls if c[0] == "maestro"]) != 2)
    assert agent.validate(agent_run, "L-aaaa03", "ios", deployed, runner=flaky)["consecutive_green"] == 1
    write_json(agent_run / out["result"], {"schema_version": 1, "run_id": agent_run.name, "batch": batch["id"],
                                          "executor": "exec-auto", "platform": "ios", "carry_over": [],
                                          "cases": [{"id": "L-aaaa03", "status": "implemented",
                                                     "flow": "automation/maestro/flows/settings/promotions.yaml"}]})
    merged = agent.merge(agent_run, out["result"], deployed)
    assert merged["implemented"] == ["L-aaaa03"] and merged["ledger_rows"] == 5  # 3 green, then 1 green and 1 red
    assert cand.accepted(agent_run)[0]["flow"].endswith("promotions.yaml")
    hier = agent.hierarchy(agent_run, "ios", deployed, runner=machine)
    assert hier["with_id"] == 1 and hier["elements"] == 2
    assert agent.open_targets(agent_run)[0].startswith("automation simulator iPhone 16")
    released = agent.release(agent_run, deployed, runner=machine)
    assert released[0].endswith("shut down") and "left running" in released[1] and agent.open_targets(agent_run) == []
    with pytest.raises(HarnessError, match="not a result file"):
        agent.merge(agent_run, "results/none.json", deployed)


def test_review_order_and_fixed_defect_proof(agent_run, deployed, monkeypatch):
    machine = Machine()
    agent.target(agent_run, "android", deployed, commit="c" * 40, runner=machine, popen=lambda *a, **k: None)
    write_flow(deployed)
    automation_index.build(deployed)
    monkeypatch.setattr(agent, "_git", lambda root, *args: subprocess.CompletedProcess(args, 0, "", ""))
    review = agent.review_order(agent_run, ["L-aaaa03"], deployed)
    order = (agent_run / review["order"]).read_text()
    assert "automation-diff.patch" in order and "Verdict: approve" in order and review["lint_errors"] >= 0
    builds = []
    monkeypatch.setattr(agent, "_install", lambda root, run_dir, platform, commit, runner: builds.append(commit))
    monkeypatch.setattr(build_sim, "app_repo", lambda root: deployed)
    monkeypatch.setattr(build_sim, "_git", lambda runner, repo, *args, check=True: "e" * 40 if args[-1].endswith("^") else "f" * 40)
    calls = {"n": 0}

    def before_fails(argv):
        calls["n"] += 1
        return calls["n"] > 1
    proof = agent.defect_check(agent_run, "L-aaaa03", "android", "f" * 40, deployed, runner=Machine(maestro=before_fails))
    assert proof["verdict"] == "proven" and builds[-1] == "c" * 40  # the build under test goes back
    assert agent.defect_check(agent_run, "L-aaaa03", "android", "f" * 40, deployed, runner=machine)["verdict"] == "not_proven"
    unbuildable = agent.defect_check(agent_run, "L-aaaa03", "android", root=deployed, unbuildable="backend-only fix")
    assert unbuildable["verdict"] == "unbuildable"
    with pytest.raises(HarnessError, match="fix-commit"):
        agent.defect_check(agent_run, "L-aaaa03", "android", None, deployed, runner=machine)


def test_emulator_boot_and_missing_targets(agent_run, deployed):
    machine = Machine(emulator_running=False)
    started = []

    def popen(argv, **kwargs):
        started.append(argv)
        machine.emulator_running = True
    serial = agent._boot_emulator("Pixel_8", deployed, machine, popen, clock=iter(range(100)).__next__, sleep=lambda s: None)
    assert serial == "emulator-5554" and started[0][1:3] == ["-avd", "Pixel_8"]
    set_profile(deployed, automation={"targets": {"android": {"avd": None}}})
    with pytest.raises(HarnessError, match="avd is not set"):
        agent.target(agent_run, "android", deployed, install=False, runner=machine)
    with pytest.raises(HarnessError, match="ios .simulator. or android"):
        agent.target(agent_run, "web", deployed, install=False, runner=machine)
    with pytest.raises(HarnessError, match="No automation target"):
        agent.load_target(agent_run, "web")
    with pytest.raises(HarnessError, match="not a flow file"):
        agent._flow_path(deployed, "scripts/qa.py")


def test_mutation_probe_verdicts(agent_run, deployed):
    agent.target(agent_run, "ios", deployed, commit="c" * 40, runner=Machine())
    write_flow(deployed)
    automation_index.build(deployed)
    state.add_consent(agent_run, "proxyman-rule", "mutation probe of L-aaaa03", "Tester", root=deployed)
    hit = [{"id": "1", "method": "GET", "host": "api.example.com", "path": "/v1/settings", "statusCode": 500,
            "tools": [{"ruleName": f"qa-{agent_run.name}-mut-l-aaaa03-ios", "toolName": "Map Local"}]}]
    killed = probe.probe(agent_run, "L-aaaa03", "ios", deployed, runner=Machine(maestro=lambda argv: False),
                         mcp_factory=FakeProxyman(flows=hit))
    assert killed["verdict"] == "killed_in_assertion" and killed["flows_hit"] == 1 and killed["inserted_proxy_steps"] >= 1
    copied = (agent_run / "automation-probes/L-aaaa03-ios/maestro/flows/settings/promotions.yaml").read_text()
    assert "- launchApp\n- runFlow: ../../subflows/proxy_on.yaml" in copied
    survived = probe.probe(agent_run, "L-aaaa03", "ios", deployed, runner=Machine(), mcp_factory=FakeProxyman(flows=hit))
    assert survived["verdict"] == "survived"
    none_hit = probe.probe(agent_run, "L-aaaa03", "ios", deployed, runner=Machine(maestro=lambda argv: False),
                           mcp_factory=FakeProxyman(flows=[]))
    assert none_hit["verdict"] == "inconclusive"
    write_flow(deployed, "# qa-case: L-aaaa03\n# qa-automation: full\n# qa-mutation-none: static labels\nappId: x\n"
                         "tags: [regression]\n---\n- launchApp\n- assertVisible:\n    id: x\n")
    automation_index.build(deployed)
    assert probe.probe(agent_run, "L-aaaa03", "ios", deployed)["verdict"] == "not_applicable"
    assert probe.insert_after_launch("- tapOn: x\n", "p.yaml")[1] == 0
    text, count = probe.insert_after_launch("appId: x\n---\n- launchApp:\n    clearState: true\n- tapOn: y\n", "p.yaml")
    assert count == 1 and text.splitlines()[4] == "- runFlow: p.yaml"


def test_build_apk_builds_once_per_commit(deployed, monkeypatch, tmp_path):
    set_profile(deployed, platforms={"android": {"emulator_build": {"build_command": ["make", "apk"],
                                                                    "apk_glob": "build/*.apk", "prepare": [["make", "deps"]]}}})
    repo = tmp_path / "app"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setattr(build_sim, "app_repo", lambda root: repo)
    monkeypatch.setattr(build_sim, "_git", lambda runner, repo, *args, check=True: "d" * 40)

    def make(argv, **kwargs):
        if argv[:2] == ["make", "apk"]:
            out = deployed / ".cache/worktrees" / ("d" * 40) / "build"
            out.mkdir(parents=True, exist_ok=True)
            (out / "app-debug.apk").write_bytes(b"apk")
        return done("")
    monkeypatch.setattr(build_sim, "_run_logged", lambda runner, argv, cwd, log, timeout, env=None: make(argv))
    result = build_apk.build(deployed, commit="HEAD", runner=make)
    assert result["apk"] == "app-debug.apk" and not result["reused"] and build_apk.apk_path(deployed, result).is_file()
    assert build_apk.build(deployed, commit="HEAD", runner=make)["reused"]
    assert "android build" in build_apk.summary(result)
    set_profile(deployed, platforms={"android": {"emulator_build": {"build_command": ["make", "apk", "--release"],
                                                                    "apk_glob": "build/*.apk"}}})
    monkeypatch.setattr(build_sim, "_run_logged", lambda runner, argv, cwd, log, timeout, env=None: make(argv[:2]))
    again = build_apk.build(deployed, commit="HEAD", runner=make)
    assert not again["reused"] and again["command"][-1] == "--release"  # another build command: built again
    with pytest.raises(HarnessError, match="Android build under test"):
        build_apk.commit_under_test(tmp_path, None)
    set_profile(deployed, platforms={"android": {"emulator_build": {"apk_glob": "x"}}})
    with pytest.raises(HarnessError, match="build_command"):
        build_apk.build(deployed, commit="HEAD")


def test_guard_keeps_the_automation_agent_on_its_own_files_and_target(deployed, tmp_path):
    def decide(tool, tool_input, role):
        env = {"QA_ROLE": role} if role.startswith("exec") else {}
        payload = {"tool_name": tool, "tool_input": tool_input, "cwd": str(deployed)}
        if role == "automation-reviewer":
            payload["agent_type"] = role
        return guards.pre_tool_use(payload, deployed, env)
    flow = str(deployed / "automation/maestro/flows/x.yaml")
    assert decide("Write", {"file_path": flow, "content": "x"}, "exec-auto") is None
    assert decide("Write", {"file_path": str(deployed / "testcases/a.test.md"), "content": "x"}, "exec-auto").kind == "deny"
    assert decide("Write", {"file_path": flow, "content": "x"}, "exec-android").kind == "deny"
    assert decide("Bash", {"command": "agent-device snapshot -i"}, "exec-auto").kind == "deny"
    assert decide("Bash", {"command": "python3 qa.py automation validate runs/x --case L-aaaa03 --platform ios"}, "exec-auto") is None
    assert decide("Bash", {"command": "python3 qa.py automation probe runs/x --case L-aaaa03 --platform ios"}, "exec-auto").kind == "deny"
    assert decide("Bash", {"command": "python3 qa.py automation gate runs/x --case L-aaaa03"}, "exec-ios").kind == "deny"
    assert decide("Bash", {"command": "python3 qa.py suite nightly --platform ios --device X"}, "exec-ios").kind == "deny"
    review = str(deployed / "runs/task-QAT-1/r/automation-review.md")
    assert decide("Write", {"file_path": review, "content": "x"}, "automation-reviewer") is None
    assert decide("Write", {"file_path": flow, "content": "x"}, "automation-reviewer").kind == "deny"


def test_a_flow_written_in_this_run_waits_for_review_before_orders_use_it(agent_run, deployed):
    from exec_fakes import FakeDevice
    from scripts import devices, exec_queue
    write_flow(deployed)
    automation_index.build(deployed)
    assert automation_index.lookup(deployed, "L-aaaa03")["status"] == "full"
    devices.reserve(agent_run, "android", None, deployed, FakeDevice())
    exec_queue.build_queue(agent_run, deployed)
    batch = next(b for b in state.load(agent_run, "run.json", deployed)["batches"] if "L-aaaa03" in b["cases"])
    order = exec_queue.write_order(agent_run, batch["id"], deployed)  # no plan-versus-index refusal
    assert next(c for c in order["cases"] if c["id"] == "L-aaaa03")["run_as"] == "agent"


def test_the_drive_dispatches_executor_groups_while_the_automation_agent_works(agent_run, deployed, monkeypatch):
    from scripts import exec_drive, exec_queue, herdr_ctl, usage_report
    run = state.load(agent_run, "run.json", deployed)
    state.set_batches(agent_run, run.get("batches", []) + [{"id": "android-b9", "platform": "android", "number": 9,
                                                            "executor": "exec-auto", "cases": ["L-aaaa03"], "status": "running",
                                                            "order": "orders/x.md", "result": "results/exec-auto-android-b9.json"}],
                      deployed)
    dispatched = []
    monkeypatch.setattr(usage_report, "budget_check", lambda run_dir, root: ({}, []))
    monkeypatch.setattr(exec_queue, "next_group", lambda run: [] if dispatched else [{"id": "android-b1", "executor": "exec-android",
                                                                                      "platform": "android"}])
    monkeypatch.setattr(exec_drive, "_dispatch", lambda *a, **k: dispatched.append(a[3]) and None)
    events = iter([{"event": "timeout"}, {"event": "done", "role": "exec-auto", "result": "results/exec-auto-android-b9.json"}])
    monkeypatch.setattr(herdr_ctl, "wait_any", lambda *a, **k: next(events))
    outcome = exec_drive.drive(agent_run, deployed, herdr=object(), minutes=5, passive=lambda *a: None)
    assert dispatched and outcome["stop"] == "automation_result"


def test_review_order_names_the_testers_approval_of_flagged_assertions(agent_run, deployed, monkeypatch):
    """First project, 2026-12-05: the guard file showed needs_decision for an assertion change the tester had approved;
    the reviewer got the guard but not automation-approvals.json."""
    from scripts import automation_lint
    write_flow(deployed)
    automation_index.build(deployed)
    monkeypatch.setattr(agent, "_git", lambda root, *args: subprocess.CompletedProcess(args, 0, "", ""))
    automation_lint.approve_assertions(agent_run, "L-aaaa03", "Tester")
    review = agent.review_order(agent_run, ["L-aaaa03"], deployed)
    assert "automation-approvals.json" in review["inputs"]
    assert "decided by the tester" in (agent_run / review["order"]).read_text()
