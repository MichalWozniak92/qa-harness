"""Build step 3: artifact collector with collector-summary.json (brief section 8), keep-on-pass policy, images shrunk
before a model, and the tester's exec-manual script (no model, executed_by tester)."""
import json

import pytest

from conftest import set_profile
from exec_fakes import PNG, FakeDevice, FakeMCP, Proc, case_window as _window
from scripts import collect_artifacts, devices, exec_queue, image_prep, manual_run, proxy_ctl
from scripts.common import HarnessError

HAR = {"log": {"entries": [{"request": {"url": "https://gateway.staging.example.com/v1/me?access_token=abc&x=1",
                                         "headers": [{"name": "Authorization", "value": "Bearer secret"}, {"name": "Accept", "value": "json"}],
                                         "cookies": [{"name": "s", "value": "1"}], "queryString": [{"name": "access_token", "value": "abc"}]},
                             "response": {"headers": [{"name": "Set-Cookie", "value": "s=2"}],
                                          "content": {"text": '{"refresh_token": "r1", "name": "Anna"}'}}}]}}


def test_collect_summarises_logs_crash_and_flows(exec_run, deployed, monkeypatch):
    set_profile(deployed, env_dependencies=[{"service": "Gateway", "environment": "staging", "mode": "real", "owner": "x",
                                             "check": {"type": "http_get", "url": "https://gateway.staging.example.com/health"}}],
                platforms={"android": {"app_ids": {"staging": "com.fixture.shop.staging"}, "proxy_method": "system"}})
    fake = FakeDevice()
    monkeypatch.setattr(collect_artifacts.time, "time", lambda: fake.epoch)
    devices.reserve(exec_run, "android", None, deployed, fake)
    proxy_ctl.set_proxy(exec_run, "android", deployed, fake)
    devices.shot(exec_run, "android", "L-aaaa03", "s1", deployed, fake)
    start, end = _window(fake)
    summary = collect_artifacts.collect(exec_run, "L-aaaa03", "android", start, end, "FAIL", deployed, fake, FakeMCP(har=HAR))
    assert summary["crash"] and any("com.fixture.shop.Checkout.pay" in f for f in summary["app_frames"])
    assert not any("android.os.Handler" in f for f in summary["app_frames"])  # system frames are left out
    assert any("Exception: boom" in line["text"] for line in summary["error_lines"])
    assert not any("outside the window" in line["text"] for line in summary["error_lines"])
    assert summary["flows"] == {"exported": True, "count": 1, "hosts": ["gateway.staging.example.com"]}
    har = (exec_run / "artifacts/L-aaaa03/android/flows-gateway.staging.example.com.har").read_text()
    assert "secret" not in har and "abc" not in har and '"r1"' not in har and "Anna" in har
    assert any(f["kind"] == "screenshot" for f in summary["files"]) and summary["kept"] == "pending"
    down = collect_artifacts.collect(exec_run, "L-aaaa03", "android", start, end, "FAIL", deployed, fake, FakeMCP(error=True))
    assert not down["flows"]["exported"] and "unavailable" in down["flows"]["note"]
    with pytest.raises(HarnessError, match="local case ID"):
        collect_artifacts.collect(exec_run, "case", "android", start, end, None, deployed, fake)


