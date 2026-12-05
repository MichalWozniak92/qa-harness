"""Build step 6, gate 17: automation validators and the gate (scripts/automation_lint.py)."""
import json
import subprocess
from pathlib import Path

import pytest

from conftest import write_json
from scripts import automation_index, automation_lint as lint, state
from scripts.common import HarnessError


def done(stdout="", code=0, stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


GOOD = """# qa-case: L-aaaa05
# qa-automation: full
# qa-platforms: android, ios
# qa-mutation: status 500 GET https://api.example.com/v1/me/settings*
# qa-selector-gap: the switch rows have no id (lib/settings.dart:12@abc Tile)
appId: ${APP_ID}
name: Settings rows
tags:
  - regression
---
# Arrange
- runFlow: ../../subflows/open.yaml
# Act
- tapOn:
    id: "toggle_order_updates"
# Assert
- assertVisible: "Order updates"
"""
SUBFLOW = "appId: ${APP_ID}\n---\n- launchApp\n- tapOn:\n    id: nav_profile\n- extendedWaitUntil:\n    visible:\n      id: account\n    timeout: 9000\n"


def write(root: Path, rel: str, text: str) -> Path:
    path = root / "automation/maestro" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def rules_of(report):
    return sorted({f["rule"] for f in report["errors"]})


def test_a_clean_flow_passes_and_the_syntax_check_runs_maestro(deployed):
    write(deployed, "subflows/open.yaml", SUBFLOW)
    flow = write(deployed, "flows/settings/rows.yaml", GOOD)
    calls = []
    report = lint.lint(deployed, runner=lambda argv, **k: calls.append(argv) or done("OK"))
    assert report["ok"] and report["files"] == 2 and report["warnings"] == []
    assert ["maestro", "check-syntax", str(flow.resolve())] in calls
    broken = lint.lint(deployed, [str(flow)], runner=lambda argv, **k: done("Incorrect Command Format: tapOn at 3:9", 1))
    assert rules_of(broken) == ["syntax"] and "Incorrect Command Format" in broken["errors"][0]["message"]
    missing = lint.lint(deployed, [str(flow)], runner=lambda argv, **k: (_ for _ in ()).throw(FileNotFoundError()))
    assert missing["ok"] and missing["warnings"][0]["rule"] == "syntax"
    assert "0 errors" in lint.render(report)


def test_every_maestro_rule_is_reported(deployed):
    bad = """# qa-case: L-aaaa06
appId: ${APP_ID}
---
- launchApp
- tapOn: "Settings"
- assertVisible: ".*"
- assertTrue: ${true}
- assertWithAI:
    assertion: the screen looks right
- swipe:
    start: 50%, 80%
    end: 50%, 20%
- runFlow:
    when:
      visible: Banner
    file: ../../subflows/close.yaml
- evalScript: ${java.lang.Thread.sleep(3000)}
- inputText: qa.member@example.com
- inputText: "password: hunter2secret"
- tapOn:
    id: save
"""
    write(deployed, "flows/x/bad.yaml", bad)
    report = lint.lint(deployed, syntax=False)
    assert rules_of(report) == ["account-identifier", "ai-assertion", "always-true", "conditional", "coordinates",
                                "empty-assertion", "end-state", "fixed-pause", "secret", "suite", "text-selector"]
    assert {w["rule"] for w in report["warnings"]} == {"mutation-header", "aaa"}
    write(deployed, "flows/x/nocase.yaml", "appId: x\n---\n- launchApp\n- assertVisible:\n    id: home\n")
    assert "case-header" in rules_of(lint.lint(deployed, ["automation/maestro/flows/x/nocase.yaml"], syntax=False))


def test_end_state_follows_run_flow_and_partial_flows_need_no_suite(deployed):
    write(deployed, "subflows/open.yaml", SUBFLOW)
    prefix = ("# qa-case: L-aaaa07\n# qa-automation: partial\n# qa-continuation-step: 2\n# qa-continuation: Account\n"
              "appId: ${APP_ID}\n---\n- runFlow:\n    file: ../../subflows/open.yaml\n")
    write(deployed, "flows/x/prefix.yaml", prefix)
    report = lint.lint(deployed, ["automation/maestro/flows/x/prefix.yaml"], syntax=False)
    assert report["ok"], report["errors"]
    write(deployed, "flows/x/loop.yaml", "# qa-case: L-aaaa08\n# qa-automation: partial\n# qa-continuation-step: 2\n"
                                         "# qa-continuation: x\nappId: x\n---\n- runFlow: loop.yaml\n")
    assert "end-state" in rules_of(lint.lint(deployed, ["automation/maestro/flows/x/loop.yaml"], syntax=False))
    assert lint.ends_with_check(deployed / "nothing.yaml") is False


def test_python_api_tests_use_ruff_and_own_checks(deployed, monkeypatch):
    test = deployed / "automation/api/test_orders.py"
    test.parent.mkdir(parents=True)
    test.write_text("import time\n\ndef test_ok():\n    assert True\n\ndef test_none():\n    time.sleep(2)\n\n"
                    "def test_raises(client):\n    with pytest.raises(KeyError):\n        client.get()\n"
                    "TOKEN = 'abcdef1234567890'\n")
    monkeypatch.setattr(lint, "_ruff", lambda: "/venv/bin/ruff")
    answer = json.dumps([{"code": "F821", "message": "Undefined name `pytest`", "location": {"row": 10}}])
    report = lint.lint(deployed, runner=lambda argv, **k: done(answer, 1))
    assert rules_of(report) == ["always-true", "fixed-pause", "no-assertion", "ruff:F821", "secret"]
    monkeypatch.setattr(lint, "_ruff", lambda: None)
    assert "ruff" in rules_of(lint.lint(deployed, ["automation/api/test_orders.py"]))
    test.write_text("def test_(:\n")
    assert "syntax" in rules_of(lint.lint(deployed, ["automation/api/test_orders.py"]))
    spec = deployed / "automation/playwright/a.spec.ts"
    spec.parent.mkdir(parents=True)
    spec.write_text("test('x', () => {})\n")
    report = lint.lint(deployed, ["automation/playwright/a.spec.ts"])  # a copy without node_modules (build step 7)
    assert {"web-tools", "case-header", "fixtures", "no-assertion"} <= {f["rule"] for f in report["errors"]}
    assert lint.lint(deployed, ["automation/nope.yaml"])["errors"][0]["rule"] == "missing"


def _gate_setup(exec_run, deployed, mutation="# qa-mutation: status 500 GET https://api.example.com/v1/me/settings*\n"):
    write(deployed, "subflows/open.yaml", SUBFLOW)
    write(deployed, "flows/settings/rows.yaml", GOOD.replace("# qa-mutation: status 500 GET https://api.example.com/v1/me/settings*\n",
                                                             mutation))
    entry = automation_index.build(deployed)["entries"]["L-aaaa05"]
    (exec_run / "automation-validation").mkdir(exist_ok=True)
    (exec_run / "automation-probes").mkdir(exist_ok=True)
    for platform in ("android", "ios"):
        write_json(exec_run / "automation-validation" / f"L-aaaa05-{platform}.json",
                   {"consecutive_green": 3, "flow_sha": entry["sha256"]})
        write_json(exec_run / "automation-probes" / f"L-aaaa05-{platform}.json",
                   {"verdict": "killed_in_assertion", "flow_sha": entry["sha256"], "detail": "assertConditionCommand"})
    (exec_run / "automation-review.md").write_text("# Automation review 1\nCases: L-aaaa05\n- no findings\nVerdict: approve\n")
    return entry


def test_gate_17_passes_only_with_every_check(exec_run, deployed):
    _gate_setup(exec_run, deployed)
    ok = lambda argv, **k: done("OK")
    result = lint.gate(exec_run, "L-aaaa05", deployed, runner=ok, guard_diff="")
    assert result["passed"], result["checks"]
    assert json.loads((exec_run / "automation-gate-L-aaaa05.json").read_text())["passed"] is True
    assert "PASS" in lint.render_gate(result)
    (exec_run / "automation-probes/L-aaaa05-ios.json").write_text(json.dumps({"verdict": "survived", "detail": "passed"}))
    (exec_run / "automation-review.md").write_text("Cases: L-aaaa05\nVerdict: changes\n")
    failed = lint.gate(exec_run, "L-aaaa05", deployed, runner=ok, guard_diff="")
    assert not failed["passed"]
    assert {c["check"] for c in failed["checks"] if not c["ok"]} == {"mutation probe (ios)", "reviewer verdict"}
    with pytest.raises(HarnessError, match="no automation"):
        lint.gate(exec_run, "L-ffff99", deployed, runner=ok, guard_diff="")


def test_gate_17_mutation_none_assertion_guard_and_fixed_defect(exec_run, deployed):
    _gate_setup(exec_run, deployed, "# qa-mutation-none: the labels are static texts of the app bundle\n"
                                    "# qa-fixed-defect: QAT-9 fix=abc1234\n")
    diff = ("--- a/automation/maestro/flows/settings/rows.yaml\n+++ b/automation/maestro/flows/settings/rows.yaml\n"
            "@@ -1 +1 @@\n-- assertVisible: \"Old\"\n+- assertVisible: \"Order updates\"\n")
    result = lint.gate(exec_run, "L-aaaa05", deployed, runner=lambda argv, **k: done(), guard_diff=diff)
    failing = {c["check"] for c in result["checks"] if not c["ok"]}
    assert failing == {"assertion guard", "fixed defect fails before and passes after the fix (rule 57)"}
    assert lint.approve_assertions(exec_run, "L-aaaa05", "Tester")["by"] == "Tester"
    write_json(exec_run / "fixed-defect-L-aaaa05.json", {"verdict": "proven", "detail": "FAIL before, PASS after"})
    assert lint.gate(exec_run, "L-aaaa05", deployed, runner=lambda argv, **k: done(), guard_diff=diff)["passed"]
    assert lint.review_verdict(exec_run, "L-bbbb99") == (None, "no automation review names this case")
    assert state.load(exec_run, "run.json", deployed)["run_id"] == exec_run.name


def test_the_post_write_hook_lints_a_flow_at_once_and_checks_automation_results(deployed, exec_run, monkeypatch):
    from scripts import validate_written
    bad = write(deployed, "flows/x/broken.yaml", "# qa-case: L-aaaa09\nappId: x\n---\n- tapOn: \"Save\"\n")
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        code = lint.main([argv[-1]], root=deployed, runner=lambda a, **k: done("Incorrect Command Format", 1))
        return subprocess.CompletedProcess(argv, code, "ERROR syntax" if code else "", "")
    monkeypatch.setattr(validate_written.subprocess, "run", fake_run)
    problems = validate_written.validate(bad, deployed)
    assert problems == ["ERROR syntax"] and calls[0][1].endswith("scripts/automation_lint.py")
    monkeypatch.undo()
    result = exec_run / "results/exec-auto-android-b3.json"
    write_json(result, {"schema_version": 1, "run_id": exec_run.name, "batch": "android-b3", "executor": "exec-auto",
                        "platform": "android", "cases": [{"id": "L-aaaa03", "status": "implemented"}], "carry_over": []})
    assert validate_written.validate(result, deployed) == []
    write_json(result, {"schema_version": 1, "executor": "exec-auto"})
    assert any("missing required property" in p for p in validate_written.validate(result, deployed))
    run_test = exec_run / "automation/api/test_state.py"
    run_test.parent.mkdir(parents=True, exist_ok=True)
    run_test.write_text("def test_setup():\n    pass\n")
    assert validate_written.validate(run_test, deployed) == []  # run-folder API tests are not linted by the hook
    good = write(deployed, "subflows/fine.yaml", "appId: x\n---\n- assertVisible:\n    id: home\n")
    assert lint.main([str(good)], root=deployed, runner=lambda a, **k: done("OK")) == 0
