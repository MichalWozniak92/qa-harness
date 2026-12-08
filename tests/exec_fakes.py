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


UDID = "00008150-000AAAA"
SIM = "SIM-UDID-1"


class FakeIPhone(FakeDevice):
    """The Android fakes plus one physical iPhone (CoreDevice, libimobiledevice) and one iOS simulator (simctl)."""

    def __init__(self, *args, ios_battery=80, ios_locked=False, connected=True, dev_mode=True, devtools=True,
                 app_installed=True, sim_state="Shutdown", sim_app=False, runner_app=True, reachable=False,
                 tunnel_fails=False, usb=None, flaky_reads=0, **kwargs):
        super().__init__(*args, **kwargs)
        self.ios_battery, self.ios_locked, self.connected, self.dev_mode = ios_battery, ios_locked, connected, dev_mode
        # CoreDevice link: `connected` = tunnel up; `reachable` = CoreDevice reaches the phone without a tunnel yet (a
        # devicectl device command raises it unless `tunnel_fails`); `usb` = usbmuxd sees it (idevice_id -l)
        self.reachable, self.tunnel_fails = reachable, tunnel_fails
        self.usb = (connected or reachable) if usb is None else usb
        self.flaky_reads = flaky_reads  # device info reads that first fail as over Wi-Fi after an idle tunnel (0.7.4)
        self.devtools, self.app_installed, self.sim_state, self.sim_app = devtools, app_installed, sim_state, sim_app
        self.runner_app = runner_app
        self.appearance = {"userInterfaceStyle": "light", "textSize": "large"}
        self.orientation = "portrait"
        self.sim_ui = {"appearance": "light", "content_size": "large"}
        self.crashes: list[dict] = []
        self.running = False
        self.launch_args: list[list[str]] = []

    def __call__(self, argv, **kwargs):
        argv = [str(a) for a in argv]
        if argv[:2] == ["xcrun", "devicectl"]:
            self.calls.append(argv)
            return self.devicectl(argv[2:])
        if argv[:2] == ["xcrun", "simctl"]:
            self.calls.append(argv)
            return self.simctl(argv[2:])
        if argv[0] == "ideviceinfo":
            self.calls.append(argv)
            domain = argv[argv.index("-q") + 1]
            if domain == "com.apple.mobile.battery":
                return done(f"BatteryCurrentCapacity: {self.ios_battery}\nBatteryIsCharging: true\nExternalConnected: true\n")
            return done("AmountDataAvailable: 188600549376\nTotalDiskCapacity: 256000000000\n")
        if argv[0] == "idevice_id":
            self.calls.append(argv)
            return done(f"{UDID}\n" if self.usb else "")
        if argv[0] == "idevicesyslog":
            self.calls.append(argv)
            return done("", 1, "no archive")  # the collector notes it and goes on
        if argv[0].endswith("DevToolsSecurity"):
            self.calls.append(argv)
            return done("Developer mode is currently " + ("enabled.\n" if self.devtools else "disabled.\n"))
        return super().__call__(argv, **kwargs)

    def _json(self, result):
        return done(json.dumps({"info": {"outcome": "success"}, "result": result}))

    def devicectl(self, args):
        if args[:2] == ["list", "devices"]:
            return self._json({"devices": [{
                "identifier": "CORE-1",
                "connectionProperties": dict({"pairingState": "paired", "tunnelState": "connected" if self.connected else
                                              "disconnected" if self.reachable else "unavailable"},
                                             **({"transportType": "wired"} if self.connected or self.reachable else {})),
                "deviceProperties": {"name": "iPhone 17 #2", "osVersionNumber": "27.2",
                                     "developerModeStatus": "enabled" if self.dev_mode else "disabled", "ddiServicesAvailable": True},
                "hardwareProperties": {"reality": "physical", "platform": "iOS", "udid": UDID, "marketingName": "iPhone 17"}},
                {"identifier": "SIMX", "connectionProperties": {}, "deviceProperties": {},
                 "hardwareProperties": {"reality": "simulated", "platform": "iOS", "udid": "X"}}]})
        sub = args[:3]
        if sub[:2] == ["device", "info"] and self.flaky_reads:
            self.flaky_reads -= 1
            return done("", 1, "ERROR: An unknown error occurred. (com.apple.dt.CoreDeviceError error -1 (0xFFFFFFFF))\n"
                               "Could not allocate a resource. (com.apple.mobiledevice error -402653181 (0xE8000003))")
        if sub == ["device", "info", "details"]:
            if not self.reachable or self.tunnel_fails:
                return done("", 1, "ERROR: The tunnel connection failed while the system tried to connect to the device")
            self.connected = True
            return self._json({"deviceProperties": {"name": "iPhone 17 #2"}})
        if sub == ["device", "info", "lockState"]:
            return self._json({"passcodeRequired": self.ios_locked, "unlockedSinceBoot": True})
        if sub == ["device", "info", "apps"]:
            apps = ([{"bundleIdentifier": "pl.example.runner.uitests.xctrunner", "version": "1.0", "bundleVersion": "1"}]
                    if self.runner_app else [])
            if self.app_installed:
                apps.append({"bundleIdentifier": "com.fixture.shop.staging", "version": "1.0.1", "bundleVersion": "22",
                             "builtByDeveloper": True, "url": "file:///private/var/containers/Bundle/Application/AB/Runner.app/"})
            return self._json({"apps": apps})
        if sub == ["device", "info", "appearance"]:
            return self._json(dict(self.appearance))
        if sub == ["device", "info", "processes"]:
            procs = [{"processIdentifier": 1, "executable": "file:///usr/libexec/backboardd"}]
            if self.running:
                procs.append({"processIdentifier": 77, "executable": "file:///private/var/containers/Bundle/Application/AB/Runner.app/Runner"})
            return self._json({"runningProcesses": procs})
        if sub == ["device", "info", "files"]:
            return self._json({"files": [{"name": c["name"], "relativePath": c["name"], "metadata": {"lastModDate": c["at"], "size": 10},
                                          "resources": {"isDirectory": False}} for c in self.crashes]})
        if sub == ["device", "process", "launch"]:
            self.running = True
            if getattr(self, "crash_on_launch", False):
                self.crashes.append({"name": "Runner-2026-12-01-100000.ips", "at": "2026-12-01T10:00:00Z"})
            self.launch_args.append(args[args.index("--terminate-existing") + 4:])
            return self._json({"process": {"processIdentifier": 77}})
        if sub == ["device", "settings", "appearance"]:
            if "--mode" in args:
                self.appearance["userInterfaceStyle"] = args[args.index("--mode") + 1]
            if "--text-size" in args:
                words = args[args.index("--text-size") + 1].split("-")
                self.appearance["textSize"] = words[0] + "".join(w.title() for w in words[1:])
            return self._json({})
        if sub == ["device", "orientation", "get"]:
            return self._json({"deviceOrientation": "faceUp", "deviceOrientationNonFlat": self.orientation})
        if sub == ["device", "orientation", "set"]:
            self.orientation = args[-1]
            return self._json({})
        if sub == ["device", "capture", "screenshot"]:
            Path(args[args.index("--destination") + 1]).write_bytes(PNG)
            return self._json({})
        if sub == ["device", "copy", "from"]:
            Path(args[args.index("--destination") + 1]).write_text("{\"crash\": true}")
            return self._json({})
        raise AssertionError(f"unexpected devicectl {args}")

    def simctl(self, args):
        if args[:3] == ["list", "devices", "available"]:
            return done(json.dumps({"devices": {
                "com.apple.CoreSimulator.SimRuntime.iOS-27-0": [
                    {"udid": SIM, "name": "iPhone 17", "state": self.sim_state, "isAvailable": True},
                    {"udid": "SIM-OLD", "name": "iPad Air", "state": "Shutdown", "isAvailable": True}],
                "com.apple.CoreSimulator.SimRuntime.iOS-18-0": [
                    {"udid": "SIM-18", "name": "iPhone 15", "state": "Shutdown", "isAvailable": True}],
                "com.apple.CoreSimulator.SimRuntime.watchOS-11-0": [{"udid": "W", "name": "Watch", "state": "Shutdown"}]}}))
        if args[0] == "bootstatus":
            self.sim_state = "Booted"
            return done("Device already booted\n")
        if args[0] == "shutdown":
            self.sim_state = "Shutdown"
            return done()
        if args[0] == "install":
            self.sim_app = True
            return done()
        if args[0] == "appinfo":
            if not self.sim_app:
                return done("", 0, "")
            return done('{\n    CFBundleIdentifier = "com.fixture.shop.staging";\n    CFBundleShortVersionString = "1.0.1";\n'
                        '    CFBundleVersion = 22;\n    Path = "/tmp/Runner.app";\n}\n')
        if args[0] == "ui":
            if len(args) == 3:
                return done(self.sim_ui[args[2]] + "\n")
            self.sim_ui[args[2]] = args[3]
            return done()
        if args[:2] == ["io", args[1]] and args[2] == "screenshot":
            Path(args[3]).write_bytes(PNG)
            return done()
        if args[0] == "launch":
            self.running = True
            self.launch_args.append(args[4:])
            return done("com.fixture.shop.staging: 88\n")
        if args[:3] == ["spawn", SIM, "launchctl"]:
            line = "88\t0\tUIKitApplication:com.fixture.shop.staging[1a2b][rb-legacy]\n" if self.running else ""
            return done("PID\tStatus\tLabel\n" + line)
        if args[:3] == ["spawn", SIM, "log"]:
            return done('{"eventMessage":"start","timestamp":"2026-12-01 10:00:01.000000+0100"}\n')
        raise AssertionError(f"unexpected simctl {args}")


def herdr_client(fake, **env):
    """A herdr_ctl.Herdr that talks to a FakeHerdr from inside a herdr pane."""
    from scripts import herdr_ctl
    return herdr_ctl.Herdr(runner=fake, env={"HERDR_ENV": "1", "HERDR_PANE_ID": "w1:p1", **env})


class Proc:
    """A background recorder process (screenrecord, devicectl capture) that ends at once."""

    def __init__(self, *a, **k):
        pass

    def wait(self, timeout=None):
        return 0

    def kill(self):
        pass


def case_window(fake) -> tuple[str, str]:
    """A case window around the fake device's log lines (one second before, five after its epoch)."""
    from datetime import datetime, timezone
    start = datetime.fromtimestamp(fake.epoch - 1, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    end = datetime.fromtimestamp(fake.epoch + 5, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return start, end
