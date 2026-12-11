"""Run a Maestro flow for one case on the reserved device, without a model (rule 30, brief section 8).

`full`: the whole flow; PASS needs a green JUnit report from this build in this run (rule 12).
`partial`: only the prefix; the executor checks the continuation state from the accessibility tree and continues.
Maestro and agent-device never drive the device at the same time: the agent-device session is closed first
(brief section 8). Outputs: junit/<case>-<run>-<label>.xml and artifacts/<case>/maestro-<label>/ (debug output).

A failed automation runs again at once (brief section 9): a PASS on the re-run is flaky, not evidence (rule 50), so the
result says `flaky: true` and the executor runs the case as the agent. A run in which Maestro lost the device
(`INFRASTRUCTURE`: the emulator dropped off adb, the driver died, a hang) is no result: `infrastructure: true`, no runner
row, never flaky and never an assertion failure. Every run appends a runner row to the run's
`automation-runs.jsonl`; `qa.py state merge` moves them into the ledger, where the flaky rate and the quarantine come
from. `failure_point` reads Maestro's commands.json for the command that failed (assertion or elsewhere), which the
mutation probe and the fixed-defect check use (gate 17, rule 57).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from scripts import automation_index, devices
from scripts.common import ROOT, HarnessError, iso, parse_iso, write_json_atomic

MAESTRO = "maestro"
ASSERT_COMMANDS = {"assertConditionCommand", "assertCommand", "assertWithAICommand", "assertNoDefectsWithAICommand"}
ASSERT_MESSAGE = re.compile(r"assertion is false|assert(ion)? (failed|is false)", re.I)
# Maestro lost the device or its driver: no result of the flow (an emulator dropping off adb, a dead driver, a hang).
INFRASTRUCTURE = re.compile(r"DeviceServerDiedException|device offline|device '?[\w.:-]+'? not found|no devices/emulators found|"
                            r"Not enough devices connected|Unable to connect to device|maestro timed out after", re.I)
PSEUDO_COMMANDS = {"defineVariablesCommand", "applyConfigurationCommand"}
ASSERT_MARK = re.compile(r"^\s*#\s*Assert\b")


def assert_section_start(flow_text: str) -> int | None:
    """Index of the first top-level command after the flow's `# Assert` comment (its final assertions), None without one."""
    body = flow_text.split("\n---", 1)[1] if "\n---" in flow_text else flow_text
    count, start = 0, None
    for line in body.splitlines():
        if start is None and ASSERT_MARK.match(line):
            start = count
        elif line.startswith("- "):
            count += 1
    return start if start is not None and start < count else None


INFRASTRUCTURE_NOTE = ("Maestro lost the device (infrastructure, not a result of the flow): no ledger row, not flaky; "
                       "the agent runs the case")


def parse_junit(path: Path) -> dict:
    if not Path(path).is_file():
        return {"tests": 0, "failures": 0, "errors": 0, "message": "no JUnit report"}
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    tests = failures = errors = 0
    messages = []
    for suite in suites:
        tests += int(suite.get("tests", 0))
        failures += int(suite.get("failures", 0))
        errors += int(suite.get("errors", 0))
        for case in suite.iter("testcase"):
            for tag in ("failure", "error"):
                node = case.find(tag)
                if node is not None:
                    messages.append(((node.get("message") or node.text or "").strip())[:300])
    return {"tests": tests, "failures": failures, "errors": errors, "message": "; ".join(m for m in messages if m)}


