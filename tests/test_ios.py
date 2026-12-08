"""Build step 4: iOS helpers, iPhone health (gate 28), reservation with a simulator, boot check, evidence, device
conditions on Android, iPhone and simulator, iOS proxy and release (gate 12). No device: FakeIPhone answers."""
import json
import subprocess
import time

import pytest

from exec_fakes import SIM, UDID, FakeIPhone, FakeMCP, done
from scripts import device_conditions, devices, ios, proxy_ctl, state
from scripts.common import HarnessError


def test_ios_inventory_and_readers():
    fake = FakeIPhone()
    phones = ios.list_physical(fake)
    assert phones == [{"udid": UDID, "ref": ios.device_ref(UDID), "kind": "physical", "name": "iPhone 17 #2", "model": "iPhone 17",
                       "os_version": "27.2", "connected": True, "transport": "wired", "developer_mode": True, "ddi": True,
                       "paired": True, "reachable": True, "tunnel": "connected"}]
    sims = ios.list_simulators(fake)
    assert {s["udid"] for s in sims} == {SIM, "SIM-OLD", "SIM-18"} and next(s for s in sims if s["udid"] == SIM)["os_version"] == "27.0"
    assert ios.pick_simulator(sims)["udid"] == SIM and ios.pick_simulator(sims, os_version="18.0")["udid"] == "SIM-18"
    assert ios.pick_simulator(sims, name="nothing") is None
    assert ios.battery(fake, UDID) == {"level": 80, "charging": True, "powered": True}
    assert ios.free_space_gb(fake, UDID) == 188.6 and ios.lock_state(fake, UDID)["locked"] is False
    assert ios.devtools_security(fake) and not ios.devtools_security(FakeIPhone(devtools=False))
    assert ios.runner_installed(ios.apps(fake, UDID)) and not ios.runner_installed([])
    info = ios.build_info(fake, UDID, "com.fixture.shop.staging")
    assert info["version_name"] == "1.0.1" and info["version_code"] == "22" and info["debuggable"]
    with pytest.raises(HarnessError, match="not installed on the iPhone"):
        ios.build_info(fake, UDID, "com.other")
    with pytest.raises(HarnessError, match="not installed on the simulator"):
        ios.sim_build_info(fake, SIM, "com.fixture.shop.staging")
    assert ios.sim_build_info(FakeIPhone(sim_app=True), SIM, "com.fixture.shop.staging")["version_code"] == "22"
    assert ios.appearance(fake, UDID) == {"mode": "light", "text_size": "large"}
    ios.set_appearance(fake, UDID, mode="dark", text_size="extra-extra-large")
    assert ios.appearance(fake, UDID) == {"mode": "dark", "text_size": "extra-extra-large"}
    assert ios.orientation(fake, UDID) == "portrait"
    assert ios.sim_ui(fake, SIM, "appearance") == "light" and ios._kebab(None) is None
    assert ios.record_argv(UDID, "x.mp4")[2:4] == ["device", "capture"] and "recordVideo" in ios.record_argv(SIM, "x.mp4", True)


def test_ios_command_errors():
    def missing(argv, **kw):
        raise FileNotFoundError(argv[0])

    def slow(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 1)
    with pytest.raises(HarnessError, match="not installed"):
        ios.run(missing, ["xcrun", "devicectl"])
    with pytest.raises(HarnessError, match="timed out"):
        ios.run(slow, ["xcrun", "devicectl"])
    with pytest.raises(HarnessError, match="failed: no device"):
        ios.run(lambda argv, **kw: done("", 1, "no device"), ["xcrun", "devicectl"])
    with pytest.raises(HarnessError, match="did not return JSON"):
        ios.devicectl(lambda argv, **kw: done("not json"), "list", "devices")
    with pytest.raises(HarnessError, match="did not return JSON"):
        ios.list_simulators(lambda argv, **kw: done("not json"))