def test_flow_export_names_each_failure_and_the_debug_proxy_confirmations(exec_run, deployed, monkeypatch):
    from datetime import timedelta
    from scripts.common import parse_iso
    set_profile(deployed, env_dependencies=[{"service": "Gateway", "environment": "staging", "mode": "real", "owner": "x",
                                             "check": {"type": "http_get", "url": "https://gateway.staging.example.com/health"}}],
                platforms={"android": {"app_ids": {"staging": "com.fixture.shop.staging"}, "proxy_method": "app_debug_menu"}})
    fake = FakeDevice()
    monkeypatch.setattr(collect_artifacts.time, "time", lambda: fake.epoch)
    devices.reserve(exec_run, "android", None, deployed, fake)
    proxy_ctl.set_proxy(exec_run, "android", deployed, fake)
    start, end = _window(fake)
    unconfirmed = collect_artifacts.collect(exec_run, "L-aaaa03", "android", start, end, "PASS", deployed, fake, FakeMCP(har=HAR))
    assert not unconfirmed["flows"]["exported"] and "not confirmed" in unconfirmed["flows"]["note"]

    def at(seconds):
        return (parse_iso(start) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for moment in (at(-600), at(-60), at(2)):  # set up, then set again after app launches (the app resets it)
        monkeypatch.setattr(proxy_ctl, "iso", lambda moment=moment: moment)
        proxy_ctl.confirm(exec_run, "android", "off", "192.168.1.10:9090", root=deployed)
    summary = collect_artifacts.collect(exec_run, "L-aaaa03", "android", start, end, "PASS", deployed, fake, FakeMCP(har=HAR))
    assert summary["flows"]["exported"] and summary["flows"]["proxy_confirmed_at"] == [at(-60), at(2)]
    failed = collect_artifacts.collect(exec_run, "L-aaaa03", "android", start, end, "PASS", deployed, fake, FakeMCP(har=None))
    assert not failed["flows"]["exported"] and "gateway.staging.example.com: no flows" in failed["flows"]["note"]
    set_profile(deployed, env_dependencies=[])
    nothing = collect_artifacts.collect(exec_run, "L-aaaa03", "android", start, end, "PASS", deployed, fake, FakeMCP(har=HAR))
    assert "no hosts" in nothing["flows"]["note"]


def test_prune_follows_artifact_keep_on_pass(exec_run, deployed):
    fake = FakeDevice()
    devices.reserve(exec_run, "android", None, deployed, fake)
    for label in ("s1", "s2", "pass"):
        devices.shot(exec_run, "android", "L-aaaa03", label, deployed, fake)
    keep = f"screenshots/L-aaaa03-{exec_run.name}-android-pass.png"
    assert collect_artifacts.prune(exec_run, "L-aaaa03", "android", "FAIL", [keep], False)["kept"] == "all"
    assert collect_artifacts.prune(exec_run, "L-aaaa03", "android", "PASS", [keep], True)["kept"] == "all"
    other = exec_run / f"screenshots/L-aaaa03-{exec_run.name}-ios-s1.png"  # the other platform's file stays (step 4)
    other.write_bytes(b"png")
    result = collect_artifacts.prune(exec_run, "L-aaaa03", "android", "PASS", [keep], False)
    assert result["kept"] == "evidence_only" and len(result["removed"]) == 2 and (exec_run / keep).is_file()
    assert other.is_file()


def test_image_prep_shrinks_and_crops_inside_the_run(exec_run):
    calls = []
    fake = FakeDevice()
    source = exec_run / "screenshots/L-aaaa03-x-pass.png"
    source.write_bytes(PNG)
    target = image_prep.prep(exec_run, source, runner=lambda argv, **kw: calls.append(argv) or fake(argv, **kw))
    assert target.parent.name == "prepped" and calls[0][1:3] == [str(source.resolve()), "-Z"]
    cropped = image_prep.prep(exec_run, source, crop="0,100,1080,400", runner=lambda argv, **kw: calls.append(argv) or fake(argv, **kw))
    assert "crop-0-100-1080-400" in cropped.name and "--cropOffset" in calls[1]
    with pytest.raises(HarnessError, match="x,y,width,height"):
        image_prep.prep(exec_run, source, crop="big", runner=fake)
    outside = exec_run.parent / "outside.png"
    outside.write_bytes(PNG)
    with pytest.raises(HarnessError, match="inside the run folder"):
        image_prep.prep(exec_run, outside, runner=fake)
    with pytest.raises(HarnessError, match="does not exist"):
        image_prep.prep(exec_run, exec_run / "none.png", runner=fake)


def test_manual_run_guides_the_tester_and_writes_the_result(exec_run, deployed, monkeypatch):
    fake = FakeDevice()
    monkeypatch.setattr(collect_artifacts.time, "time", lambda: fake.epoch)
    devices.reserve(exec_run, "android", None, deployed, fake)
    exec_queue.build_queue(exec_run, deployed)
    from scripts import state
    for batch in ("android-b1", "android-b2"):
        state.update_batch(exec_run, batch, {"status": "done"}, deployed)
    exec_queue.write_order(exec_run, "android-b3", deployed)
    answers = iter(["x", "c", "r", "r", "o", "TalkBack read all three", "p"])
    out = []
    result = manual_run.run(exec_run, "android-b3", deployed, prompt_fn=lambda text: next(answers), out=out.append,
                            runner=fake, popen=Proc)
    case = result["cases"][0]
    assert case["status"] == "PASS" and case["executed_by"] == "tester" and len(case["evidence"]) == 2
    assert case["observed"] == "TalkBack read all three" and result["executor"] == "exec-manual"
    assert (exec_run / "results/exec-manual-android-b3.json").is_file() and any("Expected:" in line for line in out)
    assert manual_run.done_marker(exec_run / "results/exec-manual-android-b3.json").is_file()
    assert any("Evidence first" in line for line in out)
    assert (exec_run / "artifacts/L-aaaa04/android/collector-summary.json").is_file()
    state.merge_result(exec_run, exec_run / "results/exec-manual-android-b3.json", deployed)
    scenario = state.load(exec_run, "run-results.json", deployed)["scenarios"][0]
    assert scenario["executed_by"] == "tester" and scenario["status"] == "PASS"


@pytest.mark.parametrize("answers,status,extra", [
    (["p"], "INCONCLUSIVE", "no_evidence"),
    (["c", "f", "the toggle stayed on"], "FAIL", "the toggle stayed on"),
    (["b", "no TalkBack on this phone", "enable TalkBack"], "BLOCKED", "enable TalkBack"),
    (["s", "out of time"], "NOT_RUN", "skipped_by_tester"),
])
def test_manual_run_statuses(exec_run, deployed, monkeypatch, answers, status, extra):
    fake = FakeDevice()
    monkeypatch.setattr(collect_artifacts.time, "time", lambda: fake.epoch)
    devices.reserve(exec_run, "android", None, deployed, fake)
    exec_queue.build_queue(exec_run, deployed)
    from scripts import state
    for batch in ("android-b1", "android-b2"):
        state.update_batch(exec_run, batch, {"status": "done"}, deployed)
    exec_queue.write_order(exec_run, "android-b3", deployed)
    replies = iter(answers)
    result = manual_run.run(exec_run, "android-b3", deployed, prompt_fn=lambda text: next(replies), out=lambda s: None,
                            runner=fake, popen=Proc)
    case = result["cases"][0]
    assert case["status"] == status and extra in json.dumps(case)


def test_manual_run_drops_a_recording_the_masker_deleted_and_says_so(exec_run, deployed, monkeypatch):
    """Step 5 demo: the result cited a tester's recording the account masker had deleted (gate 11 went red later)."""
    fake = FakeDevice()
    devices.reserve(exec_run, "android", None, deployed, fake)
    exec_queue.build_queue(exec_run, deployed)
    from scripts import state
    for batch in ("android-b1", "android-b2"):
        state.update_batch(exec_run, batch, {"status": "done"}, deployed)
    exec_queue.write_order(exec_run, "android-b3", deployed)

    def masker(run_dir, case_id, platform, *args, **kwargs):
        for video in (run_dir / "recordings").glob("*.mp4"):
            video.unlink()
        return {}
    monkeypatch.setattr(collect_artifacts, "collect", masker)
    replies, out = iter(["r", "r", "p"]), []
    result = manual_run.run(exec_run, "android-b3", deployed, prompt_fn=lambda text: next(replies), out=out.append,
                            runner=fake, popen=Proc)
    case = result["cases"][0]
    assert case["status"] == "INCONCLUSIVE" and case["subtype"] == "no_evidence" and case["evidence"] == []
    assert case["attempts"][-1]["status"] == "INCONCLUSIVE" and any(line.startswith("NOT KEPT:") for line in out)
    saved = json.loads((exec_run / "results/exec-manual-android-b3.json").read_text())
    assert saved["cases"][0]["evidence"] == []


def test_manual_run_quit_returns_the_case(exec_run, deployed):
    fake = FakeDevice()
    devices.reserve(exec_run, "android", None, deployed, fake)
    exec_queue.build_queue(exec_run, deployed)
    from scripts import state
    for batch in ("android-b1", "android-b2"):
        state.update_batch(exec_run, batch, {"status": "done"}, deployed)
    exec_queue.write_order(exec_run, "android-b3", deployed)
    result = manual_run.run(exec_run, "android-b3", deployed, prompt_fn=lambda text: "q", out=lambda s: None, runner=fake, popen=Proc)
    assert result["cases"] == [] and result["returned"][0]["id"] == "L-aaaa04"
    with pytest.raises(HarnessError, match="not an ordered exec-manual batch"):
        manual_run.run(exec_run, "android-b1", deployed, prompt_fn=lambda text: "q", out=lambda s: None, runner=fake)