def failure_point(debug: Path, output: str = "", report: dict | None = None, flow_text: str | None = None) -> dict:
    """Where a failed flow stopped: the FAILED command of Maestro's commands.json (the deepest one, so a failure inside
    a subflow names the subflow's command), else the JUnit or console message. `in_assertion` is true only for an
    assertion command, or a message that says an assertion was false. With the flow's text, `in_final_assertion` says
    whether the failing command (or the top-level command it runs in) is in the flow's `# Assert` section: a wait or an
    assertion of the Arrange part that fails is no failure of the final assertion (mutation probe, rule 57)."""
    failed, top = [], []
    for path in sorted(Path(debug).rglob("commands*.json")) if Path(debug).is_dir() else []:
        try:
            commands = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for item in commands if isinstance(commands, list) else []:
            meta = item.get("metadata") or {}
            if (meta.get("depth") or 0) == 0 and next(iter(item.get("command") or {}), "") not in PSEUDO_COMMANDS:
                top.append(meta.get("sequenceNumber") or 0)
            if meta.get("status") == "FAILED":
                name = next(iter(item.get("command") or {}), "unknown")
                error = meta.get("error") or {}
                failed.append({"command": name, "depth": meta.get("depth", 0), "sequence": meta.get("sequenceNumber"),
                               "message": (error.get("message") if isinstance(error, dict) else str(error))[:300] if error else ""})
    if failed:
        point = max(failed, key=lambda f: (f["depth"] or 0, f["sequence"] or 0))
        point = dict(point, in_assertion=point["command"] in ASSERT_COMMANDS or bool(ASSERT_MESSAGE.search(point["message"] or "")),
                     source="commands.json")
        start = assert_section_start(flow_text) if flow_text else None
        if start is not None:
            ordinal = sum(1 for seq in sorted(set(top)) if seq <= (point["sequence"] or 0)) - 1
            point["in_final_assertion"] = point["in_assertion"] and ordinal >= start
            point["section"] = "assert" if ordinal >= start else "before the assert section"
        return point
    message = (report or {}).get("message") or ""
    if not message:
        lines = [l for l in (output or "").splitlines() if l.strip() and not l.startswith("WARNING")]
        message = lines[-1][:300] if lines else ""
    return {"command": None, "message": message, "in_assertion": bool(ASSERT_MESSAGE.search(message)), "source": "message"}


def maestro_argv(udid: str, flow: Path, junit: Path, debug: Path, env: dict, config: Path | None = None) -> list[str]:
    argv = [MAESTRO, "test", "--udid", udid, "--format", "junit", "--output", str(junit),
            "--debug-output", str(debug), "--flatten-debug-output", "--no-ansi"]
    for key, value in env.items():
        argv += ["-e", f"{key}={value}"]
    if config is not None and Path(config).is_file():
        argv += ["--config", str(config)]
    return argv + [str(flow)]


SECRET_PREFIX = "MAESTRO_QA_ACCOUNT_"  # Maestro reads MAESTRO_ variables of its environment as ${MAESTRO_...}
CASE_LINE = re.compile(r"^#\s*qa-case:\s*(.+)$", re.MULTILINE)


def case_account(run_dir: Path, case_id: str, platform: str) -> str | None:
    """The test account a case runs with: its own in plan.json, else the run's account of the platform."""
    run_dir = Path(run_dir)
    plan = json.loads((run_dir / "plan.json").read_text(encoding="utf-8")) if (run_dir / "plan.json").is_file() else {}
    case = next((c for c in plan.get("cases") or [] if c.get("id") == case_id), {})
    run = json.loads((run_dir / "run.json").read_text(encoding="utf-8")) if (run_dir / "run.json").is_file() else {}
    return case.get("account") or (run.get("accounts") or {}).get(platform)


def flow_account(run_dir: Path, flow: Path, platform: str) -> str | None:
    """The account of the first case a flow declares (`# qa-case:`) that has one in this run."""
    text = Path(flow).read_text(encoding="utf-8") if Path(flow).is_file() else ""
    cases = [c for line in CASE_LINE.findall(text) for c in re.split(r"[,\s]+", line) if c]
    return next((a for a in (case_account(run_dir, c, platform) for c in cases) if a), None)


def account_secrets(root: Path, alias: str | None) -> dict:
    """MAESTRO_QA_ACCOUNT_IDENTIFIER and MAESTRO_QA_ACCOUNT_PASSWORD of the account, when it has a stored password
    (0.7.6): a sign-in flow types ${MAESTRO_QA_ACCOUNT_PASSWORD}; nothing else carries the value."""
    from scripts import secrets_exec
    return secrets_exec.account_env(root, alias, SECRET_PREFIX)[0]


