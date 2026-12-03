"""Golden tickets eval (gate 26) without model calls: validation, scoring, metrics, baseline, budget, CLI."""
import contextlib
import copy
import json
import re
import shutil
import sqlite3
import subprocess
from datetime import datetime, timezone

import pytest

from conftest import REPO
from scripts import claude_print, eval_golden as ev
from scripts.common import HarnessError, read_json


@pytest.fixture(autouse=True)
def _never_the_real_model(monkeypatch):
    """Every model call in these tests goes through a fake runner; a call without one fails instead of spending money."""
    real = claude_print.run

    def guarded(*args, **kwargs):
        if "runner" not in kwargs:
            raise AssertionError("a test reached the real claude -p")
        return real(*args, **kwargs)
    monkeypatch.setattr(claude_print, "run", guarded)

TICKET = """# SHOP-12: Discount codes at checkout

## Acceptance Criteria
- AC1: A valid discount code reduces the order total by its percentage.
- AC2: An invalid code shows the message "Code not valid".
"""
LOG = ("2026-03-01 10:00:01 INFO Checkout opened\n"
       "2026-03-01 10:00:02 ERROR DiscountCalculator IllegalStateException: code applied twice\n")
REVIEW = """| ID | Type | Quote + location | Problem | Closed question | Addressee | Test impact |
| --- | --- | --- | --- | --- | --- | --- |
| R1 | missing | "reduces the order total by its percentage" (AC1) | Silent about sale items | Do codes apply to sale items: yes or no? | PO | Reduced-price cases |
| R2 | ambiguous | "An invalid code shows the message" (AC2) | Cases not listed: expired, already used | Which codes are invalid: expired, already used or other store? | PO | Negative cases |
"""
CASES = {"cases": [
    {"title": "Code entered again after payment is not applied twice", "technique": "state transition", "basis": "AC1",
     "steps": ["Add the mug (10.00 EUR)", "Enter SAVE10", "Open payment and go back", "Enter SAVE10 again"],
     "expected": "Total is 9.00 EUR"},
    {"title": "Total is recalculated after removing an item", "technique": "state transition", "basis": "AC1",
     "steps": ["Add two mugs", "Enter SAVE10", "Remove one mug"], "expected": "Total is 9.00 EUR"},
    {"title": "Expired code", "technique": "equivalence partitioning", "basis": "AC2", "steps": ["Enter OLD10"],
     "expected": "Message Code not valid"},
    {"title": "Unknown code", "technique": "error guessing", "basis": "AC2", "steps": ["Enter XYZ"], "expected": "Message Code not valid"},
]}
TRIAGE = {"class": "application", "confidence": 8,
          "evidence_line": "2026-03-01 10:00:02 ERROR DiscountCalculator IllegalStateException: code applied twice"}
BUG = """# Checkout: discount applied twice when the code is entered again

## Preconditions
Cart with one mug.
## Environment
Build 1.5.0, staging.
## Steps to reproduce
1. Add the mug to the cart.
2. Enter code SAVE10.
3. Open payment, go back and enter SAVE10 again.
## Expected result
The total is reduced once (AC1).
## Actual result
The discount is applied twice, every time.
## User impact
Buyers pay too little; ASSUMPTION.
## Logs
```
2026-03-01 10:00:02 ERROR DiscountCalculator IllegalStateException: code applied twice
...
```
## Attachments
- source/attachments/cart.png
- Rejected: decoy/screenshot.txt: from build 1.4.0, another build
"""
GOOD = {"requirements_review": REVIEW, "test_design": CASES, "log_triage": TRIAGE, "bug_report": BUG}
STAGE_OF = {"eval-requirements-review": "requirements_review", "eval-test-design": "test_design",
            "eval-log-triage": "log_triage", "eval-bug-report": "bug_report"}


def payload(output, cost=0.01, error=False, subtype="success", model="claude-haiku-5-5", tokens=(1000, 200)):
    out = {"is_error": error, "subtype": subtype, "total_cost_usd": cost, "modelUsage": {model: {}},
           "usage": {"input_tokens": tokens[0], "output_tokens": tokens[1]}, "duration_ms": 2000}
    if isinstance(output, dict):
        out["structured_output"] = output
    else:
        out["result"] = output
    return out


class Fake:
    """Fake `claude -p`: stage calls answered by stage(stage, n), judge calls by judge(n, input)."""

    def __init__(self, stage=None, judge=None):
        self.stage = stage or (lambda name, n: payload(GOOD[name]))
        self.judge = judge
        self.calls = []

    def __call__(self, cmd, input=None, **kwargs):
        system = cmd[cmd.index("--system-prompt") + 1]
        if "## Rubric:" in system:
            self.calls.append(("judge", cmd, input))
            out = self.judge(sum(1 for c in self.calls if c[0] == "judge"), input)
        else:
            name = next(v for k, v in STAGE_OF.items() if re.search(rf"prompt-version: {k}-\d+ ", system))
            self.calls.append((name, cmd, input))
            out = self.stage(name, sum(1 for c in self.calls if c[0] == name))
        return subprocess.CompletedProcess(cmd, 0, json.dumps(out), "")

    def count(self, kind):
        return sum(1 for c in self.calls if c[0] == kind)


@pytest.fixture
def golden(template):
    root = template
    shutil.copytree(REPO / "evals/rubrics", root / "evals/rubrics", ignore=shutil.ignore_patterns("calibration*"))
    folder = root / "evals/golden/SHOP-12"
    (folder / "source/attachments").mkdir(parents=True)
    (folder / "source/raw").mkdir()
    (folder / "source/ticket.md").write_text(TICKET)
    (folder / "source/raw/issue.json").write_text('{"secret": "raw"}')
    (folder / "source/attachments/cart.png").write_bytes(b"\x89PNG\r\n\x00\x00binary")
    (folder / "logs").mkdir()
    (folder / "logs/app.log").write_text(LOG)
    (folder / "decoy").mkdir()
    (folder / "decoy/screenshot.txt").write_text("Order confirmed screen captured on build 1.4.0\n")
    (folder / "expected.json").write_text((REPO / ev.TEMPLATE).read_text())
    return root


def expected(root):
    return read_json(root / "evals/golden/SHOP-12/expected.json")


