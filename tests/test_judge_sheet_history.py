"""0.5.10: the scoring sheet's Markdown twin and the calibration history of judge.py, without model calls."""
import json
import re
import shutil
import subprocess
from datetime import datetime, timezone

import pytest

from conftest import REPO
from scripts import claude_print, eval_golden, judge
from scripts.common import HarnessError, read_json

ARTIFACT = ("# Checkout\n\n## Discount applied once\n\n- **Basis:** AC1\n- **Executor:** agent\n\n### Steps\n\n"
            "1. Add the mug to the cart.\n2. Enter code SAVE10.\n\n### Expected result\n\nTotal is 9.00 EUR.\n\n"
            "**Pass:** the expected result is observed exactly. **Fail:** anything else.\n")
CRITERIA = ["steps_logic", "single_goal", "observable_result", "explicit_data", "readability"]
SCORES = "evals/rubrics/calibration/test-case-r3.json"


@pytest.fixture(autouse=True)
def _never_the_real_model(monkeypatch):
    real = claude_print.run

    def guarded(*args, **kwargs):
        if "runner" not in kwargs:
            raise AssertionError("a test reached the real claude -p")
        return real(*args, **kwargs)
    monkeypatch.setattr(claude_print, "run", guarded)


@pytest.fixture
def root(template):
    shutil.copytree(REPO / "evals/rubrics", template / "evals/rubrics", ignore=shutil.ignore_patterns("calibration*"))
    return template


def payload(values, model="claude-opus-5-5"):
    structured = {"scores": [{"criterion": c, "score": v, "quote": "Enter code SAVE10."} for c, v in zip(CRITERIA, values)],
                  "summary": "ok"}
    return {"is_error": False, "subtype": "success", "total_cost_usd": 0.01, "structured_output": structured,
            "modelUsage": {model: {}}, "usage": {"input_tokens": 900, "output_tokens": 120}, "duration_ms": 800}


def runner(values, model="claude-opus-5-5"):
    calls = []

    def run(cmd, input=None, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, json.dumps(payload(values, model)), "")
    run.calls = calls
    return run


def write_scores(root, name=SCORES, value=4):
    items = [{"id": f"case-{n}", "artifact_text": ARTIFACT, "scores": {c: value for c in CRITERIA}} for n in range(10)]
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"rubric": "test-case", "items": items}))
    return path


def at(day, hour=9):
    return datetime(2026, 12, day, hour, tzinfo=timezone.utc)


def cells(row):
    return [c.strip() for c in re.split(r"(?<!\\)\|", row)[1:-1]]


# --- scoring sheet ----------------------------------------------------------------------------------------

def test_sheet_with_an_md_name_writes_the_json_source_and_the_markdown_twin(root):
    folder = root / "testcases/checkout"
    folder.mkdir(parents=True)
    for n in range(2):
        (folder / f"case-{n}.md").write_text(ARTIFACT)
    out = judge.template_sheet(root, "test-case", ["testcases/checkout"], "evals/rubrics/calibration/test-case-r4.md")
    assert out == root / "evals/rubrics/calibration/test-case-r4.json"
    sheet = read_json(out)  # the machine source keeps the content of 0.5.9
    assert list(sheet) == ["rubric", "instructions", "criteria", "items"] and sheet["rubric"] == "test-case"
    assert sheet["items"][0] == {"id": "testcases/checkout/case-0.md", "artifact_path": "testcases/checkout/case-0.md",
                                 "scores": {c: None for c in CRITERIA}}
    text = (root / "evals/rubrics/calibration/test-case-r4.md").read_text()
    assert text.startswith("# Calibration sheet: test-case rubric\n")
    assert "--scores evals/rubrics/calibration/test-case-r4.json" in text and "`01: 5 5 5 5 4 - <note>`" in text
    criteria = text.split("## Criteria (evals/rubrics/test-case.md)", 1)[1].split("\n## Scores", 1)[0]
    for criterion in judge.load_rubric(root, "test-case")["criteria"]:
        section = criteria.split(f"### {criterion['id']}: {criterion['name']}\n", 1)[1].split("\n### ", 1)[0]
        assert all(f"- {level}:" in section for level in (1, 3, 5)), criterion["id"]
    assert "```json" not in criteria
    table = [line for line in text.split("## Scores", 1)[1].split("## Items", 1)[0].splitlines() if line.startswith("|")]
    assert cells(table[0]) == ["Item", *CRITERIA, "Note"] and len(table) == 4
    assert [cells(row) for row in table[2:]] == [["01"] + [""] * 6, ["02"] + [""] * 6]
    items = text.split("\n## Items\n", 1)[1]
    assert "### 01\n\nFile: `testcases/checkout/case-0.md`" in items and "### 02\n\nFile: `testcases/checkout/case-1.md`" in items
    # The published view the judge scores (harness-only fields and the Pass line dropped), headings below the item's.
    assert "#### Checkout" in items and "##### Discount applied once" in items and "###### Steps" in items
    assert "Executor" not in items and "**Pass:**" not in items and "Total is 9.00 EUR." in items
    assert not re.search(r"^#{1,3} (?!0[12]$)", items, re.M)


