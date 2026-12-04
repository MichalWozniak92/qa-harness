"""collector-summary.json names no local absolute path (0.5.10): in a real run three summaries carried the run folder
in an ffprobe error and the handoff check refused the report until the prefix was replaced by hand."""
import json
from pathlib import Path

import pytest

from conftest import set_profile, write_json
from exec_fakes import FakeDevice, FakeMCP, case_window, done
from scripts import account_mask, collect_artifacts, devices, evidence_names, handoff_gallery, proxy_ctl

RUN_ID = "20261204T101010Z-ab12"
CASE = "L-1a2b3c"
GATEWAY = [{"service": "Gateway", "environment": "staging", "mode": "real", "owner": "x",
            "check": {"type": "http_get", "url": "https://gateway.staging.example.com/health"}}]


def _clean(value, root, run_dir) -> bool:
    """What the handoff check says about the value written as JSON (no finding: it is accepted as evidence)."""
    text = json.dumps(value, indent=2, ensure_ascii=False)
    return handoff_gallery.scan_text(text, handoff_gallery.local_strings(root, run_dir)) == []


@pytest.fixture
def folders(tmp_path):
    root = tmp_path / "harness"
    run_dir = root / "runs" / "task-QAT-123" / RUN_ID
    run_dir.mkdir(parents=True)
    return root, run_dir


def test_known_folders_become_labels(folders):
    root, run_dir = folders
    relative = evidence_names.relativiser(run_dir, root)
    video = f"recordings/{CASE}-{RUN_ID}-android-recording.mp4"
    assert relative(f"ffprobe failed (exit 1): {run_dir}/{video}: Invalid data found when processing input") == \
        f"ffprobe failed (exit 1): <run>/{video}: Invalid data found when processing input"
    unresolved = str(run_dir).removeprefix("/private")  # macOS: /var is a link to /private/var
    assert relative(f"cannot open {unresolved}/{video}") == f"cannot open <run>/{video}"
    assert relative(f"'{run_dir}'") == "'<run>'"
    assert relative(f"{root}/config/project.json") == "<root>/config/project.json"
    assert relative(f"{Path.home()}/Library/Logs/DiagnosticReports/Runner-2026.ips") == \
        "<home>/Library/Logs/DiagnosticReports/Runner-2026.ips"
    sibling = f"{run_dir}0/run.json"  # another folder whose name starts with this run's
    assert not relative(sibling).startswith("<run>") and _clean(relative(sibling), root, run_dir)


@pytest.mark.parametrize("text, expected", [
    ("/Users/qa-fixture/Desktop/shot.png", "<user>/Desktop/shot.png"),
    ("/home/qa-fixture/logs/app.log", "<user>/logs/app.log"),
    ("copied to /Volumes/Backup/runs/a.mp4", "copied to <volume>/runs/a.mp4"),
    ("/var/folders/ab/cdef123/T/qa-ioslog-1/window.tar", "<tmp>/qa-ioslog-1/window.tar"),
    ("/private/var/folders/ab/cdef123/T/x.json", "<tmp>/x.json"),
    ("/private/tmp/x.log and /tmp/y.log", "<tmp>/x.log and <tmp>/y.log"),
    ("/private/var/mobile/Containers/Runner", "<private>/var/mobile/Containers/Runner"),
    ("file:///Users/qa-fixture/a.png", "<user>/a.png"),
    ("~/Library/Caches/a", "<home>/Library/Caches/a"),
    ("C:\\Users\\qa-fixture\\x.txt", "C:<user>/x.txt"),
    ("\\\\server\\share\\x", "//server/share/x"),
    ("#2 HomePage.build (package:fixture/features/home/home_page.dart:42:7)",
     "#2 HomePage.build (package:fixture/features%2Fhome/home_page.dart:42:7)"),
    ('I flutter: {a:"1", b:\t2}', 'I flutter: {a: "1", b: \t2}'),
    ("E flutter: Exception: boom", "E flutter: Exception: boom"),
])
def test_other_local_paths_never_reach_the_summary(folders, text, expected):
    root, run_dir = folders
    out = evidence_names.relativiser(run_dir, root)(text)
    assert out == expected and _clean(out, root, run_dir)


def test_a_component_after_a_label_that_reads_as_a_local_path_is_escaped(folders):
    root, run_dir = folders
    out = evidence_names.relativiser(run_dir, root)(f"{run_dir}/private/notes.json; {root}/tmp/a")
    assert out == "<run>%2Fprivate/notes.json; <root>%2Ftmp/a" and _clean(out, root, run_dir)


