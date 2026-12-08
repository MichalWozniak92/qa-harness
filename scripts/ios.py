"""iOS device helpers (build step 4): the physical iPhone through CoreDevice (`xcrun devicectl`) and libimobiledevice
(`ideviceinfo`), simulators through `xcrun simctl`. Read-only by default; the few writes (appearance, text size,
orientation, simulator UI options, installing a simulator build) are made by device_conditions.py and build_sim.py,
which record the value before and after (rule 14).

Every call goes through one runner with the subprocess.run signature, so tests run without a device. Device
identifiers stay in the private run folder; output shown to the tester uses the opaque reference dev-<hash>.
Commands were checked on Xcode 27.2 with an iPhone 17 on iOS 27.2 (build step 4, decision log Y-checks):
`devicectl --json-output -` writes the JSON document to stdout, `devicectl device settings appearance` sets dark mode
and the text size of a physical iPhone, `devicectl device capture screenshot` saves a PNG without an agent session.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
from pathlib import Path

from scripts.common import HarnessError

TIMEOUT = 60
RUNNER_SUFFIX = ".xctrunner"  # the agent-device XCTest runner installed on the phone (step 0, C2)


def device_ref(udid: str) -> str:
    return "dev-" + hashlib.sha1(udid.encode()).hexdigest()[:6]


def run(runner, argv: list[str], timeout: float = TIMEOUT, check: bool = True) -> str:
    try:
        proc = runner([str(a) for a in argv], capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise HarnessError(f"{argv[0]} is not installed or not on PATH (Xcode command line tools, libimobiledevice)") from None
    except subprocess.TimeoutExpired:
        raise HarnessError(f"{' '.join(map(str, argv[:4]))} timed out after {timeout:.0f} s") from None
    if check and proc.returncode != 0:
        raise HarnessError(f"{' '.join(map(str, argv[:4]))} failed: {(proc.stderr or proc.stdout or '').strip()[:300]}")
    return proc.stdout or ""


# Over the Mac's network the CoreDevice tunnel drops after a few seconds idle, and the next device command can fail
# while CoreDevice sets up the connection again; the same command right after works (live check of 0.7.4, 2026-12-08).
TRANSIENT = ("0xE8000003", "Could not allocate a resource", "(0xFA0)")
RETRY_SECONDS = 2.0


def devicectl(runner, *args, timeout: float = TIMEOUT, positional: tuple = ()) -> dict:
    """devicectl with its JSON document on stdout (`--json-output -`); returns the `result` object. Positional arguments
    come after the option: everything after the bundle ID of `process launch` goes to the app as its arguments. A device
    command that failed while CoreDevice was still setting up the connection runs once more; a read (`device info`)
    runs once more after any error, since it changes nothing on the phone."""
    argv = ["xcrun", "devicectl", *args, "--json-output", "-", *positional]
    try:
        out = run(runner, argv, timeout)
    except HarnessError as exc:
        read = args[:2] == ("device", "info")
        if args[:1] != ("device",) or not (read or any(marker in str(exc) for marker in TRANSIENT)):
            raise
        time.sleep(RETRY_SECONDS)
        out = run(runner, argv, timeout)
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        raise HarnessError(f"devicectl {' '.join(args[:3])} did not return JSON") from None
    if (data.get("info") or {}).get("outcome") not in (None, "success"):
        raise HarnessError(f"devicectl {' '.join(args[:3])} did not succeed: {json.dumps(data.get('error'))[:300]}")
    return data.get("result") or {}


# --- inventory -----------------------------------------------------------------------------------

def list_physical(runner=subprocess.run) -> list[dict]:
    """Paired iPhones known to CoreDevice; `connected` means the CoreDevice tunnel is up (cable or network). CoreDevice
    raises the tunnel on demand: a paired iPhone it reaches over a transport shows `tunnelState: disconnected` until a
    device command needs it (`reachable`; 0.7.4, BB12), while `unavailable` without a transport means no link at all."""
    found = []
    for item in devicectl(runner, "list", "devices").get("devices", []):
        hw, props, conn = item.get("hardwareProperties", {}), item.get("deviceProperties", {}), item.get("connectionProperties", {})
        if hw.get("reality") != "physical" or hw.get("platform") != "iOS":
            continue
        udid = hw.get("udid") or item.get("identifier", "")
        tunnel = conn.get("tunnelState") or "unknown"
        found.append({"udid": udid, "ref": device_ref(udid), "kind": "physical", "name": props.get("name", ""),
                      "model": hw.get("marketingName", ""), "os_version": props.get("osVersionNumber", ""),
                      "connected": tunnel == "connected", "transport": conn.get("transportType") or "unknown",
                      "developer_mode": props.get("developerModeStatus") == "enabled",
                      "ddi": bool(props.get("ddiServicesAvailable")), "paired": conn.get("pairingState") == "paired",
                      "reachable": tunnel == "connected" or (bool(conn.get("transportType")) and tunnel != "unavailable"),
                      "tunnel": tunnel})
    return found


TUNNEL_TIMEOUT = 45


def usb_udids(runner=subprocess.run) -> set[str] | None:
    """The iPhones usbmuxd sees over USB (`idevice_id -l`, libimobiledevice): the cable layer below CoreDevice. None when
    the tool cannot answer."""
    try:
        out = run(runner, ["idevice_id", "-l"], timeout=15, check=False)
    except HarnessError:
        return None
    return {line.strip() for line in out.splitlines() if line.strip()}


def raise_tunnel(runner, udid: str) -> str | None:
    """A read-only `devicectl device info details` call: CoreDevice starts the tunnel to answer it (BB12, the tester's
    call on 2026-12-06 raised it). Returns the error when the tunnel did not come up."""
    try:
        devicectl(runner, "device", "info", "details", "--device", udid, timeout=TUNNEL_TIMEOUT)
    except HarnessError as exc:
        return str(exc)
    return None


def diagnose(device: dict | None, usb: set[str] | None, error: str | None, udid: str | None = None) -> dict:
    """Which layer keeps the harness from the iPhone (pairing, cable, CoreDevice, tunnel) and what unblocks it."""
    udid = udid or (device or {}).get("udid")
    seen = None if usb is None else udid in usb
    trust = ("unlock the iPhone and tap Trust on 'Trust This Computer' (unplug and plug the cable to see the prompt "
             "again), then python3 qa.py device health --device <ref>")
    if device is None:
        return {"layer": "pairing", "fix": trust if seen else "connect the iPhone with a data cable (not a charge-only "
                "cable), unlock it and tap Trust when it asks about this Mac",
                "detail": "usbmuxd sees it on USB, but CoreDevice does not know it (not paired with this Mac)" if seen else
                          "CoreDevice does not know this iPhone" + ("" if seen is None else " and usbmuxd does not see it on USB")}
    if not device["paired"]:
        return {"layer": "pairing", "detail": "CoreDevice knows the iPhone but it is not paired with this Mac", "fix": trust}
    if not device["reachable"]:
        if seen:
            return {"layer": "CoreDevice", "detail": "usbmuxd sees it on USB but CoreDevice has no connection to it "
                    f"(tunnel {device['tunnel']})" + (f": {error}" if error else ""),
                    "fix": "unlock the iPhone and keep it unlocked, unplug and plug the cable back; if it stays, restart the "
                           "iPhone"}
        return {"layer": "cable", "detail": f"no link: CoreDevice does not reach it (tunnel {device['tunnel']})"
                + (" and usbmuxd was not checked (idevice_id did not answer)" if seen is None else
                   " and usbmuxd does not see it on USB"),
                "fix": "connect the iPhone with a data cable (not a charge-only cable) or join the Mac's network, unlock it"}
    return {"layer": "tunnel", "detail": f"CoreDevice reaches it over {device['transport']} but its tunnel did not come up"
            + (f": {error}" if error else ""),
            "fix": "unlock the iPhone and keep it unlocked; Developer Mode must be on (Settings > Privacy & Security); then "
                   "device health again; if it stays, plug the cable back or restart the iPhone"}


def connect(runner, udid: str) -> tuple[dict | None, dict | None]:
    """(the iPhone, None) once its CoreDevice tunnel is up, raising it when CoreDevice reaches the phone (or usbmuxd sees
    it) without one; otherwise (the iPhone or None, the diagnosis). Read-only on the phone (0.7.4)."""
    device = next((d for d in list_physical(runner) if d["udid"] == udid), None)
    if device and device["connected"]:
        return device, None
    usb = usb_udids(runner)
    error = None
    if device and device["paired"] and (device["reachable"] or (usb and udid in usb)):
        error = raise_tunnel(runner, udid)
        device = next((d for d in list_physical(runner) if d["udid"] == udid), device)
        if device["connected"]:
            return dict(device, tunnel_raised=True), None
    return device, diagnose(device, usb, error, udid)


def list_simulators(runner=subprocess.run) -> list[dict]:
    """Available iOS simulators (`simctl list devices available --json`)."""
    out = run(runner, ["xcrun", "simctl", "list", "devices", "available", "--json"])
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        raise HarnessError("simctl list did not return JSON") from None
    found = []
    for runtime, items in (data.get("devices") or {}).items():
        match = re.search(r"iOS-(\d+)-(\d+)", runtime)
        if not match:
            continue
        for item in items:
            if not item.get("isAvailable", True):
                continue
            found.append({"udid": item["udid"], "ref": device_ref(item["udid"]), "kind": "simulator", "name": item.get("name", ""),
                          "model": item.get("name", ""), "os_version": f"{match.group(1)}.{match.group(2)}",
                          "state": item.get("state", "Shutdown"), "connected": True})
    return found


def pick_simulator(sims: list[dict], name: str | None = None, os_version: str | None = None) -> dict | None:
    """A booted simulator first, then the newest runtime; a name or OS version narrows the choice."""
    pool = [s for s in sims if (not name or s["name"] == name) and (not os_version or s["os_version"] == os_version)]
    pool = [s for s in pool if s["name"].startswith("iPhone")] or pool
    if not pool:
        return None

    def key(s):
        major, _, minor = s["os_version"].partition(".")
        return (s["state"] == "Booted", int(major or 0), int(minor or 0), s["name"])
    return sorted(pool, key=key)[-1]


# --- health (gate 28) ----------------------------------------------------------------------------

def _plist_lines(out: str) -> dict:
    return {k.strip(): v.strip() for k, _, v in (line.partition(":") for line in out.splitlines()) if v}


def battery(runner, udid: str) -> dict:
    values = _plist_lines(run(runner, ["ideviceinfo", "-u", udid, "-q", "com.apple.mobile.battery"], check=False))
    level = values.get("BatteryCurrentCapacity")
    return {"level": int(level) if level and level.isdigit() else None, "charging": values.get("BatteryIsCharging") == "true",
            "powered": values.get("ExternalConnected") == "true"}


def free_space_gb(runner, udid: str) -> float | None:
    values = _plist_lines(run(runner, ["ideviceinfo", "-u", udid, "-q", "com.apple.disk_usage"], check=False))
    free = values.get("AmountDataAvailable")
    return round(int(free) / 1e9, 1) if free and free.isdigit() else None


def lock_state(runner, udid: str) -> dict:
    """passcodeRequired is true while the phone is locked with a passcode (CoreDevice)."""
    result = devicectl(runner, "device", "info", "lockState", "--device", udid)
    return {"locked": bool(result.get("passcodeRequired")), "unlocked_since_boot": bool(result.get("unlockedSinceBoot"))}


def devtools_security(runner=subprocess.run) -> bool:
    """The Mac's developer tools security setting, read with its explicit read-only flag (never a bare call)."""
    out = run(runner, ["/usr/sbin/DevToolsSecurity", "-status"], check=False)
    return "enabled" in out.lower() and "disabled" not in out.lower()


