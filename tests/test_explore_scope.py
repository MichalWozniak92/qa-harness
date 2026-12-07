"""Exploration P2: the explore budget, explore scope (variant, smoke preset) and the variant gate."""
import pytest

from conftest import charter_plan_payload, phone_charter, propose_plan, set_profile
from scripts import explore_intake, profile, run_folder, state
from scripts.common import HarnessError, read_json


def _run_file(run):
    return read_json(run / "run.json")


def test_explore_run_uses_the_explore_budget(deployed):
    set_profile(deployed, explore={"budget": {"tokens": 1000, "cost_usd": 2, "minutes": 30}})
    run = _run_file(run_folder.create_run(deployed, mode="explore"))
    assert run["budget"]["limits"] == {"tokens": 1000, "cost_usd": 2, "minutes": 30}


def test_explore_budget_defaults_to_run_budget(deployed):
    run = _run_file(run_folder.create_run(deployed, mode="explore"))
    assert run["budget"]["limits"] == profile.load(deployed)["run_budget"]


def test_profile_defaults_list_the_forbidden_actions(deployed):
    data = profile.load(deployed)
    assert "completing a payment" in data["explore"]["forbidden_actions"]
    assert data["explore"]["critical_path_max_age_days"] == 14
    assert data["exec"]["mobile_charter_tool_calls_per_minute"] == 3


def test_scope_records_the_variant_and_the_smoke_preset(explore_run, deployed):
    got = explore_intake.scope(explore_run, "B", "Tester", preset="smoke", base="abc123", root=deployed)
    assert (got["variant"], got["preset"], got["base"], got["by"]) == ("B", "smoke", "abc123", "Tester")
    assert _run_file(explore_run)["explore"]["variant"] == "B"
    with pytest.raises(HarnessError, match="--base"):
        explore_intake.scope(explore_run, "B", "Tester", preset="smoke", root=deployed)
    with pytest.raises(HarnessError, match="--preset smoke"):
        explore_intake.scope(explore_run, "B", "Tester", base="abc123", root=deployed)
    with pytest.raises(HarnessError, match="A, B or C"):
        explore_intake.scope(explore_run, "D", "Tester", root=deployed)


def test_scope_refuses_c_without_consent_and_changes_after_acceptance(explore_run, deployed):
    with pytest.raises(HarnessError, match="state consent .* --action explore-variant-c --scope .* --by"):
        explore_intake.scope(explore_run, "C", "Tester", root=deployed)
    state.add_consent(explore_run, "explore-variant-c", "variant C for this run", "Tester", root=deployed)
    assert explore_intake.scope(explore_run, "C", "Tester", root=deployed)["variant"] == "C"
    propose_plan(explore_run, charter_plan_payload(), deployed)
    plan = state.accept_plan(explore_run, "Tester", deployed)
    assert plan["variant"] == "C"
    with pytest.raises(HarnessError, match="plan is accepted"):
        explore_intake.scope(explore_run, "A", "Tester", root=deployed)


def test_accept_plan_in_an_explore_run_needs_the_scope_first(explore_run, deployed):
    propose_plan(explore_run, charter_plan_payload(), deployed)
    with pytest.raises(HarnessError, match="python3 qa.py explore scope"):
        state.accept_plan(explore_run, "Tester", deployed)


def test_scope_refuses_a_task_run(run_dir, deployed):
    with pytest.raises(HarnessError, match="explore run"):
        explore_intake.scope(run_dir, "A", "Tester", root=deployed)


def test_accept_plan_checks_critical_paths_and_allowed_actions(explore_run, deployed):
    set_profile(deployed, critical_paths=[{"path": "Purchase", "failure_impact": "x", "weight": "high"}])
    explore_intake.scope(explore_run, "B", "Tester", root=deployed)
    propose_plan(explore_run, charter_plan_payload([phone_charter(critical_path="Purchse")]), deployed)
    with pytest.raises(HarnessError, match="Purchse.*Purchase"):
        state.accept_plan(explore_run, "Tester", deployed)
    propose_plan(explore_run, charter_plan_payload([phone_charter(allowed_actions=["flying a drone"])]), deployed)
    with pytest.raises(HarnessError, match="flying a drone"):
        state.accept_plan(explore_run, "Tester", deployed)
    propose_plan(explore_run, charter_plan_payload([phone_charter(critical_path="Purchase",
                                                                  allowed_actions=["completing a payment"])]), deployed)
    assert state.accept_plan(explore_run, "Tester", deployed)["status"] == "accepted"


def test_variant_c_refuses_allowed_actions(explore_run, deployed):
    state.add_consent(explore_run, "explore-variant-c", "variant C for this run", "Tester", root=deployed)
    explore_intake.scope(explore_run, "C", "Tester", root=deployed)
    propose_plan(explore_run, charter_plan_payload([phone_charter(allowed_actions=["completing a payment"])]), deployed)
    with pytest.raises(HarnessError, match="variant C"):
        state.accept_plan(explore_run, "Tester", deployed)


def test_a_charter_time_box_is_at_most_240_minutes(explore_run, deployed):
    with pytest.raises(HarnessError):
        propose_plan(explore_run, charter_plan_payload([phone_charter(time_box_minutes=241)]), deployed)
