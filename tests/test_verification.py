"""Verifier merge rules, the evidence check (gate 27), the pass gate (gate 10) and defect links (build step 5)."""
import json
import os
import time
from datetime import timedelta

import pytest

from conftest import write_json
from scripts import evidence_names, execution_ledger, qa_db, state, validate_evidence, verification
from scripts.common import HarnessError, iso, now_utc, read_json

BUILD = "1.0.1 (22)"


def _result(run_dir, cases, batch=1, platform="android"):
    return {"schema_version": 1, "run_id": run_dir.name, "batch": batch, "executor": f"exec-{platform}", "platform": platform,
            "device": {"name": "Pixel 7", "os_version": "17", "build": BUILD}, "cases": cases,
            "returned": [], "carry_over": [], "usage": {"minutes": 3}}


def _tree(run_dir, case_id, label="pass", platform="android", captured=None, texts=("Order updates",), build=BUILD, name=None):
    nodes = [{"type": "android.widget.Switch" if platform == "android" else "Switch", "label": t, "checked": True} for t in texts]
    stem = name or evidence_names.stem(case_id, run_dir.name, platform, label)
    data = {"captured_at": captured or iso(), "case_id": case_id, "label": label, "platform": platform, "target": "phone",
            "build": build, "tree": {"data": {"nodes": nodes}}}
    write_json(run_dir / "a11y" / f"{stem}.json", data)
    shot = run_dir / "screenshots" / f"{stem}.png"
    shot.write_bytes(b"png-" + stem.encode())
    return [f"screenshots/{stem}.png", f"a11y/{stem}.json"]


def _agent_case(run_dir, case_id, status="PASS", evidence=None, start=None, end=None):
    start = start or iso(now_utc() - timedelta(seconds=30))
    end = end or iso(now_utc() + timedelta(seconds=30))
    attempts = [{"start": start, "end": end, "status": status}]
    if status == "FAIL":
        attempts = [{"start": start, "end": end, "status": "FAIL"}, {"start": start, "end": end, "status": "FAIL", "retry": True}]
    return {"id": case_id, "status": status, "executed_by": "agent", "evidence": evidence or [], "attempts": attempts}


def _merge(run_dir, deployed, cases, batch=1, platform="android"):
    write_json(run_dir / f"results/exec-{platform}-b{batch}.json", _result(run_dir, cases, batch, platform))
    return state.merge_result(run_dir, run_dir / f"results/exec-{platform}-b{batch}.json", deployed)


def _propose(run_dir, deployed, updates, role="verifier", name="status-1.json"):
    write_json(run_dir / "proposals" / name, {"schema_version": 1, "kind": "status", "role": role, "created_at": iso(),
                                              "payload": {"updates": updates}, "summary": "verification"})
    return state.merge_proposal(run_dir, run_dir / "proposals" / name, deployed)


def _summary(run_dir, case_id, platform="android"):
    folder = evidence_names.artifacts_dir(run_dir, case_id, platform)
    folder.mkdir(parents=True, exist_ok=True)
    write_json(folder / "collector-summary.json", {"platform": platform, "case_id": case_id})


FI = {"assertion_target": "Order updates switch", "requirement_source": "QAT-123-AC1",
      "evidence_boundary": "the tree after step 3", "contradiction_check": "no comment changes AC1"}


