"""Devices for executors (build step 3): inventory, health (gate 28), reservation with a device session file,
baseline boot (gate 3), evidence helpers and release with the cleanup check (gate 12).

`device-session-<platform>.json` in the run folder records the reserved device, its installed build and every
setting the run changed with the value before and after (rule 14). Only this module and proxy_ctl.py write it.
One executor, one physical device: the reservation is a lock in run.json through qa.py state (rule 39).
Android is complete; the iOS executor and its health checks arrive in build step 4.
"""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

from scripts import android, profile as profile_mod
from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic
from scripts.jsonschema_lite import validate

SCHEMA = "config/device-session.schema.json"
AGENT_DEVICE = "agent-device"


def session_path(run_dir: Path, platform: str) -> Path:
    return Path(run_dir) / f"device-session-{platform}.json"


def load_session(run_dir: Path, platform: str, root: Path = ROOT) -> dict:
    path = session_path(run_dir, platform)
    if not path.is_file():
        raise HarnessError(f"No device is reserved for {platform}: python3 qa.py device reserve <run> --platform {platform}")
    data = read_json(path)
    errors = validate(data, read_json(Path(root) / SCHEMA))
    if errors:
        raise HarnessError(f"{path.name} is invalid: " + "; ".join(errors[:5]))
    return data


def save_session(run_dir: Path, platform: str, data: dict, root: Path = ROOT) -> None:
    errors = validate(data, read_json(Path(root) / SCHEMA))
    if errors:
        raise HarnessError(f"device session is invalid: " + "; ".join(errors[:5]))
    write_json_atomic(session_path(run_dir, platform), data)


def agent_device_session(run_id: str, platform: str) -> str:
    return f"qa-{run_id}-{platform}"


def _require_android(platform: str) -> None:
    if platform != "android":
        raise HarnessError("Device control for iOS arrives in build step 4 (second executor); Android is available now")


# --- inventory and health ------------------------------------------------------------------------

def inventory(platforms: list[str], runner=subprocess.run) -> list[dict]:
    found = []
    if "android" in platforms:
        for device in android.list_devices(runner):
            entry = {"platform": "android", "ref": device["ref"], "state": device["state"], "kind": device["kind"],
                     "model": device["model"]}
            if device["state"] == "device":
                entry.update(android.props(android.Adb(device["serial"], runner)))
            found.append(entry)
    return found


def _serial_for(ref: str | None, runner) -> tuple[str, dict]:
    devices = android.list_devices(runner)
    if ref:
        match = [d for d in devices if d["ref"] == ref or d["serial"] == ref]
        if not match:
            raise HarnessError(f"No Android device {ref} is connected; python3 qa.py device list")
        return match[0]["serial"], match[0]
    physical = [d for d in devices if d["kind"] == "physical"]
    pool = physical or devices
    if not pool:
        raise HarnessError("No Android device is connected. Connect the phone with a data cable, unlock it and confirm "
                           "the USB debugging prompt (gate 28)")
    if len(pool) > 1:
        refs = ", ".join(f"{d['ref']} ({d['model'] or d['kind']})" for d in pool)
        raise HarnessError(f"Several Android devices are connected; choose one with --device: {refs}")
    return pool[0]["serial"], pool[0]