def test_iphone_health_reports_fixes(deployed):
    data = json.loads((deployed / "config/project.json").read_text())
    ok = devices.health("ios", UDID, data, FakeIPhone())
    assert ok["status"] == "ok" and {c["name"] for c in ok["checks"]} >= {"connection", "developer mode", "mac developer tools",
                                                                          "battery", "screen lock", "agent-device runner"}
    low = devices.health("ios", UDID, data, FakeIPhone(ios_battery=10))
    assert low["status"] == "failed" and "charge the iPhone" in next(c for c in low["checks"] if c["name"] == "battery")["fix"]
    locked = devices.health("ios", UDID, data, FakeIPhone(ios_locked=True))
    assert "Auto-Lock" in next(c for c in locked["checks"] if c["name"] == "screen lock")["fix"]
    assert devices.health("ios", UDID, data, FakeIPhone(connected=False))["status"] == "failed"
    dev = devices.health("ios", UDID, data, FakeIPhone(dev_mode=False, devtools=False))
    assert {c["name"] for c in dev["checks"] if c["status"] == "failed"} == {"developer mode", "mac developer tools"}
    assert devices.health("ios", UDID, data, FakeIPhone(runner_app=False))["status"] == "warn"
    data["device_health"] = {"os_versions": {"ios": ["26.0"]}, "free_space_min_gb": 500}
    strict = devices.health("ios", UDID, data, FakeIPhone())
    assert {c["name"] for c in strict["checks"] if c["status"] == "failed"} == {"OS version", "free space"}


def test_a_reachable_iphone_without_a_tunnel_is_available_and_health_raises_the_tunnel(deployed):
    """A deployment's report of 2026-12-06 (BB12): a paired iPhone that CoreDevice reaches shows `tunnelState: disconnected`
    until a device command needs the tunnel; the harness called it disconnected and `device health` skipped it."""
    data = json.loads((deployed / "config/project.json").read_text())
    fake = FakeIPhone(connected=False, reachable=True)
    phone = ios.list_physical(fake)[0]
    assert (phone["connected"], phone["reachable"], phone["tunnel"]) == (False, True, "disconnected")
    assert devices.inventory(["ios"], fake)[0]["state"] == "available"
    assert not any(c[2:5] == ["device", "info", "details"] for c in fake.calls)  # listing never raises the tunnel
    result = devices.health("ios", UDID, data, fake)
    connection = next(c for c in result["checks"] if c["name"] == "connection")
    assert result["status"] == "ok" and "raised" in connection["detail"] and fake.connected
    assert any(c[2:5] == ["device", "info", "details"] for c in fake.calls)
    assert devices.inventory(["ios"], fake)[0]["state"] == "device"


@pytest.mark.parametrize("fake, layer, words, fix", [
    ({"connected": False}, "cable", "usbmuxd does not see it", "data cable"),
    ({"connected": False, "usb": True}, "CoreDevice", "usbmuxd sees it on USB", "plug the cable back"),
    ({"connected": False, "reachable": True, "tunnel_fails": True}, "tunnel", "tunnel connection failed", "Developer Mode"),
])
def test_iphone_health_names_the_layer_that_failed_and_its_fix(deployed, fake, layer, words, fix, monkeypatch):
    monkeypatch.setattr(ios, "RETRY_SECONDS", 0)
    data = json.loads((deployed / "config/project.json").read_text())
    result = devices.health("ios", UDID, data, FakeIPhone(**fake))
    connection = next(c for c in result["checks"] if c["name"] == "connection")
    assert result["status"] == "failed" and connection["detail"].startswith(f"{layer}: ")
    assert words in connection["detail"] and fix in connection["fix"]


def test_an_iphone_coredevice_does_not_know_is_a_pairing_problem(deployed):
    data = json.loads((deployed / "config/project.json").read_text())
    unknown = devices.health("ios", "00008150-0000UNKNOWN", data, FakeIPhone())
    connection = next(c for c in unknown["checks"] if c["name"] == "connection")
    assert connection["detail"].startswith("pairing: ") and "Trust" in connection["fix"]
    assert ios.diagnose(None, {"00008150-0000UNKNOWN"}, None, "00008150-0000UNKNOWN")["detail"].startswith("usbmuxd sees")
    unpaired = dict(ios.list_physical(FakeIPhone())[0], paired=False)
    assert ios.diagnose(unpaired, set(), None)["layer"] == "pairing"
    assert "not checked" in ios.diagnose(dict(unpaired, paired=True, reachable=False), None, None)["detail"]
    assert ios.usb_udids(lambda argv, **kw: (_ for _ in ()).throw(FileNotFoundError(argv[0]))) is None