def test_evidence_names_carry_the_platform(tmp_path):
    assert evidence_names.stem("L-aaaa01", "R", "ios", "s 1") == "L-aaaa01-R-ios-s-1"
    run = "20261202T101010Z-ab12"
    assert evidence_names.platform_of(f"L-aaaa01-{run}-android-pass.png") == "android"
    assert evidence_names.platform_of(f"L-aaaa01-{run}-api-state-ios.xml") == "ios"
    assert evidence_names.platform_of(f"L-aaaa01-{run}-pass.png") is None
    assert evidence_names.belongs(f"L-aaaa01-{run}-pass.png", "L-aaaa01", "ios")
    assert not evidence_names.belongs(f"L-aaaa01-{run}-ios-pass.png", "L-aaaa01", "android")
    assert not evidence_names.belongs(f"L-bbbb01-{run}-ios-pass.png", "L-aaaa01", "ios")
    with pytest.raises(HarnessError, match="local case ID"):
        evidence_names.stem("case", run, "ios", "x")
    with pytest.raises(HarnessError, match="Unknown platform"):
        evidence_names.stem("L-aaaa01", run, "tv", "x")
    with pytest.raises(HarnessError, match="known platform"):
        evidence_names.artifacts_dir(tmp_path, "L-aaaa01", "tv")
    legacy = tmp_path / "artifacts/L-aaaa01/collector-summary.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(json.dumps({"platform": "ios"}))
    assert evidence_names.summary_path(tmp_path, "L-aaaa01", "ios") == legacy
    assert evidence_names.summary_path(tmp_path, "L-aaaa01", "android").parent.name == "android"
    legacy.write_text("{")
    assert evidence_names.summary_path(tmp_path, "L-aaaa01", "ios").parent.name == "ios"


def test_agent_pass_with_a_tree_of_the_window_merges_final_with_a_verified_ledger_row(exec_run, deployed):
    evidence = _tree(exec_run, "L-aaaa03")
    _merge(exec_run, deployed, [_agent_case(exec_run, "L-aaaa03", evidence=evidence)])
    report = validate_evidence.check_run(exec_run, deployed)
    row = next(r for r in report["scenarios"] if r["id"] == "L-aaaa03")
    assert row["result"] == "ok" and (exec_run / "evidence-check.json").is_file()
    assert "Order updates" in " ".join(next(iter(row["digest"].values())))
    with pytest.raises(HarnessError, match="additional verification layer"):
        _propose(exec_run, deployed, [{"id": "L-aaaa03", "platform": "android", "status": "PASS", "final": True}])
    outcome = _propose(exec_run, deployed, [{"id": "L-aaaa03", "platform": "android", "status": "PASS", "final": True,
                                             "verification": {"layers": ["reload: Settings reopened in step 3"]}}])
    assert outcome == {"target": "run-results.json", "updates": 1, "ledger_rows": 1, "final": 1}
    scenario = next(s for s in state.load(exec_run, "run-results.json", deployed)["scenarios"] if s["id"] == "L-aaaa03")
    assert scenario["final"] and scenario["status_source"] == "verifier" and scenario["verification"]["evidence_check"] == "ok"
    rows = execution_ledger.read(deployed)
    assert rows[0]["verified"] and rows[0]["evidence_hashes"] and rows[0]["status_source"] == "verifier"
    with pytest.raises(HarnessError, match="already has a final status"):
        _propose(exec_run, deployed, [{"id": "L-aaaa03", "platform": "android", "status": "FAIL"}], name="status-2.json")


def test_a_pass_the_evidence_check_refuses_never_merges(exec_run, deployed):
    old = iso(now_utc() - timedelta(hours=3))
    other = _tree(exec_run, "L-aaaa03", platform="ios", label="pass")
    stale = _tree(exec_run, "L-aaaa02", captured=old)
    _merge(exec_run, deployed, [_agent_case(exec_run, "L-aaaa03", evidence=other), _agent_case(exec_run, "L-aaaa02", evidence=stale)])
    report = validate_evidence.check_run(exec_run, deployed, write=False)
    problems = {r["id"]: " ".join(r["problems"]) for r in report["scenarios"]}
    assert "captured on ios" in problems["L-aaaa03"] and "evidence of ios, not android" in problems["L-aaaa03"]
    assert "outside the case window" in problems["L-aaaa02"]
    with pytest.raises(HarnessError, match="gate 27") as refused:
        _propose(exec_run, deployed, [{"id": "L-aaaa03", "platform": "android", "status": "PASS"},
                                      {"id": "L-aaaa02", "platform": "android", "status": "PASS"}])
    assert "nothing merged" in str(refused.value)
    _propose(exec_run, deployed, [{"id": "L-aaaa03", "platform": "android", "status": "INCONCLUSIVE", "subtype": "no_evidence",
                                   "reason": "the tree is the iOS capture", "final": True}])
    scenario = next(s for s in state.load(exec_run, "run-results.json", deployed)["scenarios"] if s["id"] == "L-aaaa03")
    assert scenario["status"] == "INCONCLUSIVE" and scenario["previous"][-1]["status"] == "PASS"
    assert execution_ledger.read(deployed)[0]["status"] == "INCONCLUSIVE"