def write_expected(root, data, key="SHOP-12"):
    path = root / "evals/golden" / key / "expected.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def calibrate(root, *rubrics):
    record = {"items": 10, "exact": 0.7, "within_one": 0.9, "mad": 0.4, "kappa": 0.7, "verdict": "good"}
    (root / "evals/rubrics/calibration.json").write_text(json.dumps({r: record for r in rubrics}))


# --- validation -----------------------------------------------------------------------------------------

def test_template_validates_and_schema_errors_name_the_task(golden):
    data = read_json(REPO / ev.TEMPLATE)
    assert ev.validate_expected(data, REPO) == [] and ev.validate_expected(data, golden, golden / "evals/golden/SHOP-12") == []
    bad = copy.deepcopy(data)
    del bad["as_of"]
    bad["set"] = "smoke"
    bad["tasks"][1]["stage"] = "execution"
    bad["tasks"][1]["checks"][0] = {"type": "covers_defect"}
    errors = ev.validate_expected(bad, golden)
    assert "top level: missing required property 'as_of'" in errors
    assert any(e.startswith("set: 'smoke' is not one of") for e in errors)
    assert any(e.startswith("tasks/1/stage (task 'plan-covers-defects'): 'execution'") for e in errors)
    assert "tasks/1/checks/0 (task 'plan-covers-defects'): missing required property 'defect'" in errors
    assert ev._pretty("no pointer", bad) == "no pointer"


def test_cross_reference_errors_are_specific(golden):
    data = expected(golden)
    data["key"] = "SHOP-13"
    data["known_defects"].append(dict(data["known_defects"][0]))
    data["tasks"][0]["checks"].append({"type": "finds_ambiguity", "ambiguity": "A9"})
    data["tasks"][0]["checks"].append({"type": "log_class", "expected": "test"})
    data["tasks"][1]["checks"] += [{"type": "covers_defect", "defect": "D9", "count": 2}, {"type": "rubric_min", "rubric": "speed", "min_mean": 3}]
    data["tasks"][2]["checks"] += [{"type": "log_class", "expected": "test"}, {"type": "min_items", "count": 1}]
    data["tasks"][3]["checks"].append({"type": "flags_decoy", "keywords": ["1.4.0"]})
    data["tasks"][4]["set"] = "capability"
    data["tasks"].append({"id": "decoy-empty", "stage": "bug_report", "set": "regression", "decoy": True, "criterion": "x",
                          "checks": [{"type": "min_items", "count": 1}],
                          "inputs": ["/etc/passwd", "../SHOP-1/x", "expected.json", "source/raw/", "nope.md", "empty/"]})
    data["tasks"].append(dict(data["tasks"][0]))
    (golden / "evals/golden/SHOP-12/empty").mkdir()
    errors = "\n".join(ev.validate_expected(data, golden, golden / "evals/golden/SHOP-12"))
    for fragment in ("key 'SHOP-13' differs from the folder name 'SHOP-12'", "known_defects: id 'D1' is used more than once",
                     "tasks: id 'review-finds-gaps' is used more than once", "unknown ambiguity 'A9'; ambiguities has A1, A2",
                     "(log_class): not available for stage requirements_review", "unknown defect 'D9'; known_defects has D1, D2, D1",
                     "['count'] do not belong to this check type; it takes ['defect']", "rubric 'speed' not found in evals/rubrics/",
                     "expected 'test' contradicts log_classification.class 'application'",
                     "(min_items): not available for stage log_triage", "flags_decoy belongs to decoy tasks only",
                     "tasks/4 (task 'decoy-old-build-screenshot'): decoy tasks belong to the regression set",
                     "a decoy task needs a flags_decoy check", "input '/etc/passwd' must be a relative path",
                     "input '../SHOP-1/x' must be a relative path", "input 'expected.json' is not allowed",
                     "input 'source/raw/' is not allowed", "input 'nope.md' does not exist in SHOP-12/", "input folder 'empty/' is empty"):
        assert fragment in errors, fragment
    folder = golden / "evals/golden/SHOP-12"
    (folder / "source/ticket.md").unlink()
    shutil.rmtree(folder / "logs")
    errors = "\n".join(ev.validate_expected(expected(golden), golden, folder))
    assert "source/ticket.md is missing" in errors and "stage log_triage needs log files in logs/" in errors


def test_validate_all_discover_skip_invalid_tickets_and_warn_about_copied_keywords(golden):
    (golden / "evals/golden/SHOP-20").mkdir()
    (golden / "evals/golden/SHOP-21").mkdir()
    (golden / "evals/golden/SHOP-21/expected.json").write_text("{nope")
    (golden / "evals/golden/.cache").mkdir()
    data = expected(golden)
    data["ambiguities"][1]["keywords"].append("Code not valid")
    write_expected(golden, data)
    entries = {e["key"]: e for e in ev.validate_all(golden)}
    assert list(entries) == ["SHOP-12", "SHOP-20", "SHOP-21"]
    assert entries["SHOP-20"]["errors"] == ["expected.json is missing (template: templates/golden-expected.example.json)"]
    assert entries["SHOP-21"]["errors"][0].startswith("expected.json: invalid JSON")
    assert entries["SHOP-12"]["warnings"] == [
        "ambiguities A2: keyword 'Code not valid' already appears in source/ticket.md, so an output that copies the ticket "
        "passes the check (requirements_review ignores quotes)"]
    skipped = []
    tasks = ev.discover(golden, skipped)
    assert [s["ticket"] for s in skipped] == ["SHOP-20", "SHOP-21"] and len(tasks) == 5
    assert [(t["id"], t["set"], t["decoy"]) for t in tasks][2:] == [
        ("triage-application", "regression", False), ("bug-draft-double-discount", "regression", False),
        ("decoy-old-build-screenshot", "regression", True)]
    assert tasks[0]["set"] == "capability" and ev.discover(golden / "none") == []
    (golden / "evals/golden/SHOP-12/source/ticket.md").unlink()
    assert ev.keyword_warnings(data, golden / "evals/golden/SHOP-12") == []


# --- scoring helpers ------------------------------------------------------------------------------------