def test_sheet_with_a_json_name_adds_the_md_twin_and_never_overwrites_either(root, capsys):
    (root / "case.md").write_text(ARTIFACT)
    assert judge.main(["sheet", "--rubric", "bug-report", "--items", "case.md", "--out", "sheet.json"], root=root) == 0
    message = capsys.readouterr().out
    assert f"written to {root / 'sheet.json'} (machine source" in message and f"and {root / 'sheet.md'} (for reading" in message
    text = (root / "sheet.md").read_text()
    assert "**Pass:**" in text and "view, the text the judge scores" not in text  # no view: the file as written
    (root / "sheet.json").unlink()
    with pytest.raises(HarnessError, match="sheet.md exists"):  # the tester may have filled the Markdown table
        judge.template_sheet(root, "bug-report", ["case.md"], "sheet.json")
    assert not (root / "sheet.json").exists()
    with pytest.raises(HarnessError, match="other.json exists"):
        (root / "other.json").write_text("{}")
        judge.template_sheet(root, "bug-report", ["case.md"], "other.md")
    assert not (root / "other.md").exists()
    assert judge.sheet_paths(root / "plain") == (root / "plain", root / "plain.md")


def test_sheet_table_cells_never_hold_a_bare_pipe(root):
    (root / "evals/rubrics/piped.md").write_text(
        "# Rubric: piped\n\n## a|b: Pipe | name\n\n- 1: bad\n- 3: fair\n- 5: good\n\n"
        '```json\n{"rubric": "piped", "criteria": [{"id": "a|b", "name": "Pipe | name"}]}\n```\n')
    (root / "case.md").write_text("Text with | a pipe.\n")
    judge.template_sheet(root, "piped", ["case.md"], "piped.md")
    table = [line for line in (root / "piped.md").read_text().splitlines() if line.startswith("|")]
    assert cells(table[0]) == ["Item", "a\\|b", "Note"] and all(len(cells(row)) == 3 for row in table)


# --- calibration history --------------------------------------------------------------------------------

OLD = {"items": 10, "exact": 0.4, "within_one": 0.8, "mad": 0.9, "kappa": 0.43, "verdict": "weak",
       "calibrated_at": "2026-12-01T10:00:00Z", "judge_model": "claude-opus-5-5", "scores_file": SCORES,
       "per_criterion": {}, "judge_errors": []}


def test_old_single_record_files_read_as_a_one_entry_history(root):
    (root / judge.CALIBRATION).write_text(json.dumps({"test-case": OLD, "broken": "x"}))
    history = judge.load_history(root)
    assert list(history) == ["test-case"] and len(history["test-case"]) == 1
    entry = history["test-case"][0]
    assert entry["round"] == 3 and entry["model"] == "claude-opus-5-5" and entry["control"] is False
    current = judge.load_calibration(root)
    assert list(current) == ["test-case"] and current["test-case"]["kappa"] == 0.43
    assert judge.is_calibrated(OLD) and judge.is_calibrated([OLD]) and not judge.is_calibrated([dict(OLD, control=True)])
    assert "(round 3)" in judge.decision_row("test-case", current["test-case"])
    assert "round" not in judge.decision_row("test-case", OLD) and "verdict weak" in judge.decision_row("test-case", OLD)


def test_control_runs_stay_beside_the_main_record_and_reruns_replace_one_entry(root):
    (root / judge.CALIBRATION).write_text(json.dumps({"test-case": OLD}))
    write_scores(root)
    assert judge.role_model(root) == "opus"
    main = judge.calibrate(root, "test-case", SCORES, runner=runner([4] * 5), now=at(4))
    # Round 3 from the file name, the role model: it replaces the old round-3 Opus record instead of adding one.
    assert main["record"]["round"] == 3 and main["record"]["model"] == "opus" and main["record"]["control"] is False
    assert main["replaced"] == "2026-12-01T10:00:00Z" and len(judge.load_history(root)["test-case"]) == 1
    control = judge.calibrate(root, "test-case", SCORES, model="sonnet", now=at(5),
                              runner=runner([1, 2, 5, 5, 5], model="claude-sonnet-5-5"))
    assert control["record"]["control"] is True and control["record"]["round"] == 3 and control["replaced"] is None
    assert control["current"]["calibrated_at"] == "2026-12-04T09:00:00Z"
    assert "control run, verdict weak" in control["decision_row"] and "switching the judge" not in control["decision_row"]
    stored = read_json(root / judge.CALIBRATION)["test-case"]
    assert [(r["round"], r["model"], r["control"]) for r in stored] == [(3, "opus", False), (3, "sonnet", True)]
    current = judge.load_calibration(root)["test-case"]  # what gate 26 and eval_golden.py read
    assert current["model"] == "opus" and current["kappa"] == 1.0 and current["verdict"] == "good"
    again = judge.calibrate(root, "test-case", SCORES, model="sonnet", now=at(6),
                            runner=runner([4] * 5, model="claude-sonnet-5-5"))
    assert again["replaced"] == "2026-12-05T09:00:00Z" and len(read_json(root / judge.CALIBRATION)["test-case"]) == 2
    explicit = judge.calibrate(root, "test-case", SCORES, control=True, now=at(7), runner=runner([1, 1, 1, 1, 1]))
    assert explicit["record"]["control"] is True and explicit["replaced"] is None  # the main round-3 record stays
    assert judge.load_calibration(root)["test-case"]["calibrated_at"] == "2026-12-04T09:00:00Z"
    assert len(judge.load_history(root)["test-case"]) == 3


