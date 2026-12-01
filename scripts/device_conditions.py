"""device_conditions.py: device conditions of a fault attack, set and restored by script (brief section 11, rule 14).

`python3 qa.py device condition <run> --platform <p> <condition> <value> [--target simulator]` sets one condition and
records the value before and after in the device session (`settings`, key `condition:<name>`); `--restore` puts the
value before back, and device release restores whatever is still changed (gate 12).

Conditions and how each target gets them (commands checked in build step 4, decision log Y-checks):

| Condition | Android (adb) | iPhone (CoreDevice) | iOS simulator |
| --- | --- | --- | --- |
| airplane | cmd connectivity airplane-mode | executor in Control Center (agent-device), confirmed | not available: the simulator uses the Mac's network |
| dark_mode | cmd uimode night | devicectl device settings appearance --mode | simctl ui appearance |
| text_size | settings put system font_scale | devicectl device settings appearance --text-size | simctl ui content_size |
| rotation | settings accelerometer_rotation, user_rotation | devicectl device orientation set | agent-device orientation |
| language | cmd locale set-app-locales <app> (app language) | launch arguments -AppleLanguages through devicectl | launch arguments through simctl |
| slow_network | emulator: adb emu network speed; phone: Proxyman rule (build step 8) | Proxyman rule (build step 8) | Proxyman rule (build step 8) |

A condition the script cannot set returns the steps for the executor, who confirms the change with `--confirm`; the
record then says `by: executor`. Language is an app launch argument on iOS, not a device setting: its restore is a
relaunch without the argument.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from scripts import android, devices, ios
from scripts.common import ROOT, HarnessError

CONDITIONS = ("airplane", "dark_mode", "text_size", "rotation", "language", "slow_network")
DEFAULTS = {"airplane": "on", "dark_mode": "dark", "text_size": "extra-extra-large", "rotation": "landscape",
            "language": "pl", "slow_network": "gsm"}
ANDROID_FONT = {"extra-small": "0.85", "small": "0.9", "medium": "1.0", "large": "1.0", "extra-large": "1.15",
                "extra-extra-large": "1.3", "extra-extra-extra-large": "1.5"}
LATER = "Proxyman rules arrive in build step 8; until then the case is BLOCKED with this reason"


class ExecutorStep(Exception):
    """The script cannot set this condition on this target; the message is the executor's instruction."""


def key(condition: str) -> str:
    return f"condition:{condition}"


def _check(condition: str) -> None:
    if condition not in CONDITIONS:
        raise HarnessError(f"Unknown condition {condition!r}; one of: {', '.join(CONDITIONS)}")


# --- Android -------------------------------------------------------------------------------------

def _android_read(adb: android.Adb, condition: str, app_id: str, emulator: bool) -> str | None:
    if condition == "airplane":
        return "on" if adb.shell("settings", "get", "global", "airplane_mode_on").strip() == "1" else "off"
    if condition == "dark_mode":
        match = re.search(r"Night mode:\s*(\w+)", adb.shell("cmd", "uimode", "night"))
        return {"yes": "dark", "no": "light"}.get(match.group(1), match.group(1)) if match else None
    if condition == "text_size":
        value = adb.shell("settings", "get", "system", "font_scale").strip()
        return None if value in {"", "null"} else value
    if condition == "rotation":
        auto = adb.shell("settings", "get", "system", "accelerometer_rotation").strip()
        user = adb.shell("settings", "get", "system", "user_rotation").strip()
        return f"auto={auto},user={user}"
    if condition == "language":
        match = re.search(r"are \[([^\]]*)\]", adb.shell("cmd", "locale", "get-app-locales", app_id))
        return match.group(1) if match else ""
    if condition == "slow_network":
        if not emulator:
            raise ExecutorStep(f"slow network on a physical Android phone needs a Proxyman delay rule. {LATER}")
        return "unknown"  # the emulator console does not report the current speed; restore sets full speed
    raise HarnessError(condition)