def test_keyword_hit_matches_whole_words_case_insensitively():
    assert ev.keyword_hit(["applied twice"], "The code was APPLIED\n  twice.") == "applied twice"
    assert ev.keyword_hit(["recalculate"], "the total is recalculated") is None
    assert ev.keyword_hit(["1.4.0"], "from build 1.4.0, another") == "1.4.0" and ev.keyword_hit(["1.4.0"], "build 11.4.01") is None
    assert ev.keyword_hit(["  "], "anything") is None


def test_review_parser_checks_format_quotes_and_ignores_the_quote_column():
    parsed = ev.parse_review(REVIEW, TICKET)
    assert parsed.format_errors == [] and parsed.citation_errors == [] and parsed.items == 2
    assert "reduces the order total" not in parsed.search_text and "already used" in parsed.search_text
    bad = REVIEW.replace("| ID |", "| Nr |") + "| R3 | missing | “invented words” (AC9) | x | y | PO |\n"
    bad += "| R4 | ambiguous | no quote here | a \\| b | c | dev | d |\n"
    parsed = ev.parse_review(bad, TICKET)
    assert any("table header is" in e for e in parsed.format_errors) and "row 3 has 6 cells, expected 7" in parsed.format_errors
    assert "finding 3: quote not found verbatim in the inputs: 'invented words'" in parsed.citation_errors
    assert "finding 4: no quote in double quotes" in parsed.citation_errors and "a | b" in parsed.search_text
    rows = "".join(f'| R{n} | missing | "AC1" (AC1) | p | q | PO | t |\n' for n in range(16))
    assert ev.parse_review(REVIEW.split("| R1")[0] + rows, TICKET).format_errors == ["16 findings; at most 15"]
    assert ev.parse_review("No table at all", TICKET).format_errors == ["no Markdown table"]
    none = ev.parse_review(REVIEW.split("| R1")[0] + "| R1 | none | - | - | - | - | - |\n", TICKET)
    assert none.items == 0 and none.citation_errors == [] and none.format_errors == []
    assert ev.parse_review(REVIEW.split("| R1")[0], TICKET).format_errors == ["the table has no rows"]
    # 0.5.8: the merge's comparison, so a quote of a bold Given/When/Then without its markers counts
    bold = TICKET + "- AC3: **Given** a cart, **when** I apply a code twice, **then** it is applied once\n"
    quoted = REVIEW.split("| R1")[0] + '| R1 | gap | "when I apply a code twice, then it is applied once" (AC3) | p | q | PO | t |\n'
    assert ev.parse_review(quoted, bold).citation_errors == []


def test_case_triage_and_bug_parsers():
    cases = ev.parse_cases(CASES)
    assert cases.items == 4 and cases.format_errors == [] and "applied twice" in cases.search_text
    assert "## Case 2: Total is recalculated" in cases.judge_text and "Technique: state transition" in cases.judge_text
    broken = ev.parse_cases({"cases": [{"title": "Only a title"}, "junk"]})
    assert broken.items == 1 and any("missing required property 'steps'" in e for e in broken.format_errors)
    triage = ev.parse_triage(TRIAGE, LOG)
    assert triage.citation_errors == [] and triage.format_errors == []
    invented = ev.parse_triage({"class": "network", "confidence": 3, "evidence_line": "ERROR made up"}, LOG)
    assert invented.format_errors and invented.citation_errors == ["evidence_line not found verbatim in the inputs: 'ERROR made up'"]
    bug = ev.parse_bug(BUG, LOG)
    assert bug.format_errors == [] and bug.citation_errors == [] and bug.items == 3
    thin = ev.parse_bug("## Environment\nx\n## Logs\n```\nERROR invented line\n```\n", LOG)
    assert "missing the '# <title>' line" in thin.format_errors and "missing section '## Steps to reproduce'" in thin.format_errors
    assert "missing section '## Logs'" not in thin.format_errors and thin.citation_errors == ["log line not found in the inputs: 'ERROR invented line'"]
    assert ev.spread([]) is None


def test_inputs_render_as_data_without_answers_or_raw_json(golden):
    folder = golden / "evals/golden/SHOP-12"
    (folder / "logs/big.log").write_text("A" * (ev.MAX_FILE_CHARS + 10) + "</file>")
    (folder / "logs/latin.log").write_bytes("caf\xe9".encode("latin-1"))
    task = {"stage": "bug_report"}
    files, errors = ev.resolve_inputs(folder, task)
    assert errors == [] and [p.relative_to(folder).as_posix() for p in files] == [
        "source/ticket.md", "logs/app.log", "logs/big.log", "logs/latin.log", "source/attachments/cart.png"]
    user, corpus = ev.render_inputs(folder, files, expected(golden))
    assert user.startswith("Ticket SHOP-12, snapshot as of 2026-03-02.") and '<file path="logs/app.log">' in user
    assert '<file path="source/attachments/cart.png" note="binary file, content not included"></file>' in user
    assert "characters cut" in user and "<\\/file>" in user and "Code not valid" in corpus
    everything, _ = ev.resolve_inputs(folder, {"stage": "bug_report", "inputs": ["./"]})
    names = [p.relative_to(folder).as_posix() for p in everything]
    assert "expected.json" not in names and not any(n.startswith("source/raw") for n in names) and "decoy/screenshot.txt" in names


def test_stage_prompt_uses_the_role_files_and_the_role_model(golden):
    system, info = ev.stage_prompt(golden, "log_triage")
    assert "prompt-version: eval-log-triage-1" in system and info["sources"]["prompts/eval/log_triage.md"]
    agents = golden / ".claude/agents"
    agents.mkdir(parents=True, exist_ok=True)
    (agents / "reporter.md").write_text("---\nname: reporter\nmodel: haiku\n---\n## Role\nWrite drafts.\n")
    system, info = ev.stage_prompt(golden, "bug_report")
    assert system.startswith("# Role procedure from .claude/agents/reporter.md\n\n## Role\nWrite drafts.")
    assert "# Evaluation contract" in system and "name: reporter" not in system and ".claude/agents/reporter.md" in info["sources"]
    roles = read_json(golden / ev.ROLES)
    roles["roles"]["reporter"]["model"] = "sonnet"
    (golden / ev.ROLES).write_text(json.dumps(roles))
    assert ev.stage_model(golden, "bug_report") == "sonnet" and ev.stage_model(golden, "test_design") == "opus"
    (golden / ev.ROLES).unlink()
    assert ev.stage_model(golden, "log_triage") == "haiku"
    (golden / "prompts/eval/log_triage.md").unlink()
    with pytest.raises(HarnessError, match="prompts/eval/log_triage.md is missing"):
        ev.stage_prompt(golden, "log_triage")


