"""Fakes for build step 3 tests: adb, agent-device, Maestro, herdr, sips, gh and the Proxyman MCP, no device or network."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
SERIAL = "SERIAL123"


def done(stdout="", code=0, stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


class FakeDevice:
    """One Android phone behind adb, plus agent-device, Maestro, sips, ipconfig, git and gh."""

    def __init__(self, battery=80, locked=False, state="device", proxy=None, maestro_pass=True, runs=None):
        self.battery, self.locked, self.state = battery, locked, state
        self.settings = {"http_proxy": proxy, "stay_on_while_plugged_in": "0", "development_settings_enabled": "1"}
        self.maestro_pass = maestro_pass
        self.calls: list[list[str]] = []
        self.runs = runs or []
        self.epoch = 1_796_000_000.0

    def __call__(self, argv, **kwargs):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        tool = argv[0]
        if tool == "adb":
            return self.adb(argv[3:] if argv[1:2] == ["-s"] else argv[1:])
        if tool == "agent-device":
            if argv[1] == "snapshot":
                return done(json.dumps({"nodes": [{"label": "Notifications"}, {"label": "Order updates"}]}))
            if argv[1:3] == ["record", "start"]:
                Path(argv[3]).parent.mkdir(parents=True, exist_ok=True)
                Path(argv[3]).write_bytes(b"mp4")
            return done("{}")
        if tool == "maestro":
            out = Path(argv[argv.index("--output") + 1])
            failures = 0 if self.maestro_pass else 1
            out.write_text(f'<testsuites><testsuite tests="1" failures="{failures}" errors="0"><testcase name="f">'
                           + ("" if self.maestro_pass else '<failure message="Element not found: Order updates"/>')
                           + "</testcase></testsuite></testsuites>")
            return done("ok", 0 if self.maestro_pass else 1)
        if tool == "ipconfig":
            return done("192.168.1.10\n")
        if tool == "sips":
            source, target = Path(argv[1]), Path(argv[argv.index("--out") + 1])
            if source != target:
                shutil.copyfile(source, target)
            return done()
        if tool == "git":
            return done("", 0 if "deadbeef" not in " ".join(argv) else 1)
        if tool == "gh":
            return done(json.dumps({"workflow_runs": self.runs}))
        if tool == "osascript":
            return done()
        raise AssertionError(f"unexpected command {argv}")

    def adb(self, args):
        if args[:2] == ["devices", "-l"]:
            return done(f"List of devices attached\n{SERIAL}\t{self.state} usb:1-1 product:panther model:Pixel_7 device:panther\n")
        if args[:2] == ["exec-out", "screencap"]:
            return done(PNG)
        if args[0] == "logcat":
            base = self.epoch
            if "crash" == args[args.index("-b") + 1]:
                return done(f"  {base + 1:.3f}  100  100 E AndroidRuntime: FATAL EXCEPTION: main com.fixture.shop.staging\n"
                            f"  {base + 1:.3f}  100  100 E AndroidRuntime: \tat com.fixture.shop.Checkout.pay(Checkout.kt:12)\n"
                            f"  {base + 1:.3f}  100  100 E AndroidRuntime: \tat android.os.Handler.dispatch(Handler.java:1)\n")
            return done(f"  {base:.3f}  100  100 I flutter: start\n  {base + 2:.3f}  100  100 E flutter: Exception: boom\n"
                        f"  {base + 9999:.3f}  100  100 E flutter: outside the window\n")
        if args[0] in {"pull"}:
            Path(args[2]).write_bytes(b"mp4")
            return done()
        if args[0] != "shell":
            return done()
        cmd = args[1:]
        joined = " ".join(cmd)
        if cmd[:1] == ["getprop"]:
            return done({"ro.product.model": "Pixel 7", "ro.build.version.release": "17", "ro.build.version.sdk": "37"}[cmd[1]] + "\n")
        if joined == "dumpsys battery":
            return done(f"Current Battery Service state:\n  AC powered: true\n  status: 2\n  level: {self.battery}\n")
        if joined == "df -k /data":
            return done("Filesystem 1K-blocks Used Available Use% Mounted on\n/dev/block 115249236 51917112 63201052 46% /data\n")
        if joined == "dumpsys window":
            return done(f"    isKeyguardShowing={'true' if self.locked else 'false'}\n")
        if joined == "dumpsys power":
            return done("  mWakefulness=Awake\n")
        if cmd[:3] == ["settings", "get", "global"]:
            value = self.settings.get(cmd[3])
            return done(("null" if value is None else value) + "\n")
        if cmd[:3] == ["settings", "put", "global"]:
            self.settings[cmd[3]] = cmd[4]
            return done()
        if cmd[:3] == ["settings", "delete", "global"]:
            self.settings[cmd[3]] = None
            return done()
        if cmd[:3] == ["svc", "power", "stayon"]:
            self.settings["stay_on_while_plugged_in"] = "7" if cmd[3] == "usb" else "0"
            return done()
        if cmd[:2] == ["input", "keyevent"] or cmd[:2] == ["wm", "dismiss-keyguard"]:
            self.locked = False
            return done()
        if cmd[:2] == ["dumpsys", "package"]:
            return done(f"Packages:\n  Package [{cmd[2]}] (abc):\n    versionCode=22 minSdk=24\n    versionName=1.0.1\n"
                        "    firstInstallTime=2026-10-30 17:40:33\n    lastUpdateTime=2026-11-26 10:26:46\n"
                        "    pkgFlags=[ HAS_CODE ALLOW_BACKUP ]\n")
        if joined == "cmd wifi status":
            return done('Wifi is enabled\nWifi is connected to "QA-Net"\n')
        if cmd[:1] == ["date"]:
            return done(f"{int(self.epoch)}\n")
        if cmd[:1] == ["pidof"]:
            return done("1234\n")
        return done()


class FakeMCP:
    """Proxyman MCP client stand-in (context manager with call())."""

    def __init__(self, rules=None, fail_delete=(), har=None, error=False):
        self.rules = rules or []
        self.fail_delete = set(fail_delete)
        self.har = har
        self.error = error
        self.calls = []

    def __call__(self):
        return self

    def __enter__(self):
        if self.error:
            raise OSError("Proxyman is not running")
        return self

    def __exit__(self, *exc):
        return False

    def call(self, name, arguments=None):
        self.calls.append((name, arguments))
        if name == "get_proxy_status":
            return {"is_error": False, "text": "Proxy running on port 9090, recording on", "data": None}
        if name == "list_rules":
            return {"is_error": False, "text": "", "data": {"rules": self.rules}}
        if name == "delete_rule":
            return {"is_error": arguments["id"] in self.fail_delete, "text": "", "data": None}
        if name == "export_flows":
            if self.har is None:
                return {"is_error": True, "text": "no flows", "data": None}
            Path(arguments["path"]).write_text(json.dumps(self.har), encoding="utf-8")
            return {"is_error": False, "text": "exported", "data": None}
        raise AssertionError(name)


class FakeHerdr:
    """herdr CLI stand-in: panes, agents with a status and a session ID, notifications."""

    def __init__(self, protocol=22, start_error=None, screen="", shown=False):
        self.protocol, self.start_error, self.screen, self.shown = protocol, start_error, screen, shown
        self.agents: dict[str, dict] = {}
        self.panes = 0
        self.calls: list[list[str]] = []
        self.prompts: list[tuple[str, str]] = []
        self.after_prompt = "working"

    def __call__(self, argv, **kwargs):
        argv = [str(a) for a in argv]
        if argv[1] == "--session":
            argv = argv[:1] + argv[3:]
        self.calls.append(argv)
        cmd = argv[1:]
        if cmd[:2] == ["status", "--json"]:
            return done(json.dumps({"server": {"running": True, "protocol": self.protocol, "version": "0.9.5"}}))
        if cmd[:2] == ["pane", "split"]:
            self.panes += 1
            return done(json.dumps({"id": "x", "result": {"pane": {"pane_id": f"w1:p{self.panes + 1}"}}}))
        if cmd[:2] == ["agent", "start"]:
            if self.start_error:
                return done("", 1, json.dumps({"error": {"code": self.start_error, "message": "blocked during startup"}}))
            self.agents[cmd[2]] = {"status": "idle", "session": "s-1", "pane": cmd[cmd.index("--pane") + 1]}
            return done(json.dumps({"result": {"agent": {"agent_status": "idle"}}}))
        if cmd[:2] == ["agent", "get"]:
            agent = self.agents.get(cmd[2])
            if agent is None:
                return done("", 1, json.dumps({"error": {"code": "agent_not_found", "message": "no agent"}}))
            return done(json.dumps({"result": {"agent": {"agent_status": agent["status"], "pane_id": agent["pane"],
                                                         "agent_session": {"value": agent["session"]}}}}))
        if cmd[:2] == ["agent", "prompt"]:
            agent = self.agents[cmd[2]]
            self.prompts.append((cmd[2], cmd[3]))
            if cmd[3] == "/clear":
                agent["session"] = f"s-{len(self.prompts) + 1}"
            else:
                agent["status"] = self.after_prompt
            return done(json.dumps({"result": {"type": "ok"}}))
        if cmd[:2] == ["agent", "send-keys"]:
            if cmd[2] in self.agents:
                self.agents[cmd[2]]["status"] = "idle"
            return done(json.dumps({"result": {"type": "ok"}}))
        if cmd[:2] == ["agent", "read"]:
            return done(self.screen)
        if cmd[:2] == ["pane", "close"] or cmd[:2] == ["pane", "run"]:
            return done(json.dumps({"result": {"type": "ok"}}))
        if cmd[:2] == ["notification", "show"]:
            return done(json.dumps({"result": {"shown": self.shown, "reason": None if self.shown else "no_foreground_client"}}))
        raise AssertionError(f"unexpected herdr call {argv}")
