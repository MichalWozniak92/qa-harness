"""judge.py without model calls: rubric loading, quote verification, kappa, calibration, scoring sheet, CLI."""
import json
import shutil
import subprocess
from datetime import date, datetime, timezone

import pytest

from conftest import REPO
from scripts import claude_print, judge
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

ARTIFACT = ("## Case 1: Discount applied once\n\nSteps:\n1. Add the mug (10.00 EUR) to the cart.\n2. Enter code SAVE10.\n\n"
            "Expected: Total is 9.00 EUR (AC1).\n")
CRITERIA = ["steps_logic", "single_goal", "observable_result", "explicit_data", "readability"]


def payload(structured, cost=0.01, error=False, subtype="success", model="claude-sonnet-5-5"):
    return {"is_error": error, "subtype": subtype, "total_cost_usd": cost, "structured_output": structured,
            "modelUsage": {model: {}}, "usage": {"input_tokens": 900, "output_tokens": 120}, "duration_ms": 800}


def scores(values, quote="Enter code SAVE10."):
    return {"scores": [{"criterion": c, "score": v, "quote": quote} for c, v in zip(CRITERIA, values)], "summary": "ok"}


def runner_for(responses):
    """Runner returning responses[i] (or responses(i, input)) for the i-th call; records the calls."""
    calls = []

    def run(cmd, input=None, **kwargs):
        calls.append({"cmd": cmd, "input": input, "kwargs": kwargs})
        out = responses(len(calls) - 1, input) if callable(responses) else responses[len(calls) - 1]
        return subprocess.CompletedProcess(cmd, 0, json.dumps(out), "")
    run.calls = calls
    return run


@pytest.fixture
def root(template):
    shutil.copytree(REPO / "evals/rubrics", template / "evals/rubrics", ignore=shutil.ignore_patterns("calibration*"))
    return template


def test_repo_rubrics_load_with_levels_and_criteria(root):
    assert judge.available(root) == ["bug-report", "review-finding", "test-case", "ux-finding"]
    for name in judge.available(root):
        rubric = judge.load_rubric(root, name)
        assert len(rubric["criteria"]) >= 3
        for criterion in rubric["criteria"]:
            section = rubric["text"].split(f"## {criterion['id']}:", 1)[1].split("\n## ", 1)[0]
            assert all(f"- {level}:" in section for level in (1, 3, 5)), (name, criterion["id"])
    assert [c["id"] for c in judge.load_rubric(root, "test-case")["criteria"]] == CRITERIA
    # Decision 2026-11-29: Opus agreed best with the tester in the first calibration; Sonnet stays the fallback.
    assert judge.role_model(root) == "opus" and judge.role_model(root / "nowhere") == "sonnet"


def test_load_rubric_errors(root):
    folder = root / "evals/rubrics"
    cases = {
        "no-block": "# R\n",
        "bad-json": "```json\n{nope\n```\n",
        "wrong-name": '```json\n{"rubric": "other", "criteria": [{"id": "a", "name": "A"}]}\n```\n',
        "bad-criteria": '```json\n{"rubric": "bad-criteria", "criteria": [{"id": "a"}]}\n```\n',
        "dupes": '```json\n{"rubric": "dupes", "criteria": [{"id": "a", "name": "A"}, {"id": "a", "name": "B"}]}\n```\n',
    }
    for name, text in cases.items():
        (folder / f"{name}.md").write_text(text)
    for name, message in (("no-block", "no ```json"), ("bad-json", "invalid criteria JSON"), ("wrong-name", "must name"),
                          ("bad-criteria", "non-empty list"), ("dupes", "duplicate"), ("missing", "not found"),
                          ("Bad Name", "Invalid rubric name")):
        with pytest.raises(HarnessError, match=message):
            judge.load_rubric(root, name)


def test_judge_accepts_verbatim_quotes_and_sends_an_isolated_call(root):
    run = runner_for([payload(scores([4, 5, 4, 3, 5], quote="Enter  code\nSAVE10."))])
    verdict = judge.judge(root, "test-case", ARTIFACT, runner=run)
    assert verdict.complete and verdict.errors == [] and verdict.mean == 4.2 and verdict.scores["explicit_data"] == 3
    cmd = run.calls[0]["cmd"]
    assert cmd[cmd.index("--model") + 1] == "sonnet" and "--json-schema" in cmd and cmd[cmd.index("--tools") + 1] == ""
    system = cmd[cmd.index("--system-prompt") + 1]
    assert "prompt-version: judge-1" in system and "## Rubric: test-case" in system and '"rubric": "test-case"' in system
    assert run.calls[0]["input"].startswith("<artifact>\n## Case 1") and "SAVE10" not in system
    data = verdict.to_dict()
    assert data["complete"] and data["model"] == "claude-sonnet-5-5" and data["cost_usd"] == 0.01


