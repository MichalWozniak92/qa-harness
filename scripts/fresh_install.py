"""fresh_install.py: the app of the run back to a fresh install, by script (rule 14, decision 2026-12-04).

`python3 qa.py device fresh-install <run> --platform <p>` needs the tester's consent `device-fresh-install` recorded in
run.json; without it the command refuses. It is the only way an executor or the superagent resets the app.

- Android: `am force-stop`, then `pm clear <app>` (data, cache and the app's stored choices go; the app stays installed
  and is not launched). Done in one call.
- iPhone: deleting the app does not clear all of its data until the phone restarts (tester's finding, 2026-12-04), so
  the script deletes the app (`devicectl device uninstall app`), restarts the phone (`devicectl device reboot`, else
  `idevicediagnostics restart`), waits for it to reconnect, and opens TestFlight. The phone has to be unlocked after the
  restart: a locked phone stops the script with a step for the tester, then `--resume`. The executor installs the build
  under test in TestFlight (agent-device on the TestFlight app only: find the app, Install, wait for Open, never Open),
  then `--confirm` reads the installed version against the run's build.

Every fresh install is recorded in the device session (`fresh_installs`). It cannot be undone: release lists a finished
one under `info` and an unfinished one (app deleted, not installed again) as a leftover.
"""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

from scripts import android, devices, ios
from scripts.common import ROOT, HarnessError, iso

CONSENT = "device-fresh-install"
TESTFLIGHT = "com.apple.TestFlight"
RECONNECT_SECONDS = 300
POLL_SECONDS = 5


class ExecutorStep(Exception):
    """The script stopped at a step a person or the executor does on the device; the message is the instruction."""


def _context(run_dir: Path, platform: str, root: Path) -> tuple[dict, dict, str]:
    from scripts import profile as profile_mod, state
    run = state.load(run_dir, "run.json", root)
    if not state.has_consent(run, CONSENT):
        raise HarnessError(f"A fresh install needs the tester's consent first: python3 qa.py state consent <run> --action "
                           f"{CONSENT} --scope \"...\" --by <tester> (rule 14)")
    session = devices.load_session(run_dir, platform, root)
    return run, session, devices._app_id(profile_mod.load(root), run, platform)


def _label(build: dict) -> str:
    return f"{build.get('version_name')} ({build.get('version_code')})"


def _record(run_dir: Path, platform: str, root: Path, **fields) -> dict:
    session = devices.load_session(run_dir, platform, root)
    entries = session.setdefault("fresh_installs", [])
    open_entry = next((e for e in entries if e["status"] != "done"), None)
    if open_entry is None:
        if "method" not in fields:
            raise HarnessError("No fresh install is under way on this device")
        open_entry = {"started_at": iso(), "method": fields.pop("method"), "status": "started"}
        entries.append(open_entry)
    fields.pop("method", None)
    open_entry.update({k: v for k, v in fields.items() if v is not None}, updated_at=iso())
    devices.save_session(run_dir, platform, session, root)
    return open_entry


def pending(session: dict) -> dict | None:
    return next((e for e in session.get("fresh_installs", []) if e["status"] != "done"), None)


def start(run_dir: Path, platform: str, root: Path = ROOT, runner=subprocess.run, sleep=time.sleep) -> dict:
    run, session, app_id = _context(run_dir, platform, root)
    if platform == "android":
        return _android(run_dir, session, app_id, root, runner)
    if platform != "ios":
        raise HarnessError(f"Unknown device platform {platform!r} (ios or android)")
    if pending(session):
        raise HarnessError("A fresh install on the iPhone is already under way: --resume after unlocking the phone, or "
                           "--confirm after the TestFlight install")
    udid = session["device"]["serial"]
    _record(run_dir, platform, root, method="uninstall_restart_testflight", status="started")
    ios.run(runner, ["xcrun", "devicectl", "device", "uninstall", "app", "--device", udid, app_id], timeout=120)
    _record(run_dir, platform, root, status="uninstalled", uninstalled_at=iso())
    try:
        ios.run(runner, ["xcrun", "devicectl", "device", "reboot", "--device", udid], timeout=120)
    except HarnessError:
        ios.run(runner, ["idevicediagnostics", "-u", udid, "restart"], timeout=60)
    _record(run_dir, platform, root, status="restarting", restarted_at=iso())
    sleep(20)  # the phone drops off CoreDevice only some seconds after the restart command
    return _after_restart(run_dir, platform, udid, root, runner, sleep)


def resume(run_dir: Path, platform: str, root: Path = ROOT, runner=subprocess.run, sleep=time.sleep) -> dict:
    run, session, app_id = _context(run_dir, platform, root)
    entry = pending(session)
    if platform != "ios" or entry is None or entry["status"] not in {"restarting", "waiting_unlock"}:
        raise HarnessError("Nothing to resume: --resume continues an iPhone fresh install that waits for the restart or "
                           "for the unlock")
    return _after_restart(run_dir, platform, session["device"]["serial"], root, runner, sleep)