def test_copies_builds_texts_and_mock_proof(exec_run, deployed):
    first = _tree(exec_run, "L-aaaa02", texts=("Notifications",))
    copy = evidence_names.stem("L-aaaa03", exec_run.name, "android", "pass")
    (exec_run / "screenshots" / f"{copy}.png").write_bytes((exec_run / first[0]).read_bytes())
    tree = _tree(exec_run, "L-aaaa03", label="tree", build="0.9 (1)")
    _merge(exec_run, deployed, [_agent_case(exec_run, "L-aaaa02", evidence=first),
                                _agent_case(exec_run, "L-aaaa03", evidence=[f"screenshots/{copy}.png", tree[1]])])
    report = {r["id"]: r for r in validate_evidence.check_run(exec_run, deployed, write=False)["scenarios"]}
    assert "is a copy of the evidence of L-aaaa02" in " ".join(report["L-aaaa03"]["problems"])
    assert "comes from build 0.9 (1)" in " ".join(report["L-aaaa03"]["problems"])
    # L-aaaa02's expected result names the toggles, the tree shows only "Notifications"
    assert report["L-aaaa02"]["result"] == "fail" and "no text the expected result" not in " ".join(report["L-aaaa02"]["problems"])
    results = read_json(exec_run / "run-results.json")
    scenario = next(s for s in results["scenarios"] if s["id"] == "L-aaaa02")
    case = {"expected": "Shows 'Order updates'", "id": "L-aaaa02"}
    assert "no text the expected result asserts" in " ".join(
        validate_evidence.check_scenario(exec_run, scenario, case, exec_run.name, {})["problems"])
    mocked = dict(scenario, data_mode="Mocked FE")
    named = {"expected": "Notifications is visible"}
    assert "gate 6" in " ".join(validate_evidence.check_scenario(exec_run, mocked, named, exec_run.name, {})["problems"])
    (exec_run / "proxy/android").mkdir(parents=True, exist_ok=True)
    (exec_run / "proxy/android/rules.json").write_text('{"name": "qa-500-save"}')
    mocked["evidence"] = scenario["evidence"] + ["proxy/android/rules.json"]  # naming a rule is no proof (step 8)
    assert "gate 6" in " ".join(validate_evidence.check_scenario(exec_run, mocked, named, exec_run.name, {})["problems"])
    proof = {"rule": f"qa-{exec_run.name}-save-500", "kind": "status", "data_mode": "Mocked FE", "case": "L-aaaa02",
             "platform": scenario["platform"], "flows": [{"flow_id": "7", "status": 500}], "effect_seen": False}
    path = exec_run / f"proxy/L-aaaa02-{scenario['platform']}-save-500-rule-proof.json"
    path.write_text(json.dumps(proof))
    mocked["evidence"] = scenario["evidence"] + [path.relative_to(exec_run).as_posix()]
    assert "gate 6" in " ".join(validate_evidence.check_scenario(exec_run, mocked, named, exec_run.name, {})["problems"])
    path.write_text(json.dumps(dict(proof, effect_seen=True, platform="ios" if scenario["platform"] != "ios" else "android")))
    assert "gate 6" in " ".join(validate_evidence.check_scenario(exec_run, mocked, named, exec_run.name, {})["problems"])
    path.write_text(json.dumps(dict(proof, effect_seen=True)))
    assert validate_evidence.check_scenario(exec_run, mocked, named, exec_run.name, {})["result"] == "ok"
    assert validate_evidence.check_scenario(exec_run, scenario, {"expected": "a screen"}, exec_run.name, {})["result"] == "undecided"
    assert validate_evidence.assertion_texts({"expected": "Shows “Saved” and 'Done'", "assert_texts": ["id_save"]}) == [
        "id_save", "Saved", "Done"]