def apps(runner, udid: str) -> list[dict]:
    """Apps on the iPhone; an empty list (never true for a test phone with the app under test) is read once more."""
    found = devicectl(runner, "device", "info", "apps", "--device", udid, timeout=90).get("apps", [])
    return found or devicectl(runner, "device", "info", "apps", "--device", udid, timeout=90).get("apps", [])


def runner_installed(installed: list[dict]) -> bool:
    return any(str(a.get("bundleIdentifier", "")).endswith(RUNNER_SUFFIX) for a in installed)


# --- build info (brief section 15, "build-info") ------------------------------------------------

def build_info(runner, udid: str, app_id: str, installed: list[dict] | None = None) -> dict:
    app = next((a for a in (installed if installed is not None else apps(runner, udid)) if a.get("bundleIdentifier") == app_id), None)
    if app is None:
        raise HarnessError(f"{app_id} is not installed on the iPhone")
    return {"app_id": app_id, "version_name": app.get("version"), "version_code": app.get("bundleVersion"),
            "installed_at": None, "updated_at": None, "debuggable": bool(app.get("builtByDeveloper"))}


def sim_build_info(runner, udid: str, app_id: str) -> dict:
    out = run(runner, ["xcrun", "simctl", "appinfo", udid, app_id], check=False)
    if "CFBundleIdentifier" not in out:
        raise HarnessError(f"{app_id} is not installed on the simulator")

    def field(name):
        match = re.search(rf'{name}\s*=\s*"?([^";\n]+)"?;', out)
        return match.group(1) if match else None
    return {"app_id": app_id, "version_name": field("CFBundleShortVersionString"), "version_code": field("CFBundleVersion"),
            "installed_at": None, "updated_at": None, "debuggable": True, "path": field("Path")}