def test_device_reads_survive_a_tunnel_that_idles_out(deployed, monkeypatch):
    """Live check of 0.7.4 on 2026-12-08: over the local network the CoreDevice tunnel drops after seconds idle and the
    next device command fails once with 0xE8000003; `device health` ended with that error instead of a report."""
    monkeypatch.setattr(ios, "RETRY_SECONDS", 0)
    data = json.loads((deployed / "config/project.json").read_text())
    once = FakeIPhone(flaky_reads=1)
    assert devices.health("ios", UDID, data, once)["status"] == "ok" and once.flaky_reads == 0
    twice = devices.health("ios", UDID, data, FakeIPhone(flaky_reads=2))
    lock = next(c for c in twice["checks"] if c["name"] == "screen lock")
    assert twice["status"] == "failed" and lock["detail"].startswith("not read: ") and "0xE8000003" in lock["detail"]
    assert "device health again" in lock["fix"]
    apps = next(c for c in devices.health("ios", UDID, data, FakeIPhone(flaky_reads=4))["checks"] if c["name"] == "agent-device runner")
    assert apps["status"] == "warn" and apps["detail"].startswith("not read: ")
    failed = done(json.dumps({"info": {"outcome": "failed"}, "error": {"code": 4000}}))
    with pytest.raises(HarnessError, match="did not succeed"):
        ios.devicectl(lambda argv, **kw: failed, "device", "info", "apps")
    calls = []
    refused = lambda argv, **kw: calls.append(argv[3]) or done("", 1, "ERROR: The device rejected the connection")  # noqa: E731
    with pytest.raises(HarnessError, match="rejected"):
        ios.devicectl(refused, "device", "info", "lockState")
    with pytest.raises(HarnessError, match="rejected"):
        ios.devicectl(refused, "device", "settings", "appearance")
    assert calls == ["info", "info", "settings"]  # any failed read once more, a write only after a known connection error
    answers = iter([{"apps": []}, {"apps": [{"bundleIdentifier": "a.xctrunner"}]}])
    monkeypatch.setattr(ios, "devicectl", lambda *a, **k: next(answers))
    assert ios.runner_installed(ios.apps(None, UDID))  # an empty app list is read once more


def test_reservation_takes_a_reachable_iphone_and_says_why_none_is_usable(exec_run, deployed):
    session = devices.reserve(exec_run, "ios", None, deployed, FakeIPhone(connected=False, reachable=True))
    assert session["health"]["status"] == "ok"
    devices.release(exec_run, "ios", deployed, FakeIPhone())
    with pytest.raises(HarnessError, match="No iPhone is connected.*cable: "):
        devices.reserve(exec_run, "ios", None, deployed, FakeIPhone(connected=False))


def test_reserve_iphone_with_simulator_and_release(exec_run, deployed):
    fake = FakeIPhone()
    session = devices.reserve(exec_run, "ios", None, deployed, fake, simulator=True)
    assert session["device"]["kind"] == "physical" and session["build"]["version_code"] == "22"
    assert session["proxy"]["network"] is None and session["proxy"]["method"] == "system"
    sim = session["simulator"]
    assert sim["udid"] == SIM and sim["booted_by_run"] and sim["build"] is None and sim["agent_device_session"].endswith("-ios-sim")
    run = state.load(exec_run, "run.json", deployed)
    assert {lock["resource"] for lock in run["locks"]} == {f"device:{session['device']['ref']}", f"device:{sim['ref']}"}
    assert devices.reserve(exec_run, "ios", None, deployed, fake)["reserved_at"] == session["reserved_at"]
    assert devices.stay_awake(exec_run, "ios", True, deployed, fake)["note"].startswith("not available on iOS")
    shot = devices.shot(exec_run, "ios", "L-aaaa01", "step-1", deployed, fake)
    sim_shot = devices.shot(exec_run, "ios", "L-aaaa01", "sim-1", deployed, fake, target="simulator")
    assert shot.is_file() and sim_shot.is_file()
    tree = devices.tree(exec_run, "ios", "L-aaaa01", "pass", deployed, fake, target="simulator")
    assert json.loads(tree.read_text())["target"] == "simulator"
    assert any(c[:2] == ["agent-device", "snapshot"] and c[-1].endswith("-ios-sim") for c in fake.calls)
    released = devices.release(exec_run, "ios", deployed, fake)
    assert released["released_at"] and fake.sim_state == "Shutdown"
    assert state.load(exec_run, "run.json", deployed)["locks"] == []