def test_a_count_placeholder_in_a_quoted_text_matches_any_number():
    tree = {validate_evidence._norm(t) for t in ("Show results (3)", "1,250 items", "Size M", "Show results")}
    assert validate_evidence._in_tree("Show results (N)", tree)
    assert validate_evidence._in_tree("N1 items", tree)
    assert validate_evidence._in_tree("Size M", tree)  # the literal text wins before the placeholder
    assert not validate_evidence._in_tree("Show results (M) found", tree)
    assert not validate_evidence._in_tree("Filters (N)", tree)
    assert validate_evidence._placeholder_pattern("Show results") is None
    assert validate_evidence._placeholder_pattern("NM pairs") is None  # letters inside a word are not placeholders


def test_ledger_hash_finds_evidence_of_an_earlier_run(exec_run, deployed):
    evidence = _tree(exec_run, "L-aaaa03")
    digest = validate_evidence.sha(exec_run / evidence[0])
    execution_ledger.append(deployed, [{"case_id": "L-aaaa03", "executed_at": iso(), "build": BUILD, "platform": "android",
                                        "executed_by": "agent", "status": "PASS", "run_id": "20261101T000000Z-0000",
                                        "steps_hash": "abcdef123456", "verified": True, "evidence_hashes": [digest]}])
    _merge(exec_run, deployed, [_agent_case(exec_run, "L-aaaa03", evidence=evidence)])
    row = validate_evidence.check_run(exec_run, deployed, write=False)["scenarios"][0]
    assert "run 20261101T000000Z-0000" in " ".join(row["problems"])


def test_runner_tester_and_failure_rules(exec_run, deployed):
    run_id = exec_run.name
    junit = exec_run / "junit" / f"{evidence_names.stem('L-aaaa01', run_id, 'android', 'full-101010')}.xml"
    junit.parent.mkdir(exist_ok=True)
    junit.write_text('<testsuites><testsuite tests="1" failures="0" errors="0"><testcase name="t"/></testsuite></testsuites>')
    bad = exec_run / "junit/L-aaaa01-20261101T000000Z-0000-android-full.xml"
    bad.write_text('<testsuite tests="1" failures="1"><testcase name="t"><failure/></testcase></testsuite>')
    rec = exec_run / "recordings" / f"{evidence_names.stem('L-aaaa04', run_id, 'android', 'manual')}.mp4"
    rec.parent.mkdir(exist_ok=True)
    rec.write_bytes(b"mp4")
    fail_ev = _tree(exec_run, "L-aaaa02", label="fail")
    _merge(exec_run, deployed, [
        dict(_agent_case(exec_run, "L-aaaa01", evidence=[junit.relative_to(exec_run).as_posix()]), executed_by="maestro"),
        _agent_case(exec_run, "L-aaaa02", "FAIL", evidence=fail_ev),
        dict(_agent_case(exec_run, "L-aaaa04", evidence=[rec.relative_to(exec_run).as_posix()]), executed_by="tester")])
    report = {r["id"]: r for r in validate_evidence.check_run(exec_run, deployed, write=False)["scenarios"]}
    assert report["L-aaaa01"]["result"] == "ok" and report["L-aaaa04"]["result"] == "ok"
    assert report["L-aaaa02"]["result"] == "fail" and "gate 9" in report["L-aaaa02"]["problems"][0]
    results = read_json(exec_run / "run-results.json")
    maestro = next(s for s in results["scenarios"] if s["id"] == "L-aaaa01")
    other = dict(maestro, evidence=[bad.relative_to(exec_run).as_posix()])
    problems = " ".join(validate_evidence.check_scenario(exec_run, other, {}, run_id, {})["problems"])
    assert "not a report of this run" in problems and "has failures" in problems
    with pytest.raises(HarnessError, match="gate 9"):
        _propose(exec_run, deployed, [{"id": "L-aaaa02", "platform": "android", "status": "FAIL", "final": True}])
    _summary(exec_run, "L-aaaa02")
    with pytest.raises(HarnessError, match="assertion target"):
        _propose(exec_run, deployed, [{"id": "L-aaaa02", "platform": "android", "status": "FAIL", "final": True}])
    with pytest.raises(HarnessError, match="needs a subtype"):
        _propose(exec_run, deployed, [{"id": "L-aaaa04", "platform": "android", "status": "INCONCLUSIVE", "reason": "x"}])
    with pytest.raises(HarnessError, match="needs a reason"):
        _propose(exec_run, deployed, [{"id": "L-aaaa04", "platform": "android", "status": "BLOCKED"}])
    with pytest.raises(HarnessError, match="does not belong"):
        _propose(exec_run, deployed, [{"id": "L-aaaa04", "platform": "android", "status": "PASS", "subtype": "no_evidence"}])
    with pytest.raises(HarnessError, match="no executor result"):
        _propose(exec_run, deployed, [{"id": "L-aaaa03", "platform": "android", "status": "PASS"}])
    _propose(exec_run, deployed, [{"id": "L-aaaa02", "platform": "android", "status": "FAIL", "final": True,
                                   "verification": {"failure_interpretation": FI}},
                                  {"id": "L-aaaa01", "platform": "android", "status": "PASS", "final": True},
                                  {"id": "L-aaaa04", "platform": "android", "status": "PASS", "final": True}])
    rows = {r["case_id"]: r for r in execution_ledger.read(deployed)}
    assert rows["L-aaaa02"]["status"] == "FAIL" and rows["L-aaaa01"]["executed_by"] == "maestro"


