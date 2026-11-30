"""Android device helpers over adb (build step 3). Read-only by default; the few writes (stay-awake, the system
proxy, waking the screen) record their value before and after in the device session (rule 14).

Every adb call goes through one runner so tests run without a phone. Device identifiers stay in the private run
folder; output shown to the tester uses the opaque reference dev-<hash> (brief section 11, data rules).
"""
from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

from scripts.common import HarnessError

ADB_TIMEOUT = 30


def device_ref(serial: str) -> str:
    return "dev-" + hashlib.sha1(serial.encode()).hexdigest()[:6]


class Adb:
    """adb bound to one serial. runner has the subprocess.run signature."""

    def __init__(self, serial: str | None = None, runner=subprocess.run, binary: str = "adb"):
        self.serial, self.runner, self.binary = serial, runner, binary

    def _argv(self, args) -> list[str]:
        return [self.binary] + (["-s", self.serial] if self.serial else []) + [str(a) for a in args]

    def run(self, *args, timeout: float = ADB_TIMEOUT, check: bool = True, binary_output: bool = False):
        try:
            proc = self.runner(self._argv(args), capture_output=True, text=not binary_output, timeout=timeout)
        except FileNotFoundError:
            raise HarnessError("adb is not installed or not on PATH (Android SDK platform tools)") from None
        except subprocess.TimeoutExpired:
            raise HarnessError(f"adb {' '.join(map(str, args[:3]))} timed out after {timeout:.0f} s") from None
        if check and proc.returncode != 0:
            err = proc.stderr if isinstance(proc.stderr, str) else (proc.stderr or b"").decode("utf-8", "replace")
            raise HarnessError(f"adb {' '.join(map(str, args[:3]))} failed: {err.strip()[:300]}")
        return proc.stdout

    def shell(self, *args, timeout: float = ADB_TIMEOUT, check: bool = True) -> str:
        return self.run("shell", *args, timeout=timeout, check=check) or ""


# --- inventory -----------------------------------------------------------------------------------

def list_devices(runner=subprocess.run) -> list[dict]:
    """Parse `adb devices -l`; unauthorized and offline devices are listed with their state."""
    out = Adb(None, runner).run("devices", "-l", check=False) or ""
    found = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        fields = dict(p.split(":", 1) for p in parts[2:] if ":" in p)
        kind = "emulator" if serial.startswith("emulator-") else "physical"
        found.append({"serial": serial, "ref": device_ref(serial), "state": state, "model": fields.get("model", "").replace("_", " "),
                      "kind": kind, "transport": "usb" if "usb" in fields else ("tcp" if ":" in serial else "other")})
    return found


def props(adb: Adb) -> dict:
    return {"model": adb.shell("getprop", "ro.product.model").strip(),
            "os_version": adb.shell("getprop", "ro.build.version.release").strip(),
            "sdk": adb.shell("getprop", "ro.build.version.sdk").strip()}


# --- health (gate 28) ----------------------------------------------------------------------------

def battery(adb: Adb) -> dict:
    out = adb.shell("dumpsys", "battery")
    level = re.search(r"^\s*level:\s*(\d+)", out, re.M)
    status = re.search(r"^\s*status:\s*(\d+)", out, re.M)
    powered = any(re.search(rf"^\s*{k} powered:\s*true", out, re.M) for k in ("AC", "USB", "Wireless", "Dock"))
    return {"level": int(level.group(1)) if level else None, "charging": bool(status and status.group(1) in {"2", "5"}),
            "powered": powered}


def free_space_gb(adb: Adb) -> float | None:
    out = adb.shell("df", "-k", "/data")
    rows = [line.split() for line in out.splitlines()[1:] if line.strip()]
    for row in rows:
        if len(row) >= 4 and row[3].isdigit():
            return round(int(row[3]) / 1024 / 1024, 1)
    return None


def screen_state(adb: Adb) -> dict:
    window = adb.shell("dumpsys", "window")
    power = adb.shell("dumpsys", "power")
    keyguard = re.search(r"isKeyguardShowing=(true|false)", window) or re.search(r"mShowingLockscreen=(true|false)", window)
    awake = re.search(r"mWakefulness=(\w+)", power)
    return {"locked": bool(keyguard and keyguard.group(1) == "true"), "awake": bool(awake and awake.group(1) == "Awake")}


def developer_options(adb: Adb) -> bool:
    return adb.shell("settings", "get", "global", "development_settings_enabled").strip() == "1"


def wake_and_dismiss(adb: Adb) -> None:
    """Brief section 11: wake the screen and dismiss a swipe keyguard. A PIN or pattern still needs the tester."""
    adb.shell("input", "keyevent", "KEYCODE_WAKEUP")
    adb.shell("wm", "dismiss-keyguard", check=False)


def wifi_network(adb: Adb) -> str | None:
    out = adb.shell("cmd", "wifi", "status", check=False)
    match = re.search(r'connected to "([^"]+)"', out) or re.search(r'SSID: "?([^",]+)"?', out)
    return match.group(1) if match else None


# --- build info (brief section 15, "build-info") ------------------------------------------------

def build_info(adb: Adb, app_id: str) -> dict:
    out = adb.shell("dumpsys", "package", app_id)
    if f"Package [{app_id}]" not in out and "versionName=" not in out:
        raise HarnessError(f"{app_id} is not installed on the device")

    def field(name):
        match = re.search(rf"{name}=(\S+(?: \S+:\S+)?)", out)
        return match.group(1) if match else None
    flags = re.search(r"pkgFlags=\[([^\]]*)\]", out)
    return {"app_id": app_id, "version_name": field("versionName"), "version_code": field("versionCode"),
            "installed_at": field("firstInstallTime"), "updated_at": field("lastUpdateTime"),
            "debuggable": bool(flags and "DEBUGGABLE" in flags.group(1))}


# --- settings the run may change (recorded before and after) -------------------------------------

def get_global(adb: Adb, key: str) -> str | None:
    value = adb.shell("settings", "get", "global", key).strip()
    return None if value in {"", "null"} else value


def put_global(adb: Adb, key: str, value: str | None) -> None:
    if value is None:
        adb.shell("settings", "delete", "global", key)
    else:
        adb.shell("settings", "put", "global", key, value)


def set_stay_on(adb: Adb, on: bool) -> None:
    adb.shell("svc", "power", "stayon", "usb" if on else "false")


# --- evidence and logs ---------------------------------------------------------------------------

def device_epoch(adb: Adb) -> float:
    out = adb.shell("date", "+%s").strip()
    try:
        return float(out)
    except ValueError:
        raise HarnessError(f"unexpected device time {out[:40]!r}") from None


def screencap(adb: Adb, target: Path) -> Path:
    data = adb.run("exec-out", "screencap", "-p", binary_output=True)
    if not data or not data.startswith(b"\x89PNG"):
        raise HarnessError("screencap returned no PNG (a FLAG_SECURE screen gives empty captures, brief section 11)")
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def logcat(adb: Adb, since_epoch: float, buffers: str = "main,system,crash") -> str:
    """Dump log lines since a device epoch; lines start with the epoch (-v epoch) so the caller cuts the window."""
    return adb.run("logcat", "-d", "-v", "epoch", "-b", buffers, "-T", f"{since_epoch:.3f}", timeout=60, check=False) or ""


def pidof(adb: Adb, app_id: str) -> str | None:
    out = adb.shell("pidof", app_id, check=False).strip()
    return out or None


def launch(adb: Adb, app_id: str) -> None:
    adb.shell("monkey", "-p", app_id, "-c", "android.intent.category.LAUNCHER", "1", check=False)
