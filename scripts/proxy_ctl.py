"""proxy_ctl.py: route a test device through Proxyman and restore it (brief section 10, rule 14, gates 5 and 12).

Methods per platform (profile `platforms.<platform>.proxy_method`, decision 2026-11-30):
- `system`: the device proxy. Physical Android: `settings put global http_proxy <mac ip>:<port>`, restored to the
  exact value before (`:0` or none). The per-Wi-Fi proxy is a separate setting that `global http_proxy` does not
  show (brief section 11), so the Wi-Fi network is recorded too.
- `app_debug_menu`: frameworks such as Flutter ignore the system proxy; the executor sets host and port in the
  application's debug menu and confirms it here (`confirm`), and switches it off in its cleanup. The phone's
  global proxy stays untouched.
Proxyman rules created by a run are named `qa-<run_id>-<scenario>` and removed at cleanup through the Proxyman
MCP (`list_rules`, `delete_rule`, step 0 D1); without MCP they are listed for the tester.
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


def method_for(data: dict, platform: str) -> str:
    if not profile_mod.module_enabled(data, "proxy"):
        return "none"
    return (data.get("platforms", {}).get(platform) or {}).get("proxy_method") or "system"


def initial_state(adb: android.Adb, data: dict, platform: str) -> dict:
    method = method_for(data, platform)
    state = {"method": method, "status": "not_set", "network": android.wifi_network(adb), "before": None, "target": None,
             "after": None, "set_at": None, "restored_at": None}
    if method == "system":
        state["before"] = android.get_global(adb, "http_proxy")
    return state


def instructions(data: dict, platform: str, target: str | None) -> str:
    debug = (data.get("platforms", {}).get(platform) or {}).get("debug") or {}
    return (f"Open the debug menu ({debug.get('open') or 'see docs/debug-menus or the project profile'}), "
            f"set the proxy to {target} ({debug.get('proxy_setting') or 'proxy host:port field'}), note the value "
            "shown before, then confirm with python3 qa.py device proxy-confirm. Each time you set it again (an app that "
            "resets it on a restart) confirm again: the collector reads these times. In cleanup switch it off and "
            "confirm with --restored.")


def _record(proxy: dict, action: str, before: str | None, after: str | None) -> None:
    """Every change of the proxy in the run, in order: an app that resets its debug menu proxy on a restart gets it set
    again after every launch, and the collector reads these times for each case window (first demo, build step 3)."""
    proxy.setdefault("history", []).append({"at": iso(), "action": action, "before": before, "after": after})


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
    if proxy["method"] == "app_debug_menu":
        proxy["status"] = "pending_executor" if proxy["status"] != "set" else "set"
        proxy["note"] = instructions(data, platform, target)
        devices.save_session(run_dir, platform, session, root)
        return proxy
    devices._require_android(platform)
    adb = android.Adb(session["device"]["serial"], runner)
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
        devices.save_session(run_dir, platform, session, root)
        raise HarnessError(proxy["note"])
    proxy.update(status="set", after=after, set_at=iso())
    _record(proxy, "set", current, after)
    devices.save_session(run_dir, platform, session, root)
    return proxy


def confirm(run_dir: Path, platform: str, before: str | None = None, after: str | None = None, restored: bool = False,
            root: Path = ROOT) -> dict:
    """The executor confirms a debug menu proxy change it made (method app_debug_menu)."""
    session = devices.load_session(run_dir, platform, root)
    proxy = session["proxy"]
    if proxy["method"] != "app_debug_menu":
        raise HarnessError(f"proxy method is {proxy['method']}; only app_debug_menu changes are confirmed by the executor")
    if restored:
        if proxy["status"] not in {"set", "restore_pending", "pending_executor"}:
            raise HarnessError("the debug menu proxy was never set in this run")
        _record(proxy, "restored", proxy.get("after"), after or "off")
        proxy.update(status="restored", restored_at=iso(), after=after or "off")
    else:
        again = proxy["status"] in {"set", "restore_pending"}  # set again, e.g. after the app reset it on a restart
        _record(proxy, "set", before, after or proxy.get("target"))
        proxy.update(status="set", before=proxy.get("before") if again else before, after=after or proxy.get("target"),
                     set_at=iso())
    devices.save_session(run_dir, platform, session, root)
    return proxy


def restore(run_dir: Path, platform: str, root: Path = ROOT, runner=subprocess.run) -> str | None:
    """Restore the proxy. Returns a leftover for the executor or the tester, or None when nothing is left."""
    session = devices.load_session(run_dir, platform, root)
    proxy = session["proxy"]
    if proxy["status"] in {"not_set", "restored"} or proxy["method"] == "none":
        return None
    if proxy["method"] == "app_debug_menu":
        if proxy["status"] == "pending_executor":
            proxy["status"] = "restored"  # never confirmed as set; nothing to switch off
            proxy["note"] = "the executor did not confirm setting the debug proxy"
            devices.save_session(run_dir, platform, session, root)
            return None
        proxy["status"] = "restore_pending"
        devices.save_session(run_dir, platform, session, root)
        return "switch off the proxy in the application's debug menu (executor cleanup or the tester)"
    adb = android.Adb(session["device"]["serial"], runner)
    try:
        android.put_global(adb, "http_proxy", proxy["before"])
        now = android.get_global(adb, "http_proxy")
    except HarnessError as exc:
        return f"system proxy not restored ({exc}); set it back to {proxy['before'] or 'none'} in Settings"
    if now != proxy["before"]:
        return f"system proxy reads {now!r}, expected {proxy['before']!r}"
    _record(proxy, "restored", proxy.get("after"), now)
    proxy.update(status="restored", restored_at=iso())
    devices.save_session(run_dir, platform, session, root)
    return None


def network_check(run_dir: Path, platform: str, root: Path = ROOT, runner=subprocess.run, mcp_factory=None) -> dict:
    """Gate 5: Wi-Fi network and proxy of the phone, and whether Proxyman records. Run before a timeout conclusion."""
    session = devices.load_session(run_dir, platform, root)
    adb = android.Adb(session["device"]["serial"], runner)
    result = {"network": android.wifi_network(adb), "system_proxy": android.get_global(adb, "http_proxy"),
              "method": session["proxy"]["method"], "status": session["proxy"]["status"], "target": session["proxy"].get("target"),
              "proxyman": None}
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
