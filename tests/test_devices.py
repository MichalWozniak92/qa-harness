"""Build step 3: Android helpers, device health (gate 28), reservation, baseline boot (gate 3), evidence, release."""
import json

import pytest

from conftest import set_profile
from exec_fakes import PNG, SERIAL, FakeDevice, FakeIPhone
from scripts import android, devices, doctor, state
from scripts.common import HarnessError


def test_android_parsers_and_inventory():
    fake = FakeDevice()
    adb = android.Adb(SERIAL, fake)
    assert android.list_devices(fake)[0] == {"serial": SERIAL, "ref": android.device_ref(SERIAL), "state": "device",
                                              "model": "Pixel 7", "kind": "physical", "transport": "usb"}
    assert android.battery(adb) == {"level": 80, "charging": True, "powered": True}
    assert android.free_space_gb(adb) == 60.3 and android.developer_options(adb)
    assert android.screen_state(adb) == {"locked": False, "awake": True} and android.wifi_network(adb) == "QA-Net"
    info = android.build_info(adb, "com.fixture.shop.staging")
    assert info["version_name"] == "1.0.1" and info["version_code"] == "22" and info["updated_at"] == "2026-11-26 10:26:46"
    assert not info["debuggable"] and android.get_global(adb, "http_proxy") is None
    android.put_global(adb, "http_proxy", "1.2.3.4:9090")
    assert android.get_global(adb, "http_proxy") == "1.2.3.4:9090"
    android.put_global(adb, "http_proxy", None)
    assert android.get_global(adb, "http_proxy") is None
    assert android.device_epoch(adb) == fake.epoch and android.pidof(adb, "x") == "1234"
    assert devices.inventory(["android"], fake)[0]["os_version"] == "17"


def test_adb_errors_are_harness_errors(tmp_path):
    def missing(argv, **kw):
        raise FileNotFoundError(argv[0])
    with pytest.raises(HarnessError, match="not installed"):
        android.Adb("x", missing).run("devices")
    adb = android.Adb("x", lambda argv, **kw: __import__("subprocess").CompletedProcess(argv, 1, "", "error: device offline"))
    with pytest.raises(HarnessError, match="device offline"):
        adb.shell("getprop", "x")
    with pytest.raises(HarnessError, match="FLAG_SECURE"):
        android.screencap(android.Adb("x", lambda argv, **kw: __import__("subprocess").CompletedProcess(argv, 0, b"", b"")),
                          tmp_path / "a.png")


def test_health_reports_fixes_and_wakes_a_swipe_lock(deployed):
    data = json.loads((deployed / "config/project.json").read_text())
    data.setdefault("device_health", {"battery_min_pct": 30})
    low = devices.health("android", SERIAL, data, FakeDevice(battery=12))
    battery = next(c for c in low["checks"] if c["name"] == "battery")
    assert low["status"] == "failed" and "charge the phone to at least 30%" in battery["fix"]
    locked = FakeDevice(locked=True)
    assert devices.health("android", SERIAL, data, locked)["status"] == "ok" and not locked.locked
    stays = devices.health("android", SERIAL, data, FakeDevice(locked=True), repair=False)
    assert next(c for c in stays["checks"] if c["name"] == "screen lock")["status"] == "failed"
    unauthorized = devices.health("android", SERIAL, data, FakeDevice(state="unauthorized"))
    assert unauthorized["status"] == "failed" and "USB debugging prompt" in unauthorized["checks"][0]["fix"]
    data["device_health"]["os_versions"] = {"android": ["16"]}
    assert devices.health("android", SERIAL, data, FakeDevice())["status"] == "failed"
    assert "FAIL" in devices.render_health("android", "dev-1", low) or "failed" in devices.render_health("android", "dev-1", low)
    with pytest.raises(HarnessError, match="Unknown device platform"):
        devices.health("web", "x", data, FakeDevice())


def test_doctor_reports_device_health(deployed):
    data = json.loads((deployed / "config/project.json").read_text())
    ok = doctor.check_devices(data, ["mobile-android", "mobile-ios"], FakeIPhone())
    assert ok[0][0] == "OK" and ok[1][0] == "OK" and "CoreDevice" in ok[1][2]
    assert doctor.check_devices(data, ["mobile-ios"], FakeIPhone(connected=False))[0][0] == "WARN"
    reachable = FakeIPhone(connected=False, reachable=True)
    found = doctor.check_devices(data, ["mobile-ios"], reachable)
    assert found[0][0] == "WARN" and "tunnel" in found[0][2] and "device health" in found[0][2]
    assert not reachable.connected  # doctor never raises the tunnel
    assert doctor.check_devices(data, ["mobile-ios"], FakeIPhone(ios_locked=True))[0][0] == "FAIL"
    assert doctor.check_devices(data, ["mobile-android"], FakeDevice(battery=5))[0][0] == "FAIL"
    empty = doctor.check_devices(data, ["mobile-android"], lambda argv, **kw: __import__("subprocess").CompletedProcess(argv, 0, "List of devices attached\n", ""))
    assert empty[0][0] == "WARN"