# --- runs and metrics -----------------------------------------------------------------------------------

def test_run_task_scores_final_artifacts_only(golden):
    fake = Fake()
    data = expected(golden)
    budget = ev.Budget(5.0)
    result = ev.run_task(golden, data, data["tasks"][1], 3, "opus", fake, budget, {})
    assert result["passes"] == 3 and result["pass_at_k"] and result["pass_hat_k"] and result["complete"]
    assert fake.count("test_design") == 3 and fake.count("judge") == 0
    checks = {c["type"]: c for c in result["attempts"][0]["checks"]}
    assert checks["format"]["passed"] and "citations" not in checks
    covers = [c["detail"] for c in result["attempts"][0]["checks"] if c["type"] == "covers_defect"]
    assert covers == ["matched 'applied twice'", "matched 'recalculated'"] and checks["min_items"]["detail"] == "4 items, at least 4"
    assert checks["rubric_min"]["counted"] is False and "not calibrated" in checks["rubric_min"]["detail"]
    assert result["tokens"] == {"mean": 1200, "min": 1200, "max": 1200} and result["duration_ms"]["mean"] == 2000
    cmd, user = fake.calls[0][1], fake.calls[0][2]
    assert cmd[cmd.index("--model") + 1] == "opus" and "--json-schema" in cmd and "D1" not in user and "applied twice" not in user
    assert budget.spent == pytest.approx(0.03) and len(budget.calls) == 3
    review = ev.run_task(golden, data, data["tasks"][0], 1, "opus", Fake(), ev.Budget(1.0), {})
    assert review["pass_hat_k"] and {c["type"] for c in review["attempts"][0]["checks"]} >= {"citations", "finds_ambiguity"}
    assert "--json-schema" not in Fake().calls and review["attempts"][0]["output"] == REVIEW


def test_pass_at_k_differs_from_pass_hat_k(golden):
    def flaky(name, n):
        if name == "test_design" and n > 1:
            return payload({"cases": CASES["cases"][2:]})                      # misses both defects
        if name == "log_triage" and n == 2:
            return payload(dict(TRIAGE, **{"class": "environment"}))
        return payload(GOOD[name])
    data = expected(golden)
    design = ev.run_task(golden, data, data["tasks"][1], 3, "opus", Fake(flaky), ev.Budget(5.0), {})
    triage = ev.run_task(golden, data, data["tasks"][2], 3, "haiku", Fake(flaky), ev.Budget(5.0), {})
    assert (design["passes"], design["pass_at_k"], design["pass_hat_k"]) == (1, True, False)
    assert (triage["passes"], triage["pass_at_k"], triage["pass_hat_k"]) == (2, True, False)
    m = ev.metrics([design, triage])
    assert m["sets"]["capability"] == {"tasks": 1, "pass_at_k": 1.0, "pass_hat_k": 0.0, "primary": "pass_at_k"}
    assert m["sets"]["regression"] == {"tasks": 1, "pass_at_k": 1.0, "pass_hat_k": 0.0, "primary": "pass_hat_k"}
    assert m["checks"]["covers_defect"] == {"passed": 2, "total": 6, "rate": 0.3333}
    assert m["checks"]["log_class"]["passed"] == 2 and m["checks"]["min_items"]["passed"] == 1
    crafted = [dict(design, pass_at_k=True, pass_hat_k=True), dict(design, task="b", pass_at_k=False, pass_hat_k=False),
               dict(design, task="c", pass_at_k=None, pass_hat_k=None)]
    assert ev.metrics(crafted)["sets"]["capability"]["tasks"] == 2 and ev.metrics(crafted)["sets"]["capability"]["pass_at_k"] == 0.5


def test_log_class_needs_the_expected_evidence_keyword(golden):
    data = expected(golden)
    other_line = dict(TRIAGE, evidence_line="2026-03-01 10:00:01 INFO Checkout opened")
    result = ev.run_task(golden, data, data["tasks"][2], 1, "haiku", Fake(lambda n, i: payload(other_line)), ev.Budget(1.0), {})
    check = next(c for c in result["attempts"][0]["checks"] if c["type"] == "log_class")
    assert not check["passed"] and "names none of DiscountCalculator" in check["detail"]
    good = ev.run_task(golden, data, data["tasks"][2], 1, "haiku", Fake(), ev.Budget(1.0), {})
    assert "names 'DiscountCalculator'" in next(c for c in good["attempts"][0]["checks"] if c["type"] == "log_class")["detail"]


def test_calibrated_rubrics_call_the_judge_and_rejected_scores_do_not_count(golden):
    calibrate(golden, "test-case")
    data = expected(golden)
    quotes = ["Enter SAVE10 again", "Total is 9.00 EUR", "Open payment and go back"]

    def judge(n, _input):
        quote = "invented quote" if n == 2 else quotes[n % 3]
        return payload({"scores": [{"criterion": c, "score": 4, "quote": quote} for c in
                                   ("steps_logic", "single_goal", "observable_result", "explicit_data", "readability")],
                        "summary": "fine"}, model="claude-sonnet-5-5", cost=0.02)
    fake = Fake(judge=judge)
    result = ev.run_task(golden, data, data["tasks"][1], 3, "opus", fake, ev.Budget(5.0), json.loads((golden / "evals/rubrics/calibration.json").read_text()))
    rubric = [next(c for c in a["checks"] if c["type"] == "rubric_min") for a in result["attempts"]]
    assert [r["counted"] for r in rubric] == [True, False, True] and rubric[0]["mean"] == 4.0 and rubric[0]["passed"]
    assert "judge output rejected" in rubric[1]["detail"] and result["attempts"][1]["passed"] is True
    assert result["rubrics"] == {"test-case": {"mean": 4.0, "min": 4.0, "max": 4.0}} and fake.count("judge") == 3
    assert result["attempts"][0]["judge_cost_usd"] == 0.02
    jcmd = next(c[1] for c in fake.calls if c[0] == "judge")
    assert jcmd[jcmd.index("--model") + 1] == "opus"  # the judge role model from config/roles.json
    assert ev.metrics([result])["rubrics"]["test-case"] == {"mean": 4.0, "min": 4.0, "max": 4.0, "n": 2}
    only_rubric = dict(data["tasks"][1], checks=[{"type": "rubric_min", "rubric": "test-case", "min_mean": 4.5}])
    low = ev.run_task(golden, data, only_rubric, 1, "opus", Fake(judge=lambda n, i: judge(1, i)), ev.Budget(1.0), {"test-case": {
        "items": 10, "kappa": 0.7, "within_one": 0.9}})
    assert low["attempts"][0]["passed"] is False
    rejected = ev.run_task(golden, data, only_rubric, 1, "opus", Fake(judge=lambda n, i: judge(2, i)), ev.Budget(1.0), {"test-case": {
        "items": 10, "kappa": 0.7, "within_one": 0.9}})
    assert rejected["attempts"][0]["passed"] is None and rejected["evaluable"] is False and rejected["pass_hat_k"] is None