# --- processes and launch ------------------------------------------------------------------------

def processes(runner, udid: str) -> list[dict]:
    return devicectl(runner, "device", "info", "processes", "--device", udid).get("runningProcesses", [])


def pid_of(runner, udid: str, executable_hint: str) -> int | None:
    for proc in processes(runner, udid):
        url = str(proc.get("executable", ""))
        if executable_hint and executable_hint in url:
            return proc.get("processIdentifier")
    return None


def launch(runner, udid: str, app_id: str, arguments: list[str] | None = None) -> dict:
    """Launch with arguments (e.g. -AppleLanguages "(pl)"), terminating a running copy (brief section 11)."""
    return devicectl(runner, "device", "process", "launch", "--device", udid, "--terminate-existing",
                     positional=(app_id, *(arguments or [])))


def sim_launch(runner, udid: str, app_id: str, arguments: list[str] | None = None) -> str:
    return run(runner, ["xcrun", "simctl", "launch", "--terminate-running-process", udid, app_id, *(arguments or [])])


def sim_pid(runner, udid: str, app_id: str) -> int | None:
    out = run(runner, ["xcrun", "simctl", "spawn", udid, "launchctl", "list"], check=False)
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 3 and app_id in parts[2] and parts[0].isdigit():
            return int(parts[0])
    return None