def test_path_fields_become_plain_run_relative_paths(folders):
    root, run_dir = folders
    summary = {"files": [{"path": f"{run_dir}/screenshots/{CASE}-{RUN_ID}-android-pass.png", "bytes": 3}],
               "error_lines": [{"file": f"{run_dir}/artifacts/{CASE}/android/logcat.txt", "line": 2,
                                "text": f"E flutter: cannot read {run_dir}/payloads/real/a.json"}],
               "notes": [f"crash reports: {Path.home()}/Library/Logs/Runner.ips"], "crash": False, "count": 1}
    out = evidence_names.relative_paths(summary, run_dir, root)
    assert out["files"][0]["path"] == f"screenshots/{CASE}-{RUN_ID}-android-pass.png"
    assert out["error_lines"][0] == {"file": f"artifacts/{CASE}/android/logcat.txt", "line": 2,
                                     "text": "E flutter: cannot read <run>/payloads/real/a.json"}
    assert out["notes"] == ["crash reports: <home>/Library/Logs/Runner.ips"] and out["crash"] is False
    assert _clean(out, root, run_dir) and summary["files"][0]["path"].startswith(str(run_dir))  # a copy


class Tools(FakeDevice):
    """The phone plus OCR and ffmpeg: ffprobe cannot read the recording and names its absolute path (the real error)."""

    def __call__(self, argv, **kwargs):
        argv = [str(a) for a in argv]
        if argv[0] == account_mask.SWIFT:
            return done('{"check": "ok"}')
        if argv[0] in {"ffmpeg", "ffprobe"} and "-version" in argv:
            return done("version 7.1")
        if argv[0] == "ffprobe":
            return done("", 1, f"{argv[-1]}: Invalid data found when processing input")
        return super().__call__(argv, **kwargs)


class LostExport(FakeMCP):
    def call(self, name, arguments=None):
        if name == "export_flows":
            return {"is_error": True, "text": f"cannot write {arguments['path']}", "data": None}
        return super().call(name, arguments)


def test_collect_writes_tool_errors_with_relative_paths(exec_run, deployed, monkeypatch):
    set_profile(deployed, env_dependencies=GATEWAY,
                platforms={"android": {"app_ids": {"staging": "com.fixture.shop.staging"}, "proxy_method": "system"}})
    write_json(deployed / "config/test-accounts.local.json",
               {"accounts": [{"alias": "customer A", "identifier": "a@example.com", "role": "customer"}]})
    fake = Tools()
    monkeypatch.setattr(collect_artifacts.time, "time", lambda: fake.epoch)
    devices.reserve(exec_run, "android", None, deployed, fake)
    proxy_ctl.set_proxy(exec_run, "android", deployed, fake)
    video = f"recordings/L-aaaa03-{exec_run.name}-android-recording.mp4"
    (exec_run / video).write_bytes(b"not a video")
    start, end = case_window(fake)
    summary = collect_artifacts.collect(exec_run, "L-aaaa03", "android", start, end, "FAIL", deployed, fake, LostExport())
    note = next(n for n in summary["notes"] if "ffprobe failed" in n)
    assert f"(ffprobe failed (exit 1): <run>/{video}: Invalid data found when processing input)" in note
    assert summary["flows"]["note"] == ("export failed for gateway.staging.example.com: cannot write "
                                        "<run>/artifacts/L-aaaa03/android/flows-gateway.staging.example.com.har")
    written = (exec_run / "artifacts/L-aaaa03/android/collector-summary.json").read_text(encoding="utf-8")
    assert json.loads(written) == summary and str(exec_run) not in written
    assert handoff_gallery.scan_text(written, handoff_gallery.local_strings(deployed, exec_run)) == []

    def unreachable():
        raise OSError(f"[Errno 2] No such file or directory: '{exec_run}/proxy/android/session.json'")
    down = collect_artifacts.collect(exec_run, "L-aaaa03", "android", start, end, "FAIL", deployed, fake, unreachable)
    assert down["flows"]["note"] == ("Proxyman export unavailable: [Errno 2] No such file or directory: "
                                     "'<run>/proxy/android/session.json'")


def test_prune_rewrites_an_older_summary_without_local_paths(exec_run, deployed):
    folder = evidence_names.artifacts_dir(exec_run, "L-aaaa03", "android")
    folder.mkdir(parents=True)
    write_json(folder / "collector-summary.json", {
        "schema_version": 1, "run_id": exec_run.name, "case_id": "L-aaaa03", "platform": "android", "status": "FAIL",
        "window": {"start": "2026-12-04T10:10:10Z", "end": "2026-12-04T10:11:10Z"}, "crash": False, "anr": None,
        "app_frames": [], "error_lines": [], "files": [], "kept": "pending",
        "notes": [f"OCR: recording x.mp4 deleted (ffprobe failed (exit 1): {exec_run}/recordings/x.mp4: Invalid data)",
                  f"see {Path.home()}/Library/Logs/x.ips"]})
    assert collect_artifacts.prune(exec_run, "L-aaaa03", "android", "FAIL", [], False, root=deployed)["kept"] == "all"
    text = (folder / "collector-summary.json").read_text(encoding="utf-8")
    summary = json.loads(text)
    assert summary["kept"] == "all" and summary["notes"] == [
        "OCR: recording x.mp4 deleted (ffprobe failed (exit 1): <run>/recordings/x.mp4: Invalid data)",
        "see <home>/Library/Logs/x.ips"]
    assert handoff_gallery.scan_text(text, handoff_gallery.local_strings(deployed, exec_run)) == []