def health(platform: str, serial: str, data: dict, runner=subprocess.run, repair: bool = True) -> dict:
    """Gate 28: thresholds from the profile field device_health. A failed check stops the session with a fix."""
    _require_android(platform)
    limits = data.get("device_health") or {}
    checks = []

    def add(name, status, detail, fix=""):
        entry = {"name": name, "status": status, "detail": detail}
        if fix:
            entry["fix"] = fix
        checks.append(entry)

    state = next((d["state"] for d in android.list_devices(runner) if d["serial"] == serial), "missing")
    if state != "device":
        fix = {"unauthorized": "unlock the phone and confirm the USB debugging prompt for this Mac",
               "offline": "reconnect the data cable; if it stays offline, toggle USB debugging"}.get(
            state, "connect the phone with a data cable and enable USB debugging in Developer options")
        add("connection", "failed", f"adb state {state}", fix)
        return {"status": "failed", "checked_at": iso(), "checks": checks}
    add("connection", "ok", "adb state device")
    adb = android.Adb(serial, runner)
    info = android.props(adb)
    level_min = limits.get("battery_min_pct", 30)
    battery = android.battery(adb)
    if battery["level"] is None:
        add("battery", "warn", "level not reported")
    elif battery["level"] < level_min:
        add("battery", "failed", f"{battery['level']}% < {level_min}%" + (" (charging)" if battery["charging"] else ""),
            f"charge the phone to at least {level_min}% before the session")
    else:
        add("battery", "ok", f"{battery['level']}%" + (" (charging)" if battery["charging"] else ""))
    space_min = limits.get("free_space_min_gb")
    free = android.free_space_gb(adb)
    if space_min is not None and free is not None and free < space_min:
        add("free space", "failed", f"{free} GB < {space_min} GB", "free storage on the phone (recordings need space)")
    else:
        add("free space", "ok" if free is not None else "warn", f"{free} GB free" if free is not None else "not reported")
    allowed = (limits.get("os_versions") or {}).get("android") or []
    if allowed and info["os_version"] not in allowed:
        add("OS version", "failed", f"Android {info['os_version']} not in {allowed}", "use a device with a profile OS version "
            "or update device_health.os_versions with the tester's consent")
    else:
        add("OS version", "ok", f"Android {info['os_version']} (SDK {info['sdk']})")
    if limits.get("require_developer_mode", True):
        dev = android.developer_options(adb)
        add("developer mode", "ok" if dev else "failed", "Developer options on" if dev else "Developer options off",
            "" if dev else "enable Developer options and USB debugging on the phone")
    if limits.get("require_unlocked", True):
        screen = android.screen_state(adb)
        if (screen["locked"] or not screen["awake"]) and repair:
            android.wake_and_dismiss(adb)  # brief section 11; a PIN or pattern still needs the tester
            time.sleep(1)
            screen = android.screen_state(adb)
        ok = not screen["locked"] and screen["awake"]
        add("screen lock", "ok" if ok else "failed", "unlocked and awake" if ok else "locked or asleep",
            "" if ok else "unlock the phone (PIN or pattern) and keep it on the home screen")
    status = "failed" if any(c["status"] == "failed" for c in checks) else ("warn" if any(c["status"] == "warn" for c in checks) else "ok")
    return {"status": status, "checked_at": iso(), "checks": checks, "props": info}


def render_health(platform: str, ref: str, result: dict) -> str:
    lines = [f"{platform} {ref}: {result['status'].upper()}"]
    for check in result["checks"]:
        lines.append(f"  {check['status']:<6} {check['name']}: {check['detail']}" + (f" -> fix: {check['fix']}" if check.get("fix") else ""))
    return "\n".join(lines)


# --- reservation ---------------------------------------------------------------------------------

def reserve(run_dir: Path, platform: str, ref: str | None = None, root: Path = ROOT, runner=subprocess.run) -> dict:
    from scripts import proxy_ctl, state
    _require_android(platform)
    run_dir = Path(run_dir)
    run = state.load(run_dir, "run.json", root)
    data = profile_mod.load(root)
    app_id = (data["platforms"]["android"].get("app_ids") or {}).get(run.get("environment") or data.get("default_environment") or "")
    if not app_id:
        raise HarnessError(f"platforms.android.app_ids has no entry for environment {run.get('environment')!r}")
    if session_path(run_dir, platform).is_file():
        current = load_session(run_dir, platform, root)
        if current["released_at"] is None:
            return current
    serial, device = _serial_for(ref, runner)
    result = health(platform, serial, data, runner)
    if result["status"] == "failed":
        raise HarnessError("Device health failed (gate 28):\n" + render_health(platform, device["ref"], result))
    adb = android.Adb(serial, runner)
    build = android.build_info(adb, app_id)
    build["read_at"] = iso()
    state.lock_resource(run_dir, f"device:{device['ref']}", "device", f"exec-{platform}", root)
    session = {
        "schema_version": 1, "run_id": run["run_id"], "platform": platform,
        "device": {"ref": device["ref"], "serial": serial, "model": result["props"]["model"],
                   "os_version": result["props"]["os_version"], "kind": device["kind"]},
        "reserved_at": iso(), "released_at": None,
        "health": {k: result[k] for k in ("status", "checked_at", "checks")},
        "build": build,
        "proxy": proxy_ctl.initial_state(adb, data, platform),
        "settings": [], "cleanup": {"status": "pending", "at": None, "leftovers": []},
    }
    save_session(run_dir, platform, session, root)
    return session