def test_p0_pass_needs_an_independent_end_state_check(exec_run, deployed):
    evidence = _tree(exec_run, "L-aaaa02")
    _merge(exec_run, deployed, [_agent_case(exec_run, "L-aaaa02", evidence=evidence)])
    with pytest.raises(HarnessError, match="independent end-state check"):
        _propose(exec_run, deployed, [{"id": "L-aaaa02", "platform": "android", "status": "PASS", "final": True}])
    _propose(exec_run, deployed, [{"id": "L-aaaa02", "platform": "android", "status": "PASS", "final": False}])
    _propose(exec_run, deployed, [{"id": "L-aaaa02", "platform": "android", "status": "PASS", "final": True,
                                   "verification": {"independent_check": {"status": "PASS", "by": "exec-api",
                                                                          "record": "state-checks/x.json"}}}], name="status-2.json")
    scenario = state.load(exec_run, "run-results.json", deployed)["scenarios"][0]
    assert scenario["verification"]["independent_check"]["by"] == "exec-api"
    assert verification.independent({"executed_by": "agent", "state_check": {"status": "PASS"}}, {})
    assert not verification.independent({"executed_by": "agent"}, {})


def test_undecided_pass_needs_the_verifiers_screenshot_judgement(exec_run, deployed):
    evidence = _tree(exec_run, "L-aaaa03", texts=("Something else",))
    plan = state.load(exec_run, "plan.json", deployed)
    _merge(exec_run, deployed, [_agent_case(exec_run, "L-aaaa03", evidence=evidence)])
    case = next(c for c in plan["cases"] if c["id"] == "L-aaaa03")
    assert "Something else" not in case["expected"]
    for quality, match in (("not_viewed", "judgement of the screenshot"), ("fail", "quality gate")):
        with pytest.raises(HarnessError, match=match):
            _propose(exec_run, deployed, [{"id": "L-aaaa03", "platform": "android", "status": "PASS",
                                           "verification": {"screenshot_quality": quality}}])
    _propose(exec_run, deployed, [{"id": "L-aaaa03", "platform": "android", "status": "PASS",
                                   "verification": {"screenshot_quality": "ok", "notes": "toggles visible"}}])


