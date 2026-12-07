"""Build step 7: the web module. Playwright setup and session, spec and orders for web batches, the wrapper's test runs
with their evidence, gate 17 for Playwright tests, the index, suites, the guard of the exec-web pane and rule 63 as
refined on 2026-12-05. No network, browser or model: runners are fakes."""
from __future__ import annotations

import json
import subprocess
import zipfile
from pathlib import Path

import pytest

from conftest import REPO, set_profile, write_json
from scripts import automation_index, automation_lint, exec_queue, guards, run_folder, state, web
from scripts.common import HarnessError, iso

BASE = "https://shop.example.test/"
CASES = [("L-0eb001", "Cart shows the collection fee", "QAT-7-AC1"), ("L-0eb002", "Cart shows the delivery note", "QAT-7-AC2")]


def done(stdout="", code=0, stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def web_plan() -> dict:
    cases = [{"id": cid, "title": title, "suite": "checkout", "priority": "P1", "technique": "use case", "basis": basis,
              "classification": "requirement", "platforms": ["web"], "executor": "agent", "assertion_scope": "ui",
              "automation": "none", "origin": "new", "steps": ["Open the cart", "Choose collection"],
              "expected": "The fee reads 'Free'" if n == 0 else "The note reads 'Delivered tomorrow'"}
             for n, (cid, title, basis) in enumerate(CASES)]
    return {"level": "lite", "time_box_minutes": 30, "estimate_minutes": 10, "estimate_basis": "2 cases", "risks": [],
            "cases": cases, "cut_cases": []}


@pytest.fixture
def web_root(deployed):
    data = json.loads((deployed / "config/project.json").read_text())
    set_profile(deployed, modules=sorted(set(data["modules"]) | {"web"}),
                web={"base_urls": {"staging": BASE}, "allowed_hosts": ["cdn.example.test"], "browsers": ["chromium"]},
                environments=["staging"], default_environment="staging")
    return deployed


@pytest.fixture
def web_run(web_root, monkeypatch):
    run = run_folder.create_run(web_root, "QAT-7", platforms=["web"])
    write_json(run / "proposals/plan-1.json", {"schema_version": 1, "kind": "plan", "role": "planner", "created_at": iso(),
                                               "payload": web_plan(), "summary": "plan"})
    state.merge_proposal(run, run / "proposals/plan-1.json", web_root)
    state.accept_plan(run, "Tester", web_root)
    monkeypatch.setattr(web, "_helper", lambda root, config, runner=None, timeout=120: {"browser_version": "159.0.8154.6"})
    web.session(run, web_root)
    (web_root / "node_modules/.bin").mkdir(parents=True, exist_ok=True)
    (web_root / web.PLAYWRIGHT_BIN).write_text("")  # the runner itself is a fake in these tests
    return run


def spec_text(case_id: str, expected: str = "Free", extra: str = "") -> str:
    return (f"// qa-case: {case_id}\n// qa-mutation: url=**/api/cart* status=200 body={{\"fee\":\"9.99\"}}\n{extra}"
            "import { test, expect } from './fixtures';\n\n"
            "test.describe('checkout', () => {\n"
            f"  test('{case_id} fee', async ({{ page }}) => {{\n"
            "    await page.goto('/cart');\n"
            f"    await expect(page.getByTestId('fee')).toHaveText('{expected}');\n"
            "  });\n});\n")


def write_run_test(run: Path, case_id: str, text: str | None = None, name: str | None = None) -> Path:
    path = run / "automation/playwright/tests" / (name or f"{case_id}-fee.spec.ts")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text or spec_text(case_id))
    return path


