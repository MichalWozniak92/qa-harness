"""proxy_ctl.py: route a test device through Proxyman and restore it (brief section 10, rule 14, gates 5 and 12).

Methods per platform (profile `platforms.<platform>.proxy_method`, decision 2026-11-30):
- `system`: the device proxy. Physical Android: `settings put global http_proxy <mac ip>:<port>`, restored to the
  exact value before (`:0` or none). The per-Wi-Fi proxy is a separate setting that `global http_proxy` does not
  show (brief section 11), so the Wi-Fi network is recorded too.
- `app_debug_menu`: frameworks such as Flutter ignore the system proxy; the executor sets host and port in the
  application's debug menu and confirms it here (`confirm`), and switches it off in its cleanup. The phone's
  global proxy stays untouched. The same holds for iOS and its simulator (build step 4).
- `system` on the physical iPhone: the executor sets the Wi-Fi proxy in Settings with agent-device (Wi-Fi > network >
  Configure Proxy > Manual > server and port > Save; restore Off), with the labels of the phone's language, and
  confirms it like a debug menu change (brief section 10). On the simulator the Mac's system proxy, which Proxyman
  sets, applies; nothing changes on the simulator itself.
- `app_debug_menu+system` (decision 2026-12-04, 0.5.10): both together on the phone, because the app's own traffic
  ignores the system proxy while native SDKs (analytics, consent, messaging) use only the system proxy. The debug menu
  stays the main record (`proxy`); the system proxy is its `system_proxy` part: on Android the script sets and restores
  `global http_proxy`, on the iPhone the executor sets the Wi-Fi proxy and confirms it with `--channel system`.
A change the tester made by hand (e.g. switched the debug menu proxy off after the run) is confirmed with
`--by tester`, so the session records it instead of listing it as a leftover.
Proxyman rules of a run are handled by `proxyman_rules.py` (`python3 qa.py proxy rule ...`, 0.5.10); `run_rules`
stays for the name-prefix scan.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from scripts import android, devices, profile as profile_mod
from scripts.common import ROOT, HarnessError, iso

PROXYMAN_MCP = "/Applications/Proxyman.app/Contents/MacOS/mcp-server"


def mac_ip(runner=subprocess.run) -> str | None:
    for interface in ("en0", "en1"):
        proc = runner(["ipconfig", "getifaddr", interface], capture_output=True, text=True, timeout=10)
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    return None


COMBINED = "app_debug_menu+system"


def method_for(data: dict, platform: str) -> str:
    if not profile_mod.module_enabled(data, "proxy"):
        return "none"
    return (data.get("platforms", {}).get(platform) or {}).get("proxy_method") or "system"


def _blank(method: str, network: str | None) -> dict:
    return {"method": method, "status": "not_set", "network": network, "before": None, "target": None, "after": None,
            "set_at": None, "restored_at": None}


def initial_state(adb: android.Adb | None, data: dict, platform: str) -> dict:
    """adb is None for iOS: the Wi-Fi network and proxy of an iPhone are read by the executor in Settings."""
    method = method_for(data, platform)
    network = android.wifi_network(adb) if adb else None
    state = _blank("app_debug_menu" if method == COMBINED else method, network)
    if method == "system" and adb is not None:
        state["before"] = android.get_global(adb, "http_proxy")
    if method == COMBINED:
        state["system_proxy"] = _blank("system", network)
        if adb is not None:
            state["system_proxy"]["before"] = android.get_global(adb, "http_proxy")
    return state


def executor_confirms(platform: str, method: str) -> bool:
    return method in {"app_debug_menu", COMBINED} or (platform == "ios" and method == "system")


def channels(proxy: dict) -> list[tuple[str, dict]]:
    """The proxy records of a session: the main one and, with app_debug_menu+system, its system part."""
    found = [(proxy["method"], proxy)]
    if proxy.get("system_proxy"):
        found.append(("system", proxy["system_proxy"]))
    return found


def open_channels(proxy: dict) -> list[str]:
    """Channels still set or waiting for their restore (gate 12)."""
    return [name for name, record in channels(proxy) if record.get("status") in {"set", "restore_pending"}]


def instructions(data: dict, platform: str, target: str | None, method: str = "app_debug_menu",
                 with_system: bool = False) -> str:
    if with_system:
        system = (instructions(data, "ios", target, "system").replace("python3 qa.py device proxy-confirm",
                                                                      "python3 qa.py device proxy-confirm --channel system")
                  if platform == "ios" else
                  "The phone's system proxy is set by the superagent's script (python3 qa.py device proxy set); leave it.")
        return ("Two proxies on this phone (debug menu for the app's own traffic, system proxy for native SDKs). "
                + instructions(data, platform, target, "app_debug_menu") + " System proxy: " + system)
    if platform == "ios" and method == "system":
        language = (data.get("platforms", {}).get("ios") or {}).get("settings_language", "en")
        return (f"On the iPhone open Settings > Wi-Fi > (i) of the current network > Configure Proxy > Manual, set server and "
                f"port to {target}, Save (labels of the phone's language: {language}); note the value shown before, then "
                "confirm with python3 qa.py device proxy-confirm. In cleanup set Configure Proxy back to the value before "
                "(usually Off) and confirm with --restored. The proxy is stored per Wi-Fi network (brief section 11).")
    debug = (data.get("platforms", {}).get(platform) or {}).get("debug") or {}
    return (f"Open the debug menu ({debug.get('open') or 'see docs/debug-menus or the project profile'}), "
            f"set the proxy to {target} ({debug.get('proxy_setting') or 'proxy host:port field'}), note the value "
            "shown before, then confirm with python3 qa.py device proxy-confirm. Each time you set it again (an app that "
            "resets it on a restart) confirm again: the collector reads these times. In cleanup switch it off and "
            "confirm with --restored.")


def _record(proxy: dict, action: str, before: str | None, after: str | None, by: str | None = None) -> None:
    """Every change of the proxy in the run, in order: an app that resets its debug menu proxy on a restart gets it set
    again after every launch, and the collector reads these times for each case window (first demo, build step 3)."""
    entry = {"at": iso(), "action": action, "before": before, "after": after}
    if by:
        entry["by"] = by
    proxy.setdefault("history", []).append(entry)


def _set_android_system(adb: android.Adb, proxy: dict, target: str, force: bool) -> None:
    current = android.get_global(adb, "http_proxy")
    if current not in (None, ":0", target) and not force:
        raise HarnessError(f"The phone already has a system proxy {current!r} that this run did not set; ask the tester "
                           "before changing it (brief section 11), then repeat with --force")
    if proxy["status"] != "set":
        proxy["before"] = current
    android.put_global(adb, "http_proxy", target)
    after = android.get_global(adb, "http_proxy")
    if after != target:
        proxy.update(status="failed", note=f"http_proxy reads {after!r} after setting {target}")
        raise HarnessError(proxy["note"])
    proxy.update(status="set", after=after, set_at=iso(), target=target)
    _record(proxy, "set", current, after, "script")


def set_proxy(run_dir: Path, platform: str, root: Path = ROOT, runner=subprocess.run, force: bool = False) -> dict:
    data = profile_mod.load(root)
    session = devices.load_session(run_dir, platform, root)
    proxy = session["proxy"]
    if proxy["method"] == "none":
        proxy["note"] = "proxy module off; device traffic is not captured"
        devices.save_session(run_dir, platform, session, root)
        return proxy
    ip = mac_ip(runner)
    if not ip:
        raise HarnessError("The Mac has no Wi-Fi address (ipconfig getifaddr en0); the phone cannot reach Proxyman")
    target = f"{ip}:{data.get('proxyman', {}).get('port', 9090)}"
    proxy["target"] = target
    system = proxy.get("system_proxy")
    if system is not None:  # app_debug_menu+system: the script sets Android's system proxy, the executor the rest
        system["target"] = target
        try:
            if platform == "android":
                _set_android_system(android.Adb(session["device"]["serial"], runner), system, target, force)
            elif system["status"] != "set":
                system["status"] = "pending_executor"
        finally:
            devices.save_session(run_dir, platform, session, root)
    if executor_confirms(platform, proxy["method"]):
        proxy["status"] = "pending_executor" if proxy["status"] != "set" else "set"
        proxy["note"] = instructions(data, platform, target, proxy["method"], with_system=system is not None)
        devices.save_session(run_dir, platform, session, root)
        return proxy
    devices._require_android(platform)
    adb = android.Adb(session["device"]["serial"], runner)
    try:
        _set_android_system(adb, proxy, target, force)
    finally:
        devices.save_session(run_dir, platform, session, root)
    return proxy


def confirm(run_dir: Path, platform: str, before: str | None = None, after: str | None = None, restored: bool = False,
            root: Path = ROOT, channel: str = "app", by: str = "executor") -> dict:
    """The executor confirms a proxy change it made on the device (debug menu, or the iPhone's Wi-Fi settings); the
    tester confirms a change made by hand (`by="tester"`, 0.5.10), e.g. a debug menu proxy switched off after the run.
    `channel="system"` is the system part of app_debug_menu+system."""
    if by not in {"executor", "tester"}:
        raise HarnessError("--by is executor or tester")
    session = devices.load_session(run_dir, platform, root)
    proxy = session["proxy"]
    if channel == "system":
        if proxy.get("system_proxy") is None:
            raise HarnessError(f"proxy method is {proxy['method']} without a system part (proxy_method app_debug_menu+system)")
        if platform == "android" and by != "tester":
            raise HarnessError("Android's system proxy is set and restored by script (python3 qa.py device proxy set|restore); "
                               "only a change the tester made by hand is confirmed")
        record = proxy["system_proxy"]
    elif channel == "app":
        record = proxy
        if not executor_confirms(platform, proxy["method"]) and by != "tester":
            raise HarnessError(f"proxy method is {proxy['method']}; only changes the executor makes on the device are confirmed")
    else:
        raise HarnessError("--channel is app or system")
    if restored:
        if record["status"] not in {"set", "restore_pending", "pending_executor"}:
            raise HarnessError(f"the {'system' if channel == 'system' else proxy['method']} proxy was never set in this run")
        _record(record, "restored", record.get("after"), after or "off", by)
        record.update(status="restored", restored_at=iso(), after=after or "off", restored_by=by)
    else:
        again = record["status"] in {"set", "restore_pending"}  # set again, e.g. after the app reset it on a restart
        _record(record, "set", before, after or record.get("target"), by)
        record.update(status="set", before=record.get("before") if again else before, after=after or record.get("target"),
                      set_at=iso())
    devices.save_session(run_dir, platform, session, root)
    return proxy


def restore(run_dir: Path, platform: str, root: Path = ROOT, runner=subprocess.run) -> str | None:
    """Restore the proxy (both parts of app_debug_menu+system). Returns the leftovers for the executor or the tester,
    or None when nothing is left."""
    left = [_restore_system(run_dir, platform, root, runner), _restore_main(run_dir, platform, root, runner)]
    left = [item for item in left if item]
    return "; ".join(left) if left else None


def _restore_system(run_dir: Path, platform: str, root: Path, runner) -> str | None:
    session = devices.load_session(run_dir, platform, root)
    system = session["proxy"].get("system_proxy")
    if system is None or system["status"] in {"not_set", "restored"}:
        return None
    if system["status"] == "pending_executor":
        system.update(status="restored", note="the executor did not confirm setting the system proxy")
        devices.save_session(run_dir, platform, session, root)
        return None
    if platform == "ios":
        system["status"] = "restore_pending"
        devices.save_session(run_dir, platform, session, root)
        return (f"set the iPhone's Wi-Fi proxy back to {system.get('before') or 'Off'} in Settings (executor cleanup with "
                "--channel system, or the tester with --by tester)")
    adb = android.Adb(session["device"]["serial"], runner)
    try:
        android.put_global(adb, "http_proxy", system["before"])
        now = android.get_global(adb, "http_proxy")
    except HarnessError as exc:
        return f"system proxy not restored ({exc}); set it back to {system['before'] or 'none'} in Settings"
    if now != system["before"]:
        return f"system proxy reads {now!r}, expected {system['before']!r}"
    _record(system, "restored", system.get("after"), now, "script")
    system.update(status="restored", restored_at=iso(), restored_by="script")
    devices.save_session(run_dir, platform, session, root)
    return None


def _restore_main(run_dir: Path, platform: str, root: Path, runner) -> str | None:
    session = devices.load_session(run_dir, platform, root)
    proxy = session["proxy"]
    if proxy["status"] in {"not_set", "restored"} or proxy["method"] == "none":
        return None
    if executor_confirms(platform, proxy["method"]):
        if proxy["status"] == "pending_executor":
            proxy["status"] = "restored"  # never confirmed as set; nothing to switch off
            proxy["note"] = "the executor did not confirm setting the proxy"
            devices.save_session(run_dir, platform, session, root)
            return None
        proxy["status"] = "restore_pending"
        devices.save_session(run_dir, platform, session, root)
        if proxy["method"] == "system":
            return (f"set the iPhone's Wi-Fi proxy back to {proxy.get('before') or 'Off'} in Settings (executor cleanup or "
                    "the tester, then python3 qa.py device proxy-confirm <run> --platform ios --restored --by tester)")
        return ("switch off the proxy in the application's debug menu (executor cleanup, or the tester and then python3 "
                f"qa.py device proxy-confirm <run> --platform {platform} --restored --by tester)")
    adb = android.Adb(session["device"]["serial"], runner)
    try:
        android.put_global(adb, "http_proxy", proxy["before"])
        now = android.get_global(adb, "http_proxy")
    except HarnessError as exc:
        return f"system proxy not restored ({exc}); set it back to {proxy['before'] or 'none'} in Settings"
    if now != proxy["before"]:
        return f"system proxy reads {now!r}, expected {proxy['before']!r}"
    _record(proxy, "restored", proxy.get("after"), now, "script")
    proxy.update(status="restored", restored_at=iso(), restored_by="script")
    devices.save_session(run_dir, platform, session, root)
    return None


def network_check(run_dir: Path, platform: str, root: Path = ROOT, runner=subprocess.run, mcp_factory=None) -> dict:
    """Gate 5: Wi-Fi network and proxy of the phone, and whether Proxyman records. Run before a timeout conclusion."""
    session = devices.load_session(run_dir, platform, root)
    if platform == "ios":
        network, system_proxy = session["proxy"].get("network"), "read in Settings by the executor"
    else:
        adb = android.Adb(session["device"]["serial"], runner)
        network, system_proxy = android.wifi_network(adb), android.get_global(adb, "http_proxy")
    result = {"network": network, "system_proxy": system_proxy,
              "method": session["proxy"]["method"], "status": session["proxy"]["status"], "target": session["proxy"].get("target"),
              "proxyman": None}
    if session["proxy"].get("system_proxy"):
        result["system_proxy_status"] = session["proxy"]["system_proxy"]["status"]
    if session["proxy"]["method"] != "none":
        try:
            with (mcp_factory or _mcp)() as client:
                answer = client.call("get_proxy_status")
            result["proxyman"] = "error" if answer["is_error"] else (answer["text"] or "").strip()[:300]
        except Exception as exc:  # noqa: BLE001 - reported, not raised: the check informs the tester
            result["proxyman"] = f"unavailable: {exc}"
    return result


def _mcp():
    from scripts.mcp_stdio import StdioClient
    if not Path(PROXYMAN_MCP).exists():
        raise HarnessError("Proxyman is not installed")
    return StdioClient([PROXYMAN_MCP], timeout=30)


def run_rules(run_id: str, delete: bool = True, mcp_factory=None) -> dict:
    """Find Proxyman rules named qa-<run_id>-* and delete them (gate 12). Leftovers are listed for the tester."""
    prefix = f"qa-{run_id}"
    try:
        with (mcp_factory or _mcp)() as client:
            answer = client.call("list_rules")
            rules = _rules(answer)
            mine = [r for r in rules if str(r.get("name", "")).startswith(prefix)]
            deleted, failed = [], []
            for rule in mine if delete else []:
                result = client.call("delete_rule", {"id": rule.get("id"), "rule_type": rule.get("rule_type") or rule.get("type")})
                (failed if result["is_error"] else deleted).append(rule.get("name"))
    except Exception as exc:  # noqa: BLE001
        return {"status": "unavailable", "detail": str(exc), "deleted": [], "left": [f"check Proxyman for rules named {prefix}-*"]}
    return {"status": "ok" if not failed else "partial", "found": [r.get("name") for r in mine], "deleted": deleted,
            "left": [f"delete Proxyman rule {name}" for name in (failed if delete else [r.get("name") for r in mine])]}


def _rules(answer: dict) -> list[dict]:
    data = answer.get("data")
    if isinstance(data, dict):
        for key in ("rules", "items", "data"):
            if isinstance(data.get(key), list):
                return data[key]
        return [r for group in data.values() if isinstance(group, list) for r in group if isinstance(r, dict)]
    return data if isinstance(data, list) else []
