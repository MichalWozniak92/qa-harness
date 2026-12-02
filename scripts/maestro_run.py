"""Run a Maestro flow for one case on the reserved device, without a model (rule 30, brief section 8).

`full`: the whole flow; PASS needs a green JUnit report from this build in this run (rule 12).
`partial`: only the prefix; the executor checks the continuation state from the accessibility tree and continues.
Maestro and agent-device never drive the device at the same time: the agent-device session is closed first
(brief section 8). Outputs: junit/<case>-<run>-<label>.xml and artifacts/<case>/maestro-<label>/ (debug output).
"""
from __future__ import annotations

import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from scripts import automation_index, devices
from scripts.common import ROOT, HarnessError, iso, write_json_atomic

MAESTRO = "maestro"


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
    from scripts import evidence_names
    junit = run_dir / "junit" / (evidence_names.stem(case_id, session["run_id"], platform, f"{label}-{stamp}") + ".xml")
    debug = evidence_names.artifacts_dir(run_dir, case_id, platform) / f"maestro-{label}-{stamp}"
    junit.parent.mkdir(parents=True, exist_ok=True)
    debug.mkdir(parents=True, exist_ok=True)
    # One driver at a time on a device (brief section 8): end the agent-device session first; the executor opens it
    # again after the flow. Closing an unknown session is harmless.
    runner([devices.AGENT_DEVICE, "close", "--session", devices.agent_device_session(session["run_id"], platform, target)],
           capture_output=True, text=True, timeout=60)
    flow = Path(root) / entry["path"]
    argv = [MAESTRO, "test", "--udid", udid, "--format", "junit", "--output", str(junit),
            "--debug-output", str(debug), "--flatten-debug-output", "--no-ansi",
            "-e", f"APP_ID={session['build']['app_id']}"]
    config = Path(root) / automation_index.SUITE / "config.yaml"
    if config.is_file():
        argv += ["--config", str(config)]
    argv.append(str(flow))
    started = iso()
    try:
        proc = runner(argv, capture_output=True, text=True, timeout=timeout)
        code, output = proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except subprocess.TimeoutExpired:
        code, output = -1, f"maestro timed out after {timeout} s"
    (debug / "maestro-output.txt").write_text(output[-20000:], encoding="utf-8")
    report = parse_junit(junit)
    passed = code == 0 and report["tests"] > 0 and report["failures"] == 0 and report["errors"] == 0
    result = {"case_id": case_id, "platform": platform, "mode": label, "status": "PASS" if passed else "FAIL",
              "started": started, "ended": iso(), "exit_code": code, "junit": junit.relative_to(run_dir).as_posix(),
              "debug_output": debug.relative_to(run_dir).as_posix(), "flow": entry["path"], "report": report,
              "build": session["build"].get("version_name"), "continuation_step": entry.get("continuation_step"),
              "continuation_state": entry.get("continuation_state"), "target": target}
    write_json_atomic(debug / "result.json", result)
    if passed and not prefix:
        build = f"{session['build'].get('version_name')} ({session['build'].get('version_code')})"
        automation_index.mark_green(root, case_id, build)
    return result
