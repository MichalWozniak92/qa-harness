"""Devices for executors (build step 3): inventory, health (gate 28), reservation with a device session file,
baseline boot (gate 3), evidence helpers and release with the cleanup check (gate 12).

`device-session-<platform>.json` in the run folder records the reserved device, its installed build and every
setting the run changed with the value before and after (rule 14). Only this module and proxy_ctl.py write it.
One executor, one physical device: the reservation is a lock in run.json through qa.py state (rule 39).
Build step 4 adds iOS: the physical iPhone through CoreDevice and, for cases with automation, a simulator next to it
(`simulator` in the iOS session, brief section 8: the iOS executor finishes `partial` cases on the simulator).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

from scripts import android, ios, profile as profile_mod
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


def agent_device_session(run_id: str, platform: str, target: str = "phone") -> str:
    return f"qa-{run_id}-{platform}" + ("-sim" if target == "simulator" else "")


def _require_android(platform: str) -> None:
    if platform != "android":
        raise HarnessError(f"This command needs an Android device; {platform} has its own path")


def _require_known(platform: str) -> None:
    if platform not in {"ios", "android"}:
        raise HarnessError(f"Unknown device platform {platform!r} (ios or android)"
                           + ("; web runs in a browser session: python3 qa.py web session <run>" if platform == "web" else ""))


def target_udid(session: dict, target: str = "phone") -> tuple[str, bool]:
    """The device identifier of an iOS session target and whether it is the simulator."""
    if target == "simulator":
        sim = session.get("simulator")
        if not sim:
            raise HarnessError("No simulator is reserved for this run: python3 qa.py device reserve <run> --platform ios --simulator")
        return sim["udid"], True
    return session["device"]["serial"], False


# --- inventory and health ------------------------------------------------------------------------

def inventory(platforms: list[str], runner=subprocess.run) -> list[dict]:
    found = []
    if "ios" in platforms:
        for device in ios.list_physical(runner):  # available: CoreDevice reaches it, the tunnel comes up when needed
            state = "device" if device["connected"] else "available" if device["reachable"] else "disconnected"
            found.append({"platform": "ios", "ref": device["ref"], "state": state,
                          "kind": "physical", "model": device["model"], "os_version": device["os_version"],
                          "developer_mode": device["developer_mode"]})
        for sim in ios.list_simulators(runner):
            if sim["state"] == "Booted":
                found.append({"platform": "ios", "ref": sim["ref"], "state": "booted", "kind": "simulator",
                              "model": sim["name"], "os_version": sim["os_version"]})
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


def _checks():
    checks = []

    def add(name, status, detail, fix=""):
        entry = {"name": name, "status": status, "detail": detail}
        if fix:
            entry["fix"] = fix
        checks.append(entry)
    return checks, add


def _overall(checks: list[dict]) -> str:
    return "failed" if any(c["status"] == "failed" for c in checks) else ("warn" if any(c["status"] == "warn" for c in checks) else "ok")


def _battery_check(add, battery: dict, level_min: int, platform_word: str) -> None:
    if battery["level"] is None:
        add("battery", "warn", "level not reported")
    elif battery["level"] < level_min:
        add("battery", "failed", f"{battery['level']}% < {level_min}%" + (" (charging)" if battery["charging"] else ""),
            f"charge the {platform_word} to at least {level_min}% before the session")
    else:
        add("battery", "ok", f"{battery['level']}%" + (" (charging)" if battery["charging"] else ""))


def health(platform: str, serial: str, data: dict, runner=subprocess.run, repair: bool = True) -> dict:
    """Gate 28: thresholds from the profile field device_health. A failed check stops the session with a fix."""
    _require_known(platform)
    if platform == "ios":
        return ios_health(serial, data, runner)
    limits = data.get("device_health") or {}
    checks, add = _checks()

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
    _battery_check(add, android.battery(adb), limits.get("battery_min_pct", 30), "phone")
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
    if limits.get("require_developer_mode", True) and serial.startswith("emulator-"):
        add("developer mode", "ok", "not needed on an emulator (adb is on by default)")
    elif limits.get("require_developer_mode", True):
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
    return {"status": _overall(checks), "checked_at": iso(), "checks": checks, "props": info}


def ios_health(udid: str, data: dict, runner=subprocess.run) -> dict:
    """Gate 28 on the physical iPhone: CoreDevice connection, Developer Mode on the phone and developer tools security
    on the Mac (step 0 C2), battery, free space, OS version, passcode lock and the agent-device runner."""
    limits = data.get("device_health") or {}
    checks, add = _checks()
    device, problem = ios.connect(runner, udid)  # raises a missing tunnel; otherwise names the layer that failed (0.7.4)
    if problem:
        add("connection", "failed", f"{problem['layer']}: {problem['detail']}", problem["fix"])
        return {"status": "failed", "checked_at": iso(), "checks": checks}
    add("connection", "ok", f"CoreDevice tunnel connected ({device['transport']})"
        + ("; raised by a read-only devicectl details call" if device.get("tunnel_raised") else ""))
    info = {"model": device["model"], "os_version": device["os_version"], "sdk": ""}
    if limits.get("require_developer_mode", True):
        add("developer mode", "ok" if device["developer_mode"] else "failed",
            "Developer Mode on" if device["developer_mode"] else "Developer Mode off",
            "" if device["developer_mode"] else "Settings > Privacy & Security > Developer Mode on, restart the iPhone and confirm")
        mac = ios.devtools_security(runner)
        add("mac developer tools", "ok" if mac else "failed", "DevToolsSecurity enabled" if mac else "DevToolsSecurity disabled",
            "" if mac else "run /usr/sbin/DevToolsSecurity -enable as an admin user without sudo (step 0 C2)")
    _battery_check(add, ios.battery(runner, udid), limits.get("battery_min_pct", 30), "iPhone")
    space_min = limits.get("free_space_min_gb")
    free = ios.free_space_gb(runner, udid)
    if space_min is not None and free is not None and free < space_min:
        add("free space", "failed", f"{free} GB < {space_min} GB", "free storage on the iPhone (recordings need space)")
    else:
        add("free space", "ok" if free is not None else "warn", f"{free} GB free" if free is not None else "not reported")
    allowed = (limits.get("os_versions") or {}).get("ios") or []
    if allowed and device["os_version"] not in allowed:
        add("OS version", "failed", f"iOS {device['os_version']} not in {allowed}", "use a device with a profile OS version "
            "or update device_health.os_versions with the tester's consent")
    else:
        add("OS version", "ok", f"iOS {device['os_version']}")
    again = "keep the iPhone unlocked and run python3 qa.py device health again; a data cable keeps the tunnel up"
    if limits.get("require_unlocked", True):
        try:  # a read that fails is a check result, never the end of the report (0.7.4)
            lock = ios.lock_state(runner, udid)
        except HarnessError as exc:
            add("screen lock", "failed", f"not read: {exc}", again)
        else:
            add("screen lock", "failed" if lock["locked"] else "ok", "locked with a passcode" if lock["locked"] else "unlocked",
                "unlock the iPhone and set Auto-Lock to Never for the session" if lock["locked"] else "")
    try:
        installed = ios.apps(runner, udid)
    except HarnessError as exc:
        add("agent-device runner", "warn", f"not read: {exc}", again)
        installed = None
    else:
        add("agent-device runner", "ok" if ios.runner_installed(installed) else "warn",
            "installed" if ios.runner_installed(installed) else "not installed yet",
            "" if ios.runner_installed(installed) else "the first agent-device open builds and signs it "
            "(AGENT_DEVICE_IOS_TEAM_ID, AGENT_DEVICE_IOS_BUNDLE_ID); keep the phone unlocked")
    return {"status": _overall(checks), "checked_at": iso(), "checks": checks, "props": info, "apps": installed}


def render_health(platform: str, ref: str, result: dict) -> str:
    lines = [f"{platform} {ref}: {result['status'].upper()}"]
    for check in result["checks"]:
        lines.append(f"  {check['status']:<6} {check['name']}: {check['detail']}" + (f" -> fix: {check['fix']}" if check.get("fix") else ""))
    return "\n".join(lines)


# --- reservation ---------------------------------------------------------------------------------

def _app_id(data: dict, run: dict, platform: str) -> str:
    app_id = ((data.get("platforms", {}).get(platform) or {}).get("app_ids") or {}).get(
        run.get("environment") or data.get("default_environment") or "")
    if not app_id:
        raise HarnessError(f"platforms.{platform}.app_ids has no entry for environment {run.get('environment')!r}")
    return app_id


def _iphone_for(ref: str | None, runner) -> dict:
    phones = ios.list_physical(runner)
    if ref:
        match = [d for d in phones if ref in (d["ref"], d["udid"])]
        if not match:
            raise HarnessError(f"No iPhone {ref} is paired with this Mac; python3 qa.py device list")
        return match[0]
    # A phone with its tunnel up first, else one CoreDevice reaches (the health check raises its tunnel; 0.7.4)
    connected = [d for d in phones if d["connected"]] or [d for d in phones if d["reachable"] and d["paired"]]
    if not connected:
        usb = ios.usb_udids(runner)
        reasons = "; ".join(f"{d['ref']} ({d['model']}) {problem['layer']}: {problem['detail']} -> {problem['fix']}"
                            for d in phones for problem in [ios.diagnose(d, usb, None)])
        raise HarnessError("No iPhone is connected. Connect it with a data cable, unlock it and trust this Mac (gate 28)"
                           + (f". Paired iPhones: {reasons}" if reasons else ""))
    if len(connected) > 1:
        refs = ", ".join(f"{d['ref']} ({d['model']})" for d in connected)
        raise HarnessError(f"Several iPhones are connected; choose one with --device: {refs}")
    return connected[0]


def reserve_simulator(run_dir: Path, root: Path = ROOT, runner=subprocess.run, name: str | None = None) -> dict:
    """Reserve a simulator next to the iPhone for cases with automation (brief section 8). Boots it when needed and
    remembers that the run booted it, so cleanup shuts it down again (gate 12)."""
    from scripts import state
    run_dir = Path(run_dir)
    session = load_session(run_dir, "ios", root)
    if session.get("simulator"):
        return session["simulator"]
    data = profile_mod.load(root)
    run = state.load(run_dir, "run.json", root)
    wanted = (data.get("platforms", {}).get("ios") or {}).get("simulator") or {}
    sim = ios.pick_simulator(ios.list_simulators(runner), name or wanted.get("name"), wanted.get("os_version"))
    if sim is None:
        raise HarnessError("No iOS simulator is available; create one in Xcode (Window > Devices and Simulators) or set "
                           "platforms.ios.simulator.name in the profile")
    booted_by_run = sim["state"] != "Booted"
    if booted_by_run:
        ios.sim_boot(runner, sim["udid"])
    state.lock_resource(run_dir, f"device:{sim['ref']}", "device", "exec-ios", root)
    app_id = _app_id(data, run, "ios")
    try:
        build = ios.sim_build_info(runner, sim["udid"], app_id)
        build.pop("path", None)
        build["read_at"] = iso()
    except HarnessError:
        build = None
    entry = {"ref": sim["ref"], "udid": sim["udid"], "name": sim["name"], "os_version": sim["os_version"],
             "booted_by_run": booted_by_run, "build": build, "build_source": None,
             "agent_device_session": agent_device_session(run["run_id"], "ios", "simulator")}
    session = load_session(run_dir, "ios", root)
    session["simulator"] = entry
    save_session(run_dir, "ios", session, root)
    return entry


def _reserve_ios(run_dir: Path, run: dict, data: dict, ref: str | None, root: Path, runner, simulator: bool) -> dict:
    from scripts import proxy_ctl, state
    app_id = _app_id(data, run, "ios")
    if session_path(run_dir, "ios").is_file():
        current = load_session(run_dir, "ios", root)
        if current["released_at"] is None:
            if simulator and not current.get("simulator"):
                reserve_simulator(run_dir, root, runner)
                current = load_session(run_dir, "ios", root)
            return current
    phone = _iphone_for(ref, runner)
    result = ios_health(phone["udid"], data, runner)
    if result["status"] == "failed":
        raise HarnessError("Device health failed (gate 28):\n" + render_health("ios", phone["ref"], result))
    build = ios.build_info(runner, phone["udid"], app_id, result.get("apps"))
    build["read_at"] = iso()
    state.lock_resource(run_dir, f"device:{phone['ref']}", "device", "exec-ios", root)
    session = {
        "schema_version": 1, "run_id": run["run_id"], "platform": "ios",
        "device": {"ref": phone["ref"], "serial": phone["udid"], "model": phone["model"], "os_version": phone["os_version"],
                   "kind": "physical"},
        "reserved_at": iso(), "released_at": None,
        "health": {k: result[k] for k in ("status", "checked_at", "checks")},
        "build": build,
        "proxy": proxy_ctl.initial_state(None, data, "ios"),
        "settings": [], "cleanup": {"status": "pending", "at": None, "leftovers": []},
    }
    save_session(run_dir, "ios", session, root)
    if simulator:
        reserve_simulator(run_dir, root, runner)
        session = load_session(run_dir, "ios", root)
    return session


def reserve(run_dir: Path, platform: str, ref: str | None = None, root: Path = ROOT, runner=subprocess.run,
            simulator: bool = False) -> dict:
    from scripts import proxy_ctl, state
    _require_known(platform)
    run_dir = Path(run_dir)
    run = state.load(run_dir, "run.json", root)
    data = profile_mod.load(root)
    if platform == "ios":
        return _reserve_ios(run_dir, run, data, ref, root, runner, simulator)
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


def _without_secrets(value: str | None, root: Path) -> str | None:
    from scripts import account_mask
    if not value:
        return value
    accounts = account_mask.load(root)
    exact = next((a["alias"] for a in accounts if value.strip().lower() == a["identifier"].lower()), None)
    if exact:
        return exact
    masked = account_mask.mask_secrets(value, accounts)[0]
    return re.sub(r"\[account:([^\]]+)\]", r"\1", masked)  # the alias itself is no secret


def note(run_dir: Path, platform: str, key: str, before: str | None, after: str | None, by: str = "executor",
         restored: bool = False, text: str = "", root: Path = ROOT, target: str = "phone", account: str | None = None,
         field: str | None = None) -> dict:
    """Record a setting the run changed (debug menu switch, OS setting, device condition) or its restoration (rule 14).
    On iOS `target` tells the phone from the simulator of the same session. Values are free text: a test account
    identifier becomes its alias, also inside a longer value, and a one-time code becomes [code] (decision 2026-12-02).
    An account-level setting (stored for the account by the API) carries `account` (alias) and, when known, its API
    `field`: a passed API restore of that account after the note covers it at release."""
    before, after, text, account = (_without_secrets(v, root) for v in (before, after, text, account))
    session = load_session(run_dir, platform, root)
    entry = next((s for s in session["settings"] if s["key"] == key and not s["restored"]
                  and s.get("target", "phone") == target), None)
    if entry is None:
        if restored:
            raise HarnessError(f"{key} was never recorded as changed; record the change first")
        entry = {"key": key, "before": before, "after": after, "restored": False, "by": by, "at": iso(), "restored_at": None}
        if target != "phone":
            entry["target"] = target
        entry.update({k: v for k, v in (("account", account), ("field", field)) if v})
        session["settings"].append(entry)
    elif not restored and after is not None:
        entry.update(after=after, by=by, at=iso())  # a later change of the same key: keep the first "before"
    if restored:
        entry.update(restored=True, restored_at=iso())
    if text:
        entry["note"] = text
    save_session(run_dir, platform, session, root)
    return entry


def run_aliases(run_dir: Path, platforms: list[str] | None = None) -> set[str]:
    """Test account aliases of a run: the run's account of each platform, the accounts of the plan's cases, and the
    account recorded as signed in before the run on the given platforms (device note --key account)."""
    run_dir = Path(run_dir)
    run = read_json(run_dir / "run.json")
    plan = read_json(run_dir / "plan.json") if (run_dir / "plan.json").is_file() else {}
    allowed = set((run.get("accounts") or {}).values()) | {c["account"] for c in plan.get("cases", []) if c.get("account")}
    for platform in platforms if platforms is not None else run.get("platforms", []):
        session_file = run_dir / f"device-session-{platform}.json"
        if session_file.is_file():
            allowed |= {s["before"] for s in read_json(session_file).get("settings", [])
                        if s.get("key") == "account" and s.get("before") and s["before"] != "unknown"}
    return allowed


def account_switches(session: dict) -> list[dict]:
    """Account notes of the device session that are not switched back yet (phone and simulator)."""
    return [s for s in session.get("settings", []) if s.get("key") == "account" and not s.get("restored")]


def account(run_dir: Path, platform: str, alias: str, root: Path = ROOT) -> dict:
    """One entry of config/test-accounts.local.json for the executor that signs in (decision 2026-12-02): only an alias
    the run uses (run account of a platform, a case's account in plan.json) or the account recorded as signed in before
    the run on this platform (device note --key account). Executors never read the registry file itself."""
    _require_known(platform)
    run_dir = Path(run_dir)
    allowed = run_aliases(run_dir, [platform])
    if alias not in allowed:
        raise HarnessError(f"{alias!r} is not an account of this run ({', '.join(sorted(allowed)) or 'none set'}); "
                           "the superagent sets it with python3 qa.py state account")
    from scripts.common import _registry_entries
    entry = next((a for a in _registry_entries(root) if a.get("alias") == alias), None)
    if entry is None or not entry.get("identifier"):
        raise HarnessError(f"{alias!r} has no identifier in config/test-accounts.local.json; the tester adds it")
    answer = {k: entry.get(k) for k in ACCOUNT_FIELDS if entry.get(k) is not None}
    # whether a password is stored, never the password: the executor types it with device type-secret (0.7.6)
    answer["password_stored"] = bool(entry.get("password"))
    return answer


ACCOUNT_FIELDS = ("alias", "identifier", "role", "environment", "notes")  # what device account prints; never a password
ANDROID_TYPEABLE = re.compile(r"[\x20-\x7e]+")  # adb input text types printable ASCII only


def android_input_text(secret: str) -> str:
    """The device shell line that types `secret` into the focused field with `input text`: a space becomes `%s` (the
    command's own escape), the whole text sits in single quotes for the device's shell, and a single quote inside it
    closes the quotes, is escaped and reopens them. Text `input text` cannot type is refused with a reason that never
    names it."""
    if not ANDROID_TYPEABLE.fullmatch(secret):
        raise HarnessError("the password holds characters adb input text cannot type (only printable ASCII); the tester "
                           "signs this account in")
    if "%s" in secret:
        raise HarnessError("the password holds '%s', which adb input text types as a space; the tester signs this "
                           "account in")
    return "input text '" + secret.replace(" ", "%s").replace("'", "'\\''") + "'"


def type_secret(run_dir: Path, platform: str, alias: str, root: Path = ROOT, runner=None, env: dict | None = None,
                target: str = "phone", delay_ms: int | None = None) -> str:
    """Type the stored password of one test account into the field that has the focus (0.7.6, rule 9): the same accounts
    as device account (the run's), only from the executor pane of the platform (QA_ROLE exec-<platform>), returns only
    "typed". Android: `input text` through `adb shell`, the line sent on its standard input, so the password is not in
    the Mac's process list; iOS: `agent-device type` in the run's session (agent-device logs typed text as a
    placeholder). An error never carries the password: tool output is masked before it is raised."""
    from scripts.common import account_password
    _require_known(platform)
    run_dir = Path(run_dir)
    env = dict(os.environ if env is None else env)
    if env.get("QA_ROLE") != f"exec-{platform}":
        raise HarnessError(f"device type-secret runs only in the {platform} executor's pane; the superagent and the other "
                           "roles never type a password (rule 9)")
    if env.get("QA_RUN_DIR") and Path(env["QA_RUN_DIR"]).resolve() != run_dir.resolve():
        raise HarnessError("device type-secret types only for the run of this pane (QA_RUN_DIR)")
    allowed = run_aliases(run_dir, [platform])
    if alias not in allowed:
        raise HarnessError(f"{alias!r} is not an account of this run ({', '.join(sorted(allowed)) or 'none set'}); "
                           "the superagent sets it with python3 qa.py state account")
    secret = account_password(root, alias)
    if secret is None:
        raise HarnessError(f"{alias!r} has no password in config/test-accounts.local.json: human_auth_required, the "
                           "tester signs in (references/auth.md)")
    session = load_session(run_dir, platform, root)
    if session.get("released_at"):
        raise HarnessError(f"the {platform} device of this run is released")
    runner = runner or subprocess.run
    from scripts import account_mask
    masked = [{"alias": alias, "identifier": secret, "kind": "password"}]
    try:
        if platform == "android":
            if target != "phone":
                raise HarnessError("Android types on the reserved phone only")
            line = android_input_text(secret)
            proc = runner(android.Adb(session["device"]["serial"])._argv(["shell"]), input=line + "; exit $?\n",
                          capture_output=True, text=True, timeout=60)
            tool = "adb shell input text"
        else:
            target_udid(session, target)  # a simulator target needs a reserved simulator
            argv = [AGENT_DEVICE, "type", secret, "--session", agent_device_session(session["run_id"], platform, target)]
            if delay_ms:
                argv += ["--delay-ms", str(int(delay_ms))]
            proc = runner(argv, capture_output=True, text=True, timeout=120)
            tool = "agent-device type"
    except subprocess.TimeoutExpired:  # its message holds the command line, so never pass it on
        raise HarnessError(f"typing the password timed out on {platform}; check the device and the focused field") from None
    except OSError as exc:
        raise HarnessError(f"typing the password failed on {platform}: {type(exc).__name__}") from None
    if proc.returncode != 0:
        detail = account_mask.mask_text(((proc.stderr or "") + " " + (proc.stdout or "")).strip(), masked)[0]
        raise HarnessError(f"{tool} failed: {detail[:300] or 'no output'}; focus the password field and try once more, "
                           f"else the case is BLOCKED with \"sign in {alias} on <device>\"")
    return "typed"


def stay_awake(run_dir: Path, platform: str, on: bool, root: Path = ROOT, runner=subprocess.run) -> dict:
    """Keep the screen on while plugged in during the run and restore the previous value (brief section 11). iOS has no
    scriptable equivalent: Auto-Lock is set by the tester (gate 28 stops a locked iPhone), so nothing changes there."""
    if platform == "ios":
        return {"key": "stay_on_while_plugged_in", "restored": on is False,
                "note": "not available on iOS; keep Auto-Lock at Never on the test iPhone"}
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
    _require_known(platform)
    session = load_session(run_dir, platform, root)
    if platform == "ios":
        return _ios_boot_check(run_dir, session, runner, wait)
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


def _ios_boot_check(run_dir: Path, session: dict, runner, wait: float, target: str = "phone") -> dict:
    udid, simulator = target_udid(session, target)
    app_id = session["build"]["app_id"]
    if simulator:
        if not ios.sim_pid(runner, udid, app_id):
            ios.sim_launch(runner, udid, app_id)
        time.sleep(wait)
        alive, crash_lines = bool(ios.sim_pid(runner, udid, app_id)), []
    else:
        app = next((a for a in ios.apps(runner, udid) if a.get("bundleIdentifier") == app_id), {})
        url = str(app.get("url") or "")
        executable = url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".app")

        def running():
            return any(url and str(p.get("executable", "")).startswith(url) for p in ios.processes(runner, udid))
        before = {r["name"] for r in ios.crash_reports(runner, udid)}
        if not running():
            ios.launch(runner, udid, app_id)
        time.sleep(wait)
        alive = running()
        crash_lines = [r["name"] for r in ios.crash_reports(runner, udid)
                       if r["name"] not in before and executable and r["name"].startswith(executable)]
    result = {"platform": "ios", "target": target, "app_id": app_id, "checked_at": iso(), "process_alive": alive,
              "crash": bool(crash_lines), "crash_lines": crash_lines[:5], "status": "ok" if alive and not crash_lines else "failed"}
    write_json_atomic(Path(run_dir) / "logs" / f"baseline-boot-ios{'-sim' if simulator else ''}.json", result)
    return result


def sim_boot_check(run_dir: Path, root: Path = ROOT, runner=subprocess.run, wait: float = 8.0) -> dict:
    """Gate 3 on the simulator of the iOS session (the harness-built app)."""
    session = load_session(run_dir, "ios", root)
    sim = session.get("simulator") or {}
    if not sim.get("build"):
        raise HarnessError("The simulator has no build of the app yet: python3 qa.py build-sim <run> --install")
    session = dict(session, build=sim["build"])
    return _ios_boot_check(run_dir, session, runner, wait, "simulator")


# --- evidence helpers (executors save, never read, step screenshots) -----------------------------

def _case_name(run_id: str, case: str, label: str, platform: str) -> str:
    """<case>-<run_id>-<platform>-<label> (scripts/evidence_names.py, decision 2026-12-02)."""
    from scripts import evidence_names
    return evidence_names.stem(case, run_id, platform, label)


def _snapshot(session: dict, platform: str, target: str, runner) -> dict:
    name = agent_device_session(session["run_id"], platform, target)
    proc = runner([AGENT_DEVICE, "snapshot", "--json", "--force-full", "--session", name], capture_output=True, text=True, timeout=90)
    if proc.returncode != 0:
        raise HarnessError(f"agent-device snapshot failed: {(proc.stderr or proc.stdout).strip()[:300]} "
                           f"(open the app first: agent-device open <app> --session {name})")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise HarnessError("agent-device snapshot did not return JSON") from None


def shot(run_dir: Path, platform: str, case: str, label: str, root: Path = ROOT, runner=subprocess.run,
         target: str = "phone", mask: str = "required") -> Path:
    """Screenshot of the phone or the simulator. When the project has test accounts, a snapshot of the same moment
    finds the nodes that show an account identifier and they are painted black (decision 2026-12-02). A screenshot that
    cannot be checked (`mask="required"`: no agent-device session) or masked is not kept."""
    from scripts import account_mask
    _require_known(platform)
    session = load_session(run_dir, platform, root)
    path = Path(run_dir) / "screenshots" / (_case_name(session["run_id"], case, label, platform) + ".png")
    if platform == "ios":
        udid, simulator = target_udid(session, target)
        path = ios.screenshot(runner, udid, path, simulator)
    else:
        path = android.screencap(_adb(session, runner), path)
    accounts = account_mask.load(root)
    if not accounts:
        return path
    try:
        rects, viewport = account_mask.identifier_rects(_snapshot(session, platform, target, runner), accounts)
    except HarnessError as exc:
        if mask != "required":
            return path
        Path(path).unlink(missing_ok=True)
        raise HarnessError(f"Screenshot not kept: the screen could not be checked for test account identifiers ({exc})") from None
    try:
        account_mask.mask_screenshot(path, rects, viewport)
    except HarnessError as exc:
        Path(path).unlink(missing_ok=True)
        raise HarnessError(f"Screenshot not kept: it shows a test account identifier and could not be masked ({exc})") from None
    return path


def design_copy(run_dir: Path, shot_path: Path, case: str, frame: str, platform: str) -> Path:
    """The masked screenshot of a design comparison case, copied as design/app/<case>__<screen>__<state>__<platform>.png
    for `python3 qa.py figma compare` (brief section 8: both images carry the case ID)."""
    import shutil
    from scripts import figma_import
    figma_import.parse_name(f"{frame}__{platform}")
    target = Path(run_dir) / "design/app" / f"{case}__{frame}__{platform}.png"
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    shutil.copyfile(shot_path, target)
    target.chmod(0o600)
    return target


def tree(run_dir: Path, platform: str, case: str, label: str, root: Path = ROOT, runner=subprocess.run,
         target: str = "phone") -> Path:
    """Accessibility tree next to a Pass screenshot (brief section 8, gate 27): a11y/<case>-<run>-<platform>-<label>.json
    with the capture time, platform and target, and test account identifiers replaced by [account:<alias>]
    (decision 2026-12-02)."""
    from scripts import account_mask
    session = load_session(run_dir, platform, root)
    data, _, _, _ = account_mask.mask_tree(_snapshot(session, platform, target, runner), account_mask.load(root))
    path = Path(run_dir) / "a11y" / (_case_name(session["run_id"], case, label, platform) + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(path, {"captured_at": iso(), "case_id": case, "label": label, "platform": platform, "target": target,
                             "build": (session.get("build") or {}).get("build"), "tree": data})
    return path


def record(run_dir: Path, platform: str, case: str, action: str, root: Path = ROOT, runner=subprocess.run,
           target_device: str = "phone") -> Path | None:
    """Recording with an absolute path in the run folder, so gesture telemetry never lands in the repo (section 11)."""
    session = load_session(run_dir, platform, root)
    name = agent_device_session(session["run_id"], platform, target_device)
    target = (Path(run_dir) / "recordings" / (_case_name(session["run_id"], case, "recording", platform) + ".mp4")).resolve()
    argv = [AGENT_DEVICE, "record", "start", str(target), "--session", name] if action == "start" else \
        [AGENT_DEVICE, "record", "stop", "--session", name]
    proc = runner(argv, capture_output=True, text=True, timeout=180)
    if proc.returncode != 0:
        raise HarnessError(f"agent-device record {action} failed: {(proc.stderr or proc.stdout).strip()[:300]}")
    return target if action == "start" else (target if target.exists() else None)


# --- release (gate 12) ---------------------------------------------------------------------------

TRUE_WORDS, FALSE_WORDS = {"on", "true", "1", "yes", "enabled"}, {"off", "false", "0", "no", "disabled"}


def _same_value(a, b) -> bool:
    def norm(v):
        text = str(v).strip().lower()
        return "true" if text in TRUE_WORDS else "false" if text in FALSE_WORDS else text
    return norm(a) == norm(b)


def covered_by_api_restore(run_dir: Path, session: dict) -> list[str]:
    """Account-level notes (`account` set) that a passed API restore of that account after the note put back: marked
    restored, each with an information line showing the restored value next to the note's value before (step 4 demo:
    release refused on notes the restore had covered, and nobody could see the restored values)."""
    folder = Path(run_dir) / "state-checks"
    records = []
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            record = read_json(path)
        except (OSError, ValueError):
            continue
        if record.get("kind") == "restore" and record.get("status") == "PASS" and record.get("account"):
            records.append(dict(record, record=record.get("record") or f"state-checks/{path.name}"))
    info = []
    for entry in session.get("settings", []):
        if entry.get("restored") or not entry.get("account"):
            continue
        later = [r for r in records if r["account"] == entry["account"] and (r.get("checked_at") or "") >= (entry.get("at") or "")]
        if not later:
            continue
        record = max(later, key=lambda r: r.get("checked_at") or "")
        values = record.get("restored") or {}
        entry.update(restored=True, restored_at=record.get("checked_at"), restored_by=f"API restore {record['record']}")
        if entry.get("field") and entry["field"] in values:
            shown = f"{entry['field']}={json.dumps(values[entry['field']])}"
            differs = not _same_value(entry.get("before"), values[entry["field"]])
        else:
            shown = ", ".join(f"{k}={json.dumps(v)}" for k, v in values.items()) or "values not recorded"
            differs = False
        info.append(f"{entry['key']}: restored by the API restore of {entry['account']} ({record['record']}); before "
                    f"{entry.get('before')!r}, restored {shown}"
                    + (" (the note's before was an intermediate value, not the state before the run)" if differs else ""))
    return info


def release(run_dir: Path, platform: str, root: Path = ROOT, runner=subprocess.run, force: bool = False) -> dict:
    """Restore what scripts changed, list what still needs the executor or the tester, unlock the device."""
    from scripts import device_conditions, proxy_ctl, state
    session = load_session(run_dir, platform, root)
    if session["released_at"]:
        return session
    leftovers = device_conditions.restore_all(run_dir, platform, root, runner)
    session = load_session(run_dir, platform, root)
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
    info = covered_by_api_restore(run_dir, session)
    if info:
        save_session(run_dir, platform, session, root)
    from scripts import fresh_install
    reset_left, reset_info = fresh_install.release_lines(session)  # irreversible by design: info, or a leftover if unfinished
    leftovers += reset_left
    info = info + reset_info
    for entry in session["settings"]:
        if not entry["restored"] and not entry["key"].startswith("condition:"):
            where = f" on the {entry['target']}" if entry.get("target") else ""
            leftovers.append(f"{entry['key']}{where}: restore {entry['before']!r} (changed by {entry['by']} to {entry['after']!r})")
    if leftovers and not force:
        session["cleanup"] = {"status": "incomplete", "at": iso(), "leftovers": leftovers, "info": info}
        save_session(run_dir, platform, session, root)
        return session
    sim = session.get("simulator")
    if sim:
        if sim.get("booted_by_run"):
            ios.sim_shutdown(runner, sim["udid"])  # gate 12: simulators the run started are closed
        state.unlock_resource(run_dir, f"device:{sim['ref']}", root)
    session["cleanup"] = {"status": "incomplete" if leftovers else "done", "at": iso(), "leftovers": leftovers, "info": info}
    session["released_at"] = iso()
    save_session(run_dir, platform, session, root)
    state.unlock_resource(run_dir, f"device:{session['device']['ref']}", root)
    return session