def test_round_defaults_to_the_next_one_and_the_newest_main_record_is_current(root):
    write_scores(root, name="evals/rubrics/calibration/test-case.json")
    first = judge.calibrate(root, "test-case", "evals/rubrics/calibration/test-case.json", runner=runner([4] * 5), now=at(1))
    second = judge.calibrate(root, "test-case", "evals/rubrics/calibration/test-case.json", runner=runner([1, 2, 5, 5, 5]),
                             now=at(2))
    assert (first["record"]["round"], second["record"]["round"]) == (1, 2) and second["replaced"] is None
    assert judge.load_calibration(root)["test-case"]["verdict"] == "weak"  # the newest main record, not the best
    pinned = judge.calibrate(root, "test-case", "evals/rubrics/calibration/test-case.json", runner=runner([4] * 5),
                             now=at(3), round_number=1)
    assert pinned["record"]["round"] == 1 and pinned["replaced"] == "2026-12-01T09:00:00Z"
    assert [r["round"] for r in judge.load_history(root)["test-case"]] == [2, 1]
    assert judge.load_calibration(root)["test-case"]["round"] == 1
    for bad in (0, -2, True):
        with pytest.raises(HarnessError, match="round must be a whole number"):
            judge.calibrate(root, "test-case", "evals/rubrics/calibration/test-case.json", runner=runner([4] * 5),
                            round_number=bad)


def test_eval_golden_counts_a_rubric_by_its_main_record_only(root):
    good = dict(OLD, verdict="good", kappa=0.7, round=2, model="opus", control=False)
    weak_control = dict(OLD, items=3, kappa=0.1, round=3, model="sonnet", control=True, calibrated_at="2026-12-05T10:00:00Z")
    (root / judge.CALIBRATION).write_text(json.dumps({"test-case": [good, weak_control], "bug-report": [weak_control]}))
    calibration = judge.load_calibration(root)
    assert list(calibration) == ["test-case"] and calibration["test-case"]["kappa"] == 0.7
    task = {"checks": [{"type": "rubric_min", "rubric": "test-case", "min_mean": 3.5}]}
    assert eval_golden.has_counted_check(task, calibration)
    assert not eval_golden.has_counted_check({"checks": [dict(task["checks"][0], rubric="bug-report")]}, calibration)


def test_cli_calibrate_round_and_control(root, capsys):
    write_scores(root)
    assert judge.main(["calibrate", "--rubric", "test-case", "--scores", SCORES, "--round", "5", "--control"], root=root,
                      runner=runner([4] * 5)) == 0
    out = capsys.readouterr().out
    assert "Calibration of test-case round 5 with opus (control run" in out and "Decision-log row:" in out
    assert judge.load_calibration(root) == {}
    assert judge.main(["calibrate", "--rubric", "test-case", "--scores", SCORES], root=root, runner=runner([4] * 5)) == 0
    assert "round 3 with opus (main record)" in capsys.readouterr().out
    assert judge.main(["calibrate", "--rubric", "test-case", "--scores", SCORES], root=root, runner=runner([4] * 5)) == 0
    assert "Replaced the earlier record of round 3 with opus" in capsys.readouterr().out
    never = runner([4] * 5)
    assert judge.main(["calibrate", "--rubric", "test-case", "--scores", SCORES, "--round", "0"], root=root, runner=never) == 2
    assert "round must be a whole number" in capsys.readouterr().err and never.calls == []


def test_round_from_name_and_same_model():
    assert judge.round_from_name("evals/rubrics/calibration/test-case-r3.json") == 3
    assert judge.round_from_name("test-case-r12-results.json") == 12 and judge.round_from_name("r2.json") == 2
    assert judge.round_from_name("test-case.json") is None and judge.round_from_name("bug-report.json") is None
    assert judge.same_model("opus", "claude-opus-5-5") and judge.same_model("Sonnet", "sonnet")
    assert not judge.same_model("opus", "sonnet") and not judge.same_model("", "opus") and not judge.same_model(None, None)