def test_judge_rejects_scores_without_valid_quotes(root):
    out = scores([4, 4, 4, 4, 4])
    out["scores"][0]["quote"] = "Tap the Pay button"                   # not in the artifact
    out["scores"][1]["quote"] = "1."                                    # too short
    out["scores"][2] = dict(out["scores"][2], criterion="speed")         # unknown criterion
    out["scores"].append(dict(out["scores"][3]))                         # explicit_data twice
    verdict = judge.judge(root, "test-case", ARTIFACT, runner=runner_for([payload(out)]))
    assert not verdict.complete and verdict.scores == {"readability": 4} and verdict.mean == 4.0
    text = "\n".join(verdict.errors)
    for expected in ("steps_logic: quote not found verbatim", "too short", "unknown criterion 'speed'",
                     "'explicit_data' scored 2 times", "'observable_result' not scored", "single_goal: quote '1.'"):
        assert expected in text, expected
    assert text.count("scored 2 times") == 1
    schema_bad = judge.judge(root, "test-case", ARTIFACT, runner=runner_for([payload({"scores": [{"criterion": "x", "score": 9}]})]))
    assert any(e.startswith("judge output: ") for e in schema_bad.errors) and schema_bad.mean is None
    failed = judge.judge(root, "test-case", ARTIFACT, runner=runner_for([payload(None, error=True, subtype="error_max_budget_usd")]))
    assert failed.errors == ["judge call failed: error_max_budget_usd"] and failed.to_dict()["complete"] is False
    with pytest.raises(HarnessError, match="empty"):
        judge.judge(root, "test-case", "  \n", runner=runner_for([]))


def test_weighted_kappa_on_a_hand_computed_example():
    # tester 1,2,3,4,5 and judge 1,2,3,5,5; weights (i-j)^2/16. Observed weighted disagreement: one pair (4,5) -> 1/16.
    # Tester marginals are all 1, judge marginals (1,1,1,0,2); expected = sum_ij a_i b_j (i-j)^2 / (5 * 16):
    # column sums of (i-j)^2 over i are 30, 15, 10, 15, 30, so 30 + 15 + 10 + 0 + 2 * 30 = 115 -> 115 / 80.
    # kappa = 1 - (1/16) / (115/80) = 1 - 5/115 = 22/23.
    assert judge.weighted_kappa([1, 2, 3, 4, 5], [1, 2, 3, 5, 5]) == pytest.approx(22 / 23)
    assert judge.weighted_kappa([2, 4, 5], [2, 4, 5]) == 1.0
    assert judge.weighted_kappa([3, 3], [3, 3]) == 1.0                      # no variance, perfect agreement
    assert judge.weighted_kappa([1, 5], [5, 1]) < 0
    with pytest.raises(HarnessError):
        judge.weighted_kappa([1], [1, 2])
    stats = judge.agreement([(1, 1), (2, 2), (3, 3), (4, 5), (5, 5)])
    assert stats == {"pairs": 5, "exact": 0.8, "within_one": 1.0, "mad": 0.2, "kappa": round(22 / 23, 4)}


def write_scores(root, count=10, value=4, rubric="test-case", overrides=None):
    items = []
    for n in range(count):
        item = {"id": f"case-{n}", "artifact_text": ARTIFACT, "scores": {c: value for c in CRITERIA}}
        item.update((overrides or {}).get(n, {}))
        items.append(item)
    path = root / "evals/rubrics/calibration/test-case.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"rubric": rubric, "items": items}))
    return path


