"""0.5.10: rule 63 after the plan acceptance. The acceptance records the tester's decision on changed expected results,
and a registry change the acceptance applied still counts as the run's change."""
from pathlib import Path

from conftest import sample_plan_payload, write_json
from scripts import requirements_registry, state, testcase_files, validate_testcases
from test_step2_core import proposal, registry_doc


def _plan_with_update(run_dir, deployed, basis="QAT-123-AC1"):
    requirements_registry.write(deployed, registry_doc())
    testcase_files.write_case(deployed, dict(sample_plan_payload()["cases"][0], id="L-bbbbbb", expected="Total is 9.00 EUR"))
    payload = sample_plan_payload()
    payload["cases"] = [dict(payload["cases"][0], id="L-bbbbbb", origin="update", basis=basis)]
    payload["uncovered_ac"] = []
    write_json(run_dir / "proposals/plan-1.json", proposal("plan", payload, role="planner"))
    state.merge_proposal(run_dir, Path("proposals/plan-1.json"), deployed)


def _rule63(result):
    return [m for m in result["errors"] + result["warnings"] if "registry change" in m]


def test_the_plan_acceptance_records_the_changed_expected_result(run_dir, deployed):
    _plan_with_update(run_dir, deployed)
    before = validate_testcases.validate(run_dir, deployed)
    assert any("accepting the plan records" in w for w in before["warnings"]) and not _rule63({"errors": before["errors"], "warnings": []})
    plan = state.accept_plan(run_dir, "Tester", deployed)
    assert [e["id"] for e in plan["expected_changes_accepted"]] == ["L-bbbbbb"] and plan["expected_changes_accepted"][0]["by"] == "Tester"
    after = validate_testcases.validate(run_dir, deployed)
    assert _rule63(after) == [] and after["expected_changes_accepted"] == ["L-bbbbbb"]
    reopened = state.reopen_plan(run_dir, "Tester", "new automation index", deployed)
    assert reopened["expected_changes_accepted"] == []


def test_an_accepted_plan_without_the_record_is_still_an_error(run_dir, deployed):
    _plan_with_update(run_dir, deployed)
    state.accept_plan(run_dir, "Tester", deployed)
    plan = state.load(run_dir, "plan.json", deployed)
    plan["expected_changes_accepted"] = []  # a plan accepted before 0.5.10
    state.save(run_dir, "plan.json", plan, deployed)
    assert any("reopen the plan" in e for e in validate_testcases.validate(run_dir, deployed)["errors"])


def test_a_registry_change_applied_by_the_acceptance_still_counts(run_dir, deployed):
    _plan_with_update(run_dir, deployed)
    accepted = run_dir / "requirements-pending/accepted"
    accepted.mkdir(parents=True, exist_ok=True)
    (accepted / "QAT-123.json").write_text("{}")
    assert validate_testcases.registry_keys(run_dir) == {"QAT-123"}
    result = validate_testcases.validate(run_dir, deployed)
    assert _rule63(result) == []
    assert state.accept_plan(run_dir, "Tester", deployed)["expected_changes_accepted"] == []