def _adb(session: dict, runner) -> android.Adb:
    return android.Adb(session["device"]["serial"], runner)


def note(run_dir: Path, platform: str, key: str, before: str | None, after: str | None, by: str = "executor",
         restored: bool = False, text: str = "", root: Path = ROOT) -> dict:
    """Record a setting the run changed (debug menu switch, OS setting) or its restoration (rule 14)."""
    session = load_session(run_dir, platform, root)
    entry = next((s for s in session["settings"] if s["key"] == key and not s["restored"]), None)
    if entry is None:
        if restored:
            raise HarnessError(f"{key} was never recorded as changed; record the change first")
        entry = {"key": key, "before": before, "after": after, "restored": False, "by": by, "at": iso(), "restored_at": None}
        session["settings"].append(entry)
    elif not restored and after is not None:
        entry.update(after=after, by=by, at=iso())  # a later change of the same key: keep the first "before"
    if restored:
        entry.update(restored=True, restored_at=iso())
    if text:
        entry["note"] = text
    save_session(run_dir, platform, session, root)
    return entry


def stay_awake(run_dir: Path, platform: str, on: bool, root: Path = ROOT, runner=subprocess.run) -> dict:
    """Keep the screen on while plugged in during the run and restore the previous value (brief section 11)."""
    _require_android(platform)
    session = load_session(run_dir, platform, root)
    adb = _adb(session, runner)
    key = "stay_on_while_plugged_in"
    if on:
        before = android.get_global(adb, key)
        android.set_stay_on(adb, True)
        return note(run_dir, platform, key, before, android.get_global(adb, key), by="script", root=root)
    entry = next((s for s in session["settings"] if s["key"] == key and not s["restored"]), None)
    if entry is None:
        return {"key": key, "restored": True, "note": "never changed"}
    if entry["before"] in (None, "0"):
        android.set_stay_on(adb, False)
    else:
        android.put_global(adb, key, entry["before"])
    return note(run_dir, platform, key, None, None, restored=True, root=root)


def boot_check(run_dir: Path, platform: str, root: Path = ROOT, runner=subprocess.run, wait: float = 8.0) -> dict:
    """Gate 3: the installed app starts to its start or login screen without a crash (script part; the executor
    confirms the screen from the accessibility tree)."""
    _require_android(platform)
    session = load_session(run_dir, platform, root)
    adb = _adb(session, runner)
    app_id = session["build"]["app_id"]
    since = android.device_epoch(adb)
    if not android.pidof(adb, app_id):
        android.launch(adb, app_id)
    time.sleep(wait)
    alive = bool(android.pidof(adb, app_id))
    crash_lines = [line for line in android.logcat(adb, since, "crash").splitlines() if app_id in line]
    result = {"platform": platform, "app_id": app_id, "checked_at": iso(), "process_alive": alive,
              "crash": bool(crash_lines), "crash_lines": crash_lines[:5],
              "status": "ok" if alive and not crash_lines else "failed"}
    write_json_atomic(Path(run_dir) / "logs" / f"baseline-boot-{platform}.json", result)
    return result


# --- evidence helpers (executors save, never read, step screenshots) -----------------------------

