"""Exploration P1: the ticketless explore run kind (design 7.1)."""
import json

import pytest

from scripts import run_folder, state
from scripts.common import HarnessError


def test_explore_run_needs_no_issue_and_lives_under_explore(deployed):
    run = run_folder.create_run(deployed, mode="explore")
    data = json.loads((run / "run.json").read_text())
    assert run.parent.name == "explore" and run.parent.parent == deployed / "runs"
    assert (data["kind"], data["mode"], data["issue"], data["trigger"]) == ("explore", "explore", None, "attended")
    assert [s["id"] for s in data["steps"]] == ["scope", "prepare", "explore", "triage", "close"]
    assert not list(run.glob("task-*-test-plan.md"))


def test_explore_run_refuses_an_issue_key(deployed):
    with pytest.raises(HarnessError, match="no issue key"):
        run_folder.create_run(deployed, "QAT-1", mode="explore")


def test_one_attended_explore_run_at_a_time(deployed):
    run_folder.create_run(deployed, mode="explore")
    with pytest.raises(HarnessError, match="explore run"):
        run_folder.create_run(deployed, mode="explore")
    assert run_folder.create_run(deployed, mode="explore", allow_parallel=True)


def test_explore_run_resolves_by_run_id_and_closes_with_close(deployed):
    run = run_folder.create_run(deployed, mode="explore")
    assert run_folder.resolve_run(deployed, run.name) == run.resolve()
    for step in ("scope", "prepare", "explore", "triage", "close"):
        state.set_step(run, step, "done", root=deployed)
    assert state.load(run, "run.json", deployed)["status"] == "closed"


def test_older_runs_without_trigger_stay_valid(run_dir, deployed):
    data = json.loads((run_dir / "run.json").read_text())
    assert "trigger" not in data and state.load(run_dir, "run.json", deployed)
