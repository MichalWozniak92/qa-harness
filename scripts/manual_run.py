"""manual_run.py: guides the tester through the cases assigned to them in the exec-manual pane, without a model
(brief section 8, "Execution by the tester").

For every case it shows preconditions, setup, the steps and the expected result, then takes one-letter answers:
  p  PASS        f  FAIL (asks for the observation)      b  BLOCKED (asks for the reason and what unblocks it)
  s  skip (NOT_RUN skipped_by_tester, asks why)          o  add an observation
  c  capture a screenshot from the reserved device       r  start or stop a recording on the device
  a  run the case's API setup (python3 qa.py api setup; the token comes from the app's traffic, so the proxy is on)
  q  stop here (remaining cases go back to the superagent)
Evidence lands in the run folder with the case ID in the name. A PASS without evidence becomes INCONCLUSIVE with
subtype no_evidence (rule 2). The result `results/exec-manual-<platform>-b<n>.json` is written after every case.
"""
from __future__ import annotations

import signal
import subprocess
from pathlib import Path

from scripts import android, devices, exec_queue, ios
from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic
from scripts.jsonschema_lite import validate

HELP = "[p]ass [f]ail [b]locked [s]kip [o]bservation [c]apture [r]ecord [a]pi setup [q]uit"
API_UNBLOCK = ("turn the app's debug proxy on, open a screen that calls the API, then press a again; or set the start state "
               "in the app and note it with o")