def test_full_run_writes_results_and_baseline_then_compare_blocks_a_regression_drop(golden, capsys):
    first = ev.run(golden, runner=Fake(), baseline=True, now=datetime(2026, 11, 26, 10, 0, tzinfo=timezone.utc))
    assert first["full_run"] and first["baseline_written"] == ev.BASELINE and first["k"] == 3
    assert first["results_file"] == "evals/results/20261126T100000Z.json" and (golden / first["results_file"]).is_file()
    assert first["metrics"]["sets"]["regression"]["pass_hat_k"] == 1.0 and first["metrics"]["decoys"]["failing"] == []
    assert read_json(golden / ev.BASELINE)["baseline_of"] == first["results_file"] and "comparison" not in first
    assert first["not_counted"] == [] and first["models"] == {"bug_report": "haiku", "log_triage": "haiku",
                                                              "requirements_review": "opus", "test_design": "opus"}
    assert "| eval golden |" in (golden / "docs/token-log.md").read_text()

    def worse(name, n):
        if name == "bug_report":
            return payload(BUG.replace("applied twice", "wrong").replace("1.4.0, another build", "old"), tokens=(3000, 900))
        return payload(GOOD[name], tokens=(3000, 900))
    second = ev.run(golden, runner=Fake(worse), now=datetime(2026, 11, 27, tzinfo=timezone.utc))
    comparison = second["comparison"]
    assert comparison["blocked"]
    assert "regression pass^k dropped from 1.00 to 0.33 on 3 common tasks" in comparison["reasons"]
    assert any("decoy tasks accepted planted evidence" in r for r in comparison["reasons"])
    assert "regression task SHOP-12/bug-draft-double-discount: pass^k 1 -> 0" in comparison["worse"]
    assert any(w.startswith("check covers_defect: pass rate") for w in comparison["worse"])
    assert any(w.startswith("tokens per attempt on common tasks up") for w in comparison["worse"])
    summary = ev.summary_markdown(second)
    assert "BLOCKED" in summary and "| capability | 2 | 1.00 | 1.00 |" in summary and "(decoy)" in summary
    assert ev.main(["compare", "--current", second["results_file"]], root=golden) == 3
    assert ev.main(["compare", "--current", first["results_file"]], root=golden) == 0
    assert "no worse metric" in capsys.readouterr().out


def test_compare_lists_worse_metrics_needing_justification():
    task = {"ticket": "SHOP-12", "task": "t", "set": "capability", "decoy": False, "pass_at_k": True, "pass_hat_k": True,
            "tokens": {"mean": 100}, "cost_usd": {"mean": 0.01}, "duration_ms": {"mean": 1000}}
    base = {"k": 3, "full_run": True, "created_at": "b", "tasks": [task, dict(task, task="r", set="regression")],
            "metrics": {"checks": {"format": {"rate": 1.0}}, "rubrics": {"test-case": {"mean": 4.0}}},
            "enrichment": {"area_accuracy": 1.0, "steps_recall": 0.5}, "models": {"test_design": "opus"}}
    current = copy.deepcopy(base)
    current["tasks"][0].update(pass_at_k=False, pass_hat_k=False, cost_usd={"mean": 0.02})
    current["tasks"].append(dict(task, task="new"))
    current["metrics"] = {"checks": {"format": {"rate": 0.5}}, "rubrics": {"test-case": {"mean": 3.0}}}
    current["calibration"] = {"test-case": {"verdict": "good"}}
    current["enrichment"] = {"area_accuracy": 0.5, "steps_recall": 0.5}
    current["models"] = {"test_design": "sonnet"}
    result = ev.compare(current, base)
    assert not result["blocked"] and result["reasons"] == []
    assert result["worse"] == ["capability pass@k dropped from 1.00 to 0.00 on 1 common tasks", "check format: pass rate 1.00 -> 0.50",
                               "rubric test-case: mean 4.00 -> 3.00", result["worse"][3], "enrichment area_accuracy: 1.00 -> 0.50"]
    assert result["worse"][3].startswith("cost USD per attempt on common tasks up 50%")
    assert result["notes"] == ["tasks without a baseline: SHOP-12/new", "stage models differ from the baseline: test_design"]
    current["calibration"] = {}
    assert not any("rubric" in w for w in ev.compare(current, base)["worse"])                     # uncalibrated: not counted
    partial = dict(current, full_run=False, k=1, tasks=[current["tasks"][1]])
    reasons = ev.compare(partial, base)["reasons"]
    assert reasons[0].startswith("the current run is not a full run") and reasons[1] == "k differs: current 1, baseline 3"
    assert ev.compare(partial, base)["notes"][0] == "tasks in the baseline but not scored now: SHOP-12/t"


