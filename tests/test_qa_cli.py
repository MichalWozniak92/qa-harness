import json

import pytest

import qa
from conftest import answers, sample_plan_payload, write_answers, write_json
from scripts import qa_db, tool_versions, upgrade
from scripts.common import iso


@pytest.fixture
def cli(deployed, monkeypatch):
    monkeypatch.setattr(qa, "ROOT", deployed)
    return deployed


def run(capsys, *argv):
    code = qa.main(list(argv))
    out = capsys.readouterr()
    return code, out.out + out.err


def test_a_refresh_discovery_run_closes_through_the_cli(cli, capsys):
    code, out = run(capsys, "start", "--mode", "discovery", "--refresh")
    run_dir = out.splitlines()[0]
    steps = json.loads((cli / run_dir / "run.json").read_text())["steps"]  # an absolute run_dir replaces cli
    pending = [s["id"] for s in steps if s["status"] == "pending"]
    for step in pending[:-1]:
        assert "closed" not in run(capsys, "state", "step", run_dir, step, "--status", "done")[1]
    out = run(capsys, "state", "step", run_dir, pending[-1], "--status", "skipped", "--note", "no plan update")[1]
    assert "run status: closed" in out
    assert json.loads((cli / "docs/discovery-state.json").read_text())["steps"][pending[-1]] == "skipped"


def test_start_state_and_budget_through_the_cli(cli, capsys):
    code, out = run(capsys, "start", "QAT-123")
    assert code == 0 and "Run folder created" in out
    run_dir = out.splitlines()[0]
    assert run(capsys, "state", "show", "QAT-123")[1].startswith("Run ")
    assert "scope: in_progress" in run(capsys, "state", "step", "QAT-123", "scope", "--status", "in_progress")[1]
    assert "consent C1" in run(capsys, "state", "consent", run_dir, "--action", "subagent:x", "--scope", "s", "--by", "Tester")[1]
    assert "k1: planned" in run(capsys, "state", "external-write", run_dir, "--key", "k1", "--system", "app", "--action", "a", "--target", "t")[1]
    assert "order-1: planned" in run(capsys, "state", "record", run_dir, "--key", "order-1", "--type", "order",
                                     "--case", "L-1a2b3c", "--environment", "staging")[1]
    assert "locked" in run(capsys, "state", "lock", run_dir, "--resource", "pixel", "--kind", "device", "--holder", "exec-android")[1]
    assert "unlocked" in run(capsys, "state", "unlock", run_dir, "--resource", "pixel")[1]
    assert "registered" in run(capsys, "state", "session", run_dir, "--role", "superagent", "--session-id", "s1", "--kind", "main")[1]
    write_json(qa.Path(run_dir) / "proposals/plan.json", {"schema_version": 1, "kind": "plan", "role": "planner",
                                                          "created_at": iso(), "payload": sample_plan_payload()})
    assert '"cases": 1' in run(capsys, "state", "merge", run_dir, "proposals/plan.json")[1]
    assert "plan accepted" in run(capsys, "state", "accept-plan", run_dir, "--by", "Tester")[1]
    result = {"schema_version": 1, "run_id": qa.Path(run_dir).name, "batch": 1, "executor": "exec-android", "platform": "android",
              "device": {"name": "Pixel", "os_version": "16", "build": "45"}, "returned": [], "carry_over": [], "usage": {},
              "cases": [{"id": "L-1a2b3c", "status": "PASS", "executed_by": "maestro", "evidence": ["a.xml"],
                         "attempts": [{"start": iso(), "end": iso(), "status": "PASS"}]}]}
    write_json(qa.Path(run_dir) / "results/exec-android.json", result)
    assert '"merged": 1' in run(capsys, "state", "merge", run_dir, f"{run_dir}/results/exec-android.json")[1]
    assert "risk acceptance recorded" in run(capsys, "state", "accept-risk", run_dir, "--risk", "r", "--cases", "L-1a2b3c",
                                             "--platforms", "ios", "--by", "Tester", "--link", "l")[1]
    assert "rule 34" in (run(capsys, "state", "failed-fix", run_dir), run(capsys, "state", "failed-fix", run_dir))[1][1]
    write_json(qa.Path(run_dir) / "requests/r.json", {"schema_version": 1, "role": "consultant", "reason": "conflict", "inputs": [],
                                                      "outputs": [], "requested_by": "planner", "created_at": iso(), "status": "open"})
    assert "consultant (planner)" in run(capsys, "state", "requests", run_dir)[1]
    assert "r.json: done" in run(capsys, "state", "resolve-request", run_dir, "r.json", "--status", "done", "--resolution", "ok")[1]
    assert "run status: paused" in run(capsys, "state", "status", run_dir, "paused")[1]
    code, out = run(capsys, "budget", run_dir)
    assert code == 0 and "Usage for run" in out


def test_init_stats_db_and_errors(template, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(qa, "ROOT", template)
    code, out = run(capsys, "init", "--answers", str(write_answers(tmp_path, answers())))
    assert code == 0 and "Modules: core" in out and "web" not in out.split("MCP")[0]
    code, out = run(capsys, "init", "--answers", str(write_answers(tmp_path, answers(platforms=["ios", "api"]))), "--change")
    assert "Added: api" in out
    assert run(capsys, "stats", "--list")[1].count(":") >= 7
    assert run(capsys, "stats", "open_bugs_by_priority")[0] == 2  # database not created yet
    assert "schema version 1" in run(capsys, "db", "init")[1]
    code, out = run(capsys, "stats", "--sql", "SELECT 1 AS one", "--json")
    assert code == 0 and json.loads(out)["rows"] == [[1]]
    assert "retest_queue" in run(capsys, "stats", "retest_queue", "--param", "reporter=tester")[1]
    assert run(capsys, "stats", "--sql", "DELETE FROM jira_issues")[0] == 2
    assert run(capsys, "start", "XYZ-1")[0] == 2


def test_doctor_update_upgrade_version_and_later_commands(cli, monkeypatch, capsys):
    monkeypatch.setattr(qa.doctor_mod, "run", lambda root, versions_only=False: [("OK", "x", "y"), ("FAIL", "z", "w")])
    code, out = run(capsys, "doctor", "--versions")
    assert code == 1 and "1 failed" in out
    monkeypatch.setattr(tool_versions, "check_updates", lambda root: [{"tool": "gh", "state": "current"}])
    assert "1 tools current" in run(capsys, "update", "--check")[1]
    assert run(capsys, "update", "--apply")[0] == 2
    monkeypatch.setattr(upgrade, "upgrade", lambda root, allow_major=False, remote=None, branch=None: {"status": "current", "changed": []})
    assert '"current"' in run(capsys, "upgrade")[1]
    monkeypatch.setattr(upgrade, "after_merge", lambda root: {"migrations": [], "checks": ["-m pytest"]})
    assert json.loads(run(capsys, "upgrade", "--after-merge")[1].splitlines()[-1])["migrations"] == []
    assert run(capsys, "version")[1].strip() == (cli / "VERSION").read_text().strip()
    code, out = run(capsys, "suite", "pr")
    assert code == 2 and "build step 6" in out
    assert qa_db.DB_PATH == ".local/db/qa.sqlite"
