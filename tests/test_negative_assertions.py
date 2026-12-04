"""Negative assertions at gate 27: a quoted text the expected result says is absent refuses a PASS when a valid tree
holds it, and its absence alone never fails nor proves a PASS (validate_evidence.py, 0.5.10)."""
import json
from datetime import timedelta

import pytest

from conftest import write_json
from scripts import evidence_names, state, validate_evidence
from scripts.common import HarnessError, iso, now_utc, read_json

BUILD = "1.0.1 (22)"
RUN_ID = "20261204T101010Z-ab12"
CASE = "L-1a2b3c"
CONSENT = ("The consent banner appears over Welcome. No app-drawn consent dialog titled 'Privacy preferences' with "
           "'Save selection' appears before or after it.")


def _tree(run_dir, case_id, texts, label="pass"):
    nodes = [{"type": "android.widget.TextView", "label": t} for t in texts]
    stem = evidence_names.stem(case_id, run_dir.name, "android", label)
    (run_dir / "a11y").mkdir(parents=True, exist_ok=True)
    (run_dir / "screenshots").mkdir(parents=True, exist_ok=True)
    write_json(run_dir / "a11y" / f"{stem}.json", {"captured_at": iso(), "case_id": case_id, "platform": "android",
                                                   "target": "phone", "build": BUILD, "tree": {"data": {"nodes": nodes}}})
    (run_dir / "screenshots" / f"{stem}.png").write_bytes(b"png-" + stem.encode())
    return [f"screenshots/{stem}.png", f"a11y/{stem}.json"]


def _check(run_dir, case, *trees):
    evidence = [rel for i, texts in enumerate(trees) for rel in _tree(run_dir, CASE, texts, f"s{i}")]
    scenario = {"id": CASE, "platform": "android", "status": "PASS", "executed_by": "agent", "evidence": evidence,
                "build": BUILD, "timing": {"start": iso(now_utc() - timedelta(seconds=30)),
                                           "end": iso(now_utc() + timedelta(seconds=30))}}
    return validate_evidence.check_scenario(run_dir, scenario, case, run_dir.name, {})


@pytest.fixture
def run(tmp_path):
    return tmp_path / RUN_ID


@pytest.mark.parametrize("expected, texts", [
    (CONSENT, [("Privacy preferences", True), ("Save selection", True)]),
    ("The banner shows 'Accept all', but 'Settings' is not shown.", [("Accept all", False), ("Settings", True)]),
    ("'Saved' disappears and 'Done' shows.", [("Saved", True), ("Done", False)]),
    ("The list shows 'Today' instead of 'Yesterday'.", [("Today", False), ("Yesterday", True)]),
    ("The screen shows 'Welcome' without 'Sign in'.", [("Welcome", False), ("Sign in", True)]),
    ("Neither 'Retry' nor 'Cancel' appears.", [("Retry", True), ("Cancel", True)]),
    ("'Home' does not show 'Dark mode'.", [("Home", False), ("Dark mode", True)]),
    ("'Dark mode' is no longer shown on 'Settings'.", [("Dark mode", True), ("Settings", False)]),
    ("The badge 'New' doesn't appear.", [("New", True)]),
    ("The app never shows 'Rate us'.", [("Rate us", True)]),
    ("The 'Error' text can't be seen.", [("Error", True)]),
    ("The 'Privacy preferences' sheet is gone.", [("Privacy preferences", True)]),
    ("The list shows 'Today', not 'Yesterday'.", [("Today", False), ("Yesterday", True)]),
    ("No 'Retry', 'Cancel' or 'Close' appears and 'Done' shows.",
     [("Retry", True), ("Cancel", True), ("Close", True), ("Done", False)]),
    ("'Saved' and 'Synced' disappear while 'Offline' stays.", [("Saved", True), ("Synced", True), ("Offline", False)]),
    # positive clauses stay positive
    ("When no account is signed in, 'Sign in' shows.", [("Sign in", False)]),
    ("After step 4 the consent card is absent and 'Promotions & offers' shows on.", [("Promotions & offers", False)]),
    ("'Save' is not enabled and 'Promotions' is not selected.", [("Save", False), ("Promotions", False)]),
    ("Shows “Saved” and 'Done'", [("Saved", False), ("Done", False)]),
    ("The banner shows not only 'Accept all' but also 'Deny'.", [("Accept all", False), ("Deny", False)]),
])
def test_the_clause_of_a_quoted_text_decides_whether_it_is_absent(expected, texts):
    assert validate_evidence.polarity(expected)[0] == texts