def _android_write(adb: android.Adb, condition: str, value: str, app_id: str) -> None:
    if condition == "airplane":
        adb.shell("cmd", "connectivity", "airplane-mode", "enable" if value == "on" else "disable")
    elif condition == "dark_mode":
        adb.shell("cmd", "uimode", "night", {"dark": "yes", "light": "no"}.get(value, value))
    elif condition == "text_size":
        adb.shell("settings", "put", "system", "font_scale", ANDROID_FONT.get(value, value))
    elif condition == "rotation":
        if value.startswith("auto="):
            auto, user = (part.split("=", 1)[1] for part in value.split(","))
        else:
            auto, user = "0", {"portrait": "0", "landscape": "1", "landscape-left": "1", "portrait-upside-down": "2",
                               "landscape-right": "3"}.get(value, value)
        adb.shell("settings", "put", "system", "accelerometer_rotation", auto)
        adb.shell("settings", "put", "system", "user_rotation", user)
    elif condition == "language":
        adb.shell("cmd", "locale", "set-app-locales", app_id, "--locales", value or "''")  # '' reaches the device shell
    elif condition == "slow_network":
        adb.run("emu", "network", "speed", "full" if value in {"unknown", "full"} else value)


def _android_value(condition: str, value: str) -> str:
    """The value as the read-back reports it, to compare after a write."""
    if condition == "text_size":
        return ANDROID_FONT.get(value, value)
    if condition == "rotation" and not value.startswith("auto="):
        user = {"portrait": "0", "landscape": "1", "landscape-left": "1", "portrait-upside-down": "2",
                "landscape-right": "3"}.get(value, value)
        return f"auto=0,user={user}"
    return value


# --- iOS -----------------------------------------------------------------------------------------

def _ios_read(runner, udid: str, simulator: bool, condition: str) -> str | None:
    if condition == "airplane":
        if simulator:
            raise HarnessError("Airplane mode does not exist on the simulator: it uses the Mac's network. Use a Proxyman "
                               f"block rule for the API host instead. {LATER}")
        raise ExecutorStep("Turn airplane mode on the iPhone in Control Center with agent-device (swipe down from the top "
                           "right corner, tap the airplane button, check it is highlighted, close Control Center), then "
                           "confirm: python3 qa.py device condition <run> --platform ios airplane on --confirm")
    if condition == "dark_mode":
        return ios.sim_ui(runner, udid, "appearance") if simulator else ios.appearance(runner, udid)["mode"]
    if condition == "text_size":
        return ios.sim_ui(runner, udid, "content_size") if simulator else ios.appearance(runner, udid)["text_size"]
    if condition == "rotation":
        if simulator:
            return "portrait"  # simctl cannot read it; agent-device sets it and the restore goes back to portrait
        return ios.orientation(runner, udid)
    if condition == "language":
        return "system"
    if condition == "slow_network":
        raise ExecutorStep(f"slow network on iOS needs a Proxyman delay rule. {LATER}")
    raise HarnessError(condition)


def _ios_write(runner, udid: str, simulator: bool, condition: str, value: str, app_id: str) -> None:
    if condition == "dark_mode":
        ios.sim_ui(runner, udid, "appearance", value) if simulator else ios.set_appearance(runner, udid, mode=value)
    elif condition == "text_size":
        ios.sim_ui(runner, udid, "content_size", value) if simulator else ios.set_appearance(runner, udid, text_size=value)
    elif condition == "rotation":
        if simulator:
            name = {"landscape": "landscape-left", "portrait": "portrait"}.get(value, value)
            ios.run(runner, ["agent-device", "orientation", name, "--platform", "ios", "--udid", udid])
        else:
            ios.set_orientation(runner, udid, {"landscape": "landscapeLeft", "portrait": "portrait"}.get(value, value))
    elif condition == "language":
        args = [] if value == "system" else ["-AppleLanguages", f"({value})", "-AppleLocale", value]
        ios.sim_launch(runner, udid, app_id, args) if simulator else ios.launch(runner, udid, app_id, args)


def _ios_value(condition: str, value: str) -> str:
    if condition == "rotation":
        return {"landscape": "landscapeLeft", "portrait": "portrait"}.get(value, value)
    return value


# --- public --------------------------------------------------------------------------------------

def _context(run_dir: Path, platform: str, target: str, root: Path, runner):
    session = devices.load_session(run_dir, platform, root)
    if platform == "ios":
        udid, simulator = devices.target_udid(session, target)
        # the simulator runs the harness build of the same app (build_sim.py); its app ID is the phone's
        return session, {"udid": udid, "simulator": simulator, "app_id": session["build"]["app_id"]}
    return session, {"adb": android.Adb(session["device"]["serial"], runner), "app_id": session["build"]["app_id"],
                     "emulator": session["device"]["kind"] == "emulator"}