def test_reserve_records_build_proxy_and_lock(exec_run, deployed):
    set_profile(deployed, platforms={"android": {"app_ids": {"staging": "com.fixture.shop.staging"}, "proxy_method": "app_debug_menu"}})
    fake = FakeDevice()
    session = devices.reserve(exec_run, "android", None, deployed, fake)
    assert session["build"]["version_name"] == "1.0.1" and session["proxy"]["method"] == "app_debug_menu"
    assert session["proxy"]["network"] == "QA-Net" and session["device"]["serial"] == SERIAL
    run = state.load(exec_run, "run.json", deployed)
    assert run["locks"][0]["resource"] == f"device:{session['device']['ref']}"
    assert devices.reserve(exec_run, "android", None, deployed, fake)["reserved_at"] == session["reserved_at"]
    with pytest.raises(HarnessError, match="No iPhone is connected"):
        devices.reserve(exec_run, "ios", None, deployed, FakeIPhone(connected=False))


def test_reserve_refuses_unhealthy_or_missing_devices(exec_run, deployed):
    with pytest.raises(HarnessError, match="gate 28"):
        devices.reserve(exec_run, "android", None, deployed, FakeDevice(battery=3))
    with pytest.raises(HarnessError, match="No Android device dev-zzz"):
        devices.reserve(exec_run, "android", "dev-zzz", deployed, FakeDevice())
    with pytest.raises(HarnessError, match="No device is reserved"):
        devices.load_session(exec_run, "android", deployed)


def test_settings_evidence_boot_and_release(exec_run, deployed, monkeypatch):
    monkeypatch.setattr(devices.time, "sleep", lambda s: None)
    fake = FakeDevice()
    devices.reserve(exec_run, "android", None, deployed, fake)
    entry = devices.stay_awake(exec_run, "android", True, deployed, fake)
    assert entry["before"] == "0" and entry["after"] == "7" and fake.settings["stay_on_while_plugged_in"] == "7"
    devices.note(exec_run, "android", "pref:order_updates", "on", "off", root=deployed)
    again = devices.note(exec_run, "android", "pref:order_updates", "off", "partly", root=deployed)
    assert again["before"] == "on" and again["after"] == "partly"  # the first "before" stays (demo: re-notes were lost)
    with pytest.raises(HarnessError, match="never recorded"):
        devices.note(exec_run, "android", "other", None, None, restored=True, root=deployed)
    boot = devices.boot_check(exec_run, "android", deployed, fake, wait=0)
    assert boot["status"] == "failed" and boot["crash"]  # the fake crash buffer names the app
    shot = devices.shot(exec_run, "android", "L-aaaa03", "s1", deployed, fake)
    assert shot.read_bytes() == PNG and shot.name.startswith("L-aaaa03-")
    with pytest.raises(HarnessError, match="local case ID"):
        devices.shot(exec_run, "android", "case-1", "s1", deployed, fake)
    tree = devices.tree(exec_run, "android", "L-aaaa03", "pass", deployed, fake)
    assert json.loads(tree.read_text())["tree"]["nodes"][0]["label"] == "Notifications"
    video = devices.record(exec_run, "android", "L-aaaa03", "start", deployed, fake)
    assert video.is_absolute() and devices.record(exec_run, "android", "L-aaaa03", "stop", deployed, fake) == video
    left = devices.release(exec_run, "android", deployed, fake)
    assert left["released_at"] is None and left["cleanup"]["status"] == "incomplete"
    assert any("pref:order_updates" in item for item in left["cleanup"]["leftovers"])
    assert fake.settings["stay_on_while_plugged_in"] == "0"
    devices.note(exec_run, "android", "pref:order_updates", None, None, restored=True, root=deployed)
    released = devices.release(exec_run, "android", deployed, fake)
    assert released["released_at"] and released["cleanup"]["status"] == "done"
    assert state.load(exec_run, "run.json", deployed)["locks"] == []
