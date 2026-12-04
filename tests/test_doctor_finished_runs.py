"""0.5.10: doctor warns about runs still active whose every step is done or skipped (their close step was set before the
close step closed a run, 0.5.7): their consents keep counting for the guard and a new run of the ticket is refused."""
import json

from scripts import doctor, profile, run_folder, state
from scripts.common import read_json


def finished(run_dir, status="active", close="done"):
    """Every step final while the run stays open, as a run finished before 0.5.7 looks."""
    run = json.loads((run_dir / "run.json").read_text())
    for step in run["steps"]:
        step.update(status="done", started_at="2026-12-01T10:00:00Z", finished_at="2026-12-01T11:00:00Z")
    run["steps"][-1]["status"] = close
    run["status"] = status
    (run_dir / "run.json").write_text(json.dumps(run))


def warnings(root, data):
    return [(status, name, detail) for status, name, detail in doctor.check_finished_runs(root, data)]


def test_the_template_has_no_runs_and_no_warning(template):
    defaults = read_json(template / "config/project.defaults.json")
    assert doctor.check_finished_runs(template, defaults) == []


def test_a_finished_task_run_still_active_is_a_warning_with_its_fix(deployed, run_dir):
    data = profile.load(deployed)
    assert warnings(deployed, data) == []  # steps still pending: a live run
    finished(run_dir)
    [(status, name, detail)] = warnings(deployed, data)
    where = run_dir.relative_to(deployed.resolve()).as_posix()
    assert status == "WARN" and name == "finished run"
    assert detail.startswith(f"{where} (task QAT-123) is still active although every step is done or skipped")
    assert "its close step should have closed it" in detail and "consents still count for the guard" in detail
    assert "a new run of QAT-123 is refused" in detail
    assert detail.endswith(f"python3 qa.py state status {run_dir.name} closed")
    text, code = doctor.render(warnings(deployed, data))
    assert text.startswith(f"WARN finished run: {where} ") and text.endswith("0 failed, 1 warnings") and code == 0
    assert run_folder.resolve_run(deployed, run_dir.name) == run_dir.resolve()  # the command's reference finds the run
    state.set_status(run_dir, "closed", deployed)  # what python3 qa.py state status <run> closed does
    assert warnings(deployed, data) == []


def test_a_skipped_close_step_and_a_paused_run_are_reported(deployed, run_dir):
    data = profile.load(deployed)
    finished(run_dir, status="paused", close="skipped")
    [(_, _, detail)] = warnings(deployed, data)
    assert "is still paused" in detail and "set before 0.5.7 or skipped" in detail
    assert "consents" not in detail and "a new run of QAT-123 is refused" in detail


def test_a_discovery_run_names_its_last_step_and_no_ticket(template):
    defaults = read_json(template / "config/project.defaults.json")
    folder = template / "runs/discovery/20261201T100000Z-abcd"
    folder.mkdir(parents=True)
    steps = [{"id": "stage", "status": "done", "finished_at": "2026-12-01T10:00:00Z"},
             {"id": "test_plan", "status": "skipped", "finished_at": "2026-12-01T12:00:00Z"},
             {"id": "interview", "status": "done", "finished_at": "2026-12-01T11:00:00Z"}]
    (folder / "run.json").write_text(json.dumps({"kind": "discovery", "issue": None, "status": "active", "steps": steps}))
    [(_, _, detail)] = warnings(template, defaults)
    assert detail.startswith("runs/discovery/20261201T100000Z-abcd (discovery) is still active")
    assert "its test_plan step should have closed it (set before 0.5.8" in detail and "refused" not in detail


def test_unreadable_closed_and_unfinished_runs_are_skipped(template):
    defaults = read_json(template / "config/project.defaults.json")
    base = template / "runs/task-QAT-1"
    for name, content in {"a": b"{not json", "b": b"\xff\xfe\x00", "c": b"[]", "d": b'{"status": "active"}',
                          "e": b'{"status": "active", "steps": "done"}',
                          "f": json.dumps({"status": "closed", "steps": [{"id": "close", "status": "done"}]}).encode(),
                          "g": json.dumps({"status": "active", "steps": [{"id": "close", "status": "failed"}]}).encode(),
                          "h": json.dumps({"status": "active", "steps": []}).encode()}.items():
        (base / name).mkdir(parents=True)
        (base / name / "run.json").write_bytes(content)
    (base / "i").mkdir()
    (base / "i/run.json").mkdir()  # a folder where the file should be: unreadable
    assert warnings(template, defaults) == []


def test_doctor_runs_the_check_in_template_mode(template, monkeypatch):
    for name in ("check_versions", "check_remotes", "check_settings", "check_isolation", "check_parent_content",
                 "check_workspace", "check_git_hooks", "check_dev_venv", "check_herdr"):
        monkeypatch.setattr(doctor, name, lambda *args, **kwargs: [])
    assert "finished run" not in {name for _, name, _ in doctor.run(template)}
    folder = template / "runs/task-QAT-1/20261201T100000Z-abcd"
    folder.mkdir(parents=True)
    (folder / "run.json").write_text(json.dumps({"kind": "task", "issue": "QAT-1", "status": "active",
                                                 "steps": [{"id": "close", "status": "done"}]}))
    found = [(status, detail) for status, name, detail in doctor.run(template) if name == "finished run"]
    assert found and found[0][0] == "WARN" and "task QAT-1" in found[0][1]
    assert doctor.render(doctor.run(template))[1] == 0


def test_proxyman_licence_is_read_when_the_handshake_exists(tmp_path):
    """0.5.10, step 0 D4: Proxyman Free limits MCP calls; the rule commands and flow exports need them."""
    handshake = tmp_path / "Library/Application Support/com.proxyman.NSProxy/mcp-handshake.json"
    handshake.parent.mkdir(parents=True)
    handshake.write_text("{}")
    handshake.chmod(0o600)

    class Client:
        def __init__(self, text, fail=False):
            self.text, self.fail = text, fail

        def __call__(self):
            return self

        def __enter__(self):
            if self.fail:
                raise OSError("not running")
            return self

        def __exit__(self, *exc):
            return False

        def call(self, name, args=None):
            assert name == "get_license_status"
            return {"is_error": False, "text": self.text}

    pro = doctor.check_proxy(tmp_path, Client('Proxyman Pro is active.\n{"is_expired" : false}'))
    assert [r[0] for r in pro] == ["OK", "OK"] and pro[1][1] == "Proxyman licence"
    assert doctor.check_proxy(tmp_path, Client("Proxyman Free: 20 MCP calls left"))[1][0] == "WARN"
    assert doctor.check_proxy(tmp_path, Client("", fail=True))[1][0] == "WARN"
    assert len(doctor.check_proxy(tmp_path)) == 1  # no factory: no call