def _after_restart(run_dir: Path, platform: str, udid: str, root: Path, runner, sleep) -> dict:
    deadline = time.monotonic() + RECONNECT_SECONDS
    while True:
        connected = _safe(lambda: ios.connect(runner, udid)[1] is None, False)  # raises the tunnel once it reaches it
        if connected:
            lock = _safe(lambda: ios.lock_state(runner, udid), {"locked": True})
            if not lock["locked"]:
                break
            _record(run_dir, platform, root, status="waiting_unlock")
            raise ExecutorStep("The iPhone restarted and is locked: ask the tester to unlock it (BLOCKED for the tester), "
                               "then run python3 qa.py device fresh-install <run> --platform ios --resume")
        if time.monotonic() > deadline:
            _record(run_dir, platform, root, status="waiting_unlock")
            raise ExecutorStep(f"The iPhone did not reconnect within {RECONNECT_SECONDS} s of the restart: ask the tester to "
                               "unlock it and check the cable (BLOCKED for the tester), then --resume")
        sleep(POLL_SECONDS)
    ios.run(runner, ["xcrun", "devicectl", "device", "process", "launch", "--device", udid, TESTFLIGHT], timeout=60)
    entry = _record(run_dir, platform, root, status="waiting_testflight")
    session = devices.load_session(run_dir, platform, root)
    raise ExecutorStep(
        f"TestFlight is open on the iPhone. Open your agent-device session again (the restart ended it), find the app of "
        f"this run in TestFlight (bundle id {session['build']['app_id']}, build {_label(session['build'])}), tap Install "
        f"(or Update), wait until its button reads Open and never tap Open: the app must stay unlaunched. Touch nothing "
        f"else in TestFlight. Then run python3 qa.py device fresh-install <run> --platform ios --confirm"
        + (f" (started {entry['started_at']})" if entry.get("started_at") else ""))


def confirm(run_dir: Path, platform: str, root: Path = ROOT, runner=subprocess.run) -> dict:
    run, session, app_id = _context(run_dir, platform, root)
    entry = pending(session)
    if platform != "ios" or entry is None or entry["status"] != "waiting_testflight":
        raise HarnessError("Nothing to confirm: --confirm closes an iPhone fresh install after the TestFlight install")
    udid = session["device"]["serial"]
    installed = ios.apps(runner, udid)
    build = ios.build_info(runner, udid, app_id, installed)
    expected = session["build"]
    if (build["version_name"], build["version_code"]) != (expected.get("version_name"), expected.get("version_code")):
        raise HarnessError(f"TestFlight installed {_label(build)}, the run tests {_label(expected)}: install the run's build "
                           "in TestFlight (its Previous Builds list), then --confirm again")
    url = str(next((a.get("url") for a in installed if a.get("bundleIdentifier") == app_id), "") or "")
    if url and any(str(p.get("executable", "")).startswith(url) for p in ios.processes(runner, udid)):
        raise HarnessError("The app is already running: a fresh install must stay unlaunched until the case starts; tell "
                           "the tester (the first launch of the case is lost) before going on")
    return _record(run_dir, platform, root, status="done", build=_label(build), done_at=iso())


def _android(run_dir: Path, session: dict, app_id: str, root: Path, runner) -> dict:
    adb = android.Adb(session["device"]["serial"], runner)
    build = android.build_info(adb, app_id)  # refuses when the app is not installed: clearing needs the app
    _record(run_dir, "android", root, method="pm_clear", status="started")
    adb.shell("am", "force-stop", app_id)
    out = adb.shell("pm", "clear", app_id).strip()
    if "Success" not in out:
        raise HarnessError(f"pm clear {app_id} did not succeed: {out[:200]}")
    return _record(run_dir, "android", root, status="done", build=_label(build), done_at=iso())


def _safe(call, default):
    try:
        return call()
    except HarnessError:
        return default


def release_lines(session: dict) -> tuple[list[str], list[str]]:
    """Leftovers (an iPhone left without the app) and info lines (finished fresh installs) for device release."""
    leftovers, info = [], []
    for entry in session.get("fresh_installs", []):
        if entry["status"] == "done":
            info.append(f"fresh install {entry['method']} done at {entry.get('done_at')} (build {entry.get('build')}): the "
                        "app's data before the run cannot be restored (tester's consent device-fresh-install)")
        else:
            leftovers.append(f"fresh install {entry['method']} stopped at {entry['status']}: the app may be missing from "
                             "the phone; install the run's build from TestFlight and confirm it")
    return leftovers, info