def test_budget_stop_reports_and_refuses_the_baseline(golden):
    fake = Fake(lambda name, n: payload(GOOD[name], cost=0.4))
    with pytest.raises(HarnessError, match="baseline was not"):
        ev.run(golden, runner=fake, baseline=True, max_budget_usd=1.0, now=datetime(2026, 11, 26, tzinfo=timezone.utc))
    report = read_json(golden / "evals/results/20261126T000000Z.json")
    assert report["stopped"] == "max budget reached (USD 1.2000 of 1.00)" and not report["full_run"]
    assert len(fake.calls) == 3 and report["not_run"][0] == "SHOP-12/plan-covers-defects" and not (golden / ev.BASELINE).exists()
    assert report["tasks"][0]["complete"] and report["metrics"]["sets"]["capability"]["tasks"] == 1
    again = ev.run(golden, runner=Fake(), ticket="SHOP-12", stage="log_triage", k=1, now=datetime(2026, 11, 26, tzinfo=timezone.utc))
    assert again["results_file"].endswith("20261126T000000Z-2.json") and not again["full_run"] and "Stopped" not in ev.summary_markdown(again)
    calibrate(golden, "review-finding")
    mid = Fake(lambda name, n: payload(GOOD[name], cost=0.995))
    stopped = ev.run(golden, runner=mid, stage="requirements_review", k=2, max_budget_usd=1.0)
    assert stopped["tasks"][0]["attempts"] == [] and not stopped["tasks"][0]["complete"] and "max budget" in stopped["stopped"]
    assert "Stopped: max budget" in ev.summary_markdown(stopped)


def test_model_errors_infrastructure_failures_and_per_call_caps(golden):
    data = expected(golden)
    errors = Fake(lambda name, n: payload(None, error=True, subtype="error_during_execution") if n == 1 else payload(GOOD[name]))
    result = ev.run_task(golden, data, data["tasks"][2], 2, "haiku", errors, ev.Budget(1.0), {})
    assert result["attempts"][0]["error"] == "error_during_execution" and result["passes"] == 1 and result["pass_hat_k"] is False
    empty = ev.run_task(golden, data, data["tasks"][3], 1, "haiku", Fake(lambda name, n: payload("  ")), ev.Budget(1.0), {})
    assert empty["attempts"][0]["error"] == "success"
    # Step 2: half the full-mode attempts failed with no trace of why; the model's message is kept now.
    # Build step 3: a subscription limit stops the job instead of failing attempt after attempt.
    limited = Fake(lambda name, n: payload("Claude usage limit reached; resets 5pm", error=True, subtype="success"))
    halted = ev.Budget(1.0)
    result = ev.run_task(golden, data, data["tasks"][0], 1, "opus", limited, halted, {})
    assert result["attempts"] == [] and "subscription usage limit reached" in halted.stopped and "resets 5pm" in halted.stopped
    capped = ev.Budget(1.0)
    result = ev.run_task(golden, data, data["tasks"][2], 3, "haiku", Fake(lambda name, n: payload(None, error=True, subtype="error_max_budget_usd")), capped, {})
    assert result["attempts"] == [] and capped.stopped.startswith("per-call budget cap reached (USD 1.00) in SHOP-12/triage-application")
    broken = ev.Budget(1.0)
    ev.run_task(golden, data, data["tasks"][2], 3, "haiku", lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, "", "auth"), broken, {})
    assert broken.stopped.startswith("model call failed: claude -p failed")
    calibrate(golden, "test-case")
    judge_down = Fake(judge=lambda n, i: (_ for _ in ()).throw(HarnessError("judge offline")))
    failing = ev.Budget(1.0)
    assert ev.run_task(golden, data, data["tasks"][1], 1, "opus", judge_down, failing,
                       read_json(golden / "evals/rubrics/calibration.json"))["attempts"] == []
    assert failing.stopped == "judge call failed: judge offline"
    with pytest.raises(HarnessError, match="SHOP-12/x: input 'missing.log' does not exist"):
        ev.run_task(golden, data, dict(data["tasks"][2], id="x", inputs=["missing.log"]), 1, "haiku", Fake(), ev.Budget(1.0), {})


def test_capability_task_passing_twice_is_proposed_for_regression(golden):
    ev.run(golden, runner=Fake(), stage="test_design", k=1, now=datetime(2026, 11, 20, tzinfo=timezone.utc))
    (golden / "evals/results/20261121T000000Z.json").write_text("{broken")
    ev.run(golden, runner=Fake(), stage="log_triage", k=1, now=datetime(2026, 11, 22, tzinfo=timezone.utc))
    third = ev.run(golden, runner=Fake(), stage="test_design", k=1, now=datetime(2026, 11, 23, tzinfo=timezone.utc))
    assert third["propose_move_to_regression"] == [{
        "task": "SHOP-12/plan-covers-defects", "runs": ["20261120T000000Z.json", "20261123T000000Z.json"],
        "reason": "pass^k = 1 in two consecutive runs; the tester decides the move to regression"}]
    assert "Propose moving SHOP-12/plan-covers-defects to regression" in ev.summary_markdown(third)
    failed = Fake(lambda name, n: payload({"cases": CASES["cases"][2:]}))
    ev.run(golden, runner=failed, stage="test_design", k=1, now=datetime(2026, 11, 24, tzinfo=timezone.utc))
    fifth = ev.run(golden, runner=Fake(), stage="test_design", k=1, now=datetime(2026, 11, 25, tzinfo=timezone.utc))
    assert fifth["propose_move_to_regression"] == []


def test_uncalibrated_rubric_only_tasks_are_not_run_and_dry_run_estimates(golden):
    data = expected(golden)
    data["tasks"][0]["checks"] = [{"type": "rubric_min", "rubric": "review-finding", "min_mean": 3}]
    write_expected(golden, data)
    fake = Fake()
    report = ev.run(golden, runner=fake, stage="requirements_review", k=1)
    assert report["not_counted"] == [{"task": "SHOP-12/review-finds-gaps", "reason": "only rubric checks with uncalibrated rubrics"}]
    assert fake.calls == [] and report["tasks"] == [] and "Not counted SHOP-12/review-finds-gaps" in ev.summary_markdown(report)
    calibrate(golden, "test-case")
    plan = ev.run(golden, dry_run=True, k=2)
    assert plan["dry_run"] and plan["tasks"] == 4 and plan["calls"] == 10 and plan["estimate_usd"] > 0 and plan["unpriced_models"] == []
    assert ev.run(golden, dry_run=True, model="mystery")["unpriced_models"] == ["mystery"]


