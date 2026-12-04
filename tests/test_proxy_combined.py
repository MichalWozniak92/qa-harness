"""0.5.10: the debug menu proxy and the system proxy together on every tested phone (proxy_method app_debug_menu+system,
gate 5, rule 14), recorded and restored, and a change the tester made by hand confirmed with --by tester."""
import pytest

from conftest import set_profile
from exec_fakes import FakeDevice, FakeIPhone, FakeMCP, case_window
from scripts import collect_artifacts, devices, exec_queue, proxy_ctl, run_control
from scripts.common import HarnessError
from test_collect_and_manual import HAR

COMBINED = "app_debug_menu+system"


def _android(exec_run, deployed, fake, method=COMBINED):
    set_profile(deployed, platforms={"android": {"app_ids": {"staging": "com.fixture.shop.staging"}, "proxy_method": method}},
                env_dependencies=[{"service": "Gateway", "environment": "staging", "mode": "real", "owner": "x",
                                   "check": {"type": "http_get", "url": "https://gateway.staging.example.com/health"}}])
    return devices.reserve(exec_run, "android", None, deployed, fake)


def test_android_sets_the_system_part_by_script_and_restores_both(exec_run, deployed):
    fake = FakeDevice()
    session = _android(exec_run, deployed, fake)
    assert session["proxy"]["method"] == "app_debug_menu" and session["proxy"]["system_proxy"]["status"] == "not_set"
    proxy = proxy_ctl.set_proxy(exec_run, "android", deployed, fake)
    assert proxy["status"] == "pending_executor" and proxy["system_proxy"]["status"] == "set"
    assert fake.settings["http_proxy"] == "192.168.1.10:9090" and "Two proxies" in proxy["note"]
    with pytest.raises(HarnessError, match="set and restored by script"):
        proxy_ctl.confirm(exec_run, "android", restored=True, root=deployed, channel="system")
    proxy_ctl.confirm(exec_run, "android", "off", "192.168.1.10:9090", root=deployed)
    left = proxy_ctl.restore(exec_run, "android", deployed, fake)
    assert fake.settings["http_proxy"] is None and "debug menu" in left and "--by tester" in left
    session = devices.load_session(exec_run, "android", deployed)
    assert session["proxy"]["system_proxy"]["status"] == "restored" and session["proxy"]["status"] == "restore_pending"
    # the tester switched the debug menu proxy off by hand after the run (first project, 2026-12-04)
    done = proxy_ctl.confirm(exec_run, "android", after="off", restored=True, root=deployed, by="tester")
    assert done["status"] == "restored" and done["restored_by"] == "tester" and done["history"][-1]["by"] == "tester"
    assert proxy_ctl.restore(exec_run, "android", deployed, fake) is None


def test_ios_executor_confirms_both_channels(exec_run, deployed):
    set_profile(deployed, platforms={"ios": {"app_ids": {"staging": "com.fixture.shop.staging"}, "proxy_method": COMBINED,
                                             "settings_language": "en"}})
    fake = FakeIPhone()
    devices.reserve(exec_run, "ios", None, deployed, fake)
    proxy = proxy_ctl.set_proxy(exec_run, "ios", deployed, fake)
    assert proxy["system_proxy"]["status"] == "pending_executor" and "--channel system" in proxy["note"]
    proxy_ctl.confirm(exec_run, "ios", "off", "192.168.1.10:9090", root=deployed)
    proxy_ctl.confirm(exec_run, "ios", "Off", "192.168.1.10:9090", root=deployed, channel="system")
    session = devices.load_session(exec_run, "ios", deployed)
    assert proxy_ctl.open_channels(session["proxy"]) == ["app_debug_menu", "system"]
    assert run_control._needs_executor_cleanup(session)
    left = proxy_ctl.restore(exec_run, "ios", deployed, fake)
    assert "Wi-Fi proxy back to Off" in left and "debug menu" in left
    proxy_ctl.confirm(exec_run, "ios", after="Off", restored=True, root=deployed, channel="system")
    proxy_ctl.confirm(exec_run, "ios", restored=True, root=deployed)
    assert proxy_ctl.open_channels(devices.load_session(exec_run, "ios", deployed)["proxy"]) == []


def test_orders_carry_both_proxies(exec_run, deployed):
    fake = FakeDevice()
    _android(exec_run, deployed, fake)
    proxy_ctl.set_proxy(exec_run, "android", deployed, fake)
    exec_queue.build_queue(exec_run, deployed)
    order = exec_queue.write_order(exec_run, "android-b1", deployed)
    assert order["proxy"]["method"] == COMBINED and "System proxy" in order["proxy"]["instructions"]


def test_the_collector_exports_flows_when_only_the_system_proxy_was_on(exec_run, deployed, monkeypatch):
    fake = FakeDevice()
    monkeypatch.setattr(collect_artifacts.time, "time", lambda: fake.epoch)
    _android(exec_run, deployed, fake)
    from datetime import timedelta
    from scripts.common import parse_iso
    start, end = case_window(fake)
    monkeypatch.setattr(proxy_ctl, "iso", lambda: (parse_iso(start) - timedelta(seconds=60)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    proxy_ctl.set_proxy(exec_run, "android", deployed, fake)
    summary = collect_artifacts.collect(exec_run, "L-aaaa03", "android", start, end, "PASS", deployed, fake, FakeMCP(har=HAR))
    flows = summary["flows"]
    assert flows["exported"] and flows["proxy_confirmed_at"] == [] and flows["system_proxy_set_at"]
    assert "only the system proxy" in flows["note"]