def execute(runner, argv: list[str], junit: Path, debug: Path, timeout: int, flow: Path | None = None,
            secrets_env: dict | None = None, root: Path = ROOT) -> dict:
    """One Maestro run: exit code, JUnit summary and, on failure, where it stopped. A test account's credentials
    (`secrets_env`, account_secrets) reach Maestro only through its environment, never its command line, which other
    processes can list. Maestro prints and stores what a flow typed, so the JUnit report, the debug output and every
    message returned here are masked with the registry's identifiers and passwords first (0.7.6)."""
    from scripts import account_mask
    started = iso()
    extra = {"env": dict(os.environ, **secrets_env)} if secrets_env else {}
    try:
        proc = runner(argv, capture_output=True, text=True, timeout=timeout, **extra)
        code, output = proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except subprocess.TimeoutExpired:
        code, output = -1, f"maestro timed out after {timeout} s"
    accounts = account_mask.load(root)
    known = {a["identifier"] for a in accounts}
    accounts += [{"alias": "account", "identifier": v, "kind": "password"} for k, v in (secrets_env or {}).items()
                 if k.endswith("PASSWORD") and v not in known]
    output = account_mask.mask_text(output, accounts)[0]
    Path(debug).mkdir(parents=True, exist_ok=True)
    (Path(debug) / "maestro-output.txt").write_text(output[-20000:], encoding="utf-8")
    if accounts:
        account_mask.mask_file(junit, accounts)
        account_mask.mask_folder(debug, accounts)
    report = parse_junit(junit)
    passed = code == 0 and report["tests"] > 0 and report["failures"] == 0 and report["errors"] == 0
    out = {"passed": passed, "exit_code": code, "report": report, "started": started, "ended": iso()}
    if not passed:
        text = Path(flow).read_text(encoding="utf-8") if flow is not None and Path(flow).is_file() else None
        failure = failure_point(debug, output, report, text)
        lost = INFRASTRUCTURE.search(f"{failure.get('message') or ''}\n{report.get('message') or ''}\n{output[-6000:]}")
        if lost:  # never an assertion verdict: the probe and the fixed-defect check must not read it as one
            failure.update(in_assertion=False, infrastructure=True, cause=lost.group(0))
        out["failure"] = failure
        out["infrastructure"] = bool(lost)
    return account_mask.mask_json(out, accounts, codes=False)[0] if accounts else out


def seconds_between(start: str, end: str) -> float:
    return max(0.0, (parse_iso(end) - parse_iso(start)).total_seconds())