# --- simulator lifecycle -------------------------------------------------------------------------

def sim_boot(runner, udid: str) -> None:
    run(runner, ["xcrun", "simctl", "bootstatus", udid, "-b"], timeout=240)


def sim_shutdown(runner, udid: str) -> None:
    run(runner, ["xcrun", "simctl", "shutdown", udid], check=False)


def sim_install(runner, udid: str, app_path: Path) -> None:
    run(runner, ["xcrun", "simctl", "install", udid, str(app_path)], timeout=240)


def sim_ui(runner, udid: str, option: str, value: str | None = None) -> str:
    """simctl ui: `appearance` (light|dark) and `content_size` (extra-small … accessibility-extra-extra-extra-large)."""
    return run(runner, ["xcrun", "simctl", "ui", udid, option] + ([value] if value else [])).strip()


# --- physical iPhone settings (device_conditions.py) ---------------------------------------------

def appearance(runner, udid: str) -> dict:
    result = devicectl(runner, "device", "info", "appearance", "--device", udid)
    return {"mode": result.get("userInterfaceStyle"), "text_size": _kebab(result.get("textSize"))}


def set_appearance(runner, udid: str, mode: str | None = None, text_size: str | None = None) -> None:
    argv = ["device", "settings", "appearance", "--device", udid]
    if mode:
        argv += ["--mode", mode]
    if text_size:
        argv += ["--text-size", text_size]
    devicectl(runner, *argv)