def test_reserve_iphone_errors(exec_run, deployed):
    with pytest.raises(HarnessError, match="gate 28"):
        devices.reserve(exec_run, "ios", None, deployed, FakeIPhone(ios_locked=True))
    with pytest.raises(HarnessError, match="No iPhone dev-zzz"):
        devices.reserve(exec_run, "ios", "dev-zzz", deployed, FakeIPhone())
    with pytest.raises(HarnessError, match="not installed on the iPhone"):
        devices.reserve(exec_run, "ios", None, deployed, FakeIPhone(app_installed=False))
    with pytest.raises(HarnessError, match="No simulator is reserved"):
        devices.target_udid({"device": {"serial": UDID}}, "simulator")


def test_ios_boot_checks(exec_run, deployed):
    fake = FakeIPhone(sim_state="Booted", sim_app=True)
    devices.reserve(exec_run, "ios", None, deployed, fake, simulator=True)
    result = devices.boot_check(exec_run, "ios", deployed, fake, wait=0)
    assert result["status"] == "ok" and fake.running
    fake.crash_on_launch, fake.running = True, False
    crashed = devices.boot_check(exec_run, "ios", deployed, fake, wait=0)
    assert crashed["crash"] and crashed["status"] == "failed"
    sim = devices.sim_boot_check(exec_run, deployed, fake, wait=0)
    assert sim["status"] == "ok" and sim["target"] == "simulator"
    assert (exec_run / "logs/baseline-boot-ios-sim.json").is_file()
    released = devices.release(exec_run, "ios", deployed, fake)
    assert fake.sim_state == "Booted" and released["released_at"]  # booted before the run: left running


def test_sim_boot_check_needs_a_build(exec_run, deployed):
    fake = FakeIPhone()
    devices.reserve(exec_run, "ios", None, deployed, fake, simulator=True)
    with pytest.raises(HarnessError, match="build-sim"):
        devices.sim_boot_check(exec_run, deployed, fake, wait=0)


def test_conditions_on_the_iphone_and_simulator(exec_run, deployed):
    fake = FakeIPhone()
    devices.reserve(exec_run, "ios", None, deployed, fake, simulator=True)
    entry = device_conditions.set_condition(exec_run, "ios", "dark_mode", None, "phone", deployed, fake)
    assert entry["before"] == "light" and entry["after"] == "dark" and fake.appearance["userInterfaceStyle"] == "dark"
    device_conditions.set_condition(exec_run, "ios", "text_size", None, "phone", deployed, fake)
    device_conditions.set_condition(exec_run, "ios", "rotation", "landscape", "phone", deployed, fake)
    assert fake.orientation == "landscapeLeft"
    device_conditions.set_condition(exec_run, "ios", "language", "pl", "phone", deployed, fake)
    assert fake.launch_args[-1] == ["-AppleLanguages", "(pl)", "-AppleLocale", "pl"]
    sim = device_conditions.set_condition(exec_run, "ios", "dark_mode", "dark", "simulator", deployed, fake)
    assert sim["target"] == "simulator" and fake.sim_ui["appearance"] == "dark"
    with pytest.raises(device_conditions.ExecutorStep, match="Control Center"):
        device_conditions.set_condition(exec_run, "ios", "airplane", None, "phone", deployed, fake)
    with pytest.raises(HarnessError, match="Mac's network"):
        device_conditions.set_condition(exec_run, "ios", "airplane", None, "simulator", deployed, fake)
    with pytest.raises(device_conditions.ExecutorStep, match="build step 8"):
        device_conditions.set_condition(exec_run, "ios", "slow_network", None, "phone", deployed, fake)
    device_conditions.confirm(exec_run, "ios", "airplane", "off", "on", root=deployed)
    with pytest.raises(device_conditions.ExecutorStep, match="by the executor"):
        device_conditions.restore(exec_run, "ios", "airplane", "phone", deployed, fake)
    restored = device_conditions.restore(exec_run, "ios", "dark_mode", "phone", deployed, fake)
    assert restored["restored"] and fake.appearance["userInterfaceStyle"] == "light"
    assert device_conditions.restore(exec_run, "ios", "dark_mode", "phone", deployed, fake)["note"] == "never changed"
    session = devices.release(exec_run, "ios", deployed, fake)
    assert session["released_at"] is None and any("airplane" in item for item in session["cleanup"]["leftovers"])
    assert fake.appearance["textSize"] == "large" and fake.orientation == "portrait" and fake.sim_ui["appearance"] == "light"
    assert fake.launch_args[-1] == []  # language restored by a launch without arguments
    device_conditions.confirm(exec_run, "ios", "airplane", None, "off", restored=True, root=deployed)
    assert devices.release(exec_run, "ios", deployed, fake)["released_at"]
    with pytest.raises(HarnessError, match="Unknown condition"):
        device_conditions.read(exec_run, "ios", "gravity", "phone", deployed, fake)


