"""0.5.9 (tester's decisions 2026-12-04, rubric calibration round 3): the published view of a case file, the
judge seeing that view, no Pass/Fail line and the checklist style warnings of gate 14."""
import json
import shutil
import subprocess

import pytest

from conftest import REPO
from scripts import claude_print, judge, testcase_files, validate_testcases
from scripts.common import HarnessError

CASE = {
    "id": "L-3f9a1c", "suite": "checkout", "title": "Cart: a valid discount code lowers the total", "priority": "P0",
    "labels": ["SHOP-12", "automation:none", "regression"], "group": "main", "type": "functional",
    "technique": "equivalence partitioning", "basis": "SHOP-12-AC1", "coverage_item": "valid code partition",
    "classification": "requirement", "platforms": ["ios", "android"], "executor": "agent", "assertion_scope": "ui+state",
    "state_check": "API executor: GET /cart/{id} returns one discount line", "automation": "none",
    "setup": "Signed in as buyer.alpha@example.com, cart with 3 x Mug open", "preconditions": "New checkout on",
    "data": "Code SAVE10", "steps": ["Tap the discount code field", "Type SAVE10", "Tap 'Apply'"],
    "expected": "The total shows 26.97 EUR with the line 'Discount SAVE10 -3.00 EUR'.",
}
CRITERIA = ["steps_logic", "single_goal", "observable_result", "explicit_data", "readability"]
OLD_PASS = "**Pass:** the expected result is observed exactly. **Fail:** anything else.\n"


def test_render_has_no_pass_line_and_parses_back():
    text = testcase_files.render(CASE)
    assert "**Pass:**" not in text and text.rstrip().endswith(CASE["expected"])
    parsed = testcase_files.parse(text, CASE["id"])
    for key in ("title", "technique", "state_check", "setup", "steps", "expected", "platforms"):
        assert parsed[key] == CASE[key], key
    # files written before 0.5.9 still parse: the old Pass line ends the expected result
    assert testcase_files.parse(text + "\n" + OLD_PASS, CASE["id"])["expected"] == CASE["expected"]


def test_public_text_keeps_the_five_fields_steps_and_expected():
    text = testcase_files.render(dict(CASE, assumption=True, automation="partial", automation_ref="flows/cart.yaml")) + "\n" + OLD_PASS
    public = testcase_files.public_text(text)
    for kept in ("<!-- suite -->", "# checkout", "priority: high", "tags: SHOP-12", "## Cart: a valid discount code",
                 "- **Automation:** partial", "- **Setup:** Signed in", "- **Preconditions:** New checkout on",
                 "- **Data:** Code SAVE10", "### Steps", "3. Tap 'Apply'", "### Expected result", CASE["expected"]):
        assert kept in public, kept
    for dropped in ("Group", "Type", "Technique", "Coverage item", "Classification", "Platforms", "Executor",
                    "Assertion scope", "State check", "Automation ref", "ASSUMPTION", "**Pass:**"):
        assert f"**{dropped}" not in public, dropped
    assert "- **Basis:** SHOP-12-AC1 (assumption, not confirmed yet)" in public
    assert "\n\n\n" not in public and public.endswith(CASE["expected"] + "\n")
    assert testcase_files.public_text(public) == public  # idempotent: published twice reads the same
    plain = testcase_files.public_text(testcase_files.render(CASE))
    assert "- **Basis:** SHOP-12-AC1\n" in plain  # no assumption note without the flag
    unknown = testcase_files.public_text("## T\n\n- **Owner note:** kept as written\n")
    assert "Owner note" in unknown  # a line the harness does not know stays


@pytest.fixture
def root(template):
    shutil.copytree(REPO / "evals/rubrics", template / "evals/rubrics", ignore=shutil.ignore_patterns("calibration*"))
    return template


def _runner(quote_for):
    calls = []

    def run(cmd, input=None, **kwargs):
        calls.append(input)
        out = {"scores": [{"criterion": c, "score": 4, "quote": quote_for(c)} for c in CRITERIA], "summary": "ok"}
        payload = {"is_error": False, "subtype": "success", "total_cost_usd": 0.01, "structured_output": out,
                   "modelUsage": {"claude-opus-5-5": {}}, "usage": {"input_tokens": 1, "output_tokens": 1}, "duration_ms": 1}
        return subprocess.CompletedProcess(cmd, 0, json.dumps(payload), "")
    run.calls = calls
    return run


def test_the_test_case_rubric_judges_the_published_view(root, monkeypatch):
    real = claude_print.run
    monkeypatch.setattr(claude_print, "run", lambda *a, **k: real(*a, **k) if "runner" in k else pytest.fail("real model"))
    spec = judge.load_rubric(root, "test-case")
    assert spec["view"] == "published-case" and judge.load_rubric(root, "bug-report")["view"] is None
    text = testcase_files.render(CASE)
    run = _runner(lambda c: "Signed in as buyer.alpha@example.com" if c != "single_goal" else "GET /cart/{id} returns one discount line")
    verdict = judge.judge(root, spec, text, runner=run)
    sent = run.calls[0]
    assert "**Technique:**" not in sent and "State check" not in sent and "- **Setup:** Signed in" in sent
    # a quote from a harness field is not in what the judge was shown, so it does not count
    assert set(verdict.scores) == set(CRITERIA) - {"single_goal"}
    assert any("single_goal: quote not found verbatim" in e for e in verdict.errors)
    assert judge.artifact_view({"view": None}, text) == text


def test_an_unknown_rubric_view_is_refused(root):
    (root / "evals/rubrics/odd.md").write_text('```json\n{"rubric": "odd", "view": "html", "criteria": [{"id": "a", "name": "A"}]}\n```\n')
    with pytest.raises(HarnessError, match="unknown view 'html'"):
        judge.load_rubric(root, "odd")


def test_style_warnings_follow_the_checklist_form():
    assert validate_testcases.style_warnings(CASE, "L-3f9a1c") == []
    noisy = dict(CASE, title="Sign-in keeps marketing_consent = false", setup="Guest (end of L-60e89c)",
                 preconditions="Fresh install (app-knowledge K-1). " + "Long. " * 40,
                 expected="After step 1 the card shows. After step 3 the sheet opens.", steps=[f"Tap {n}" for n in range(8)])
    text = " | ".join(validate_testcases.style_warnings(noisy, "L-x"))
    for expected in ("only the state after the last step", "setup refers to another case", "preconditions refers to another case",
                     "technical identifier or a value", "8 steps"):
        assert expected in text, expected
    long_case = dict(CASE, setup="Signed in. " * 20, expected="The total shows 26.97 EUR. " * 15)
    text = " | ".join(validate_testcases.style_warnings(long_case, "L-y"))
    assert "setup of 220 characters" in text and "expected result of" in text


def test_validate_file_reports_style_warnings_without_failing(tmp_path):
    folder = testcase_files.write_case(tmp_path, dict(CASE, setup="Cart open (end of L-aaaaaa)"))
    result = validate_testcases.validate_file(folder)
    assert result["passed"] and any("refers to another case" in w for w in result["warnings"])