def orientation(runner, udid: str) -> str | None:
    """The interface-relevant orientation (`deviceOrientationNonFlat`: a phone lying flat still reads portrait)."""
    result = devicectl(runner, "device", "orientation", "get", "--device", udid)
    return result.get("deviceOrientationNonFlat") or result.get("deviceOrientation")


def set_orientation(runner, udid: str, value: str) -> None:
    devicectl(runner, "device", "orientation", "set", "--device", udid, positional=(value,))


def _kebab(value: str | None) -> str | None:
    """devicectl reads `Large` or `extraExtraLarge`; it is set as `large` or `extra-extra-large`."""
    if not value:
        return value
    return re.sub(r"(?<!^)(?=[A-Z])", "-", value.replace(" ", "")).lower()


# --- evidence ------------------------------------------------------------------------------------

def screenshot(runner, udid: str, target: Path, simulator: bool = False) -> Path:
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    if simulator:
        run(runner, ["xcrun", "simctl", "io", udid, "screenshot", str(target)])
    else:
        devicectl(runner, "device", "capture", "screenshot", "--device", udid, "--destination", str(target))
    if not target.is_file():
        raise HarnessError("the screenshot was not written")
    return target


def record_argv(udid: str, target: Path, simulator: bool = False) -> list[str]:
    """A recording runs until it is interrupted (SIGINT); the caller keeps the process (manual_run, executors)."""
    if simulator:
        return ["xcrun", "simctl", "io", udid, "recordVideo", "--codec", "h264", "--force", str(target)]
    return ["xcrun", "devicectl", "device", "capture", "screen-record", "--device", udid, "--destination", str(target)]


def crash_reports(runner, udid: str) -> list[dict]:
    """Crash and hang reports on the iPhone (`.ips`), with their modification time. Never idevicecrashreport without -k
    (it removes reports from the phone, step 0 C5)."""
    files = devicectl(runner, "device", "info", "files", "--device", udid, "--domain-type", "systemCrashLogs").get("files", [])
    return [{"name": f["relativePath"], "modified": (f.get("metadata") or {}).get("lastModDate"), "size": (f.get("metadata") or {}).get("size")}
            for f in files if not (f.get("resources") or {}).get("isDirectory") and str(f.get("name", "")).endswith(".ips")]


def copy_crash(runner, udid: str, name: str, target: Path) -> Path:
    Path(target).parent.mkdir(parents=True, exist_ok=True)
    devicectl(runner, "device", "copy", "from", "--device", udid, "--domain-type", "systemCrashLogs", "--source", name,
              "--destination", str(target))
    return Path(target)


def sim_log_show(runner, udid: str, start: str, end: str) -> str:
    """Simulator system log of a window (`log show --style ndjson`); start and end as 'YYYY-MM-DD HH:MM:SS' local time."""
    return run(runner, ["xcrun", "simctl", "spawn", udid, "log", "show", "--style", "ndjson", "--start", start, "--end", end],
               timeout=120, check=False)


def sim_crash_dir() -> Path:
    """Simulator crash reports land in the Mac's DiagnosticReports folder."""
    return Path.home() / "Library" / "Logs" / "DiagnosticReports"