def _case_name(run_id: str, case: str, label: str) -> str:
    if not case.startswith("L-"):
        raise HarnessError("Evidence names start with the local case ID L-<hex> (brief section 7)")
    return f"{case}-{run_id}-{label}"


def shot(run_dir: Path, platform: str, case: str, label: str, root: Path = ROOT, runner=subprocess.run) -> Path:
    _require_android(platform)
    session = load_session(run_dir, platform, root)
    target = Path(run_dir) / "screenshots" / (_case_name(session["run_id"], case, label) + ".png")
    return android.screencap(_adb(session, runner), target)


def tree(run_dir: Path, platform: str, case: str, label: str, root: Path = ROOT, runner=subprocess.run) -> Path:
    """Accessibility tree next to a Pass screenshot (brief section 8, gate 27): a11y/<case>-<run>-<label>.json."""
    session = load_session(run_dir, platform, root)
    name = agent_device_session(session["run_id"], platform)
    proc = runner([AGENT_DEVICE, "snapshot", "--json", "--force-full", "--session", name], capture_output=True, text=True, timeout=90)
    if proc.returncode != 0:
        raise HarnessError(f"agent-device snapshot failed: {(proc.stderr or proc.stdout).strip()[:300]} "
                           f"(open the app first: agent-device open <app> --session {name})")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise HarnessError("agent-device snapshot did not return JSON") from None
    target = Path(run_dir) / "a11y" / (_case_name(session["run_id"], case, label) + ".json")
    target.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(target, {"captured_at": iso(), "case_id": case, "label": label, "tree": data})
    return target


def record(run_dir: Path, platform: str, case: str, action: str, root: Path = ROOT, runner=subprocess.run) -> Path | None:
    """Recording with an absolute path in the run folder, so gesture telemetry never lands in the repo (section 11)."""
    session = load_session(run_dir, platform, root)
    name = agent_device_session(session["run_id"], platform)
    target = (Path(run_dir) / "recordings" / (_case_name(session["run_id"], case, "recording") + ".mp4")).resolve()
    argv = [AGENT_DEVICE, "record", "start", str(target), "--session", name] if action == "start" else \
        [AGENT_DEVICE, "record", "stop", "--session", name]
    proc = runner(argv, capture_output=True, text=True, timeout=180)
    if proc.returncode != 0:
        raise HarnessError(f"agent-device record {action} failed: {(proc.stderr or proc.stdout).strip()[:300]}")
    return target if action == "start" else (target if target.exists() else None)


# --- release (gate 12) ---------------------------------------------------------------------------

def release(run_dir: Path, platform: str, root: Path = ROOT, runner=subprocess.run, force: bool = False) -> dict:
    """Restore what scripts changed, list what still needs the executor or the tester, unlock the device."""
    from scripts import proxy_ctl, state
    session = load_session(run_dir, platform, root)
    if session["released_at"]:
        return session
    leftovers = []
    if any(s["key"] == "stay_on_while_plugged_in" and not s["restored"] for s in session["settings"]):
        try:
            stay_awake(run_dir, platform, False, root, runner)
        except HarnessError as exc:
            leftovers.append(f"stay awake not restored: {exc}")
    session = load_session(run_dir, platform, root)
    proxy_left = proxy_ctl.restore(run_dir, platform, root, runner)
    session = load_session(run_dir, platform, root)
    if proxy_left:
        leftovers.append(proxy_left)
    for entry in session["settings"]:
        if not entry["restored"]:
            leftovers.append(f"{entry['key']}: restore {entry['before']!r} (changed by {entry['by']} to {entry['after']!r})")
    if leftovers and not force:
        session["cleanup"] = {"status": "incomplete", "at": iso(), "leftovers": leftovers}
        save_session(run_dir, platform, session, root)
        return session
    session["cleanup"] = {"status": "incomplete" if leftovers else "done", "at": iso(), "leftovers": leftovers}
    session["released_at"] = iso()
    save_session(run_dir, platform, session, root)
    state.unlock_resource(run_dir, f"device:{session['device']['ref']}", root)
    return session