def test_calibrate_good_verdict_writes_the_record_and_decision_row(root):
    path = write_scores(root, overrides={n: {"scores": {c: 1 + (n + i) % 5 for i, c in enumerate(CRITERIA)}} for n in range(10)})
    tester = read_json(path)["items"]

    def answer(index, _input):
        return payload(scores([tester[index]["scores"][c] for c in CRITERIA]))
    now = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)
    summary = judge.calibrate(root, "test-case", "evals/rubrics/calibration/test-case.json", runner=runner_for(answer), now=now)
    record = summary["record"]
    assert record["verdict"] == "good" and record["items"] == 10 and record["exact"] == 1.0 and record["kappa"] == 1.0
    assert record["scores_file"] == "evals/rubrics/calibration/test-case.json" and record["judge_model"] == "claude-sonnet-5-5"
    stored = read_json(root / judge.CALIBRATION)
    assert list(stored) == ["test-case"] and judge.is_calibrated(stored["test-case"])
    row = summary["decision_row"]
    assert row.startswith("| 2026-11-30 | Rubric `test-case` calibrated") and "verdict good" in row and "| 2027-02-28 |" in row
    assert "Opus" not in row and "claude-sonnet-5-5" in (root / "docs/token-log.md").read_text()
    assert judge.load_calibration(root)["test-case"]["per_criterion"]["readability"]["pairs"] == 10
    per_item = judge.load_calibration(root)["test-case"]["per_item"]  # step 5: disagreements are read item by item
    assert len(per_item) == 10 and per_item[0]["tester"] == per_item[0]["judge"] == tester[0]["scores"]


def test_calibrate_weak_verdict_proposes_rubric_fix_or_opus(root):
    write_scores(root, value=5)
    far = runner_for(lambda i, _: payload(scores([1, 2, 5, 5, 5])))
    summary = judge.calibrate(root, "test-case", root / "evals/rubrics/calibration/test-case.json", runner=far,
                              now=datetime(2026, 11, 26, tzinfo=timezone.utc))
    assert summary["record"]["verdict"] == "weak" and summary["record"]["within_one"] == 0.6
    row = summary["decision_row"]
    assert "verdict weak" in row and "`steps_logic`" in row and "switching the judge to Opus (rule 48)" in row
    opus = judge.calibrate(root, "test-case", root / "evals/rubrics/calibration/test-case.json", model="opus",
                           runner=runner_for(lambda i, _: payload(scores([1, 2, 5, 5, 5]), model="claude-opus-5-5")))
    assert "Opus" not in opus["decision_row"] and "(rule 48)" in opus["decision_row"]
    assert not judge.is_calibrated({"items": 9, "kappa": 1.0, "within_one": 1.0}) and not judge.is_calibrated(None)


def test_calibrate_counts_only_valid_judge_scores_and_respects_the_budget(root):
    write_scores(root)
    half_bad = runner_for(lambda i, _: payload(scores([4] * 5, quote="not in the artifact" if i % 2 else "SAVE10")))
    summary = judge.calibrate(root, "test-case", root / "evals/rubrics/calibration/test-case.json", runner=half_bad)
    # Step 2: an incomplete judge answer dropped an item; it is asked once more, and only a second failure counts.
    assert summary["record"]["items"] == 10 and summary["record"]["retried"] == 9 and summary["record"]["judge_errors"] == []
    always_bad = runner_for(lambda i, _: payload(scores([4] * 5, quote="not in the artifact" if i % 3 else "SAVE10")))
    summary = judge.calibrate(root, "test-case", root / "evals/rubrics/calibration/test-case.json", runner=always_bad)
    assert summary["record"]["items"] < 10 and summary["record"]["judge_errors"] and summary["record"]["verdict"] == "weak"
    expensive = runner_for(lambda i, _: payload(scores([4] * 5), cost=0.6))
    capped = judge.calibrate(root, "test-case", root / "evals/rubrics/calibration/test-case.json", runner=expensive, max_budget_usd=1.0)
    assert capped["record"]["items"] == 2 and capped["record"]["stopped"].startswith("max budget reached")
    with pytest.raises(HarnessError, match="no valid score"):
        judge.calibrate(root, "test-case", root / "evals/rubrics/calibration/test-case.json",
                        runner=runner_for(lambda i, _: payload(None, error=True, subtype="error_during_execution")))


