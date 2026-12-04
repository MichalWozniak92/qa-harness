"""0.5.10: retiring project cases (plan retire list, change list, consent on named IDs, deletion with a read-back,
cleanup of testcases/, id-map.json and the automation index) and automation candidate decisions carried from earlier
runs."""
import json

import pytest

from conftest import set_profile, write_json
from scripts import automation_index, maintenance, run_folder, state, testcase_files, testomat_publish
from scripts.common import HarnessError, read_json


class FakeTestomat:
    """testomat.io MCP stand-in: a deleted test is no longer readable; `stuck` IDs survive the delete."""

    def __init__(self, stuck=()):
        self.stuck, self.deleted, self.calls = set(stuck), set(), []

    def __call__(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def call(self, name, args):
        self.calls.append((name, args["command"], args["test_id"]))
        assert not args["test_id"].startswith("@")  # bare IDs only (0.5.9)
        if args["command"] == "delete":
            if args["test_id"] not in self.stuck:
                self.deleted.add(args["test_id"])
            return {"is_error": False, "data": {}}
        if args["test_id"] in self.deleted:
            return {"is_error": False, "data": {"error": "not found", "status": 404}}
        return {"is_error": False, "data": {"id": args["test_id"]}}


def _project_cases(exec_run, deployed):
    """L-aaaa01 (full flow toggles.yaml) and L-aaaa02 (partial flow open_settings.yaml) exist in the project; a second
    case shares toggles.yaml so that flow stays after the retirement."""
    plan = state.load(exec_run, "plan.json", deployed)
    for case in plan["cases"][:2]:
        testcase_files.write_case(deployed, dict(case, labels=["regression"]))
    write_json(deployed / "testcases/id-map.json", {"L-aaaa01": "@T11111111", "L-aaaa02": "@T22222222"})
    flow = deployed / "automation/maestro/flows/settings/toggles.yaml"
    flow.write_text(flow.read_text().replace("# qa-case: L-aaaa01\n", "# qa-case: L-aaaa01\n# qa-case: L-bbbb01\n"))
    automation_index.build(deployed)
    plan["cases"] = [c for c in plan["cases"] if c["id"] not in {"L-aaaa01", "L-aaaa02"}]
    plan["retire"] = [{"id": "L-aaaa01", "reason": "merged into L-aaaa03", "replaced_by": ["L-aaaa03"]},
                      {"id": "L-aaaa02", "reason": "the requirement was removed"}]
    state.save(exec_run, "plan.json", plan, deployed)


def test_retired_cases_are_on_the_change_list_with_their_flows(exec_run, deployed):
    _project_cases(exec_run, deployed)
    summary = maintenance.changes(exec_run, deployed)
    assert summary["retire"] == 2
    items = {i["id"]: i for i in read_json(exec_run / "testcase-changes.json")["items"] if i["kind"] == "retire"}
    assert items["L-aaaa01"]["testomat_id"] == "@T11111111" and items["L-aaaa01"]["replaced_by"] == ["L-aaaa03"]
    assert items["L-aaaa01"]["flows"] == [{"path": "automation/maestro/flows/settings/toggles.yaml",
                                           "action": "remove the case line", "other_cases": ["L-bbbb01"]}]
    assert items["L-aaaa02"]["flows"][0]["action"] == "remove the flow"
    view = (exec_run / "testcase-changes.md").read_text()
    assert "## Retired cases" in view and "merged into L-aaaa03" in view and "remove the flow" in view
    assert {d["id"] for d in read_json(exec_run / "testcase-changes.json")["regression_delta"] if d["change"] == "removed"} == {
        "L-aaaa01", "L-aaaa02"}
    assert any("retired in the plan but not deleted" in p for p in maintenance.check(exec_run))


def test_a_case_cannot_be_planned_and_retired(exec_run, deployed):
    plan = state.load(exec_run, "plan.json", deployed)
    plan["retire"] = [{"id": plan["cases"][0]["id"], "reason": "x"}]
    state.save(exec_run, "plan.json", plan, deployed)
    with pytest.raises(HarnessError, match="both a planned case and retired"):
        maintenance.changes(exec_run, deployed)


def test_retire_deletes_only_named_ids_with_a_read_back_and_cleans_up(exec_run, deployed):
    _project_cases(exec_run, deployed)
    maintenance.changes(exec_run, deployed)
    fake = FakeTestomat()
    with pytest.raises(HarnessError, match="names the IDs"):
        testomat_publish.retire(exec_run, deployed, fake)
    state.add_consent(exec_run, "testomatio-delete", "all", "Tester", None, deployed)
    with pytest.raises(HarnessError, match="'all' is no consent"):
        testomat_publish.retire(exec_run, deployed, fake)
    run = state.load(exec_run, "run.json", deployed)
    run["consents"] = [c for c in run["consents"] if c["action"] != "testomatio-delete"]
    state.save(exec_run, "run.json", run, deployed)
    state.add_consent(exec_run, "testomatio-delete", "11111111", "Tester", None, deployed)  # bare testomat.io ID
    result = testomat_publish.retire(exec_run, deployed, fake)
    assert result["retired"] == ["L-aaaa01"] and result["not_named"] == ["L-aaaa02"] and fake.deleted == {"11111111"}
    assert ("tests", "get", "11111111") in fake.calls  # the read-back
    assert not list((deployed / "testcases").glob("*/L-aaaa01.test.md")) and list((deployed / "testcases").glob("*/L-aaaa02.test.md"))
    assert read_json(deployed / "testcases/id-map.json") == {"L-aaaa02": "@T22222222"}
    retired = read_json(deployed / "testcases/retired.json")["L-aaaa01"]
    assert retired["testomat_id"] == "@T11111111" and retired["reason"] == "merged into L-aaaa03"
    flow = (deployed / "automation/maestro/flows/settings/toggles.yaml").read_text()
    assert "L-aaaa01" not in flow and "# qa-case: L-bbbb01" in flow
    index = automation_index.load(deployed)["entries"]
    assert "L-aaaa01" not in index and "L-bbbb01" in index
    writes = [w for w in state.load(exec_run, "run.json", deployed)["external_writes"] if ":retire:" in w["key"]]
    assert [w["status"] for w in writes] == ["verified"]
    assert testomat_publish.retire(exec_run, deployed, fake)["retired"] == ["L-aaaa01"]  # idempotent
    assert fake.calls.count(("tests", "delete", "11111111")) == 1


def test_a_test_still_readable_after_the_delete_keeps_its_local_files(exec_run, deployed):
    _project_cases(exec_run, deployed)
    maintenance.changes(exec_run, deployed)
    state.add_consent(exec_run, "testomatio-delete", "L-aaaa02", "Tester", None, deployed)
    result = testomat_publish.retire(exec_run, deployed, FakeTestomat(stuck={"22222222"}))
    assert result["failed"] == ["L-aaaa02"] and result["retired"] == []
    assert list((deployed / "testcases").glob("*/L-aaaa02.test.md"))
    assert (deployed / "automation/maestro/flows/settings/open_settings.yaml").is_file()
    assert any("not deleted" in p for p in maintenance.check(exec_run))


def test_retire_refuses_a_sandbox_target(exec_run, deployed):
    set_profile(deployed, testomatio={"project_id": "p", "publish_target": "sandbox"})
    with pytest.raises(HarnessError, match="sandbox"):
        testomat_publish.retire(exec_run, deployed, FakeTestomat())


def test_candidate_decisions_are_carried_from_earlier_runs(exec_run, deployed):
    plan = state.load(exec_run, "plan.json", deployed)
    plan["cases"][2]["automation_candidate"] = True  # cases with full automation are never candidates (build step 6)
    plan["cases"][1]["automation_candidate"] = True
    state.save(exec_run, "plan.json", plan, deployed)
    first, second = plan["cases"][2]["id"], plan["cases"][1]["id"]
    older = run_folder.create_run(deployed, "QAT-77", platforms=["android"])
    newer = run_folder.create_run(deployed, "QAT-78", platforms=["android"])
    write_json(older / "automation-candidates.json", {"schema_version": 1, "candidates": [
        {"id": first, "reason": "planned", "decision": "accepted", "decided_by": "Tester", "decided_at": "2026-12-01T10:00:00Z"},
        {"id": second, "reason": "planned", "decision": None}]})
    write_json(newer / "automation-candidates.json", {"schema_version": 1, "candidates": [
        {"id": first, "reason": "planned", "decision": "deferred", "decided_by": "Tester", "decided_at": "2026-12-03T10:00:00Z"}]})
    summary = maintenance.changes(exec_run, deployed)
    candidates = {c["id"]: c for c in read_json(exec_run / "automation-candidates.json")["candidates"]}
    assert candidates[first]["decision"] == "deferred" and candidates[first]["carried_from"] == newer.name
    assert candidates[second]["decision"] is None and summary["carried_decisions"] == 1
    assert f"carried from run {newer.name}" in (exec_run / "testcase-changes.md").read_text()
    assert maintenance.check(exec_run) == [f"{second}: automation candidate without the tester's decision"]
    decided = maintenance.decide(exec_run, first, "rejected", "Tester")
    assert decided["decision"] == "rejected" and "carried_from" not in decided
    maintenance.changes(exec_run, deployed)  # a decision of this run wins over the earlier runs
    assert {c["id"]: c for c in read_json(exec_run / "automation-candidates.json")["candidates"]}[first]["decision"] == "rejected"
    json.dumps(summary)