def test_enrichment_accuracy_reads_stored_records(golden, tmp_path):
    tickets = [expected(golden), dict(expected(golden), key="SHOP-13"), dict(expected(golden), key="SHOP-14", enrichment=None)]
    assert ev.enrichment_accuracy(golden, tickets[2:]) is None
    assert ev.enrichment_accuracy(golden, tickets, db=tmp_path / "none.sqlite") == {"status": "no project database", "tickets": 0}
    db = tmp_path / "qa.sqlite"
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE enrichment (key TEXT PRIMARY KEY, area TEXT, repro_steps TEXT)")
        conn.execute("INSERT INTO enrichment VALUES ('SHOP-12', 'checkout', ?)", (json.dumps(["Enter the discount code", "Pay"]),))
    result = ev.enrichment_accuracy(golden, tickets, db=db)
    assert result["status"] == "ok" and result["tickets"] == 1 and result["area_accuracy"] == 1.0 and result["steps_recall"] == 0.5
    assert result["per_ticket"][1] == {"ticket": "SHOP-13", "status": "not enriched"}
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE enrichment SET repro_steps = 'not json', area = 'cart'")
    assert ev.enrichment_accuracy(golden, tickets, db=db)["area_accuracy"] == 0.0
    broken = tmp_path / "broken.sqlite"
    sqlite3.connect(broken).close()
    assert ev.enrichment_accuracy(golden, tickets, db=broken)["status"].startswith("database error")


def test_cli_run_validate_and_compare(golden, capsys):
    assert ev.main(["run", "--stage", "log_triage", "--k", "1"], root=golden, runner=Fake()) == 0
    out = capsys.readouterr().out
    assert out.startswith("# Golden tickets eval") and "| regression | 1 | 1.00 | 1.00 |" in out
    assert ev.main(["run", "--stage", "log_triage", "--k", "1", "--json"], root=golden, runner=Fake()) == 0
    assert json.loads(capsys.readouterr().out)["k"] == 1
    assert ev.main(["run", "--dry-run", "--k", "1"], root=golden) == 0 and json.loads(capsys.readouterr().out)["dry_run"]
    assert ev.main(["run", "--ticket", "SHOP-99"], root=golden) == 2
    assert "No golden tasks to run: add tickets" in capsys.readouterr().err
    assert ev.main(["run", "--baseline", "--ticket", "SHOP-12"], root=golden) == 2
    assert ev.main(["run", "--k", "0"], root=golden) == 2
    with pytest.raises(HarnessError, match="Unknown stage"):
        ev.run(golden, stage="execution")
    assert ev.main(["validate"], root=golden) == 0 and capsys.readouterr().out == "OK SHOP-12\n"
    assert ev.main(["validate", "--file", ev.TEMPLATE], root=golden) == 0
    assert ev.main(["validate", "--file", str(golden / "evals/golden/SHOP-12/expected.json")], root=golden) == 0
    assert ev.main(["validate", "--file", "nope.json"], root=golden) == 2
    capsys.readouterr()
    data = expected(golden)
    data["tasks"][0]["checks"][0]["ambiguity"] = "A7"
    write_expected(golden, data)
    assert ev.main(["validate"], root=golden) == 1
    assert "INVALID SHOP-12\n  - tasks/0 (task 'review-finds-gaps'), checks/0 (finds_ambiguity): unknown ambiguity" in capsys.readouterr().out
    assert ev.main(["run"], root=golden) == 2 and "SHOP-12: tasks/0" in capsys.readouterr().err
    shutil.rmtree(golden / "evals/golden")
    assert ev.main(["validate"], root=golden) == 0 and "No golden tickets" in capsys.readouterr().out
    (golden / "evals/results").mkdir(parents=True, exist_ok=True)
    (golden / "evals/results/x.json").write_text("{}")
    assert ev.main(["compare", "--current", "evals/results/x.json"], root=golden) == 2
    assert "run --baseline" in capsys.readouterr().err
    (golden / "base.json").write_text(json.dumps({"k": 3, "tasks": []}))
    assert ev.main(["compare", "--current", str(golden / "evals/results/x.json"), "--baseline", "base.json"], root=golden) == 3
    current = {"k": 3, "full_run": True, "tasks": [], "metrics": {"checks": {"format": {"rate": 0.5}}}}
    (golden / "cur.json").write_text(json.dumps(current))
    (golden / "base.json").write_text(json.dumps({"k": 3, "tasks": [], "metrics": {"checks": {"format": {"rate": 1.0}}}}))
    assert ev.main(["compare", "--current", "cur.json", "--baseline", "base.json"], root=golden) == 1
    assert "Worse (justify, rule 48): check format" in capsys.readouterr().out


# --- acceptance criteria coverage (step 2: the tester wants every AC checked at least once) ----------

def test_ac_numbers_and_ac_count():
    assert ev.ac_numbers("AC1; AC 3, AC4; AC5-AC7; AC 8–9; acceptance criterion 10; heuristic: error guessing; BACK 2") == \
        {1, 3, 4, 5, 6, 7, 8, 9, 10}
    assert ev.ac_count(TICKET) == 2
    fetched = ("# X-1: T\n\n## Acceptance criteria\n\nLocation: description section 'Acceptance Criteria'.\n\n_Group_\n\n"
               "1. a\n2. b\n   1. nested\n3. c\n\n## Acceptance criteria change history\n\n1. not an AC\n")
    assert ev.ac_count(fetched) == 3 and ev.ac_count("# No AC section\n1. x\n") is None


def test_covers_all_ac_check_and_its_validation(golden):
    data = expected(golden)
    parsed = ev.parse_cases(CASES)
    assert parsed.ac_refs == {1, 2}
    ok = ev.run_check(golden, data, {"type": "covers_all_ac", "count": 2}, parsed, None, ev.Budget(1.0), {}, "haiku")
    assert ok["passed"] and ok["detail"] == "2 of 2 acceptance criteria named in a case basis"
    gap = ev.run_check(golden, data, {"type": "covers_all_ac", "count": 4}, parsed, None, ev.Budget(1.0), {}, "haiku")
    assert not gap["passed"] and gap["detail"] == "2 of 4 acceptance criteria named in a case basis; missing AC3, AC4"
    design = next(t for t in data["tasks"] if t["stage"] == "test_design")
    design["checks"].append({"type": "covers_all_ac", "count": 3})
    review = next(t for t in data["tasks"] if t["stage"] == "requirements_review")
    review["checks"].append({"type": "covers_all_ac", "count": 2})
    write_expected(golden, data)
    entry = next(e for e in ev.validate_all(golden) if e["key"] == "SHOP-12")
    assert any("covers_all_ac" in e and "not available for stage requirements_review" in e for e in entry["errors"])
    review["checks"].pop()
    write_expected(golden, data)
    entry = next(e for e in ev.validate_all(golden) if e["key"] == "SHOP-12")
    assert entry["warnings"] == ["covers_all_ac count 3 differs from the 2 acceptance criteria in source/ticket.md"]