class Recorder:
    def __init__(self, adb: android.Adb, run_dir: Path, run_id: str, case_id: str, popen=subprocess.Popen):
        from scripts import evidence_names
        self.adb, self.run_dir, self.case_id, self.popen = adb, Path(run_dir), case_id, popen
        self.remote = f"/sdcard/qa-{run_id}-{case_id}.mp4"
        self.local = self.run_dir / "recordings" / (evidence_names.stem(case_id, run_id, "android", "manual") + ".mp4")
        self.process = None

    def start(self) -> None:
        self.process = self.popen(self.adb._argv(["shell", "screenrecord", "--time-limit", "180", self.remote]),
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def stop(self) -> Path | None:
        if self.process is None:
            return None
        self.adb.shell("pkill", "-INT", "screenrecord", check=False)
        try:
            self.process.wait(timeout=15)
        except Exception:  # noqa: BLE001 - a stuck recorder must not lose the case
            self.process.kill()
        self.process = None
        self.local.parent.mkdir(parents=True, exist_ok=True)
        self.adb.run("pull", self.remote, str(self.local), check=False, timeout=120)
        self.adb.shell("rm", "-f", self.remote, check=False)  # only the run's own qa- file
        return self.local if self.local.is_file() else None


class IosRecorder:
    """Recording of the iPhone screen through CoreDevice (`devicectl device capture screen-record`), stopped with SIGINT
    so the file is finalised; written straight into the run folder (build step 4)."""

    def __init__(self, udid: str, run_dir: Path, run_id: str, case_id: str, popen=subprocess.Popen):
        from scripts import evidence_names
        self.udid, self.popen = udid, popen
        self.local = Path(run_dir) / "recordings" / (evidence_names.stem(case_id, run_id, "ios", "manual") + ".mp4")
        self.process = None

    def start(self) -> None:
        self.local.parent.mkdir(parents=True, exist_ok=True)
        self.process = self.popen(ios.record_argv(self.udid, self.local), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def stop(self) -> Path | None:
        if self.process is None:
            return None
        self.process.send_signal(signal.SIGINT)
        try:
            self.process.wait(timeout=30)
        except Exception:  # noqa: BLE001 - a stuck recorder must not lose the case
            self.process.kill()
        self.process = None
        return self.local if self.local.is_file() else None


def _ask(prompt_fn, text: str) -> str:
    return (prompt_fn(text) or "").strip()


def _api_setup(run_dir: Path, case_id: str, platform: str, root: Path, runner) -> dict:
    """The same as `python3 qa.py api setup <run> --case <id> --platform <p>` (the tester's cases, step 4 demo)."""
    from scripts import api_run
    return api_run.check(run_dir, case_id, platform, "setup", root, runner)


def run(run_dir: Path, batch_id: str, root: Path = ROOT, prompt_fn=input, out=print, runner=subprocess.run,
        popen=subprocess.Popen, api_setup=None) -> dict:
    run_dir = Path(run_dir)
    from scripts import state
    run = state.load(run_dir, "run.json", root)
    batch = next((b for b in run.get("batches", []) if b["id"] == batch_id), None)
    if batch is None or batch["executor"] != "exec-manual" or not batch.get("order"):
        raise HarnessError(f"{batch_id} is not an ordered exec-manual batch")
    order = exec_queue.order_json(run_dir, batch["order"])
    session = devices.load_session(run_dir, order["platform"], root)
    adb = android.Adb(session["device"]["serial"], runner) if order["platform"] == "android" else None
    result_path = run_dir / order["result_path"]
    result = read_json(result_path) if result_path.is_file() else {
        "schema_version": 1, "run_id": order["run_id"], "batch": order["batch"], "executor": "exec-manual",
        "platform": order["platform"], "device": {"name": session["device"]["model"], "os_version": session["device"]["os_version"],
                                                  "build": order["build"]},
        "cases": [], "returned": [], "carry_over": [], "usage": {"minutes": 0}}
    done = {c["id"] for c in result["cases"]}
    schema = read_json(Path(root) / "config/exec-result.schema.json")
    out(f"Tester batch {batch_id}: {len(order['cases'])} cases on {session['device']['model']} "
        f"({'iOS' if order['platform'] == 'ios' else 'Android'} {session['device']['os_version']}), build {order['build']}.")
    out("For each case: prepare the preconditions, do the steps on the phone, then answer after '>' with one letter. "
        "Evidence first (c screenshot, r recording), then the verdict (p, f, b, s). A PASS without evidence becomes "
        "INCONCLUSIVE. " + HELP)
    stopped = False
    for case in order["cases"]:
        if case["id"] in done:
            continue
        if stopped:
            result["returned"].append({"id": case["id"], "reason": "the tester stopped the batch"})
            continue
        out("")
        out(f"=== {case['id']}: {case['title']} ({case['priority']}) ===")
        for label, key in (("Setup", "setup"), ("Preconditions", "preconditions"), ("Data", "data")):
            if case.get(key):
                out(f"{label}: {case[key]}")
        for number, step in enumerate(case["steps"], 1):
            out(f"  {number}. {step}")
        out(f"Expected: {case['expected']}")
        if case.get("api_setup"):
            out("API setup: press a before step 1 (the app's debug proxy on and a screen that calls the API open first).")
        out("Pass/Fail: PASS when the expected result is visible; FAIL otherwise. " + HELP)
        start, evidence, notes, shots = iso(), [], [], 0
        recorder = Recorder(adb, run_dir, order["run_id"], case["id"], popen) if adb else \
            IosRecorder(session["device"]["serial"], run_dir, order["run_id"], case["id"], popen)
        status = subtype = reason = unblock = None
        while status is None:
            answer = _ask(prompt_fn, "> ").lower()[:1]
            if answer == "c":
                shots += 1
                path = devices.shot(run_dir, order["platform"], case["id"], f"manual-{shots}", root, runner, mask="best_effort")
                evidence.append(path.relative_to(run_dir).as_posix())
                out(f"saved {evidence[-1]}")
            elif answer == "r":
                if recorder.process is None:
                    recorder.start()
                    out("recording... press r again to stop")
                else:
                    saved = recorder.stop()
                    if saved:
                        evidence.append(saved.relative_to(run_dir).as_posix())
                        out(f"saved {evidence[-1]}")
            elif answer == "o":
                notes.append(_ask(prompt_fn, "observation: "))
            elif answer == "a":
                if not case.get("api_setup"):
                    out("This case has no API setup.")
                    continue
                try:
                    setup = (api_setup or _api_setup)(run_dir, case["id"], order["platform"], root, runner)
                except HarnessError as exc:
                    setup = {"status": "BLOCKED", "reason": str(exc), "unblock": API_UNBLOCK}
                line = f"API setup {setup['status']}"
                if setup["status"] == "PASS":
                    out(f"{line} ({setup.get('record')}).")
                else:
                    out(f"{line}: {setup.get('reason') or 'see the record'}; unblock: {setup.get('unblock') or API_UNBLOCK}")
                notes.append(f"{line} ({setup.get('record') or 'no record'}).")
            elif answer == "p":
                status = "PASS"
            elif answer == "f":
                status = "FAIL"
                notes.append(_ask(prompt_fn, "what did you see (actual result): "))
            elif answer == "b":
                status, reason = "BLOCKED", _ask(prompt_fn, "what blocks it: ") or "blocked by the tester"
                unblock = _ask(prompt_fn, "what would unblock it: ") or "the tester's decision"
            elif answer == "s":
                status, subtype = "NOT_RUN", "skipped_by_tester"
                reason = _ask(prompt_fn, "why skipped: ") or "skipped by the tester"
            elif answer == "q":
                stopped = True
                break
            else:
                out(HELP)
        if recorder.process is not None:
            saved = recorder.stop()
            if saved:
                evidence.append(saved.relative_to(run_dir).as_posix())
        if stopped and status is None:
            result["returned"].append({"id": case["id"], "reason": "the tester stopped the batch"})
            continue
        end = iso()
        if status in {"PASS", "FAIL"} and not evidence:
            status, subtype, reason = "INCONCLUSIVE", "no_evidence", "no screenshot or recording from the device (rule 2)"
        item = {"id": case["id"], "status": status, "executed_by": "tester", "attempts": [{"start": start, "end": end, "status": status}],
                "evidence": evidence}
        if notes:
            item["observed"] = " ".join(n for n in notes if n)
        for key, value in (("subtype", subtype), ("reason", reason), ("unblock", unblock)):
            if value:
                item[key] = value
        result["cases"].append(item)
        errors = validate(result, schema)
        if errors:
            raise HarnessError("manual result is invalid: " + "; ".join(errors[:3]))
        write_json_atomic(result_path, result)
        try:
            from scripts import collect_artifacts
            collect_artifacts.collect(run_dir, case["id"], order["platform"], start, end, status, root, runner)
        except HarnessError as exc:
            out(f"(artifacts not collected: {exc})")
        gone = [e for e in item["evidence"] if not (run_dir / e).is_file()]
        if gone:  # the account masker deletes a file it cannot check (decision 2026-12-02); the result must not cite it
            item["evidence"] = [e for e in item["evidence"] if e not in gone]
            out(f"NOT KEPT: {', '.join(gone)} (the account masker could not check it; see the collector summary). "
                "Repeat the case now if this was the only proof.")
            if item["status"] in {"PASS", "FAIL"} and not item["evidence"]:
                item.update(status="INCONCLUSIVE", subtype="no_evidence",
                            reason="the evidence file could not be checked for test account identifiers and was not kept")
                item["attempts"][-1]["status"] = "INCONCLUSIVE"
                status = "INCONCLUSIVE"
            write_json_atomic(result_path, result)
        out(f"{case['id']}: {status}")
    write_json_atomic(result_path, result)
    done_marker(result_path).write_text(iso() + "\n", encoding="utf-8")  # wait-any sees the end without the pane
    out("")
    out(f"Done: {result_path.relative_to(run_dir)}. The superagent merges it; this pane closes now.")
    return result


def done_marker(result_path: Path) -> Path:
    return Path(result_path).with_name(f".{Path(result_path).stem}.done")
