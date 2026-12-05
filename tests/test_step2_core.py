"""Build step 2 core: citations, requirements registry through qa.py state, case files and gate 14, discovery
promotion, capabilities and preflight, testomat.io and Postman wrappers, the stdio MCP client. No network."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import REPO, sample_plan_payload, write_json
from scripts import (capabilities, discovery, mcp_stdio, postman_api, preflight, requirements_registry, state, testcase_files,
                     testomat, validate_citations, validate_testcases)
from scripts.common import HarnessError, read_json

GIT = ["git", "-c", "user.email=qa@example.invalid", "-c", "user.name=qa", "-c", "commit.gpgsign=false"]


def registry_doc(key="QAT-123", status="accepted", text="Given a cart When I open checkout Then the total is 10.00 EUR", **extra):
    req = {"id": f"{key}-AC1", "text": text, "source": {"quote": "Total shows 10.00 EUR", "location": "source/ticket.md, AC"},
           "approved_by": {"person": "PO", "link": "https://example.com/c/1"} if status == "accepted" else None,
           "status": status, "updated_at": "2026-11-26", **extra}
    if status == "ASSUMPTION":
        req["question"] = {"text": "Is VAT included?", "addressee": "PO"}
    return {"schema_version": 1, "source_key": key, "source_type": "ticket", "requirements": [req]}


def proposal(kind, payload, role="requirements"):
    return {"schema_version": 1, "kind": kind, "role": role, "created_at": "2026-11-26T10:00:00Z", "summary": "s", "payload": payload}


# --- citations ----------------------------------------------------------------------------------------

@pytest.fixture
def app_repo(tmp_path):
    app = tmp_path / "app"
    (app / "lib").mkdir(parents=True)
    (app / "lib/cart.dart").write_text("class Cart {\n  int total() {\n    return 10;\n  }\n}\n")
    subprocess.run(["git", "init", "-q", str(app)], check=True)
    subprocess.run([*GIT, "-C", str(app), "add", "-A"], check=True)
    subprocess.run([*GIT, "-C", str(app), "commit", "-qm", "init"], check=True)
    commit = subprocess.run(["git", "-C", str(app), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    return app, commit


def test_citations_quotes_pages_comments_logs_and_code(tmp_path, app_repo):
    app, commit = app_repo
    run = tmp_path / "run"
    (run / "source").mkdir(parents=True)
    (run / "source/ticket.md").write_text("# QAT-1\n\n## Description\n\nUsers pay.\n\n## Acceptance criteria\n\nTotal shows 10.00 EUR\n\n"
                                          "## Comments\n\n### C1: Ann, 2026-11-03\n\nDecision: 12.00 EUR\n")
    (run / "logs").mkdir()
    (run / "logs/app.log").write_text("start\nE/Flutter: Exception: boom\n")
    root = tmp_path / "root"
    (root / "docs/source").mkdir(parents=True)
    (root / "docs/source/spec.md").write_text("<!-- page 1 -->\nIntro\n<!-- page 2 -->\nThe coupon applies once per order.\n")
    review = tmp_path / "review.md"
    review.write_text(
        "| ID | Type | Quote + location | Problem |\n| --- | --- | --- | --- |\n"
        '| F1 | gap | "Total shows 10.00 EUR" (source/ticket.md, AC) | x |\n'
        '| F2 | outdated AC | "Decision: 12.00 EUR" (source/ticket.md, C1) | y |\n'
        '| F3 | gap | "coupon applies once per order" (docs/source/spec.md, p. 2) | z |\n'
        '| F4 | code | ' + f"lib/cart.dart:2@{commit} (total)" + ' | w |\n'
        '| F5 | log | "Exception: boom" (logs/app.log:2) | v |\n'
        '| F6 | design | "Empty state" (figma: Cart empty) | u |\n')
    result = validate_citations.validate(review, run, root, app)
    assert result["passed"], result["errors"]
    assert result["quotes_checked"] == 5 and result["code_refs_checked"] == 1 and len(result["warnings"]) == 1
    bad = tmp_path / "bad.md"
    bad.write_text(
        "| ID | Quote + location |\n| --- | --- |\n"
        '| F1 | "Total shows 11.00 EUR" (source/ticket.md, AC) |\n'
        '| F2 | "coupon applies once per order" (docs/source/spec.md, p. 1) |\n'
        '| F3 | "Decision" (source/ticket.md, C9) |\n'
        '| F4 | "x y z w" (source/raw/issue.json) |\n'
        '| F5 | "start" (logs/app.log:2) |\n'
        '| F6 | "abcd" (missing.md) |\n'
        '| F7 | no citation at all |\n'
        f"| F8 | lib/cart.dart:2@{commit} (Basket) |\n"
        f"| F9 | lib/cart.dart:99@{commit} (Cart) |\n"
        "| F10 | lib/cart.dart:1@deadbeef (Cart) |\n"
        "| F11 | see lib/cart.dart:3 |\n")
    errors = " ".join(validate_citations.validate(bad, run, root, app)["errors"])
    for fragment in ("does not occur verbatim", "not on page 1", "section 'C9' not found", "raw tracker JSON", "not on line 2",
                     "missing.md not found", "finding without a quote", "symbol 'Basket'", "line out of range",
                     "file or commit not found", "needs a revision and a symbol"):
        assert fragment in errors, fragment
    assert "no application repository" in validate_citations.check_code_ref("a.dart", 1, "abc1234", "X", None)
    with pytest.raises(HarnessError):
        validate_citations.validate(tmp_path / "nope.md")


@pytest.mark.app_repo
def test_citations_cli_and_default_app_repo(tmp_path, capsys, deployed):
    doc = tmp_path / "f.md"
    doc.write_text("| ID | Quote + location |\n| --- | --- |\n| F1 | none |\n")
    assert validate_citations.main([str(doc)]) == 1 and "FAIL" in capsys.readouterr().out
    assert validate_citations.main([str(doc), "--json"]) == 1 and '"passed": false' in capsys.readouterr().out
    assert validate_citations.main([str(tmp_path / "missing.md")]) == 2
    assert validate_citations.default_app_repo(deployed) is None


# --- requirements registry through qa.py state --------------------------------------------------------

def test_requirements_proposal_pending_until_plan_acceptance(run_dir, deployed):
    write_json(run_dir / "proposals/requirements-QAT-123.json", proposal("requirements", registry_doc()))
    outcome = state.merge_proposal(run_dir, Path("proposals/requirements-QAT-123.json"), deployed)
    assert outcome["pending"] and not (deployed / "requirements/QAT-123.json").exists()
    write_json(run_dir / "proposals/plan-1.json", proposal("plan", sample_plan_payload(), role="planner"))
    state.merge_proposal(run_dir, Path("proposals/plan-1.json"), deployed)
    result = validate_testcases.validate(run_dir, deployed)
    assert result["passed"], result["errors"]
    plan = state.accept_plan(run_dir, "Tester", deployed)
    assert plan["registry"]["changes"] == [{"id": "QAT-123-AC1", "change": "added", "status": "accepted"}]
    stored = read_json(deployed / "requirements/QAT-123.json")
    assert stored["requirements"][0]["version"] == 1 and (deployed / "requirements/QAT-123.md").is_file()
    assert not list((run_dir / "requirements-pending").glob("*.json"))


def test_requirement_change_lists_affected_cases_and_tamper_check(run_dir, deployed):
    requirements_registry.write(deployed, registry_doc())
    case = dict(sample_plan_payload()["cases"][0], id="L-aaaaaa")
    testcase_files.write_case(deployed, case)
    changed = registry_doc(status="outdated", superseded_by="QAT-123-AC2")
    write_json(run_dir / "proposals/requirements-QAT-123.json", proposal("requirements", changed))
    state.merge_proposal(run_dir, Path("proposals/requirements-QAT-123.json"), deployed)
    pending = run_dir / "requirements-pending/QAT-123.json"
    pending.write_text(pending.read_text().replace("outdated", "accepted", 1))
    with pytest.raises(HarnessError, match="changed after it was merged"):
        state.accept_requirements(run_dir, "Tester", deployed)
    state.merge_proposal(run_dir, Path("proposals/requirements-QAT-123.json"), deployed)
    report = state.accept_requirements(run_dir, "Tester", deployed)
    change = report["changes"][0]
    assert change["change"] == "status" and change["previous_status"] == "accepted"
    assert change["affected_cases"][0]["case_id"] == "L-aaaaaa"
    assert "affected case L-aaaaaa" in (run_dir / "requirements-changes-applied.md").read_text()
    with pytest.raises(HarnessError, match="No pending"):
        state.accept_requirements(run_dir, "Tester", deployed)


def test_registry_checks_and_merge_rules(deployed):
    with pytest.raises(HarnessError, match="QAT-9-AC<n>"):
        requirements_registry.check(dict(registry_doc(), source_key="QAT-9"), deployed)
    dup = registry_doc()
    dup["requirements"].append(dup["requirements"][0])
    with pytest.raises(HarnessError, match="duplicate"):
        requirements_registry.check(dup, deployed)
    with pytest.raises(HarnessError, match="superseded_by"):
        requirements_registry.check(registry_doc(status="outdated", superseded_by="nope"), deployed)
    with pytest.raises(HarnessError, match="Bad registry key"):
        requirements_registry.path_for(deployed, "../x")
    first, _ = requirements_registry.merge_documents(None, registry_doc(), "2026-11-26")
    same, changes = requirements_registry.merge_documents(first, registry_doc(), "2026-11-27")
    assert changes == []
    edited, changes = requirements_registry.merge_documents(same, registry_doc(text="Given a cart When I pay Then the total is 12.00 EUR"), "2026-11-28")
    assert changes[0]["change"] == "text" and edited["requirements"][0]["version"] == 2
    view = requirements_registry.render(requirements_registry.merge_documents(None, registry_doc(status="ASSUMPTION"), "2026-11-26")[0])
    assert "question to PO" in view


# --- case files and gate 14 -----------------------------------------------------------------------------

def test_case_files_round_trip_and_index(deployed):
    case = dict(sample_plan_payload()["cases"][0], labels=["regression"], coverage_item="valid class", assumption=True,
                state_check="One order via API", assertion_scope="ui+state")
    path = testcase_files.write_case(deployed, case)
    assert path.name == "L-1a2b3c.test.md" and path.parent.name == "checkout"
    text = path.read_text()
    assert text.startswith("<!-- suite -->\n# checkout") and "tags: regression" in text and "priority: high" in text
    parsed = testcase_files.parse(text, "L-1a2b3c")
    for key in ("suite", "title", "priority", "technique", "basis", "steps", "expected", "platforms", "state_check"):
        assert parsed[key] == case[key], key
    assert parsed["assumption"] is True and parsed["labels"] == ["regression"]
    with pytest.raises(HarnessError):
        testcase_files.write_case(deployed, dict(case, id="X-1"))
    with pytest.raises(HarnessError, match="missing"):
        testcase_files.parse("no headings", "L-x")
    assert testcase_files.new_id("s", "t", {"L-000000"}).startswith("L-")
    from scripts import qa_db
    db = deployed / ".local/db/qa.sqlite"
    qa_db.init(deployed, db)
    assert testcase_files.index(deployed, db) == 1


def test_plan_schema_refuses_a_code_reference_as_basis(run_dir, deployed):
    payload = sample_plan_payload()
    payload["cases"][0]["basis"] = "lib/cart.dart:12"
    write_json(run_dir / "proposals/plan-1.json", proposal("plan", payload, role="planner"))
    with pytest.raises(HarnessError, match="forbidden shape"):
        state.merge_proposal(run_dir, Path("proposals/plan-1.json"), deployed)


def test_gate14_errors(run_dir, deployed):
    requirements_registry.write(deployed, registry_doc())
    payload = sample_plan_payload()
    good = payload["cases"][0]
    payload["cases"] = [
        dict(good, id="L-000002", basis="QAT-123-AC9"),
        dict(good, id="L-000003", basis="RISK-9", classification="extended"),
        dict(good, id="L-000004", basis="whatever", classification="extended"),
        dict(good, id="L-000005", basis="SPEC: checkout 2.1", classification="requirement"),
        dict(good, id="L-000006", technique=" ", assertion_scope="ui+state"),
        dict(good, id="L-000007", expected="Total 12.00 EUR (computed from QAT-123-AC7)"),
        dict(good, id="L-000008", computed_from="QAT-123-AC1"),
        dict(good, id="L-000009", depends_on=["L-999999"], origin="update"),
    ]
    payload["cut_cases"] = [{"title": "cut", "risk": " ", "area": "a", "weight": "low"}]
    payload["charters"] = [{"id": "CH-1", "goal": "g", "area": "a", "time_box_minutes": 30, "hypotheses": [{"text": "h", "source": " "}]}]
    payload["estimate_minutes"], payload["time_box_minutes"] = 200, 60
    write_json(run_dir / "proposals/plan-1.json", proposal("plan", payload, role="planner"))
    state.merge_proposal(run_dir, Path("proposals/plan-1.json"), deployed)
    project = deployed / "config/project.json"
    data = json.loads(project.read_text())
    data["scenario_limit"] = 3
    project.write_text(json.dumps(data))
    errors = " | ".join(validate_testcases.validate(run_dir, deployed)["errors"])
    for fragment in ("not in the requirements registry", "RISK-9 is not in the plan", "must be a requirement ID",
                     "needs a requirement ID", "no technique", "needs a state_check", "QAT-123-AC7, which is not", "must say 'computed from",
                     "depends_on L-999999", "exceed scenario_limit", "exceeds the time box", "no remaining risk", "hypothesis without a source"):
        assert fragment in errors, fragment


def test_gate14_coverage_assumption_and_expected_change(run_dir, deployed, capsys, monkeypatch):
    doc = registry_doc()
    doc["requirements"].append(dict(doc["requirements"][0], id="QAT-123-AC2"))
    doc["requirements"].append(dict(registry_doc(status="ASSUMPTION")["requirements"][0], id="QAT-123-AC3"))
    doc["requirements"].append(dict(registry_doc(status="outdated", superseded_by="QAT-123-AC2")["requirements"][0], id="QAT-123-AC4"))
    requirements_registry.write(deployed, doc)
    old = dict(sample_plan_payload()["cases"][0], id="L-bbbbbb", expected="Total is 9.00 EUR")
    testcase_files.write_case(deployed, old)
    payload = sample_plan_payload()
    payload["cases"] = [dict(payload["cases"][0], id="L-bbbbbb", origin="update"),
                        dict(payload["cases"][0], id="L-cccccc", basis="QAT-123-AC3"),
                        dict(payload["cases"][0], id="L-dddddd", basis="QAT-123-AC4")]
    payload["uncovered_ac"] = []
    write_json(run_dir / "proposals/plan-1.json", proposal("plan", payload, role="planner"))
    state.merge_proposal(run_dir, Path("proposals/plan-1.json"), deployed)
    result = validate_testcases.validate(run_dir, deployed)
    errors, warnings = " | ".join(result["errors"]), " | ".join(result["warnings"])
    assert "QAT-123-AC2: no case and no reason" in errors
    # 0.5.10: before the acceptance a changed expected result is shown to the tester; accepting the plan decides it
    assert "expected result changed without a registry change" in warnings and "accepting the plan" in warnings
    assert "QAT-123-AC4 is outdated (superseded by QAT-123-AC2)" in errors
    assert "is an ASSUMPTION" in warnings and "no draft file" in warnings and "no coverage item" in warnings
    monkeypatch.setattr(validate_testcases, "ROOT", deployed)
    assert validate_testcases.main([str(run_dir)]) == 1 and "FAIL" in capsys.readouterr().out
    case_file = testcase_files.write_case(run_dir, payload["cases"][1])
    assert validate_testcases.main([str(case_file), "--json"]) == 0
    broken = case_file.parent / "L-eeeeee.test.md"
    broken.write_text(case_file.read_text().replace("- **Basis:** QAT-123-AC3", "- **Basis:** lib/a.dart:3"))
    file_errors = validate_testcases.validate_file(broken)["errors"]
    # 0.5.9: no Pass/Fail line any more (tester's decision 2026-12-04), so its absence is no error
    assert any("code reference" in e for e in file_errors) and not any("Pass:" in e for e in file_errors)
    proc = subprocess.run([sys.executable, str(deployed / "scripts/validate_testcases.py"), str(case_file)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr  # runs directly from the post-write hook


# --- discovery promotion -------------------------------------------------------------------------------

def discovery_run(deployed):
    from scripts import run_folder
    run_dir = run_folder.create_run(deployed, mode="discovery")
    return run_dir, read_json(run_dir / "run.json")


def test_promote_areas_context_profile_and_code_map(deployed, tmp_path):
    run_dir, run = discovery_run(deployed)
    with pytest.raises(HarnessError, match="missing"):
        discovery.promote(deployed, run_dir, run, "code-map", None)
    (run_dir / "areas.json").write_text(json.dumps({"areas": {"Bad Code": {}, "unknown": {"description": "x"}}}))
    with pytest.raises(HarnessError, match="tester"):
        discovery.promote(deployed, run_dir, run, "areas", None)
    with pytest.raises(HarnessError, match="lowercase"):
        discovery.promote(deployed, run_dir, run, "areas", "Tester")
    (run_dir / "areas.json").write_text(json.dumps({"schema_version": 1, "areas": {"cart": {"description": "Cart", "suite": "Cart"}}}))
    assert discovery.promote(deployed, run_dir, run, "areas", "Tester")["target"] == "config/areas.json"
    (run_dir / "project-context.md").write_text("# Context\n\n## Purpose\nOrder cakes.\n\n## Glossary\n- **Basket**: the cart\n")
    discovery.promote(deployed, run_dir, run, "project-context", None)
    skill = (deployed / ".claude/skills/project-context/SKILL.md").read_text()
    assert "### Purpose" in skill and "- **Basket**: the cart" in skill and skill.count("\n## ") >= 13
    (run_dir / "project-context.md").write_text("x\n" * 200)
    with pytest.raises(HarnessError, match="limit"):
        discovery.promote(deployed, run_dir, run, "project-context", None)
    (run_dir / "critical-paths.json").write_text(json.dumps([{"path": "Checkout", "failure_impact": "No orders", "weight": "high"}]))
    discovery.promote(deployed, run_dir, run, "critical-paths", "Tester")
    assert read_json(deployed / "config/project.json")["critical_paths"][0]["path"] == "Checkout"
    (run_dir / "env-dependencies.json").write_text(json.dumps([{"service": "x"}]))
    with pytest.raises(HarnessError):
        discovery.promote(deployed, run_dir, run, "env-dependencies", "Tester")
    assert "env_dependencies" not in read_json(deployed / "config/project.json") or read_json(deployed / "config/project.json")["env_dependencies"] == []
    (run_dir / "code-map.md").write_text("| ID | Quote + location |\n| --- | --- |\n| F1 | nothing |\n")
    with pytest.raises(HarnessError, match="citation"):
        discovery.promote(deployed, run_dir, run, "code-map", None)
    (run_dir / "static-findings.md").write_text("# Static findings\n")
    discovery.promote(deployed, run_dir, run, "static-findings", None)
    state_file = read_json(deployed / "docs/discovery-state.json")
    assert set(state_file["promoted"]) == {"areas", "project-context", "critical-paths", "static-findings"}
    with pytest.raises(HarnessError, match="Unknown artifact"):
        discovery.promote(deployed, run_dir, run, "secrets", None)
    with pytest.raises(HarnessError, match="Only a discovery run"):
        discovery.promote(deployed, run_dir, dict(run, kind="task"), "areas", "Tester")
    assert "Profile critical_paths set" in (deployed / "docs/decision-log.md").read_text()


def test_promote_test_plan_uses_the_renderer_validation(deployed, monkeypatch):
    run_dir, run = discovery_run(deployed)
    (run_dir / "test-plan.json").write_text("{}")
    with pytest.raises(HarnessError, match="test-plan.json is invalid"):
        discovery.promote(deployed, run_dir, run, "test-plan", "Tester")
    from scripts import render_test_plan
    monkeypatch.setattr(render_test_plan, "validate_plan", lambda doc, root: [])
    assert discovery.promote(deployed, run_dir, run, "test-plan", "Tester")["target"] == "docs/test-plan/test-plan.json"


def test_interview_docs(deployed):
    data = {"process_map": [{"stage": "Requirements review", "performer": "QA", "resolves": {"requirements": "PO", "design": "Designer",
                             "implementation": "Tech lead"}, "for_tester": "Review before refinement", "for_agent": "Ask PO"}],
            "user_roles": [{"role": "Guest", "functions": ["browse"], "account_alias": None}],
            "ai_policy": {"confirmed": True, "code": "allowed"}, "data_rules": {"keep_email_domains": ["example.com"],
            "extra_patterns": [{"name": "order", "pattern": "ORD-\\d+"}], "notes": ["No production data"]}}
    assert discovery.write_interview_docs(deployed, data) == ["docs/process-map.md", "docs/roles-matrix.md", "docs/data-rules.md"]
    assert "| Requirements review | QA | PO |" in (deployed / "docs/process-map.md").read_text()
    assert "missing (limitation)" in (deployed / "docs/roles-matrix.md").read_text()
    rules = (deployed / "docs/data-rules.md").read_text()
    assert "kept for example.com" in rules and "Project pattern order" in rules and "No production data" in rules
    assert "(not filled in yet)" in discovery.process_map_markdown({}) and "(not filled in yet)" in discovery.roles_matrix_markdown({})


# --- capabilities and preflight ---------------------------------------------------------------------------

def test_capabilities_and_preflight(deployed, monkeypatch, capsys):
    calls = {"jira": lambda d: ("ok", "project visible"), "testomat": lambda d: (_ for _ in ()).throw(HarnessError("token missing")),
             "postman": lambda d: (_ for _ in ()).throw(ValueError("boom")), "proxyman": lambda d: ("ok", "status")}
    checks = {name: (fn, preflight.CHECKS[name][1]) for name, fn in calls.items()}
    result = preflight.run(deployed, checks=checks, record={"lucid": "ok"})
    services = result["services"]
    assert services["jira"]["status"] == "ok" and services["testomat"]["status"] == "failed" and "boom" in services["postman"]["detail"]
    assert services["lucid"]["status"] == "ok"
    monkeypatch.setattr("scripts.jira_sync.sync", lambda root, data: {"as_of": "now", "inserted": 1, "updated": 0})
    assert preflight.run(deployed, only=["jira"], sync=True, checks=checks)["sync"]["status"] == "ok"
    monkeypatch.setattr("scripts.jira_sync.sync", lambda root, data: (_ for _ in ()).throw(HarnessError("no token")))
    assert preflight.run(deployed, only=["jira"], sync=True, checks=checks)["sync"]["status"] == "failed"
    rows = {r["id"]: r for r in capabilities.write(deployed)["rows"]}
    assert rows["requirements-review"]["status"] == "partial" and "process-map" not in rows["requirements-review"]["reason"]
    assert rows["testomat-read"]["status"] == "blocked" and "token missing" in rows["testomat-read"]["reason"]
    assert rows["design-compare"]["status"] == "blocked" and "module design is off" in rows["design-compare"]["reason"]
    assert (deployed / "docs/capabilities.md").read_text().count("|") > 40
    assert capabilities.diff([{"id": "a", "action": "A", "status": "blocked"}], [{"id": "a", "action": "A", "status": "partial"}]) == ["A: blocked -> partial"]
    with pytest.raises(HarnessError, match="Unknown capability"):
        capabilities.condition("weird:x", {}, {}, deployed, 2)
    monkeypatch.setattr(preflight, "CHECKS", checks)
    monkeypatch.setattr(preflight, "ROOT", deployed)
    assert preflight.main(["--only", "jira"]) in (0, 1) and "jira" in capsys.readouterr().out
    monkeypatch.setattr(capabilities, "ROOT", deployed)
    assert capabilities.main([]) == 0 and "counts" in capsys.readouterr().out


# --- testomat.io, Postman and MCP -------------------------------------------------------------------------

def keychain_runner(secret="tstmt_secret123", account="proj1"):
    def runner(args, **kwargs):
        if "-w" in args:
            return subprocess.CompletedProcess(args, 0, secret + "\n", "")
        return subprocess.CompletedProcess(args, 0, f'"acct"<blob>="{account}"\n', "")
    return runner


def test_testomat_check_tests_masks_and_conflicts(tmp_path):
    seen = {}

    def runner(cmd, cwd=None, env=None, **kwargs):
        seen.update(cmd=cmd, token=env["TESTOMATIO"])
        return subprocess.CompletedProcess(cmd, 0, "sent with tstmt_secret123", "")
    result = testomat.check_tests({"project_slug": "shop"}, ["push"], tmp_path, runner, keychain_runner())
    assert seen["token"] == "tstmt_secret123" and "tstmt_secret123" not in result["stdout"] and result["project"] == "proj1"
    assert seen["cmd"][:3] == ["npx", "-y", testomat.CHECK_TESTS]
    fail = lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, "", "denied tstmt_secret123")
    with pytest.raises(HarnessError, match="pull failed") as exc:
        testomat.pull({"project_slug": "shop"}, tmp_path / "p", ["S1"], fail, keychain_runner())
    assert "tstmt_secret123" not in str(exc.value)
    block = "<!-- test\nid: @T{id}\npriority: high\n-->\n## Case {id}\n\n{body}\n"
    base, fresh = tmp_path / "base", tmp_path / "fresh"
    base.mkdir()
    fresh.mkdir()
    (base / "s.md").write_text("<!-- suite\nid: @S11111111\n-->\n# S\n\n" + block.format(id="aaaaaaaa", body="x") + block.format(id="bbbbbbbb", body="y"))
    (fresh / "s.md").write_text("<!-- suite\nid: @S11111111\n-->\n# S\n\n" + block.format(id="aaaaaaaa", body="x") + block.format(id="bbbbbbbb", body="changed"))
    found = testomat.conflicts(base, fresh, ["@Taaaaaaaa", "@Tbbbbbbbb", "@Tcccccccc"])
    assert found == [{"id": "@Tbbbbbbbb", "change": "changed upstream", "file": "s.md"}]
    (fresh / "s.md").write_text("")
    assert testomat.conflicts(base, fresh, ["@Taaaaaaaa"]) == [{"id": "@Taaaaaaaa", "change": "deleted upstream"}]
    assert testomat.id_map(tmp_path) == {}
    with pytest.raises(HarnessError, match="tools"):
        testomat.mcp({"project_slug": "shop"}, "write")


class FakeProcess:
    """Popen double speaking newline-delimited JSON-RPC like an MCP server."""

    def __init__(self, cmd, stdin=None, stdout=None, stderr=None, env=None, cwd=None, text=None, bufsize=None):
        import os
        self.env, self.cmd = env, cmd
        self.reader, self.writer = os.pipe()
        self.stdout = os.fdopen(self.reader, "r")
        self._out = os.fdopen(self.writer, "w")
        self.stdin = self
        self.returncode = None

    def write(self, text):
        message = json.loads(text)
        if "id" not in message:
            return
        if message["method"] == "initialize":
            result = {"protocolVersion": mcp_stdio.PROTOCOL}
        elif message["method"] == "tools/list":
            result = {"tools": [{"name": "system_ping"}]}
        elif message["params"].get("name") == "broken":
            self._out.write(json.dumps({"jsonrpc": "2.0", "id": message["id"], "error": {"message": "no such tool"}}) + "\n")
            self._out.flush()
            return
        else:
            result = {"content": [{"type": "text", "text": json.dumps({"ok": True})}], "isError": False}
        self._out.write("server log line\n" + json.dumps({"jsonrpc": "2.0", "id": 999}) + "\n")
        self._out.write(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}) + "\n")
        self._out.flush()

    def flush(self):
        pass

    def close(self):
        pass

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = 0

    def wait(self, timeout=None):
        return 0


def test_mcp_stdio_client_with_testomat_env():
    created = []

    def popen(cmd, **kwargs):
        process = FakeProcess(cmd, **kwargs)
        created.append(process)
        return process
    with testomat.mcp({"project_slug": "shop"}, "read", popen=popen, runner=keychain_runner()) as client:
        assert client.tools() == [{"name": "system_ping"}]
        assert client.call("system_ping") == {"is_error": False, "text": '{"ok": true}', "data": {"ok": True}}
        with pytest.raises(HarnessError, match="no such tool"):
            client.call("broken")
    env = created[0].env
    assert env["TESTOMATIO_TOOLS"] == "read" and env["TESTOMATIO_PROJECT_ID"] == "proj1" and created[0].returncode == 0


def test_mcp_stdio_timeouts_and_closed_server(monkeypatch):
    client = mcp_stdio.StdioClient(["cat"], timeout=0.3)  # echoes our own request back: never taken as the answer
    with pytest.raises(HarnessError, match="in time"):
        client.request("x")
    client.close()
    dead = mcp_stdio.StdioClient([sys.executable, "-c", "pass"], timeout=2)
    dead.process.wait()
    with pytest.raises(HarnessError):
        dead.request("x")
    dead.close()


def test_postman_client_sync_and_errors():
    store = {}

    def send(method, url, headers, body, timeout):
        assert headers["X-Api-Key"] == "PMAK-x"
        payload = json.loads(body) if body else None
        if method == "GET" and url.endswith("/workspaces"):
            return 200, {"workspaces": [{"id": "w1", "name": "Mine", "visibility": "personal", "extra": 1}]}
        if method == "POST":
            store["c"] = payload["collection"]
            return 200, {"collection": {"uid": "u1"}}
        if method == "PUT":
            store["c"] = payload["collection"]
            return 200, {"collection": {"uid": "u1"}}
        if method == "GET":
            return 200, {"collection": store["c"]}
        if method == "DELETE":
            return 200, {"collection": {"uid": "u1"}}
        return 500, {}
    client = postman_api.PostmanClient("PMAK-x", send)
    assert client.workspaces() == [{"id": "w1", "name": "Mine", "visibility": "personal"}]
    coll = {"info": {"name": "c"}, "item": [{"name": "Folder", "item": [{"name": "Get cart"}]}, {"name": "Ping"}]}
    assert postman_api.sync(client, "w1", coll) == {"uid": "u1", "created": True, "verified": True, "requests": 2, "missing": []}
    assert postman_api.sync(client, "w1", coll, uid="u1")["created"] is False
    assert client.delete_collection("u1")["uid"] == "u1"
    bad = postman_api.PostmanClient("PMAK-x", lambda *a: (401, {"error": {"name": "AuthenticationError", "message": "Invalid key"}}))
    with pytest.raises(HarnessError, match="401: AuthenticationError Invalid key"):
        bad.workspaces()
    client = postman_api.from_profile({"project_slug": "shop"}, runner=keychain_runner("PMAK-x"), send=send)
    assert client.workspaces()[0]["id"] == "w1"


def test_ingest_applies_the_project_data_rules(deployed, tmp_path):
    from scripts import docs_ingest
    project = deployed / "config/project.json"
    data = json.loads(project.read_text())
    data["ai_policy"].update(confirmed=True, documents="sanitized_only")
    project.write_text(json.dumps(data))
    clean = docs_ingest.project_sanitizer(deployed)
    assert clean("mail ann@client.com token=abcdef123") == "mail [REDACTED:email] token=[REDACTED:key_value_secret]"
    data["ai_policy"]["documents"] = "allowed"
    project.write_text(json.dumps(data))
    assert docs_ingest.project_sanitizer(deployed) is None
    data["ai_policy"]["documents"] = "denied"
    project.write_text(json.dumps(data))
    with pytest.raises(HarnessError, match="documents"):
        docs_ingest.project_sanitizer(deployed)
    from conftest import copy_core
    assert docs_ingest.project_sanitizer(copy_core(tmp_path / "template")) is None  # template mode


def test_postman_build_from_openapi(tmp_path, capsys):
    from scripts import postman_build
    spec = {"openapi": "3.0.3", "info": {"title": "Shop API", "version": "1.2"}, "servers": [{"url": "https://api.example.com"}],
            "security": [{"bearer": []}],
            "components": {"schemas": {"Item": {"type": "object", "properties": {"sku": {"type": "string", "example": "A1"},
                           "qty": {"type": "integer"}, "tags": {"type": "array", "items": {"type": "string", "enum": ["x"]}}}},
                           "Node": {"type": "object", "properties": {"child": {"$ref": "#/components/schemas/Node"}}}},
                           "parameters": {"Lang": {"name": "lang", "in": "query", "required": True, "schema": {"type": "string", "default": "en"}}}},
            "paths": {"/cart/{cartId}": {"parameters": [{"name": "cartId", "in": "path", "required": True, "schema": {"type": "string", "format": "uuid"}}],
                                         "get": {"tags": ["Cart"], "summary": "Get cart", "parameters": [{"$ref": "#/components/parameters/Lang"},
                                                 {"name": "Authorization", "in": "header", "schema": {"type": "string"}},
                                                 {"name": "X-Client", "in": "header", "schema": {"type": "string", "example": "app"}}]},
                                         "post": {"tags": ["Cart"], "operationId": "addItem", "requestBody": {"content": {"application/json":
                                                  {"schema": {"allOf": [{"$ref": "#/components/schemas/Item"}, {"type": "object", "properties": {"note": {"type": "string"}}}]}}}}}},
                      "/health": {"get": {"security": [], "description": "Ping"}},
                      "/tree": {"put": {"requestBody": {"content": {"text/plain": {"schema": {"type": "string"}}}}},
                                "patch": {"requestBody": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Node"}}}}}}}}
    collection, environment = postman_build.build(spec)
    folders = {f["name"]: f["item"] for f in collection["item"]}
    assert set(folders) == {"Cart", "health", "tree"}
    get = folders["Cart"][0]["request"]
    assert get["url"]["raw"] == "{{baseUrl}}/cart/:cartId?lang=en" and get["url"]["variable"][0]["value"].startswith("00000000")
    assert get["auth"]["bearer"][0]["value"] == "{{token}}" and [h["key"] for h in get["header"]] == ["X-Client"]
    post = folders["Cart"][1]
    assert post["name"] == "addItem" and json.loads(post["request"]["body"]["raw"]) == {"note": "string", "qty": 1, "sku": "A1", "tags": ["x"]}
    assert "auth" not in folders["health"][0]["request"] and folders["health"][0]["request"]["description"].strip() == "Ping"
    assert {i["request"]["method"] for i in folders["tree"]} == {"PUT", "PATCH"}
    assert environment["values"][0]["value"] == "" and environment["values"][1]["value"] == ""
    assert "https://api.example.com (no description)" in collection["info"]["description"]
    assert postman_build.build(spec, base_url="https://staging.example.com")[1]["values"][0]["value"] == "https://staging.example.com"
    assert postman_build.example(spec, {"anyOf": [{"type": "number"}, {"type": "string"}]}) == 1.5
    assert postman_build.example(spec, {"type": "boolean"}) is True and postman_build._ref(spec, "http://x") == {}
    with pytest.raises(HarnessError, match="OpenAPI 3"):
        postman_build.build({"swagger": "2.0"})
    path = tmp_path / "openapi.json"
    path.write_text(json.dumps(spec))
    assert postman_build.main(["--openapi", str(path), "--out", str(tmp_path / "postman")]) == 0
    assert '"requests": 5' in capsys.readouterr().out and (tmp_path / "postman/collection.postman_collection.json").is_file()
    path.write_text("openapi: 3.0.0\n")
    assert postman_build.main(["--openapi", str(path), "--out", str(tmp_path / "p2")]) == 2
    assert postman_build.main(["--openapi", str(tmp_path / "none.json"), "--out", str(tmp_path / "p2")]) == 2
    good = tmp_path / "good.json"
    good.write_text(json.dumps(spec))
    assert postman_build.main(["--openapi", str(good), "--out", str(tmp_path / "p3"), "--base-url", "https://prod.example.com"]) == 2
    yaml_path = tmp_path / "openapi.yaml"
    yaml_path.write_text("openapi: 3.0.3\ninfo:\n  title: Y\npaths:\n  /a:\n    get:\n      summary: A\n")
    if Path(postman_build.RUBY).exists():
        assert postman_build.load_spec(yaml_path)["info"]["title"] == "Y"
    failing = lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, "", "bad yaml")
    if Path(postman_build.RUBY).exists():
        with pytest.raises(HarnessError, match="bad yaml"):
            postman_build.load_spec(yaml_path, runner=failing)


def test_preflight_testomat_reads_the_project_not_only_ping(monkeypatch):
    """Step 2: system_ping answered with a token of another project; the project read returns the API error as text."""
    from scripts import testomat
    answers = {"system_ping": {"is_error": False, "text": "pong", "data": None},
               "project_info": {"is_error": False, "text": "", "data": {
                   "error": "Request failed with status 403", "status": 403,
                   "details": {"error": "Token project does not match requested project"}}}}

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def call(self, name, arguments=None):
            return answers[name]

    monkeypatch.setattr(testomat, "mcp", lambda data, tools="read": Client())
    status, detail = preflight.check_testomat({"project_slug": "demo"})
    assert status == "failed" and "Token project does not match requested project" in detail and "403" in detail
    answers["project_info"] = {"is_error": False, "text": "", "data": {"data": {"title": "Demo"}}}
    assert preflight.check_testomat({"project_slug": "demo"}) == ("ok", "project_info answered for the project")
    assert testomat.api_error({"is_error": True, "text": "boom", "data": None}) == "boom"
    assert testomat.api_error({"is_error": False, "text": "", "data": [1]}) is None


def test_postman_project_sync_keeps_uids_and_refuses_secrets(tmp_path, monkeypatch, capsys):
    """Step 2: `qa.py postman sync` sends postman/ to the profile workspace, verifies by a read, keeps the UIDs."""
    calls = []
    remote = {}

    def send(method, url, headers, body, timeout):
        calls.append((method, url.split("getpostman.com")[1]))
        payload = json.loads(body) if body else None
        kind = "collection" if "/collections" in url else "environment"
        if method in {"POST", "PUT"}:
            remote[kind] = payload[kind]
            return 200, {kind: {"uid": f"{kind[0]}-uid"}}
        return 200, {kind: remote[kind]}
    root = tmp_path
    (root / "postman").mkdir()
    collection = {"info": {"name": "Shop API"}, "item": [{"name": "Ping"}]}
    environment = {"name": "Shop API (no secrets)", "values": [{"key": "baseUrl", "value": "https://staging.example.com"},
                                                               {"key": "token", "value": "", "type": "secret"}]}
    (root / "postman/collection.postman_collection.json").write_text(json.dumps(collection))
    (root / "postman/environment.postman_environment.json").write_text(json.dumps(environment))
    data = {"project_slug": "shop", "postman": {"workspace_id": "w1"}}
    client = postman_api.PostmanClient("PMAK-x", send)
    first = postman_api.sync_project(root, data, client)
    assert first["collection"]["created"] and first["collection"]["verified"] and first["environment"]["verified"]
    assert ("POST", "/collections?workspace=w1") in calls and ("POST", "/environments?workspace=w1") in calls
    kept = json.loads((root / "postman/remote.json").read_text())
    assert kept["workspace_id"] == "w1" and kept["collection_uid"] == "c-uid" and kept["environment_uid"] == "e-uid"
    calls.clear()
    second = postman_api.sync_project(root, data, client)
    assert not second["collection"]["created"] and ("PUT", "/collections/c-uid") in calls and ("PUT", "/environments/e-uid") in calls
    # Another workspace in the profile: create there instead of replacing the old UIDs.
    calls.clear()
    postman_api.sync_project(root, {**data, "postman": {"workspace_id": "w2"}}, client)
    assert ("POST", "/collections?workspace=w2") in calls
    environment["values"][1]["value"] = "eyJsecret"
    (root / "postman/environment.postman_environment.json").write_text(json.dumps(environment))
    with pytest.raises(HarnessError, match="secret"):
        postman_api.sync_project(root, data, client)
    environment["values"][1]["value"] = ""
    environment["values"][0]["value"] = "https://api.prod.example.com"
    (root / "postman/environment.postman_environment.json").write_text(json.dumps(environment))
    with pytest.raises(HarnessError, match="production"):
        postman_api.sync_project(root, data, client)
    with pytest.raises(HarnessError, match="workspace_id"):
        postman_api.sync_project(root, {"project_slug": "shop"}, client)
    monkeypatch.setattr(postman_api, "from_profile", lambda d: client)
    environment["values"][0]["value"] = "https://staging.example.com"
    (root / "postman/environment.postman_environment.json").write_text(json.dumps(environment))
    (root / "config").mkdir()
    (root / "config/project.json").write_text(json.dumps(data))
    assert postman_api.main(["sync"], root=root) == 0 and '"verified": true' in capsys.readouterr().out
    assert postman_api.main(["sync"], root=tmp_path / "none") == 2


def test_a_baseline_pull_lands_in_the_run_folder_once(run_dir, deployed, monkeypatch):
    """First project, 2026-12-05: check-tests resolves -d against its cwd, and the cwd was the target itself, so a
    relative target was nested a second time (<target>/<target>)."""
    monkeypatch.chdir(deployed)
    monkeypatch.setattr(testomat, "credentials", lambda data, runner=None, target="project": ("proj", "tstmt_x"))

    def check_tests(argv, cwd=None, **kwargs):
        folder = Path(cwd) / argv[argv.index("-d") + 1]
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "s.md").write_text("<!-- test\nid: @Taaaaaaaa\n-->\n## Case\n")
        return subprocess.CompletedProcess(argv, 0, "", "")
    testomat.pull({"project_slug": "shop"}, (run_dir / "testomat-baseline").relative_to(deployed), runner=check_tests)
    assert (run_dir / "testomat-baseline/s.md").is_file()


def test_a_baseline_pull_by_run_id_goes_to_that_run(run_dir, deployed, monkeypatch):
    """First project, 2026-12-05: `testomat pull --run <run ID>` took the ID as a path and wrote
    <cwd>/<run ID>/testomat-baseline."""
    from scripts import common
    monkeypatch.setattr(common, "ROOT", deployed)
    monkeypatch.chdir(deployed)
    seen = []
    monkeypatch.setattr(testomat, "pull", lambda data, target, suite_ids=None, where="project": seen.append(Path(target)))
    assert testomat.main(["pull", "--run", run_dir.name]) == 0
    assert seen == [run_dir.resolve() / "testomat-baseline"]