def read(run_dir: Path, platform: str, condition: str, target: str = "phone", root: Path = ROOT, runner=subprocess.run) -> str | None:
    _check(condition)
    _, ctx = _context(run_dir, platform, target, root, runner)
    if platform == "ios":
        return _ios_read(runner, ctx["udid"], ctx["simulator"], condition)
    return _android_read(ctx["adb"], condition, ctx["app_id"], ctx["emulator"])


def set_condition(run_dir: Path, platform: str, condition: str, value: str | None = None, target: str = "phone",
                  root: Path = ROOT, runner=subprocess.run) -> dict:
    """Set a condition and record it. Raises ExecutorStep when the executor has to do it on the device."""
    _check(condition)
    value = value or DEFAULTS[condition]
    _, ctx = _context(run_dir, platform, target, root, runner)
    if platform == "ios":
        before = _ios_read(runner, ctx["udid"], ctx["simulator"], condition)
        _ios_write(runner, ctx["udid"], ctx["simulator"], condition, value, ctx["app_id"])
        after = value if condition in {"language", "rotation"} and ctx["simulator"] or condition == "language" \
            else _ios_read(runner, ctx["udid"], ctx["simulator"], condition)
        expected = _ios_value(condition, value)
    else:
        before = _android_read(ctx["adb"], condition, ctx["app_id"], ctx["emulator"])
        _android_write(ctx["adb"], condition, value, ctx["app_id"])
        after = value if condition == "slow_network" else _android_read(ctx["adb"], condition, ctx["app_id"], ctx["emulator"])
        expected = _android_value(condition, value)
    entry = devices.note(run_dir, platform, key(condition), before, after, by="script", root=root, target=target,
                         text=f"set {condition} {value}")
    if after != expected:
        raise HarnessError(f"{condition} reads {after!r} after setting {value!r}; recorded, restore it with --restore")
    return entry


def confirm(run_dir: Path, platform: str, condition: str, before: str, after: str, target: str = "phone",
            restored: bool = False, root: Path = ROOT) -> dict:
    """The executor confirms a condition it set or restored on the device itself (iPhone airplane mode)."""
    _check(condition)
    return devices.note(run_dir, platform, key(condition), before, after, by="executor", restored=restored, root=root,
                        target=target, text=f"{'restored' if restored else 'set'} {condition} on the device by the executor")


def restore(run_dir: Path, platform: str, condition: str, target: str = "phone", root: Path = ROOT,
            runner=subprocess.run) -> dict:
    """Put back the value recorded before the first change (rule 14)."""
    _check(condition)
    session, ctx = _context(run_dir, platform, target, root, runner)
    entry = next((s for s in session["settings"] if s["key"] == key(condition) and not s["restored"]
                  and s.get("target", "phone") == target), None)
    if entry is None:
        return {"key": key(condition), "restored": True, "note": "never changed"}
    if entry["by"] == "executor":
        raise ExecutorStep(f"{condition} was changed on the device by the executor; set it back to {entry['before']!r} the "
                           f"same way and confirm with --confirm --restore")
    before = entry["before"]
    if platform == "ios":
        _ios_write(runner, ctx["udid"], ctx["simulator"], condition, before or "system", ctx["app_id"])
        now = before if condition in {"language", "rotation"} and ctx["simulator"] or condition == "language" \
            else _ios_read(runner, ctx["udid"], ctx["simulator"], condition)
    else:
        if condition == "slow_network":
            _android_write(ctx["adb"], condition, "full", ctx["app_id"])
            now = before
        else:
            _android_write(ctx["adb"], condition, before if before is not None else "", ctx["app_id"])
            now = _android_read(ctx["adb"], condition, ctx["app_id"], ctx["emulator"])
    if now != before:
        raise HarnessError(f"{condition} reads {now!r} after restoring {before!r}; restore it on the device and confirm")
    return devices.note(run_dir, platform, key(condition), None, None, by="script", restored=True, root=root, target=target)


def restore_all(run_dir: Path, platform: str, root: Path = ROOT, runner=subprocess.run) -> list[str]:
    """Restore every condition still changed on the platform's devices; leftovers are returned for the tester."""
    session = devices.load_session(run_dir, platform, root)
    leftovers = []
    for entry in [s for s in session["settings"] if s["key"].startswith("condition:") and not s["restored"]]:
        condition, target = entry["key"].split(":", 1)[1], entry.get("target", "phone")
        try:
            restore(run_dir, platform, condition, target, root, runner)
        except (HarnessError, ExecutorStep) as exc:
            leftovers.append(f"{condition} on the {target}: {exc}")
    return leftovers