class FakePlaywright:
    """`playwright test`: writes the JUnit report, a screenshot, the accessibility snapshot and a trace like the real
    runner with the harness config; `outcomes` is a list of pass | assertion | action | skipped per call."""

    def __init__(self, outcomes=("pass",), mutation_hit=True):
        self.outcomes, self.calls, self.mutation_hit = list(outcomes), [], mutation_hit

    def __call__(self, argv, **kwargs):
        argv = [str(a) for a in argv]
        self.calls.append((argv, kwargs.get("env") or {}))
        env = kwargs.get("env") or {}
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        out = Path(env["QA_WEB_OUTPUT"]) / "test-chromium"
        out.mkdir(parents=True, exist_ok=True)
        (out / "test-finished-1.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
        (out / "aria-snapshot.yml").write_text("- heading \"Cart\"\n- text: Free\n")
        with zipfile.ZipFile(out / "trace.zip", "w") as archive:
            archive.writestr("trace.trace", json.dumps({"type": "console", "messageType": "error", "text": "boom"}) + "\n")
            archive.writestr("trace.network", json.dumps({"snapshot": {"request": {"url": "https://shop.example.test/api/cart?x=1",
                                                                                   "method": "GET"},
                                                                       "response": {"status": 500}}}) + "\n"
                             + json.dumps({"snapshot": {"request": {"url": "https://other.example.org/a"},
                                                        "response": {"status": 404}}}) + "\n")
        properties = '<properties><property name="qa-mutation" value="x"/></properties>' if env.get("QA_WEB_MUTATION") and self.mutation_hit else ""
        body = {"pass": "", "skipped": "<skipped/>",
                "assertion": '<failure message="expect(locator).toHaveText(expected) failed">Error: expect(locator).toHaveText(expected) failed</failure>',
                "action": '<failure message="locator.click: Timeout">Error: locator.click: Timeout 30000ms exceeded</failure>'}[outcome]
        Path(env["QA_WEB_JUNIT"]).write_text(f'<testsuites><testsuite name="t" tests="1" failures="{int(outcome in ("assertion", "action"))}" '
                                             f'skipped="{int(outcome == "skipped")}" timestamp="{iso()}">{properties}'
                                             f'<testcase name="fee">{body}</testcase></testsuite></testsuites>')
        return done("1 passed" if outcome == "pass" else "1 failed", 0 if outcome == "pass" else 1)


# --- profile, setup and session --------------------------------------------------------------------

def test_environment_refuses_production_and_missing_urls(web_root):
    data = json.loads((web_root / "config/project.json").read_text())
    assert web.environment(data) == ("staging", BASE)
    with pytest.raises(HarnessError, match="production marker"):
        web.environment(dict(data, web={"base_urls": {"prod": "https://shop.example.test"}}), "prod")
    with pytest.raises(HarnessError, match="production marker"):
        web.environment(dict(data, web={"base_urls": {"live-like": "https://www.prod.example.test"}}), "live-like")
    with pytest.raises(HarnessError, match="no web.base_urls"):
        web.environment(dict(data, web={}))
    with pytest.raises(HarnessError, match="has no 'qa'"):
        web.environment(data, "qa")


def test_setup_installs_checks_the_browser_and_scaffolds_the_project(web_root):
    calls = []

    def runner(argv, **kwargs):
        argv = [str(a) for a in argv]
        calls.append(argv)
        if argv[:2] == ["node", "--version"]:
            return done("v26.14.0\n")
        if argv[:2] == ["npm", "ci"]:
            for name, version in json.loads((web_root / "package.json").read_text())["devDependencies"].items():
                meta = web_root / "node_modules" / name / "package.json"
                meta.parent.mkdir(parents=True, exist_ok=True)
                meta.write_text(json.dumps({"version": version}))
            (web_root / "node_modules/.bin").mkdir(parents=True, exist_ok=True)
            (web_root / web.PLAYWRIGHT_BIN).write_text("#!/bin/sh\n")
            return done()
        if "--dry-run" in argv:
            return done(f"Chrome for Testing (playwright chromium v1255)\n  Install location:    {web_root}\n")
        if "init-agents" in argv:
            agents = Path(kwargs["cwd"]) / ".claude/agents"
            agents.mkdir(parents=True, exist_ok=True)
            (agents / "playwright-test-generator.md").write_text("---\ntools: Read, mcp__playwright-test__generator_write_test\n---\n")
            return done()
        return done()

    report = web.setup(web_root, runner)
    assert report["npm"] == "installed" and report["chromium"] == ["chromium 1255"]
    assert report["agents"]["agents"] == ["playwright-test-generator"]
    tools = json.loads((web_root / report["agents"]["folder"] / "tools.json").read_text())
    assert tools["playwright-test-generator"] == ["Read", "mcp__playwright-test__generator_write_test"]
    project = web_root / web.PROJECT
    assert (project / "playwright.config.ts").is_file() and (project / "tests/seed.spec.ts").is_file()
    (project / "tests/seed.spec.ts").write_text("// the project's own seed\n")
    (project / "tests/fixtures.ts").write_text("// edited\n")
    again = web.setup(web_root, runner, agents=False)
    assert again["npm"] == "up to date" and again["project"]["written"] == [f"{web.PROJECT}/tests/fixtures.ts"]
    assert (project / "tests/seed.spec.ts").read_text() == "// the project's own seed\n"


def test_setup_needs_node_and_reports_a_missing_browser(web_root, monkeypatch):
    with pytest.raises(HarnessError, match="Node 22.13"):
        web.setup(web_root, lambda argv, **k: done("v20.1.0"))
    monkeypatch.setattr(web, "check_install", lambda root: [])
    (web_root / "node_modules/.bin").mkdir(parents=True, exist_ok=True)
    (web_root / web.PLAYWRIGHT_BIN).write_text("")
    runner = lambda argv, **k: done("v26.1.0") if argv[0] == "node" else done(
        "Chrome (playwright chromium v1255)\n  Install location:    /nonexistent/chromium-1255\n")
    report = web.setup(web_root, runner, agents=False)
    assert "web setup --browsers" in report["chromium"]


def test_session_and_smoke(web_run, web_root, monkeypatch):
    sess = json.loads((web_run / web.SESSION).read_text())
    assert sess["base_url"] == BASE and sess["allowed_hosts"] == ["shop.example.test", "cdn.example.test"]
    assert sess["browser"]["version"] == "159.0.8154.6" and sess["storage_state"]["present"] is False
    assert sess["build"]["source"] == "unverified"
    monkeypatch.setattr(web, "_helper", lambda root, config, runner=None, timeout=120: {
        "status": 200, "final_url": "https://login.other.test/", "title": "Shop", "body_text_length": 10})
    receipt = web.smoke(web_run, web_root)
    assert receipt["result"] == "FAIL" and "outside the allowed hosts" in receipt["failures"][0]
    monkeypatch.setattr(web, "_helper", lambda root, config, runner=None, timeout=120: {
        "status": 200, "final_url": BASE, "title": "Shop", "body_text_length": 10})
    assert web.smoke(web_run, web_root)["result"] == "PASS"
    assert web.release(web_run, web_root)["released"]  # the default root is the real harness root
    from scripts import run_control
    assert not any("web browser session" in p for p in run_control.cleanup_check(web_run, web_root))


def test_session_needs_web_in_the_run(deployed):
    run = run_folder.create_run(deployed, "QAT-8", platforms=["android"])
    set_profile(deployed, web={"base_urls": {"staging": BASE}})
    with pytest.raises(HarnessError, match="not a platform of this run"):
        web.session(run, deployed)


def test_login_and_state_keep_the_session_in_local(web_root, monkeypatch):
    seen = []
    monkeypatch.setattr(web, "_helper", lambda root, config, runner=None, timeout=120: seen.append(config) or {"state": {"cookies": 3}})
    out = web.login(web_root)
    assert out["cookies"] == 3 and seen[0]["profile_dir"].endswith(".local/chromium/staging")
    assert seen[0]["storage_state"].endswith(".local/web/staging-storage-state.json")
    assert web.export_state(web_root)["storage_state"] == "saved"


# --- spec, orders and the wrapper's runs -----------------------------------------------------------

def test_web_orders_have_modes_and_pass_validation(web_run, web_root, monkeypatch):
    from scripts import requirements_registry
    monkeypatch.setattr(requirements_registry, "all_requirements", lambda root: {
        "QAT-7-AC1": {"id": "QAT-7-AC1", "status": "accepted"}, "QAT-7-AC2": {"id": "QAT-7-AC2", "status": "pending"}})
    batches = exec_queue.build_queue(web_run, web_root)
    assert [b["executor"] for b in batches] == ["exec-web"]
    order = exec_queue.write_order(web_run, "web-b1", web_root)
    modes = {c["id"]: (c["run_as"], c["web_mode"]) for c in order["cases"]}
    assert modes == {"L-0eb001": ("playwright", "generate"), "L-0eb002": ("playwright", "explore")}
    text = (web_run / "orders/exec-web-b1.md").read_text()
    assert "qa-exec-web" in text and "mode **generate**" in text and BASE in text and "fixme" in text
    spec = (web_run / order["browser"]["spec"]).read_text()
    assert "**Seed:** `tests/seed.spec.ts`" in spec and "// qa-case: L-0eb001" in spec and "Expected Results" in spec
    assert (web_run / "automation/playwright/tests/fixtures.ts").is_file()
    from scripts import validate_orders
    assert validate_orders.check(web_run, web_run / "orders/exec-web-b1.md", web_root) == []


def test_find_test_and_mutation_lines(web_run, web_root):
    with pytest.raises(HarnessError, match="has no Playwright test"):
        web.find_test(web_run, "L-0eb001", web_root)
    path = write_run_test(web_run, "L-0eb001")
    assert web.find_test(web_run, "L-0eb001", web_root) == path
    assert web.parse_mutation(path.read_text()) == {"url": "**/api/cart*", "status": 200, "body": '{"fee":"9.99"}',
                                                    "contentType": "application/json"}
    assert web.parse_mutation("// nothing") is None
    with pytest.raises(HarnessError, match="url="):
        web.parse_mutation("// qa-mutation: status=500")
    write_run_test(web_run, "L-0eb001", name="copy.spec.ts")
    with pytest.raises(HarnessError, match="one test per case"):
        web.find_test(web_run, "L-0eb001", web_root)


@pytest.mark.parametrize("outcome, status, kind", [("pass", "PASS", None), ("assertion", "FAIL", "assertion"),
                                                     ("action", "FAIL", "action"), ("skipped", "FAIL", "skipped")])
def test_run_test_writes_evidence_and_the_collector_summary(web_run, web_root, outcome, status, kind):
    write_run_test(web_run, "L-0eb001")
    fake = FakePlaywright([outcome])
    result = web.run_test(web_run, "L-0eb001", web_root, runner=fake)
    assert result["status"] == status and (result["failure"] or {}).get("kind") == kind
    assert result["junit"].startswith("junit/L-0eb001-") and "-web-run-" in result["junit"]
    assert result["screenshots"] and result["a11y"][0].endswith(".yml") and result["traces"]
    env = fake.calls[0][1]
    assert env["QA_WEB_BASE_URL"] == BASE and env["QA_WEB_ALLOWED_HOSTS"] == "cdn.example.test"
    assert "QA_WEB_STORAGE_STATE" not in env and "QA_WEB_MUTATION" not in env
    summary = json.loads((web_run / result["collector_summary"]).read_text())
    texts = [e["text"] for e in summary["error_lines"]]
    assert texts == ["console: boom", "network: 500 GET https://shop.example.test/api/cart"]  # other hosts, queries dropped
    rows = (web_run / "automation-runs.jsonl").read_text().splitlines() if outcome in ("pass", "assertion", "action") else []
    if rows:
        row = json.loads(rows[-1])
        assert row["executed_by"] == "playwright" and row["target"] == "browser" and row["status"] == status
    if outcome == "assertion":
        assert "keep the assertion" in result["note"]


def test_junit_outcome_without_a_report(tmp_path):
    assert web.junit_outcome(tmp_path / "none.xml")["kind"] == "no_report"
    (tmp_path / "empty.xml").write_text("<testsuites/>")
    assert web.junit_outcome(tmp_path / "empty.xml")["kind"] == "no_test"


def test_validate_and_probe(web_run, web_root):
    write_run_test(web_run, "L-0eb001")
    record = web.validate(web_run, "L-0eb001", web_root, runner=FakePlaywright(["pass", "pass", "action"]))
    assert not record["passed"] and record["consecutive_green"] == 2
    assert web.validate(web_run, "L-0eb001", web_root, runner=FakePlaywright(["pass"]))["passed"]
    assert web.probe(web_run, "L-0eb001", web_root, runner=FakePlaywright(["assertion"]))["verdict"] == "killed_in_assertion"
    assert web.probe(web_run, "L-0eb001", web_root, runner=FakePlaywright(["pass"]))["verdict"] == "survived"
    assert web.probe(web_run, "L-0eb001", web_root, runner=FakePlaywright(["action"]))["verdict"] == "failed_elsewhere"
    assert web.probe(web_run, "L-0eb001", web_root, runner=FakePlaywright(["pass"], mutation_hit=False))["verdict"] == "inconclusive"
    write_run_test(web_run, "L-0eb002", spec_text("L-0eb002").replace("// qa-mutation: url=**/api/cart* status=200 body={\"fee\":\"9.99\"}",
                                                                      "// qa-mutation-none: a static label"))
    assert web.probe(web_run, "L-0eb002", web_root)["verdict"] == "not_applicable"
    write_run_test(web_run, "L-0eb002", spec_text("L-0eb002").replace("// qa-mutation: url=**/api/cart* status=200 body={\"fee\":\"9.99\"}", ""))
    assert web.probe(web_run, "L-0eb002", web_root)["verdict"] == "missing"


def test_web_gate_and_promotion(web_run, web_root, monkeypatch):
    test = write_run_test(web_run, "L-0eb001")
    monkeypatch.setattr(automation_lint, "lint", lambda root, paths, syntax=True, runner=None: {"files": 1, "errors": [], "warnings": [], "ok": True})
    gate = automation_lint.gate(web_run, "L-0eb001", web_root)
    failed = {c["check"] for c in gate["checks"] if not c["ok"]}
    assert failed == {"three green runs (web)", "mutation probe (web)", "reviewer verdict"}
    with pytest.raises(HarnessError, match="Gate 17 is not met"):
        web.promote(web_run, "L-0eb001", web_root, "Tester")
    web.validate(web_run, "L-0eb001", web_root, runner=FakePlaywright(["pass"]))
    web.probe(web_run, "L-0eb001", web_root, runner=FakePlaywright(["assertion"]))
    (web_run / "automation-review-1.md").write_text("L-0eb001: assertions from the case\nVerdict: approve\n")
    gate = automation_lint.web_gate(web_run, "L-0eb001", web_root)
    assert gate["passed"], gate["checks"]
    out = web.promote(web_run, "L-0eb001", web_root, "Tester")
    assert out["promoted"] == f"{web.PROJECT}/tests/{test.name}"
    entry = automation_index.lookup(web_root, "L-0eb001")
    assert entry["runner"] == "playwright" and entry["platforms"] == ["web"] and entry["mutation"]["kind"] == "route"
    assert web.promote(web_run, "L-0eb001", web_root, "Tester")["promoted"] == out["promoted"]  # the same test again
    (web_root / out["promoted"]).write_text("// changed in the project\n")
    with pytest.raises(HarnessError, match="exists with other content"):
        web.promote(web_run, "L-0eb001", web_root, "Tester")


def test_web_gate_wants_assertion_values_from_the_case(web_run, web_root, monkeypatch):
    write_run_test(web_run, "L-0eb001", spec_text("L-0eb001", expected="£0.00"))
    monkeypatch.setattr(automation_lint, "lint", lambda root, paths, syntax=True, runner=None: {"files": 1, "errors": [], "warnings": [], "ok": True})
    check = next(c for c in automation_lint.web_gate(web_run, "L-0eb001", web_root)["checks"] if c["check"].startswith("assertions"))
    assert not check["ok"] and "£0.00" in check["detail"]
    automation_lint.approve_assertions(web_run, "L-0eb001", "Tester")
    check = next(c for c in automation_lint.web_gate(web_run, "L-0eb001", web_root)["checks"] if c["check"].startswith("assertions"))
    assert check["ok"] and "approved by Tester" in check["detail"]


# --- lint, guard of assertions, index and suites ---------------------------------------------------

def test_lint_typescript_reads_eslint_and_tsc(web_root, tmp_path):
    folder = web_root / "automation/playwright/tests"
    folder.mkdir(parents=True)
    spec = folder / "a.spec.ts"
    spec.write_text(spec_text("L-0eb001"))
    (web_root / "node_modules/.bin").mkdir(parents=True)
    for tool in ("eslint", "tsc"):
        (web_root / "node_modules/.bin" / tool).write_text("")

    def runner(argv, **kwargs):
        if argv[0].endswith("eslint"):
            return done(json.dumps([{"filePath": str(spec), "messages": [
                {"ruleId": "playwright/no-wait-for-timeout", "line": 7, "severity": 2, "message": "no pauses"},
                {"ruleId": "playwright/consistent-spacing-between-blocks", "line": 3, "severity": 1, "message": "spacing"}]}]))
        return done(f"{spec}(6,11): error TS2304: Cannot find name 'pagee'.\n")

    report = automation_lint.lint(web_root, [str(spec)], runner=runner)
    rules = {f["rule"] for f in report["errors"]}
    assert rules == {"eslint:playwright/no-wait-for-timeout", "tsc:TS2304"}
    assert [f["rule"] for f in report["warnings"]] == ["eslint:playwright/consistent-spacing-between-blocks"]


def test_own_typescript_checks(web_root):
    folder = web_root / "automation/playwright/tests"
    folder.mkdir(parents=True)
    bad = folder / "b.spec.ts"
    bad.write_text("import { test, expect } from '@playwright/test';\ntest.fixme('x', async ({ page }) => {\n"
                   "  page.goto('/');\n  await page.waitForTimeout(500);\n  await page.mouse.click(1, 2);\n"
                   "  await expect(page.locator('h1')).toHaveText('');\n  expect(true).toBeTruthy();\n"
                   "  await page.fill('#p', 'password: hunter22secret');\n});\n")
    report = automation_lint.lint(web_root, [str(bad)], runner=lambda argv, **k: done("[]"))
    rules = {f["rule"] for f in report["errors"]}
    assert {"case-header", "fixtures", "skipped-test", "missing-await", "fixed-pause", "coordinates", "empty-assertion",
            "always-true", "secret", "web-tools"} <= rules


def test_assertion_literals_and_the_oracle():
    text = ("await expect(page.getByTestId('fee')).toHaveText('Free');\n"
            "await expect(\n  page.getByRole('heading'),\n).toHaveText(/Order\\s+summary/i, { timeout: 15000 });\n"
            "await expect(page.locator('li')).toHaveCount(2);\n")
    assert [v for _, v in automation_lint.assertion_literals(text)] == ["Free", "Order\\s+summary", "2"]
    assert automation_lint.oracle_problems(text, "Fee reads Free; the Order summary lists 2 items") == []
    assert len(automation_lint.oracle_problems(text, "Fee reads £0.00; summary lists 3 items")) == 3


def test_rule_63_form_only_changes():
    from scripts import assertion_guard
    diff = ("--- a/automation/playwright/tests/x.spec.ts\n+++ b/automation/playwright/tests/x.spec.ts\n"
            "-    await expect(page.getByTestId('fee')).toHaveText('Free');\n"
            "+    await expect(page.getByRole('cell')).toContainText('Free', { timeout: 15000 });\n"
            "--- a/automation/maestro/flows/a.yaml\n+++ b/automation/maestro/flows/a.yaml\n"
            "-- assertVisible: \"Free\"\n+- assertVisible: \"£0.00\"\n")
    verdicts = {i["file"]: i["verdict"] for i in assertion_guard.findings(diff, author="healer")}
    assert verdicts == {"automation/playwright/tests/x.spec.ts": "form_only", "automation/maestro/flows/a.yaml": "rejected"}
    assert assertion_guard.exit_code([{"verdict": "form_only"}]) == 0


def test_index_merges_a_playwright_test_with_a_maestro_flow(web_root):
    flow = web_root / "automation/maestro/flows/fee.yaml"
    flow.parent.mkdir(parents=True)
    flow.write_text("# qa-case: L-0eb001\n# qa-automation: full\n# qa-platforms: android\nappId: x\n---\n- assertVisible: Free\n")
    test = web_root / "automation/playwright/tests/fee.spec.ts"
    test.parent.mkdir(parents=True)
    test.write_text(spec_text("L-0eb001", extra="// qa-tags: regression\n"))
    (test.parent / "seed.spec.ts").write_text("// seed\n")
    entry = automation_index.build(web_root)["entries"]["L-0eb001"]
    assert entry["runner"] == "maestro" and entry["platforms"] == ["android", "web"]
    assert entry["web"]["path"] == "automation/playwright/tests/fee.spec.ts" and entry["web"]["suites"] == ["nightly", "rc"]
    assert automation_index.web_test(entry)["path"] == entry["web"]["path"] and automation_index.web_test(None) is None
    from scripts import suite
    chosen = suite.select(web_root, "nightly", "web")
    assert [i["flow"] for i in chosen["main"]] == ["automation/playwright/tests/fee.spec.ts"]
    (test.parent / "fee2.spec.ts").write_text(spec_text("L-0eb001"))
    with pytest.raises(HarnessError, match="two Playwright tests"):
        automation_index.parse_test(test.parent / "fee2.spec.ts", web_root) and automation_index.build(web_root)


def test_suite_runs_web_tests_through_the_wrapper(web_root, monkeypatch):
    test = web_root / "automation/playwright/tests/fee.spec.ts"
    test.parent.mkdir(parents=True)
    test.write_text(spec_text("L-0eb001", extra="// qa-tags: regression\n"))
    automation_index.build(web_root)
    (web_root / "node_modules/.bin").mkdir(parents=True)
    (web_root / web.PLAYWRIGHT_BIN).write_text("")
    from scripts import suite
    summary = suite.run(web_root, "nightly", "web", runner=FakePlaywright(["pass"]))
    assert summary["verdict"] == "PASS" and summary["device"] == "browser"
    row = [json.loads(line) for line in (web_root / "ledger/executions.jsonl").read_text().splitlines()][-1]
    assert row["executed_by"] == "playwright" and row["suite"] == "nightly"


# --- the exec-web pane's guard (rule 63 as refined, rule 8) ----------------------------------------

def pane(root: Path, run: Path, tool: str, tool_input: dict):
    payload = {"tool_name": tool, "tool_input": tool_input, "cwd": str(root), "session_id": "w1"}
    return guards.pre_tool_use(payload, root, {"QA_ROLE": "exec-web", "QA_RUN_DIR": str(run)})


def denied(decision, text=""):
    return decision is not None and decision.kind == "deny" and text in decision.reason


def test_web_pane_writes_only_its_run_folder_and_keeps_expected_values(web_run, web_root):
    test = write_run_test(web_run, "L-0eb001")
    assert denied(pane(web_root, web_run, "Write", {"file_path": str(web_root / "automation/x.spec.ts"), "content": "x"}))
    assert denied(pane(web_root, web_run, "Write", {"file_path": str(web_root / "docs/x.md"), "content": "x"}),
                  "only in its run folder")
    edit = {"file_path": str(test), "old_string": "toHaveText('Free')", "new_string": "toHaveText('£0.00')"}
    assert denied(pane(web_root, web_run, "Edit", edit), "expected value")
    form = {"file_path": str(test), "old_string": "page.getByTestId('fee')).toHaveText('Free')",
            "new_string": "page.getByRole('cell', { name: 'Fee' })).toContainText('Free')"}
    assert not denied(pane(web_root, web_run, "Edit", form))
    assert denied(pane(web_root, web_run, "Edit", {"file_path": str(test), "old_string": "test(", "new_string": "test.fixme("}),
                  "never accepted")
    rewrite = {"file_path": str(test), "content": spec_text("L-0eb001", expected="FREE")}
    assert denied(pane(web_root, web_run, "Write", rewrite), "expected value")
    automation_lint.approve_assertions(web_run, "L-0eb001", "Tester")
    assert not denied(pane(web_root, web_run, "Write", rewrite))
    new = {"file_path": str(web_run / "automation/playwright/tests/new.spec.ts"), "content": spec_text("L-0eb002")}
    assert not denied(pane(web_root, web_run, "Write", new))  # a new file is the generator's first version


def test_web_pane_mcp_and_commands(web_run, web_root):
    write = "mcp__playwright-test__generator_write_test"
    name = str((web_run / "automation/playwright/tests/L-0eb001-fee.spec.ts").relative_to(web_root))
    assert denied(pane(web_root, web_run, write, {"fileName": name, "code": "test('x', () => {})"}), "qa-case")
    assert denied(pane(web_root, web_run, write, {"fileName": name, "code": spec_text("L-0eb001").replace("test(", "test.skip(")}),
                  "never uses fixme")
    assert denied(pane(web_root, web_run, write, {"fileName": "automation/playwright/tests/a.spec.ts", "code": spec_text("L-0eb001")}),
                  "nowhere else")
    assert not denied(pane(web_root, web_run, write, {"fileName": name, "code": spec_text("L-0eb001")}))
    for tool in ("browser_evaluate", "browser_storage_state", "browser_cookie_list", "browser_mouse_click_xy", "browser_route"):
        assert denied(pane(web_root, web_run, f"mcp__playwright-test__{tool}", {}), "not one of the generator's")
    assert not denied(pane(web_root, web_run, "mcp__playwright-test__browser_snapshot", {}))
    navigate = "mcp__playwright-test__browser_navigate"
    assert denied(pane(web_root, web_run, navigate, {"url": "https://www.example.com/"}), "rule 8")
    assert not denied(pane(web_root, web_run, navigate, {"url": "https://shop.example.test/cart"}))
    assert not denied(pane(web_root, web_run, navigate, {"url": "https://img.cdn.example.test/a.png"}))
    assert denied(pane(web_root, web_run, "Bash", {"command": f"python3 qa.py web promote {web_run} --case L-0eb001 --by x"}))
    assert denied(pane(web_root, web_run, "Bash", {"command": "npx playwright test"}), "python3 qa.py web test")
    assert denied(pane(web_root, web_run, "Bash", {"command": "agent-device snapshot"}), "no device")
    assert not denied(pane(web_root, web_run, "Bash", {"command": f"python3 qa.py web test {web_run} --case L-0eb001"}))


def test_figma_compare_writes_only_its_proposal(web_run, web_root):
    payload = lambda path: {"tool_name": "Write", "tool_input": {"file_path": str(path), "content": "{}"}, "cwd": str(web_root),
                            "agent_type": "figma-compare", "session_id": "f1"}
    assert denied(guards.pre_tool_use(payload(web_run / "design-review.md"), web_root, {}), "design-review-<n>.json")
    assert guards.pre_tool_use(payload(web_run / "proposals/design-review-1.json"), web_root, {}) is None
    command = {"tool_name": "Bash", "tool_input": {"command": f"python3 qa.py figma decide {web_run} --diff D-1 "
                                                               "--decision confirmed --by x"},
               "cwd": str(web_root), "agent_type": "verifier", "session_id": "v1"}
    assert denied(guards.pre_tool_use(command, web_root, {}))


def test_exec_web_pane_starts_with_the_playwright_mcp_server(web_run, web_root):
    from scripts import herdr_ctl
    args = herdr_ctl.claude_args("exec-web", "sonnet")
    assert args[args.index("--mcp-config") + 1] == "config/claude/mcp-playwright.json"
    assert "--mcp-config" not in herdr_ctl.claude_args("exec-android", "sonnet")
    env = herdr_ctl.web_env(web_run, web_root, "exec-web")
    assert f"QA_WEB_BASE_URL={BASE}" in env and not any("STORAGE_STATE" in e for e in env)
    assert herdr_ctl.web_env(web_run, web_root, "exec-ios") == []
    saved = json.loads((web_root / ".cache/web/exec-web-env.json").read_text())
    assert saved["QA_RUN_DIR"] == str(web_run.resolve()) and saved["QA_WEB_BASE_URL"] == BASE
    mcp = json.loads((REPO / "config/claude/mcp-playwright.json").read_text())["mcpServers"]["playwright-test"]
    assert mcp["args"][:1] == ["run-test-mcp-server"] and "automation/playwright/playwright.config.ts" in mcp["args"]


def test_change_list_names_the_run_tests(web_run, web_root):
    from scripts import maintenance
    write_run_test(web_run, "L-0eb001")
    write_run_test(web_run, "L-0eb002", spec_text("L-0eb002", extra="// qa-explore: run-only evidence\n"))
    found = {w["test"].rsplit("/", 1)[1]: w for w in maintenance.web_tests_of(web_run)}
    assert found["L-0eb001-fee.spec.ts"]["kind"] == "generate" and found["L-0eb002-fee.spec.ts"]["kind"] == "explore"


def test_doctor_checks_the_web_module(web_root):
    from scripts import doctor
    assert doctor.check_web(web_root, {})[0][0] == "FAIL"
    (web_root / "node_modules/.bin").mkdir(parents=True)
    (web_root / web.PLAYWRIGHT_BIN).write_text("")
    rows = doctor.check_web(web_root, {"web": {"base_urls": {"staging": BASE}}},
                            runner=lambda argv, **k: done(f"(playwright chromium v1255)\n  Install location:    {web_root}\n"))
    assert [r[0] for r in rows] == ["OK", "WARN", "OK"]


@pytest.mark.skipif(not (REPO / "node_modules/playwright/lib/agents").is_dir(), reason="Playwright is not installed here")
def test_the_skill_uses_tools_of_the_installed_playwright_agents():
    """Brief section 9: the agents' definitions change with Playwright; the skill qa-exec-web names only their tools."""
    import re
    known = set()
    for path in (REPO / "node_modules/playwright/lib/agents").glob("playwright-test-*.agent.md"):
        known |= set(re.findall(r"^\s*-\s*playwright-test/([a-z_]+)\s*$", path.read_text(), re.M))
    skill = (REPO / ".claude/skills/qa-exec-web/SKILL.md").read_text()
    named = set(re.findall(r"`((?:browser|generator|planner|test)_[a-z_]+)`", skill))
    allowed = named - {"browser_evaluate", "browser_run_code_unsafe"}  # named in the skill as refused
    read_only = {"browser_find"}  # searches the snapshot browser_snapshot returns (step 7 demo B)
    assert known and allowed and allowed <= known | read_only, allowed - known
    assert allowed <= guards.PLAYWRIGHT_ALLOWED, allowed - guards.PLAYWRIGHT_ALLOWED
    assert guards.PLAYWRIGHT_ALLOWED <= known | {"browser_navigate_back", "browser_close"} | read_only


# --- exploratory sessions on web (charter batches) ------------------------------------------------

def charter_plan(web_run, web_root):
    """The accepted plan of web_run with one charter (plans are accepted once; the fixture's plan is reopened)."""
    state.reopen_plan(web_run, "Tester", "add a charter")
    payload = web_plan()
    payload["charters"] = [{"id": "CH-1", "goal": "Explore the order summary with collection", "area": "checkout",
                            "time_box_minutes": 20, "hypotheses": [{"text": "Collection fee shows Free", "source": "QAT-7-AC1"},
                                                                   {"text": "The total excludes a collection fee", "source": "QAT-7-AC1"}]}]
    write_json(web_run / "proposals/plan-2.json", {"schema_version": 1, "kind": "plan", "role": "planner", "created_at": iso(),
                                                   "payload": payload, "summary": "plan with a charter"})
    state.merge_proposal(web_run, web_run / "proposals/plan-2.json", web_root)
    state.accept_plan(web_run, "Tester", web_root)


def test_charter_batch_order_and_merge(web_run, web_root):
    charter_plan(web_run, web_root)
    with pytest.raises(HarnessError, match="not a charter"):
        exec_queue.queue_charter(web_run, "CH-9", "web", web_root)
    with pytest.raises(HarnessError, match="not a platform of this run"):
        exec_queue.queue_charter(web_run, "CH-1", "android", web_root)
    batch = exec_queue.queue_charter(web_run, "CH-1", "web", web_root)
    with pytest.raises(HarnessError, match="already queued"):
        exec_queue.queue_charter(web_run, "CH-1", "web", web_root)
    assert batch["kind"] == "charter" and batch["cases"] == []
    assert any(b.get("charter") == "CH-1" for b in exec_queue.build_queue(web_run, web_root))  # a rebuild keeps it
    order = exec_queue.write_order(web_run, batch["id"], web_root)
    text = (web_run / f"orders/exec-web-b{batch['number']}.md").read_text()
    assert order["kind"] == "charter" and "CH-1: exploratory session" in text and "Collection fee shows Free" in text
    assert (web_run / "automation/playwright/tests/seed.spec.ts").is_file()
    test = write_run_test(web_run, "L-0eb001", spec_text("L-0eb001").replace("// qa-case: L-0eb001", "// qa-charter: CH-1"),
                          name="CH-1-fee.spec.ts")
    assert automation_lint.lint(web_root, [str(test)], runner=lambda argv, **k: done("[]"))["errors"][0]["rule"] == "web-tools"
    run_id = state.load(web_run, "run.json", web_root)["run_id"]
    finding = web.run_test(web_run, "CH-1", web_root, label="finding", runner=FakePlaywright(["assertion"]), test_name=test.name)
    assert finding["status"] == "FAIL" and finding["junit"].startswith(f"junit/CH-1-{run_id}-web-finding")
    assert not (web_run / "automation-runs.jsonl").exists()  # a finding's test is not an automation run
    with pytest.raises(HarnessError, match="not a test of CH-1"):
        web.run_test(web_run, "CH-1", web_root, runner=FakePlaywright(["pass"]), test_name="L-0eb001-other.spec.ts")
    result = {"schema_version": 1, "run_id": run_id, "batch": batch["number"], "executor": "exec-web", "platform": "web",
              "kind": "charter", "device": {"name": "chromium", "os_version": "macOS", "build": "staging"}, "cases": [],
              "returned": [], "carry_over": [], "usage": {},
              "charters": [{"id": "CH-1", "minutes": 18, "hypotheses": [
                  {"text": "Collection fee shows Free", "result": "refuted", "evidence": [finding["junit"]]},
                  {"text": "The total excludes a collection fee", "result": "not_checked", "note": "checkout needs an account"}],
                  "findings": [{"title": "Collection fee shows £0.00", "observed": "The summary reads £0.00",
                                "expected_source": "QAT-7-AC1", "severity": "medium", "test": test.name,
                                "evidence": [finding["junit"], *finding["screenshots"]]}]}]}
    write_json(web_run / f"results/exec-web-b{batch['number']}.json", result)
    merged = state.merge_result(web_run, web_run / f"results/exec-web-b{batch['number']}.json", web_root)
    assert merged["kind"] == "charter" and merged["findings"] == 1
    assert "Collection fee shows £0.00" in (web_run / "exploration.md").read_text()
    assert next(b for b in state.load(web_run, "run.json", web_root)["batches"] if b.get("charter"))["status"] == "done"
    from scripts import maintenance
    assert {w["test"].rsplit("/", 1)[1]: w["kind"] for w in maintenance.web_tests_of(web_run)}["CH-1-fee.spec.ts"] == "explore"


def test_charter_header_passes_the_generator_guard(web_run, web_root):
    name = str((web_run / "automation/playwright/tests/CH-1-x.spec.ts").relative_to(web_root))
    code = spec_text("L-0eb001").replace("// qa-case: L-0eb001", "// qa-charter: CH-1")
    assert not denied(pane(web_root, web_run, "mcp__playwright-test__generator_write_test", {"fileName": name, "code": code}))


# --- step 7 demo B: the web exploration run ---------------------------------------------------------

def charter_result(run_id: str, number: int, **session) -> dict:
    return {"schema_version": 1, "run_id": run_id, "batch": number, "executor": "exec-web", "platform": "web",
            "kind": "charter", "device": {"name": "chromium", "os_version": "macOS", "build": "staging"}, "cases": [],
            "returned": [], "carry_over": [], "usage": {},
            "charters": [dict({"id": "CH-1", "hypotheses": [{"text": "Collection fee shows Free", "result": "not_checked",
                                                              "note": "the store list hung"}], "findings": []}, **session)]}


def test_a_charter_session_lives_by_its_time_box(web_run, web_root):
    """Demo B: the charter batches got the run budget's 180 minutes and 30 tool calls; the second session's 15 minutes
    the tester granted were nowhere."""
    charter_plan(web_run, web_root)
    first = exec_queue.queue_charter(web_run, "CH-1", "web", web_root)
    order = exec_queue.write_order(web_run, first["id"], web_root)
    assert order["limits"]["minutes"] == 24.0 and order["limits"]["tool_calls"] == 30 + 4 * 20
    state.update_batch(web_run, first["id"], {"status": "done"}, web_root)
    with pytest.raises(HarnessError, match="1 to 240"):
        exec_queue.queue_charter(web_run, "CH-1", "web", web_root, minutes=500)
    second = exec_queue.queue_charter(web_run, "CH-1", "web", web_root, minutes=15)
    assert second["minutes"] == 15.0
    order = exec_queue.write_order(web_run, second["id"], web_root)
    assert order["limits"]["minutes"] == 18.0 and order["limits"]["tool_calls"] == 90
    assert "Time box: 15.0 minutes" in (web_run / f"orders/exec-web-b{second['number']}.md").read_text()
    set_profile(web_root, exec={"charter_tool_calls_per_minute": 6})
    assert exec_queue._limits(state.load(web_run, "run.json", web_root), json.loads((web_root / "config/project.json").read_text()),
                              second, [], charter_box=20)["tool_calls"] == 30 + 6 * 15


def test_a_charter_merge_proposes_knowledge_and_records_its_minutes(web_run, web_root):
    """Demo B: the session's web facts were refused by the schema (platform web), then lost by the charter merge; the
    exploration view said '? min'."""
    charter_plan(web_run, web_root)
    batch = exec_queue.queue_charter(web_run, "CH-1", "web", web_root)
    exec_queue.write_order(web_run, batch["id"], web_root)
    state.update_batch(web_run, batch["id"], {"status": "running", "started_at": iso()}, web_root)
    run_id = state.load(web_run, "run.json", web_root)["run_id"]
    result = charter_result(run_id, batch["number"])
    result["knowledge"] = [{"kind": "quirk", "platform": "web", "area": "checkout",
                            "text": "A cookie banner covers the page on the first visit; Allow all dismisses it"}]
    path = web_run / f"results/exec-web-b{batch['number']}.json"
    write_json(path, result)
    merged = state.merge_result(web_run, path, web_root)
    assert merged["knowledge_proposed"] == ["P-1"]
    from scripts import app_knowledge
    assert app_knowledge.pending(web_root, web_run)[0]["platform"] == "web"
    session = json.loads((web_run / "exploration/CH-1-web.json").read_text())
    assert isinstance(session["minutes"], float) and "? min" not in (web_run / "exploration.md").read_text()


def test_the_plan_view_shows_charters(web_run, web_root):
    plan = dict(web_plan(), run_id="r", status="proposed", cases=[], charters=[
        {"id": "CH-1", "goal": "Explore the order summary", "area": "checkout", "time_box_minutes": 25, "executor": "agent",
         "data": "guest", "hypotheses": [{"text": "Collection shows Free", "source": "QAT-7-AC1"}]}])
    view = run_folder.render_plan_view(plan, "QAT-7")
    assert "No cases yet" not in view and "No scripted cases" in view
    assert "### CH-1: checkout (25 min, agent)" in view and "1. Collection shows Free (source: QAT-7-AC1)" in view
    assert "No cases yet" in run_folder.render_plan_view(dict(plan, charters=[]), "QAT-7")


def test_the_report_shows_the_exploration_and_lists_its_evidence(web_run, web_root):
    """Demo B: the comment draft had no attachment because the report's manifest listed only case evidence."""
    charter_plan(web_run, web_root)
    batch = exec_queue.queue_charter(web_run, "CH-1", "web", web_root)
    exec_queue.write_order(web_run, batch["id"], web_root)
    run_id = state.load(web_run, "run.json", web_root)["run_id"]
    test = write_run_test(web_run, "L-0eb001", spec_text("L-0eb001").replace("// qa-case: L-0eb001", "// qa-charter: CH-1"),
                          name="CH-1-fee.spec.ts")
    shot = web.run_test(web_run, "CH-1", web_root, runner=FakePlaywright(["pass"]), test_name=test.name)
    result = charter_result(run_id, batch["number"], minutes=7, notes="store list hung")
    result["charters"][0]["hypotheses"] = [{"text": "Collection fee shows Free", "result": "refuted",
                                            "evidence": [shot["junit"], *shot["screenshots"], "artifacts/CH-1/web/x.zip"]}]
    (web_run / "artifacts/CH-1/web").mkdir(parents=True, exist_ok=True)
    (web_run / "artifacts/CH-1/web/x.zip").write_bytes(b"zip")
    path = web_run / f"results/exec-web-b{batch['number']}.json"
    write_json(path, result)
    state.merge_result(web_run, path, web_root)
    from scripts import handoff_gallery
    report = handoff_gallery.generate(web_run, web_root)
    page = (report / "results.html").read_text()
    assert 'id="exploration"' in page and "Collection fee shows Free" in page and "store list hung" in page
    manifest = json.loads((report / handoff_gallery.MANIFEST).read_text())
    listed = {a["localPath"]: a for a in manifest["attachments"]}
    assert shot["junit"] in listed and listed[shot["junit"]]["scenario"] == ["CH-1"]
    assert "artifacts/CH-1/web/x.zip" not in listed  # a format the report cannot show is left out for a session


def test_demo_b_guard_fixes(web_run, web_root):
    assert not denied(pane(web_root, web_run, "mcp__playwright-test__browser_find", {"text": "Pick up in store"}))
    assert denied(pane(web_root, web_run, "mcp__playwright-test__browser_take_screenshot", {}), "not one of the generator's")
    charter = write_run_test(web_run, "L-0eb001", spec_text("L-0eb001").replace("// qa-case: L-0eb001", "// qa-charter: CH-1"),
                             name="CH-1-fee.spec.ts")
    added = {"file_path": str(charter), "old_string": "    await page.goto('/cart');\n",
             "new_string": "    await page.goto('/cart');\n    await expect(page).toHaveURL(/cart/);\n"}
    assert not denied(pane(web_root, web_run, "Edit", added))  # a charter test may get stricter
    changed = {"file_path": str(charter), "old_string": "toHaveText('Free')", "new_string": "toHaveText('£2.00')"}
    assert denied(pane(web_root, web_run, "Edit", changed), "expected value")
    removed = {"file_path": str(charter), "old_string": "    await expect(page.getByTestId('fee')).toHaveText('Free');\n",
               "new_string": ""}
    assert denied(pane(web_root, web_run, "Edit", removed), "expected value")
    case = write_run_test(web_run, "L-0eb002")
    assert denied(pane(web_root, web_run, "Edit", dict(added, file_path=str(case))), "expected value")  # a case keeps its oracle


def test_web_release_removes_the_mcp_output_and_web_has_no_provenance(web_run, web_root):
    output = web_root / web.MCP_OUTPUT
    output.mkdir()
    (output / "page-1.yml").write_text("- heading 'Cart'")
    assert web.release(web_run, web_root) == {"released": True, "mcp_output_removed": 1}
    assert not output.exists()
    from scripts import devices, provenance
    with pytest.raises(HarnessError, match="no build provenance and no device"):
        provenance.resolve(web_run, "web", web_root)
    with pytest.raises(HarnessError, match="web session"):
        devices._require_known("web")


def test_demo_b_configuration_fixes():
    config = (REPO / "templates/playwright/playwright.config.ts").read_text()
    assert "actionTimeout: Number(env.QA_WEB_ACTION_TIMEOUT_MS || 15000)" in config and "navigationTimeout" in config
    project = json.loads((REPO / ".claude/settings.json").read_text())["env"]
    pane_env = json.loads((REPO / "config/claude/pane-settings.json").read_text())["env"]
    assert project.items() <= pane_env.items() and pane_env["CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT"] == "300000"
    for helper in ("scripts/web_session.mjs", "scripts/figma_export.mjs"):
        assert "context.pages().length === 0" in (REPO / helper).read_text(), helper
    assert ".playwright-mcp/" in (REPO / ".gitignore").read_text().splitlines()


def test_a_web_charter_session_writes_a_task_row_to_the_exploration_log(web_run, web_root):
    """Exploration P2: every charter session, also a web one in a task run, gets one row of ledger/exploration.jsonl."""
    charter_plan(web_run, web_root)
    batch = exec_queue.queue_charter(web_run, "CH-1", "web", web_root)
    exec_queue.write_order(web_run, batch["id"], web_root)
    run_id = state.load(web_run, "run.json", web_root)["run_id"]
    write_json(web_run / f"results/exec-web-b{batch['number']}.json", charter_result(run_id, batch["number"], minutes=12))
    state.merge_result(web_run, web_run / f"results/exec-web-b{batch['number']}.json", web_root)
    row = json.loads((web_root / "ledger/exploration.jsonl").read_text().splitlines()[-1])
    assert (row["trigger"], row["variant"], row["platform"], row["area"], row["minutes"]) == ("task", None, "web", "checkout", 12)