def test_verdict_and_run_results_table(exec_run, deployed):
    qa_db.init(deployed)
    ok = _tree(exec_run, "L-aaaa03")
    p0 = _tree(exec_run, "L-aaaa02", label="p0")
    _merge(exec_run, deployed, [_agent_case(exec_run, "L-aaaa03", evidence=ok), _agent_case(exec_run, "L-aaaa02", evidence=p0)])
    with pytest.raises(HarnessError, match="without a final status"):
        state.verdict(exec_run, deployed)
    draft = state.verdict(exec_run, deployed, draft=True)
    assert draft["status"] == "PASS" and "not final" in " ".join(draft["reasons"]) and draft["run_results_rows"] == 0
    _propose(exec_run, deployed, [
        {"id": "L-aaaa03", "platform": "android", "status": "PASS", "final": True, "verification": {"layers": ["reload"]}},
        {"id": "L-aaaa02", "platform": "android", "status": "BLOCKED", "reason": "the account was locked; unblock: reset it",
         "final": True}])
    result = state.verdict(exec_run, deployed)
    assert result["status"] == "BLOCKED" and result["p0"] == "BLOCKED" and result["platforms"] == {"android": "BLOCKED"}
    assert result["requirements"] == {"QAT-123-AC1": "BLOCKED"} and result["run_results_rows"] == 2
    assert "Verdict (gate 10): BLOCKED" in verification.render_verdict(result)
    timing = state.load(exec_run, "run-results.json", deployed)["timing"]  # rule 16: the comment reads it
    assert timing["estimated"] != "Not recorded" and "min of case execution (2 rows)" in timing["actual"]
    plan = {"estimate_minutes": 30, "estimate_basis": "4 cases", "cases": []}
    run = {"budget": {"usage": {"minutes": 12.34, "measured_at": "2026-12-02T10:00:00Z"}}}
    assert verification.run_timing({"scenarios": []}, plan, run) == {
        "estimated": "30 min (plan: 4 cases)", "actual": "12.3 agent minutes in the run (measured 2026-12-02T10:00:00Z)"}
    assert verification.run_timing({"scenarios": []}, {"cases": []}, {}) == {"estimated": "Not recorded",
                                                                             "actual": "Not recorded"}
    cut = {"title": "Offline save", "risk": "Untested: offline save may lose the change", "area": "area-x",
           "weight": "medium"}
    line = "Offline save: Untested: offline save may lose the change (area area-x, weight medium)"
    assert verification.open_risks({"open_risks": ["from the parent run"]}, {"cut_cases": [cut, cut]}) == [
        "from the parent run", line]  # rule 56: cut risks reach "Open risks" once, recorded items stay first
    assert verification.open_risks({}, {}) == []
    state_plan = state.load(exec_run, "plan.json", deployed)
    state_plan["cut_cases"] = [cut]
    state.save(exec_run, "plan.json", state_plan, deployed)
    state.verdict(exec_run, deployed)
    assert state.load(exec_run, "run-results.json", deployed)["open_risks"] == [line]
    import contextlib
    import sqlite3
    with contextlib.closing(sqlite3.connect(qa_db.db_path(deployed))) as conn, conn:
        assert conn.execute("SELECT COUNT(*) FROM run_results").fetchone()[0] == 2
    assert verification.worst(["PASS", "NOT_APPLICABLE"]) == "PASS" and verification.worst(["NOT_APPLICABLE"]) == "NOT_APPLICABLE"
    assert verification.worst([]) is None and verification.record_results_db(deployed / "none.sqlite", {}, None) == 0
    extended = {"scenarios": [{"id": "L-x", "platform": "ios", "classification": "extended", "status": "FAIL", "final": True}],
                "requirements": []}
    v = verification.compute_verdict(extended, {"cases": []}, {"platforms": ["ios"]})
    assert v["status"] == "NOT_RUN" and "reported apart" in " ".join(v["reasons"])


def test_link_defect_and_retest_parent(exec_run, deployed):
    evidence = _tree(exec_run, "L-aaaa03")
    plan = state.load(exec_run, "plan.json", deployed)
    plan["retest"] = {"parent_run_id": "20261101T000000Z-0000", "items": [
        {"case": "L-aaaa03", "platform": "android", "reason": "false FAIL"},
        {"case": "L-aaaa02", "platform": "android", "retest_of": "QAT-9", "reason": "fix"}]}
    state.save(exec_run, "plan.json", plan, deployed)
    p0 = _tree(exec_run, "L-aaaa02", label="p0")
    _merge(exec_run, deployed, [_agent_case(exec_run, "L-aaaa03", evidence=evidence), _agent_case(exec_run, "L-aaaa02", evidence=p0)])
    rows = {s["id"]: s for s in state.load(exec_run, "run-results.json", deployed)["scenarios"]}
    assert rows["L-aaaa03"]["retest_parent"] == "20261101T000000Z-0000:L-aaaa03:android"
    assert rows["L-aaaa02"]["retest_of"] == "QAT-9" and "retest_parent" not in rows["L-aaaa02"]
    linked = state.link_defect(exec_run, "L-aaaa03", "android", "QAT-77", "Tester", deployed)
    assert linked["defects"][0]["jira_key"] == "QAT-77"
    assert len(state.link_defect(exec_run, "L-aaaa03", "android", "QAT-77", "Tester", deployed)["defects"]) == 1
    with pytest.raises(HarnessError, match="not a Jira key"):
        state.link_defect(exec_run, "L-aaaa03", "android", "77", "Tester", deployed)
    with pytest.raises(HarnessError, match="no result"):
        state.link_defect(exec_run, "L-aaaa01", "ios", "QAT-77", "Tester", deployed)