def test_an_apostrophe_inside_a_word_neither_opens_nor_closes_a_quote():
    assert validate_evidence.polarity("The banner doesn't show 'Privacy preferences'.")[0] == [("Privacy preferences", True)]
    assert validate_evidence.polarity("The 'Don't allow' button shows and the user's 'Save' button is hidden.")[0] == [
        ("Don't allow", False), ("Save", True)]
    assert validate_evidence.polarity("The ‘Don’t allow’ button isn’t shown.")[0] == [("Don’t allow", True)]


def test_the_positive_prose_drops_negative_clauses_and_keeps_the_rest():
    prose = validate_evidence.polarity("The Save and continue button shows, and no error message appears.")[1]
    assert "Save and continue" in prose and "error" not in prose
    assert validate_evidence.polarity(CONSENT)[1].startswith("The consent banner appears over Welcome.")
    assert "Privacy" not in validate_evidence.polarity(CONSENT)[1]


def test_explicit_lists_win_over_the_wording():
    assert validate_evidence.classify_texts({"expected": CONSENT}) == ([], ["Privacy preferences", "Save selection"])
    case = {"expected": CONSENT, "assert_texts": ["Save selection"], "assert_absent_texts": ["Rate the app"]}
    assert validate_evidence.classify_texts(case) == (["Save selection"], ["Rate the app", "Privacy preferences"])
    # a text in both lists is asserted; the same quote asserted in one step and denied in another stays asserted
    both = {"expected": "'Saved' shows after step 2. After step 3 'Saved' disappears.", "assert_texts": ["Order updates"],
            "assert_absent_texts": ["order updates", "Offline"]}
    assert validate_evidence.classify_texts(both) == (["Order updates", "Saved"], ["Offline"])
    assert validate_evidence.assertion_texts(case) == ["Save selection"]
    assert validate_evidence.absent_texts(case) == ["Rate the app", "Privacy preferences"]


def test_absent_negative_texts_never_fail_a_correct_pass(run):
    """The real case: the tree correctly lacked both texts and the script refused the PASS."""
    undecided = _check(run, {"expected": CONSENT}, ("Accept all", "Deny"))
    assert undecided["result"] == "undecided" and not undecided["problems"]
    notes = " ".join(undecided["notes"])
    assert "texts treated as absent" in notes and "Privacy preferences; Save selection" in notes
    assert "the Verifier views the screenshot" in notes
    named = _check(run, {"expected": CONSENT}, ("Welcome", "Accept all"))  # a text of the positive sentence
    assert named["result"] == "ok" and "tree texts the expected result names: welcome" in " ".join(named["notes"])


def test_a_negative_text_in_any_valid_tree_refuses_the_pass(run):
    row = _check(run, {"expected": CONSENT}, ("Welcome",), ("Privacy preferences", "Save selection", "Cancel"))
    assert row["result"] == "fail"
    problem = next(p for p in row["problems"] if "Privacy preferences" in p)
    assert f"a11y/{CASE}-{RUN_ID}-android-s1.json" in problem and "says it is absent" in problem
    assert "read from its wording" in problem
    listed = _check(run, {"expected": "The Welcome screen shows.", "assert_absent_texts": ["Rate the app"]},
                    ("Welcome", "Rate the app"))
    problem = next(p for p in listed["problems"] if "Rate the app" in p)
    assert listed["result"] == "fail" and "read from its wording" not in problem


def test_positive_texts_behave_as_today_next_to_negatives(run):
    expected = "The banner shows 'Accept all', but 'Settings' is not shown."
    assert _check(run, {"expected": expected}, ("Accept all", "Deny"))["result"] == "ok"
    missing = _check(run, {"expected": expected}, ("Deny",))
    assert missing["result"] == "fail" and missing["problems"] == [
        "no text the expected result asserts is in the tree: Accept all"]
    both = _check(run, {"expected": expected}, ("Accept all", "Settings"))
    assert both["result"] == "fail" and any("'Settings' is in the tree" in p for p in both["problems"])
    # the case's assert_texts overrides the wording
    assert _check(run, {"expected": expected, "assert_texts": ["Settings"]}, ("Settings",))["result"] == "ok"