def log_runner_row(run_dir: Path, row: dict) -> None:
    path = Path(run_dir) / "automation-runs.jsonl"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def run(run_dir: Path, case_id: str, platform: str, prefix: bool = False, root: Path = ROOT, runner=subprocess.run,
        timeout: int = 900) -> dict:
    run_dir = Path(run_dir)
    entry = automation_index.lookup(root, case_id)
    if entry is None:
        raise HarnessError(f"{case_id} has no automation in automation/index.json (status none: the agent executes it)")
    if platform not in entry["platforms"]:
        raise HarnessError(f"{case_id} has no {platform} flow")
    if prefix and entry["status"] != "partial":
        raise HarnessError(f"{case_id} is {entry['status']}; only partial flows run as a prefix")
    if not prefix and entry["status"] != "full":
        raise HarnessError(f"{case_id} is partial: run it with --prefix and continue as the agent")
    session = devices.load_session(run_dir, platform, root)
    udid, target = session["device"]["serial"], "phone"
    if entry.get("clears_state") and platform == "android" and session["device"].get("kind", "physical") == "physical":
        raise HarnessError(f"The flow of {case_id} clears the app data (clearState): emulators and simulators only, never a "
                           "shared phone; run the case as the agent")
    if platform == "ios" and session["device"]["kind"] == "physical":
        sim = session.get("simulator") or {}
        if not (sim.get("build") and sim.get("build_source")):
            raise HarnessError("Maestro does not support physical iPhones and the run's simulator has no harness build of "
                               "the commit under test: python3 qa.py build-sim <run> --install (brief section 8, rule 12)")
        # the simulator runs the harness build of the same commit; its result counts as evidence (rule 12)
        udid, target = sim["udid"], "simulator"
        session = dict(session, build=dict(sim["build"], app_id=session["build"]["app_id"]))
    label = "prefix" if prefix else "full"
    stamp = time.strftime("%H%M%S")
    from scripts import evidence_names, execution_ledger
    # One driver at a time on a device (brief section 8): end the agent-device session first; the executor opens it
    # again after the flow. Closing an unknown session is harmless.
    runner([devices.AGENT_DEVICE, "close", "--session", devices.agent_device_session(session["run_id"], platform, target)],
           capture_output=True, text=True, timeout=60)
    flow = Path(root) / entry["path"]
    config = Path(root) / automation_index.SUITE / "config.yaml"
    build = f"{session['build'].get('version_name')} ({session['build'].get('version_code')})"
    secrets_env = account_secrets(root, case_account(run_dir, case_id, platform))  # sign-in flows (0.7.6)
    attempts = []
    for attempt in (1, 2):  # a failed automation runs again at once; a PASS on the re-run is flaky (rule 50) unless the
        # first run lost the device (infrastructure): then the re-run is the only result
        suffix = f"{label}-{stamp}" + ("" if attempt == 1 else "-rerun")
        junit = run_dir / "junit" / (evidence_names.stem(case_id, session["run_id"], platform, suffix) + ".xml")
        debug = evidence_names.artifacts_dir(run_dir, case_id, platform) / f"maestro-{suffix}"
        junit.parent.mkdir(parents=True, exist_ok=True)
        debug.mkdir(parents=True, exist_ok=True)
        outcome = execute(runner, maestro_argv(udid, flow, junit, debug, {"APP_ID": session["build"]["app_id"]}, config),
                          junit, debug, timeout, secrets_env=secrets_env, root=root)
        attempts.append(dict(outcome, junit=junit.relative_to(run_dir).as_posix(), debug_output=debug.relative_to(run_dir).as_posix()))
        if outcome["passed"]:
            break
    last, first = attempts[-1], attempts[0]
    lost = bool(last.get("infrastructure"))
    flaky = last["passed"] and len(attempts) > 1 and not first.get("infrastructure")
    status = "PASS" if last["passed"] else "FAIL"
    result = {"case_id": case_id, "platform": platform, "mode": label, "status": status, "flaky": flaky,
              "infrastructure": lost,
              "evidence": last["passed"] and not flaky and not entry.get("quarantine"),
              "started": first["started"], "ended": last["ended"], "exit_code": last["exit_code"], "junit": last["junit"],
              "debug_output": last["debug_output"], "flow": entry["path"], "report": last["report"],
              "build": session["build"].get("version_name"), "continuation_step": entry.get("continuation_step"),
              "continuation_state": entry.get("continuation_state"), "target": target, "quarantine": bool(entry.get("quarantine")),
              "attempts": [{k: a.get(k) for k in ("passed", "started", "ended", "junit", "failure") if a.get(k) is not None}
                           for a in attempts]}
    if lost:
        result["note"] = INFRASTRUCTURE_NOTE + f" ({last['failure'].get('cause')}); say so in the result"
    elif flaky:
        result["note"] = ("PASS only on the immediate re-run: flaky, not evidence (rule 50); run the case as the agent and "
                          "say so in the result")
    elif entry.get("quarantine"):
        result["note"] = "this automation is in quarantine (rule 50): its result is not evidence; run the case as the agent"
    write_json_atomic(run_dir / last["debug_output"] / "result.json", result)
    if not prefix and not lost:
        log_runner_row(run_dir, execution_ledger.runner_row(
            case_id, platform, session["run_id"], build, status, flaky, "task", target, entry["path"], entry.get("sha256"),
            last["junit"], seconds_between(first["started"], last["ended"])))
    if last["passed"] and not flaky and not prefix:
        automation_index.mark_green(root, case_id, build)
    return result
