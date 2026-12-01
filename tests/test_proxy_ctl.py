"""Build step 3: proxy methods system and app_debug_menu (gate 5), restoration (rule 14), Proxyman qa- rules (gate 12)."""
import pytest

from conftest import set_profile
from exec_fakes import FakeDevice, FakeMCP
from scripts import devices, proxy_ctl
from scripts.common import HarnessError


def _reserve(run, root, fake, method):
    set_profile(root, platforms={"android": {"app_ids": {"staging": "com.fixture.shop.staging"}, "proxy_method": method}})
    return devices.reserve(run, "android", None, root, fake)


def test_system_proxy_is_set_and_restored_to_the_exact_value(exec_run, deployed):
    fake = FakeDevice()
    _reserve(exec_run, deployed, fake, "system")
    proxy = proxy_ctl.set_proxy(exec_run, "android", deployed, fake)
    assert proxy["status"] == "set" and proxy["target"] == "192.168.1.10:9090" and fake.settings["http_proxy"] == proxy["target"]
    assert proxy_ctl.restore(exec_run, "android", deployed, fake) is None
    assert fake.settings["http_proxy"] is None  # it was not set before the run
    assert devices.load_session(exec_run, "android", deployed)["proxy"]["status"] == "restored"


def test_a_foreign_system_proxy_needs_the_tester(exec_run, deployed):
    fake = FakeDevice(proxy="10.0.0.5:8888")
    _reserve(exec_run, deployed, fake, "system")
    with pytest.raises(HarnessError, match="ask the tester"):
        proxy_ctl.set_proxy(exec_run, "android", deployed, fake)
    proxy_ctl.set_proxy(exec_run, "android", deployed, fake, force=True)
    proxy_ctl.restore(exec_run, "android", deployed, fake)
    assert fake.settings["http_proxy"] == "10.0.0.5:8888"


def test_debug_menu_proxy_is_the_executors_job(exec_run, deployed):
    fake = FakeDevice()
    _reserve(exec_run, deployed, fake, "app_debug_menu")
    proxy = proxy_ctl.set_proxy(exec_run, "android", deployed, fake)
    assert proxy["status"] == "pending_executor" and "proxy-confirm" in proxy["note"] and fake.settings["http_proxy"] is None
    confirmed = proxy_ctl.confirm(exec_run, "android", "off", "192.168.1.10:9090", root=deployed)
    assert confirmed["status"] == "set" and confirmed["before"] == "off"
    assert "debug menu" in proxy_ctl.restore(exec_run, "android", deployed, fake)
    assert proxy_ctl.confirm(exec_run, "android", restored=True, root=deployed)["status"] == "restored"
    assert proxy_ctl.restore(exec_run, "android", deployed, fake) is None


def test_a_debug_proxy_set_again_after_an_app_restart_is_kept_in_the_history(exec_run, deployed):
    fake = FakeDevice()
    _reserve(exec_run, deployed, fake, "app_debug_menu")
    proxy_ctl.set_proxy(exec_run, "android", deployed, fake)
    target = "192.168.1.10:9090"
    proxy_ctl.confirm(exec_run, "android", "off", target, root=deployed)
    proxy_ctl.confirm(exec_run, "android", "off", target, root=deployed)  # the app switched it off on a restart
    proxy_ctl.restore(exec_run, "android", deployed, fake)
    proxy = proxy_ctl.confirm(exec_run, "android", restored=True, root=deployed)
    assert [h["action"] for h in proxy["history"]] == ["set", "set", "restored"]
    assert proxy["history"][1] == dict(proxy["history"][1], before="off", after=target) and proxy["before"] == "off"
    assert all(h["at"] for h in proxy["history"])


def test_system_proxy_changes_are_kept_in_the_history(exec_run, deployed):
    fake = FakeDevice()
    _reserve(exec_run, deployed, fake, "system")
    proxy_ctl.set_proxy(exec_run, "android", deployed, fake)
    proxy_ctl.restore(exec_run, "android", deployed, fake)
    history = devices.load_session(exec_run, "android", deployed)["proxy"]["history"]
    assert [h["action"] for h in history] == ["set", "restored"]


def test_unconfirmed_debug_proxy_needs_no_restoration_and_system_proxy_cannot_be_confirmed(exec_run, deployed):
    fake = FakeDevice()
    _reserve(exec_run, deployed, fake, "app_debug_menu")
    proxy_ctl.set_proxy(exec_run, "android", deployed, fake)
    assert proxy_ctl.restore(exec_run, "android", deployed, fake) is None
    with pytest.raises(HarnessError, match="never set"):
        proxy_ctl.confirm(exec_run, "android", restored=True, root=deployed)


def test_proxy_module_off_and_mac_without_wifi(exec_run, deployed):
    data = set_profile(deployed)
    set_profile(deployed, modules=[m for m in data["modules"] if m != "proxy"])
    fake = FakeDevice()
    session = devices.reserve(exec_run, "android", None, deployed, fake)
    assert session["proxy"]["method"] == "none"
    assert "not captured" in proxy_ctl.set_proxy(exec_run, "android", deployed, fake)["note"]


def test_network_check_and_qa_rules(exec_run, deployed):
    fake = FakeDevice()
    _reserve(exec_run, deployed, fake, "system")
    result = proxy_ctl.network_check(exec_run, "android", deployed, fake, FakeMCP())
    assert result["network"] == "QA-Net" and "recording on" in result["proxyman"]
    assert "unavailable" in proxy_ctl.network_check(exec_run, "android", deployed, fake, FakeMCP(error=True))["proxyman"]
    run_id = exec_run.name
    mcp = FakeMCP(rules=[{"id": "1", "name": f"qa-{run_id}-http500", "rule_type": "scripting"},
                         {"id": "2", "name": f"qa-{run_id}-empty", "rule_type": "maplocal"},
                         {"id": "3", "name": "tester's own rule", "rule_type": "maplocal"}], fail_delete={"2"})
    report = proxy_ctl.run_rules(run_id, True, mcp)
    assert report["deleted"] == [f"qa-{run_id}-http500"] and report["status"] == "partial"
    assert report["left"] == [f"delete Proxyman rule qa-{run_id}-empty"]
    assert proxy_ctl.run_rules(run_id, False, FakeMCP(rules=mcp.rules))["left"] == [
        f"delete Proxyman rule qa-{run_id}-http500", f"delete Proxyman rule qa-{run_id}-empty"]
    down = proxy_ctl.run_rules(run_id, True, FakeMCP(error=True))
    assert down["status"] == "unavailable" and down["left"]
    assert proxy_ctl._rules({"data": [{"name": "a"}]}) == [{"name": "a"}]
    assert proxy_ctl._rules({"data": {"maplocal": [{"name": "b"}]}}) == [{"name": "b"}]
