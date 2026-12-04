"""Fresh install by script (rule 14, decision 2026-12-04): consent first, Android pm clear, iPhone delete, restart,
unlock, TestFlight and confirm, recorded in the device session and listed at release; the order permission."""
import pytest

from exec_fakes import FakeDevice, FakeIPhone, done
from scripts import devices, exec_queue, fresh_install, state
from scripts.common import HarnessError

APP = "com.fixture.shop.staging"


class ResettablePhone(FakeIPhone):
    """FakeIPhone plus app delete, restart, TestFlight launch and Android pm clear."""

    def __init__(self, *args, lock_after_restart=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.lock_after_restart = lock_after_restart
        self.cleared = []

    def devicectl(self, args):
        if args[:3] == ["device", "uninstall", "app"]:
            assert args[-1] == APP
            self.app_installed, self.running = False, False
            return self._json({})
        if args[:2] == ["device", "reboot"]:
            self.ios_locked = self.lock_after_restart
            return self._json({})
        if args[:3] == ["device", "process", "launch"] and args[-1] == fresh_install.TESTFLIGHT:
            return self._json({"process": {"processIdentifier": 9}})
        return super().devicectl(args)

    def adb(self, args):
        if args[:4] == ["shell", "pm", "clear", APP]:
            self.cleared.append(APP)
            return done("Success\n")
        return super().adb(args)


def _consent(run_dir, deployed):
    state.add_consent(run_dir, fresh_install.CONSENT, "fresh installs of the run's build", "Tester", root=deployed)


def test_fresh_install_needs_the_consent_and_clears_android_data(exec_run, deployed):
    fake = ResettablePhone()
    devices.reserve(exec_run, "android", None, deployed, fake)
    with pytest.raises(HarnessError, match="consent"):
        fresh_install.start(exec_run, "android", deployed, fake)
    _consent(exec_run, deployed)
    entry = fresh_install.start(exec_run, "android", deployed, fake)
    assert entry["method"] == "pm_clear" and entry["status"] == "done" and entry["build"] == "1.0.1 (22)"
    assert fake.cleared == [APP]
    assert any(c[-3:] == ["am", "force-stop", APP] for c in fake.calls)
    session = devices.release(exec_run, "android", deployed, fake)
    assert session["released_at"] and any("fresh install pm_clear done" in line for line in session["cleanup"]["info"])
    assert not any("fresh install" in line for line in session["cleanup"]["leftovers"])


def test_iphone_fresh_install_restarts_waits_for_unlock_and_confirms_the_testflight_build(exec_run, deployed):
    fake = ResettablePhone(lock_after_restart=True)
    devices.reserve(exec_run, "ios", None, deployed, fake)
    _consent(exec_run, deployed)
    with pytest.raises(fresh_install.ExecutorStep, match="unlock"):
        fresh_install.start(exec_run, "ios", deployed, fake, sleep=lambda s: None)
    calls = [c[2:5] for c in fake.calls if c[:2] == ["xcrun", "devicectl"]]
    assert ["device", "uninstall", "app"] in calls and ["device", "reboot", "--device"] in calls
    assert fresh_install.pending(devices.load_session(exec_run, "ios", deployed))["status"] == "waiting_unlock"
    with pytest.raises(HarnessError, match="already under way"):
        fresh_install.start(exec_run, "ios", deployed, fake, sleep=lambda s: None)
    with pytest.raises(HarnessError, match="Nothing to confirm"):
        fresh_install.confirm(exec_run, "ios", deployed, fake)
    fake.ios_locked = False  # the tester unlocked the phone
    with pytest.raises(fresh_install.ExecutorStep, match="TestFlight is open"):
        fresh_install.resume(exec_run, "ios", deployed, fake, sleep=lambda s: None)
    leftover = devices.release(exec_run, "ios", deployed, fake)  # the app is not back yet
    assert not leftover["released_at"] and any("waiting_testflight" in line for line in leftover["cleanup"]["leftovers"])
    with pytest.raises(HarnessError, match="not installed"):
        fresh_install.confirm(exec_run, "ios", deployed, fake)
    fake.app_installed = True  # the executor installed the build in TestFlight
    fake.running = True
    with pytest.raises(HarnessError, match="already running"):
        fresh_install.confirm(exec_run, "ios", deployed, fake)
    fake.running = False
    entry = fresh_install.confirm(exec_run, "ios", deployed, fake)
    assert entry["status"] == "done" and entry["method"] == "uninstall_restart_testflight" and entry["restarted_at"]
    session = devices.release(exec_run, "ios", deployed, fake)
    assert any("uninstall_restart_testflight done" in line for line in session["cleanup"]["info"])


def test_unlocked_iphone_goes_straight_to_testflight_and_a_wrong_build_is_refused(exec_run, deployed):
    fake = ResettablePhone()
    devices.reserve(exec_run, "ios", None, deployed, fake)
    _consent(exec_run, deployed)
    with pytest.raises(fresh_install.ExecutorStep, match="never tap Open"):
        fresh_install.start(exec_run, "ios", deployed, fake, sleep=lambda s: None)
    assert any(c[-1] == fresh_install.TESTFLIGHT for c in fake.calls)
    fake.app_installed = True
    session = devices.load_session(exec_run, "ios", deployed)
    session["build"]["version_code"] = "23"  # the run tests another build than TestFlight installed
    devices.save_session(exec_run, "ios", session, deployed)
    with pytest.raises(HarnessError, match="the run tests 1.0.1 \\(23\\)"):
        fresh_install.confirm(exec_run, "ios", deployed, fake)


def test_order_permissions_name_the_fresh_install_only_with_the_consent(exec_run, deployed):
    devices.reserve(exec_run, "android", None, deployed, FakeDevice())
    exec_queue.build_queue(exec_run, deployed)
    order = exec_queue.write_order(exec_run, "android-b1", deployed)
    assert "fresh_install" not in order
    assert "device fresh-install" not in (exec_run / "orders/exec-android-b1.md").read_text()
    _consent(exec_run, deployed)
    order = exec_queue.write_order(exec_run, "android-b2", deployed)
    md = (exec_run / "orders/exec-android-b2.md").read_text()
    assert order["fresh_install"] is True and exec_queue.PERMISSIONS in md
    assert "python3 qa.py device fresh-install" in md and "<run>" not in md.split("## Permissions")[1].split("##")[0]