def test_shared_legacy_files_belong_to_the_row_whose_window_wrote_them(exec_run, deployed):
    legacy = exec_run / "recordings" / f"L-aaaa04-{exec_run.name}-manual.mp4"
    legacy.parent.mkdir(exist_ok=True)
    legacy.write_bytes(b"mp4")
    start, end = iso(now_utc() - timedelta(minutes=1)), iso(now_utc() + timedelta(minutes=1))
    long_ago = time.time() - 86400
    rel = legacy.relative_to(exec_run).as_posix()
    results = {"scenarios": [
        {"id": "L-aaaa04", "platform": "ios", "status": "PASS", "executed_by": "tester", "evidence": [rel], "timing": {"start": start, "end": end}},
        {"id": "L-aaaa04", "platform": "android", "status": "PASS", "executed_by": "tester", "evidence": [rel],
         "timing": {"start": iso(now_utc() - timedelta(days=1, minutes=1)), "end": iso(now_utc() - timedelta(days=1) + timedelta(minutes=1))}}]}
    ios, android = results["scenarios"]
    assert validate_evidence.shared_paths(exec_run, results, ios) == {}  # written now: inside the iOS window
    assert validate_evidence.shared_paths(exec_run, results, android) == {rel: "ios"}
    os.utime(legacy, (long_ago, long_ago))
    assert validate_evidence.shared_paths(exec_run, results, android) == {}
    shared = validate_evidence.shared_paths(exec_run, results, ios)
    assert "may hold that platform" in " ".join(validate_evidence.check_scenario(exec_run, ios, {}, exec_run.name, {}, shared)["notes"])


def test_tree_platform_digest_and_render():
    assert validate_evidence.tree_platform({"tree": {"data": {"nodes": [{"type": "android.widget.Button"}]}}}, "x.json") == "android"
    assert validate_evidence.tree_platform({"tree": {"data": {"nodes": [{"type": "Application"}]}}}, "x.json") == "ios"
    assert validate_evidence.tree_platform({"tree": {"text": "XCUIElementTypeButton"}}, "x.json") == "ios"
    assert validate_evidence.tree_platform({"tree": {}}, "x.json") is None
    lines = validate_evidence.digest({"tree": {"data": {"nodes": [
        {"type": "Switch", "label": "Order updates\nGet notified", "checked": False, "value": "0"},
        {"type": "Other", "label": "Debug"}, {"type": "Other"}]}}}, "Order updates is off")
    assert lines[0].startswith("Switch 'Order updates") and "checked=False" in lines[0] and len(lines) == 2
    report = {"run_id": "R", "summary": {"ok": 1, "fail": 1, "undecided": 0, "not_applicable": 0}, "scenarios": [
        {"id": "L-a", "platform": "ios", "status": "PASS", "result": "fail", "problems": ["x"]}]}
    assert "L-a ios PASS: fail: x" in validate_evidence.render(report)


def test_junit_timestamps_and_unreadable_reports(tmp_path):
    report = tmp_path / "r.xml"
    report.write_text('<testsuite tests="0" skipped="1" timestamp="2020-01-01T10:00:00"><skipped/></testsuite>')
    window = (now_utc() - timedelta(minutes=1), now_utc() + timedelta(minutes=1))
    problems = " ".join(validate_evidence._junit_ok(report, window))
    assert "no test" in problems and "skipped" in problems and "outside the case window" in problems
    report.write_text("<oops")
    assert "unreadable" in validate_evidence._junit_ok(report, window)[0]