class AndroidConditions(FakeIPhone):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.system = {"font_scale": "1.0", "accelerometer_rotation": "1", "user_rotation": "0"}
        self.night, self.airplane, self.locales = "no", "0", ""

    def adb(self, args):
        cmd = args[1:] if args and args[0] == "shell" else args
        if cmd[:3] == ["settings", "get", "global"] and cmd[3] == "airplane_mode_on":
            return done(self.airplane + "\n")
        if cmd[:3] == ["cmd", "connectivity", "airplane-mode"]:
            self.airplane = "1" if cmd[3] == "enable" else "0"
            return done()
        if cmd[:3] == ["cmd", "uimode", "night"]:
            if len(cmd) == 4:
                self.night = cmd[3]
                return done()
            return done(f"Night mode: {self.night}\n")
        if cmd[:3] == ["settings", "get", "system"]:
            return done(self.system[cmd[3]] + "\n")
        if cmd[:3] == ["settings", "put", "system"]:
            self.system[cmd[3]] = cmd[4]
            return done()
        if cmd[:3] == ["cmd", "locale", "get-app-locales"]:
            return done(f"Locales for {cmd[3]} for user 0 are [{self.locales}]\n")
        if cmd[:3] == ["cmd", "locale", "set-app-locales"]:
            self.locales = "" if cmd[5] == "''" else cmd[5]
            return done()
        if args[:3] == ["emu", "network", "speed"]:
            return done()
        return super().adb(args)


def test_conditions_on_android(exec_run, deployed):
    fake = AndroidConditions()
    devices.reserve(exec_run, "android", None, deployed, fake)
    for condition, value in (("airplane", None), ("dark_mode", None), ("text_size", "extra-extra-large"),
                             ("rotation", "landscape"), ("language", "pl-PL")):
        device_conditions.set_condition(exec_run, "android", condition, value, "phone", deployed, fake)
    assert fake.airplane == "1" and fake.night == "yes" and fake.system["font_scale"] == "1.3"
    assert fake.system["user_rotation"] == "1" and fake.system["accelerometer_rotation"] == "0" and fake.locales == "pl-PL"
    assert device_conditions.read(exec_run, "android", "rotation", "phone", deployed, fake) == "auto=0,user=1"
    with pytest.raises(device_conditions.ExecutorStep, match="Proxyman"):
        device_conditions.set_condition(exec_run, "android", "slow_network", None, "phone", deployed, fake)
    assert device_conditions.restore_all(exec_run, "android", deployed, fake) == []
    assert fake.airplane == "0" and fake.night == "no" and fake.system == {"font_scale": "1.0", "accelerometer_rotation": "1",
                                                                         "user_rotation": "0"} and fake.locales == ""


def test_condition_that_does_not_apply_is_recorded_and_reported(exec_run, deployed):
    class Stuck(AndroidConditions):
        def adb(self, args):
            cmd = args[1:] if args and args[0] == "shell" else args
            if cmd[:3] == ["cmd", "uimode", "night"] and len(cmd) == 4:
                return done()  # the write does nothing
            return super().adb(args)
    fake = Stuck()
    devices.reserve(exec_run, "android", None, deployed, fake)
    with pytest.raises(HarnessError, match="reads 'light' after setting 'dark'"):
        device_conditions.set_condition(exec_run, "android", "dark_mode", None, "phone", deployed, fake)
    session = devices.load_session(exec_run, "android", deployed)
    assert any(s["key"] == "condition:dark_mode" for s in session["settings"])