def test_a_negative_text_is_found_only_as_whole_words(run):
    case = {"expected": "The 'Error' banner is hidden after saving."}
    assert _check(run, case, ("No errors found",))["result"] == "undecided"
    assert _check(run, case, ("Error: try again",))["result"] == "fail"
    counted = {"expected": "'Show results (N)' is no longer shown."}
    assert _check(run, counted, ("Show results (3)",))["result"] == "fail"
    assert _check(run, counted, ("Show results",))["result"] == "undecided"


def test_tree_texts_named_in_a_negative_clause_never_confirm_a_pass(run):
    row = _check(run, {"expected": "The app starts without a consent banner."}, ("Consent banner",))
    assert row["result"] == "undecided" and "tree texts the expected result names" not in " ".join(row["notes"])
    assert _check(run, {"expected": "The consent banner shows."}, ("Consent banner",))["result"] == "ok"


def _merge_pass(run_dir, deployed, evidence):
    start, end = iso(now_utc() - timedelta(seconds=30)), iso(now_utc() + timedelta(seconds=30))
    case = {"id": "L-aaaa03", "status": "PASS", "executed_by": "agent", "evidence": evidence,
            "attempts": [{"start": start, "end": end, "status": "PASS"}]}
    result = {"schema_version": 1, "run_id": run_dir.name, "batch": 1, "executor": "exec-android", "platform": "android",
              "device": {"name": "Pixel 7", "os_version": "17", "build": BUILD}, "cases": [case],
              "returned": [], "carry_over": [], "usage": {"minutes": 3}}
    write_json(run_dir / "results/exec-android-b1.json", result)
    state.merge_result(run_dir, run_dir / "results/exec-android-b1.json", deployed)


def _propose(run_dir, deployed, update):
    write_json(run_dir / "proposals/status-1.json", {"schema_version": 1, "kind": "status", "role": "verifier",
                                                     "created_at": iso(), "payload": {"updates": [update]},
                                                     "summary": "verification"})
    return state.merge_proposal(run_dir, run_dir / "proposals/status-1.json", deployed)


def test_the_plan_lists_absent_texts_and_a_pass_whose_tree_shows_one_never_merges(exec_run, deployed):
    plan = state.load(exec_run, "plan.json", deployed)
    case = next(c for c in plan["cases"] if c["id"] == "L-aaaa03")
    case.update(expected="Settings opens and no rating prompt appears.", assert_absent_texts=["Rate the app"])
    state.save(exec_run, "plan.json", plan, deployed)  # the schema allows the list next to assert_texts
    stem = evidence_names.stem("L-aaaa03", exec_run.name, "android", "pass")
    write_json(exec_run / "a11y" / f"{stem}.json", {"captured_at": iso(), "case_id": "L-aaaa03", "platform": "android",
                                                    "build": BUILD, "tree": {"data": {"nodes": [
                                                        {"type": "android.widget.TextView", "label": "Settings"},
                                                        {"type": "android.widget.Button", "label": "Rate the app"}]}}})
    (exec_run / "screenshots" / f"{stem}.png").write_bytes(b"png-settings")
    _merge_pass(exec_run, deployed, [f"screenshots/{stem}.png", f"a11y/{stem}.json"])
    report = validate_evidence.check_run(exec_run, deployed)
    row = next(r for r in report["scenarios"] if r["id"] == "L-aaaa03")
    assert row["result"] == "fail" and "texts treated as absent (negative assertion" in " ".join(row["notes"])
    saved = read_json(exec_run / validate_evidence.OUTPUT)
    assert "Rate the app" in json.dumps(next(r for r in saved["scenarios"] if r["id"] == "L-aaaa03")["notes"])
    with pytest.raises(HarnessError, match="'Rate the app' is in the tree"):
        _propose(exec_run, deployed, {"id": "L-aaaa03", "platform": "android", "status": "PASS",
                                      "verification": {"screenshot_quality": "ok"}})