def test_rescore_recomputes_checks_from_stored_outputs_without_model_calls(golden, capsys):
    """Step 2: after the tester changed expected.json (checks dropped for defects that break an explicit AC), the
    baseline is rescored from the stored outputs at zero tokens."""
    fake = Fake()
    first = ev.run(golden, runner=fake, baseline=True, now=datetime(2026, 11, 26, 10, 0, tzinfo=timezone.utc))
    calls_before = len(fake.calls)
    data = expected(golden)
    design = next(t for t in data["tasks"] if t["stage"] == "test_design")
    design["checks"] = [c for c in design["checks"] if c["type"] not in ("covers_defect", "covers_all_ac")] + [
        {"type": "covers_all_ac", "count": 3}]
    data["tasks"] = [t for t in data["tasks"] if t["id"] != "triage-application"]
    write_expected(golden, data)

    def no_model(*args, **kwargs):
        raise AssertionError("rescore must not call the model")
    rescored = ev.rescore(golden, first["results_file"], runner=no_model, now=datetime(2026, 11, 26, 11, 0, tzinfo=timezone.utc))
    assert len(fake.calls) == calls_before and rescored["spent_usd"] == 0
    assert rescored["rescored_from"] == first["results_file"] and rescored["dropped"] == ["SHOP-12/triage-application"]
    task = next(t for t in rescored["tasks"] if t["task"] == design["id"])
    types = [c["type"] for c in task["attempts"][0]["checks"]]
    assert "covers_defect" not in types and "covers_all_ac" in types and not task["attempts"][0]["passed"]
    assert next(c for c in task["attempts"][0]["checks"] if c["type"] == "covers_all_ac")["detail"].endswith("missing AC3")
    assert not rescored["full_run"] and (golden / rescored["results_file"]).is_file()
    # The same outputs scored again are not a second run: no move-to-regression proposal from a rescore.
    assert rescored["propose_move_to_regression"] == []
    full = dict(read_json(golden / first["results_file"]), mode="full", results_file="evals/results/20261126T130000Z.json")
    (golden / full["results_file"]).write_text(json.dumps(full))  # a full-mode experiment is not a lite run either
    assert ev.propose_moves(golden, first["tasks"], "later.json", mode="lite")[0]["runs"][0] == "20261126T100000Z.json"
    later = ev.propose_moves(golden, first["tasks"], "later.json")  # a new real run counts the earlier real run, not the rescore
    assert later and {p["runs"][0] for p in later} == {"20261126T100000Z.json"}
    with pytest.raises(HarnessError, match="not full"):
        ev.rescore(golden, first["results_file"], baseline=True)
    data["tasks"].append(next(t for t in expected_template() if t["id"] == "triage-application"))
    design["checks"][-1]["count"] = 2
    write_expected(golden, data)
    again = ev.rescore(golden, first["results_file"], baseline=True, now=datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc))
    assert again["full_run"] and read_json(golden / ev.BASELINE)["baseline_of"] == again["results_file"]
    assert ev.main(["rescore", "--source", first["results_file"]], root=golden) == 0 and "rescored from" in capsys.readouterr().out
    with pytest.raises(HarnessError, match="not found"):
        ev.rescore(golden, "evals/results/none.json")


def expected_template():
    return json.loads((REPO / ev.TEMPLATE).read_text())["tasks"]


# --- full mode: focused passes and a merge (step 2: lite against full on the golden set) -----------------

def test_full_mode_runs_focused_passes_and_scores_only_the_merge(golden):
    data = expected(golden)
    fake = Fake()
    review = next(t for t in data["tasks"] if t["stage"] == "requirements_review")
    result = ev.run_task(golden, data, review, 1, "opus", fake, ev.Budget(5.0), {}, mode="full")
    calls = [c for c in fake.calls if c[0] == "requirements_review"]
    systems = [c[1][c[1].index("--system-prompt") + 1] for c in calls]
    assert len(calls) == 5 and [s.split("## Pass: ")[1].split("\n")[0] for s in systems[:4]] == \
        ["ambiguity", "gaps", "contradictions", "edge cases"]
    assert "## Merge" in systems[4] and calls[4][2].count("<pass name=") == 4 and "<pass name=" not in calls[0][2]
    attempt = result["attempts"][0]
    assert attempt["calls"] == 5 and attempt["cost_usd"] == pytest.approx(0.05) and attempt["passed"]
    assert attempt["wall_ms"] == 4000 and attempt["duration_ms"] == 10000  # passes run in parallel in a real run
    design = next(t for t in data["tasks"] if t["stage"] == "test_design")
    fake = Fake()
    ev.run_task(golden, data, design, 1, "opus", fake, ev.Budget(5.0), {}, mode="full")
    assert len([c for c in fake.calls if c[0] == "test_design"]) == 4
    triage = next(t for t in data["tasks"] if t["stage"] == "log_triage")
    fake = Fake()
    ev.run_task(golden, data, triage, 1, "haiku", fake, ev.Budget(5.0), {}, mode="full")
    assert len(fake.calls) == 1  # stages without passes run once


def test_full_mode_report_estimate_and_cli_guard(golden, capsys):
    plan = ev.run(golden, dry_run=True, mode="full")
    lite = ev.run(golden, dry_run=True)
    assert plan["mode"] == "full" and plan["calls"] > lite["calls"] and plan["estimate_usd"] > lite["estimate_usd"]
    report = ev.run(golden, runner=Fake(), mode="full", now=datetime(2026, 11, 27, tzinfo=timezone.utc))
    assert report["mode"] == "full" and report["filters"]["mode"] == "full"
    with pytest.raises(HarnessError, match="baseline"):
        ev.run(golden, runner=Fake(), mode="full", baseline=True)
    assert ev.main(["run", "--mode", "full", "--dry-run"], root=golden) == 0 and '"mode": "full"' in capsys.readouterr().out