def test_iphone_wifi_proxy_is_set_and_restored_by_the_executor(exec_run, deployed):
    fake = FakeIPhone()
    devices.reserve(exec_run, "ios", None, deployed, fake)
    proxy = proxy_ctl.set_proxy(exec_run, "ios", deployed, fake)
    assert proxy["status"] == "pending_executor" and "Configure Proxy" in proxy["note"]
    proxy_ctl.confirm(exec_run, "ios", before="Off", after=proxy["target"], root=deployed)
    left = proxy_ctl.restore(exec_run, "ios", deployed, fake)
    assert "Wi-Fi proxy back to Off" in left
    status = proxy_ctl.network_check(exec_run, "ios", deployed, fake, mcp_factory=lambda: (_ for _ in ()).throw(OSError("off")))
    assert status["system_proxy"].startswith("read in Settings") and status["proxyman"].startswith("unavailable")


def test_debug_menu_proxy_on_ios(exec_run, deployed):
    from conftest import set_profile
    set_profile(deployed, platforms={"ios": {"app_ids": {"staging": "com.fixture.shop.staging"}, "proxy_method": "app_debug_menu",
                                             "debug": {"open": "tap the debug button"}},
                                     "android": {"app_ids": {"staging": "com.fixture.shop.staging"}}})
    fake = FakeIPhone()
    devices.reserve(exec_run, "ios", None, deployed, fake)
    proxy = proxy_ctl.set_proxy(exec_run, "ios", deployed, fake)
    assert proxy["method"] == "app_debug_menu" and "tap the debug button" in proxy["note"]


def test_collector_on_the_iphone_and_the_simulator(exec_run, deployed, monkeypatch, tmp_path):
    import io
    import tarfile
    from scripts import collect_artifacts
    fake = FakeIPhone(sim_state="Booted", sim_app=True)
    devices.reserve(exec_run, "ios", None, deployed, fake, simulator=True)
    lines = [json.dumps({"timestamp": "2026-12-01 10:00:01", "messageType": "Error", "eventMessage": "Exception: boom",
                         "processImagePath": "/private/var/containers/Bundle/Application/AB/Runner.app/Runner"}),
             json.dumps({"timestamp": "2026-12-01 10:00:02", "messageType": "Default", "eventMessage": "noise",
                         "processImagePath": "/usr/libexec/locationd"})]

    class WithLogs(FakeIPhone):
        def __call__(self, argv, **kwargs):
            argv = [str(a) for a in argv]
            if argv[0] == "idevicesyslog":
                with tarfile.open(argv[argv.index("archive") + 1], "w") as tar:
                    data = b"<plist/>"
                    info = tarfile.TarInfo("Info.plist")
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
                return done()
            if argv[0] == "/usr/bin/log":
                return done("\n".join(lines) + "\nnot json\n")
            if argv[:3] == ["xcrun", "simctl", "spawn"] and "log" in argv:
                return done("\n".join(lines) + "\n")
            return fake(argv, **kwargs)
    runner = WithLogs()
    now = time.time()
    fake.crashes.append({"name": "Runner-2026-12-01.ips", "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))})
    start = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 30))
    end = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 30))
    summary = collect_artifacts.collect(exec_run, "L-aaaa01", "ios", start, end, "FAIL", deployed, runner, FakeMCP())
    assert summary["crash"] and summary["error_lines"][0]["text"].endswith("Exception: boom")
    assert (exec_run / "artifacts/L-aaaa01/ios/device-log.txt").read_text().count("\n") == 1
    assert (exec_run / "artifacts/L-aaaa01/ios/Runner-2026-12-01.ips").is_file()
    assert not [p for p in (exec_run / "artifacts/L-aaaa01/ios").iterdir() if p.name.startswith("qa-ioslog-")]
    monkeypatch.setattr(ios, "sim_crash_dir", lambda: tmp_path)
    (tmp_path / "Runner-sim.ips").write_text("{}")
    sim = collect_artifacts.collect(exec_run, "L-aaaa02", "ios", start, end, "FAIL", deployed, runner, FakeMCP(), target="simulator")
    assert sim["crash"] and (exec_run / "artifacts/L-aaaa02/ios/simulator-log.txt").is_file()