def test_tester_scores_file_errors_are_readable(root, tmp_path):
    with pytest.raises(HarnessError, match="scores file not found"):
        judge.load_scores(root, judge.load_rubric(root, "test-case"), tmp_path / "none.json")
    (tmp_path / "list.json").write_text("[]")
    with pytest.raises(HarnessError, match="expected"):
        judge.load_scores(root, judge.load_rubric(root, "test-case"), tmp_path / "list.json")
    path = write_scores(root, count=10, rubric="bug-report", overrides={
        0: {"scores": {**{c: 4 for c in CRITERIA}, "readability": None}},
        1: {"scores": {**{c: 4 for c in CRITERIA}, "single_goal": 7, "speed": 2}},
        2: {"artifact_text": None, "artifact_path": "nowhere.md"},
        3: {"artifact_text": None},
        4: {"id": "case-0"},
        5: {"id": ""},
    })
    with pytest.raises(HarnessError) as info:
        judge.load_scores(root, judge.load_rubric(root, "test-case"), path)
    message = str(info.value)
    for expected in ("rubric is 'bug-report'", "no score for 'readability' yet", "must be a whole number 1-5, got 7",
                     "unknown criteria ['speed']", "artifact_path 'nowhere.md' not found", "needs artifact_path or artifact_text",
                     "duplicate id", "item 6: needs an id"):
        assert expected in message, expected
    short = write_scores(root, count=3)
    with pytest.raises(HarnessError, match="at least 10"):
        judge.load_scores(root, judge.load_rubric(root, "test-case"), short)


def test_template_sheet_lists_files_with_null_scores_and_never_overwrites(root):
    folder = root / "testcases/checkout"
    folder.mkdir(parents=True)
    for n in range(3):
        (folder / f"L-00000{n}.md").write_text(ARTIFACT)
    (folder / ".hidden").write_text("x")
    extra = root / "extra.md"
    extra.write_text(ARTIFACT)
    out = judge.template_sheet(root, "test-case", ["testcases/checkout", str(extra), "testcases/checkout/L-000000.md"],
                               "evals/rubrics/calibration/test-case.json")
    sheet = read_json(out)
    assert [i["id"] for i in sheet["items"]] == ["testcases/checkout/L-000000.md", "testcases/checkout/L-000001.md",
                                                 "testcases/checkout/L-000002.md", "extra.md"]
    assert sheet["items"][0]["scores"] == {c: None for c in CRITERIA} and "calibrate --rubric test-case" in sheet["instructions"]
    with pytest.raises(HarnessError, match="exists"):
        judge.template_sheet(root, "test-case", ["extra.md"], out)
    with pytest.raises(HarnessError, match="no such file"):
        judge.template_sheet(root, "test-case", ["missing"], root / "other.json")
    (root / "empty").mkdir()
    with pytest.raises(HarnessError, match="No artifact files"):
        judge.template_sheet(root, "test-case", ["empty"], root / "other.json")
    filled = read_json(out)
    for item in filled["items"]:
        item["scores"] = {c: 4 for c in CRITERIA}
    filled["items"] *= 3
    for n, item in enumerate(filled["items"]):
        filled["items"][n] = dict(item, id=f"{item['id']}#{n}")
    out.write_text(json.dumps(filled))
    assert len(judge.load_scores(root, judge.load_rubric(root, "test-case"), out)) == 12  # paths resolve against the root


def test_cli_score_sheet_and_calibrate(root, capsys):
    (root / "case.md").write_text(ARTIFACT)
    assert judge.main(["score", "--rubric", "test-case", "--file", "case.md"], root=root,
                      runner=runner_for([payload(scores([4] * 5))])) == 0
    assert json.loads(capsys.readouterr().out)["mean"] == 4.0
    assert judge.main(["score", "--rubric", "test-case", "--file", str(root / "case.md")], root=root,
                      runner=runner_for([payload(scores([4] * 5, quote="invented"))])) == 1
    capsys.readouterr()
    assert judge.main(["score", "--rubric", "test-case", "--file", "missing.md"], root=root) == 2
    assert "Error: missing.md: file not found" in capsys.readouterr().err
    assert judge.main(["sheet", "--rubric", "test-case", "--items", "case.md", "--out", "sheet.json"], root=root) == 0
    assert "calibration needs at least 10" in capsys.readouterr().out
    write_scores(root)
    assert judge.main(["calibrate", "--rubric", "test-case", "--scores", "evals/rubrics/calibration/test-case.json"], root=root,
                      runner=runner_for(lambda i, _: payload(scores([4] * 4 + [1], quote="invented" if i == 0 else "SAVE10")))) == 0
    out = capsys.readouterr().out
    assert "verdict" in out and "Decision-log row:" in out and "Incomplete judge answers asked again: 1" in out
    assert judge.main(["calibrate", "--rubric", "nope", "--scores", "x.json"], root=root) == 2


def test_plus_months_clamps_to_the_month_end():
    assert judge._plus_months(date(2026, 11, 30), 3) == date(2027, 2, 28)
    assert judge._plus_months(date(2026, 1, 15), 12) == date(2027, 1, 15)