def test_manual_run_on_the_iphone_records_through_coredevice(exec_run, deployed):
    from scripts import exec_queue, manual_run

    class Proc:
        def __init__(self, argv, **kwargs):
            self.argv = argv
            Path(argv[argv.index("--destination") + 1]).write_bytes(b"mp4")

        def send_signal(self, sig):
            self.sig = sig

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass
    from pathlib import Path
    plan = state.load(exec_run, "plan.json", deployed)
    run = state.load(exec_run, "run.json", deployed)
    run["platforms"] = ["ios", "android"]
    state.save(exec_run, "run.json", run, deployed)
    fake = FakeIPhone()
    devices.reserve(exec_run, "ios", None, deployed, fake)
    queue = exec_queue.build_queue(exec_run, deployed, ["ios"])
    for batch in queue:
        if batch["executor"] != "exec-manual":
            state.update_batch(exec_run, batch["id"], {"status": "done"}, deployed)
    manual = next(b for b in queue if b["executor"] == "exec-manual")
    exec_queue.write_order(exec_run, manual["id"], deployed)
    answers = iter(["r", "r", "c", "p"])
    out = []
    result = manual_run.run(exec_run, manual["id"], deployed, prompt_fn=lambda text: next(answers), out=out.append,
                            runner=fake, popen=Proc)
    assert result["cases"][0]["status"] == "PASS" and len(result["cases"][0]["evidence"]) == 2
    assert any("(iOS 27.2)" in line for line in out) and plan["cases"]


def test_ios_orders_with_simulator_and_phone_targets_end_to_end(deployed):
    """Open item after step 4: an iOS run whose automated cases go to the simulator with the harness build and whose
    other cases go to the iPhone; each first batch on a target carries that target's session setup."""
    from conftest import exec_plan_payload, write_flows, write_json
    from scripts import automation_index, exec_queue, run_folder, validate_orders
    from scripts.common import iso
    write_flows(deployed)
    automation_index.build(deployed)
    run = run_folder.create_run(deployed, "QAT-124", platforms=["ios"])
    write_json(run / "proposals/plan-1.json", {"schema_version": 1, "kind": "plan", "role": "planner", "created_at": iso(),
                                               "payload": exec_plan_payload(), "summary": "plan"})
    state.merge_proposal(run, run / "proposals/plan-1.json", deployed)
    state.accept_plan(run, "Tester", deployed)
    index = json.loads((deployed / "automation/index.json").read_text())
    for entry in index["entries"].values():
        entry["platforms"] = ["android", "ios"]
    (deployed / "automation/index.json").write_text(json.dumps(index))
    session = devices.reserve(run, "ios", None, deployed, FakeIPhone(), simulator=True)
    session["simulator"].update(build=dict(session["build"]), build_source="harness build of abcdef123456")
    devices.save_session(run, "ios", session, deployed)
    exec_queue.build_queue(run, deployed)
    first = exec_queue.write_order(run, "ios-b1", deployed)
    targets = {c["id"]: c.get("target") for c in first["cases"]}
    assert targets == {"L-aaaa01": "simulator", "L-aaaa02": "simulator"}
    assert first["setup_targets"] == ["simulator"] and first["simulator"]["agent_device_session"].endswith("-ios-sim")
    assert validate_orders.check(run, run / "orders/exec-ios-b1.md", deployed) == []
    write_json(run / "logs/baseline-boot-ios-sim.json", {"checked_at": iso()})
    state.update_batch(run, "ios-b1", {"status": "done"}, deployed)
    second = exec_queue.write_order(run, "ios-b2", deployed)
    assert [c.get("target", "phone") for c in second["cases"]] == ["phone"]
    assert second["setup_targets"] == ["phone"] and second["session_setup"]
    assert "on the **simulator**" not in (run / "orders/exec-ios-b2.md").read_text()
