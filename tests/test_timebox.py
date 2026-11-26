import json
import subprocess
import sys

import pytest

from conftest import REPO, write_json
from scripts.common import HarnessError
from scripts.test_design import timebox


def case(case_id, priority, minutes, **extra):
    return {"id": case_id, "title": f"Case {case_id}", "priority": priority, "estimate_minutes": minutes, **extra}


CASES = [
    case("L-p2low", "P2", 5, area="profile", ac="SHOP-3-AC1"),
    case("L-p1high", "P1", 20, risk_weight="high", area="checkout", ac="SHOP-1-AC2"),
    case("L-p0b", "P0", 15),
    case("L-p0a", "P0", 15),
    case("L-crit", "P1", 10, critical_path=True),
    case("L-p2high", "P2", 10, risk_weight="high", suite="payments", basis="SHOP-2-AC1"),
    case("L-p1med", "P1", 10),
]


def ids(items):
    return [item["id"] for item in items]


def test_order_without_limits_cuts_nothing():
    result = timebox.fit(CASES)
    assert ids(result["kept"]) == ["L-crit", "L-p0a", "L-p0b", "L-p1high", "L-p2high", "L-p1med", "L-p2low"]
    assert result["cut"] == [] and result["fits"] is True
    assert result["total_cases"] == 7 and result["total_minutes"] == result["kept_minutes"] == 85
    assert result["cut_minutes"] == 0
    assert "nothing is cut" in result["order_rationale"][1]
    assert result["order_rationale"][2] == "1. L-crit (critical path, P1, medium risk, 10 min): kept"
    assert timebox.fit(list(reversed(CASES))) == result  # deterministic, independent of input order


def test_time_box_keeps_the_risk_order_prefix():
    result = timebox.fit(CASES, time_box_minutes=65)
    assert ids(result["kept"]) == ["L-crit", "L-p0a", "L-p0b", "L-p1high"]
    assert result["kept_minutes"] == 60 and result["cut_minutes"] == 25 and result["fits"] is True
    # L-p2low (5 min) would still fit, but it is lower risk than the cut L-p2high, so it is cut too
    assert ids(result["cut"]) == ["L-p2high", "L-p1med", "L-p2low"]
    assert result["cut"][0] == {"id": "L-p2high", "title": "Case L-p2high", "area": "payments", "ac": "SHOP-2-AC1",
                                "weight": "high", "risk": "Not tested: Case L-p2high; remaining risk in payments (SHOP-2-AC1)"}
    assert result["cut"][1]["area"] == "unspecified area" and result["cut"][1]["ac"] == ""
    assert result["cut"][1]["risk"] == "Not tested: Case L-p1med; remaining risk in unspecified area"
    assert result["cut"][2]["weight"] == "low" and result["cut"][2]["area"] == "profile"
    assert any("from L-p2high on: L-p2high (10 min) would bring the total to 70 min, over the time box of 65 min" in line
               for line in result["order_rationale"])
    assert result["order_rationale"][-1] == "7. L-p2low (P2, low risk, 5 min): cut"


def test_suite_and_basis_are_used_for_cut_risk():
    result = timebox.fit(CASES, scenario_limit=3)
    assert ids(result["kept"]) == ["L-crit", "L-p0a", "L-p0b"]
    cut = {item["id"]: item for item in result["cut"]}
    assert cut["L-p2high"]["area"] == "payments" and cut["L-p2high"]["ac"] == "SHOP-2-AC1"
    assert any("scenario limit of 3 cases is reached" in line for line in result["order_rationale"])
    assert "Limits: scenario limit 3 cases." in result["order_rationale"]


def test_p0_and_critical_path_are_never_cut_silently():
    result = timebox.fit(CASES, time_box_minutes=30, scenario_limit=2)
    assert ids(result["kept"]) == ["L-crit", "L-p0a", "L-p0b"]
    assert result["fits"] is False and result["kept_minutes"] == 40
    assert len(result["cut"]) == 4
    explanation = next(line for line in result["order_rationale"] if line.startswith("P0 and critical-path"))
    assert "need 40 min, over the time box of 30 min" in explanation
    assert "are 3 cases, over the scenario limit of 2" in explanation
    only_time = timebox.fit(CASES, time_box_minutes=30)
    assert only_time["fits"] is False and len(only_time["cut"]) == 4


def test_unestimated_cases_and_float_minutes():
    cases = [case("L-a", "P1", None), case("L-b", "P2", 2.5), case("L-c", "P2", 0.5)]
    result = timebox.fit(cases)
    assert result["unestimated"] == ["L-a"] and result["total_minutes"] == 3
    assert result["order_rationale"][2] == "1. L-a (P1, medium risk, no estimate): kept"
    with pytest.raises(HarnessError, match="L-a has no estimate_minutes"):
        timebox.fit(cases, time_box_minutes=10)
    half = timebox.fit(cases[1:], time_box_minutes=2.5)
    assert half["kept_minutes"] == 0.5 and half["cut_minutes"] == 2.5


@pytest.mark.parametrize("cases, kwargs, message", [
    ({}, {}, "cases must be a list"),
    (["x"], {}, "Case 1 must be an object"),
    ([{"title": "t"}], {}, "Case 1 needs an 'id'"),
    ([case("L-a", "P1", 1), case("L-a", "P1", 1)], {}, "listed twice"),
    ([{"id": "L-a", "priority": "P1"}], {}, "needs a 'title'"),
    ([case("L-a", "P3", 1)], {}, "priority must be one of"),
    ([case("L-a", "P1", 1, risk_weight="huge")], {}, "risk_weight must be one of"),
    ([case("L-a", "P1", -1)], {}, "estimate_minutes must be a number"),
    ([case("L-a", "P1", True)], {}, "estimate_minutes must be a number"),
    ([], {"time_box_minutes": 0}, "time_box_minutes must be a positive number"),
    ([], {"time_box_minutes": "60"}, "time_box_minutes must be a positive number"),
    ([], {"scenario_limit": 2.5}, "scenario_limit must be a positive whole number"),
])
def test_invalid_input(cases, kwargs, message):
    with pytest.raises(HarnessError, match=message):
        timebox.fit(cases, **kwargs)


def test_fit_document_accepts_a_plan_or_a_list():
    plan = {"schema_version": 1, "time_box_minutes": 40, "cases": CASES}
    assert timebox.fit_document(plan)["time_box_minutes"] == 40
    assert timebox.fit_document(plan, time_box_minutes=100)["cut"] == []
    assert timebox.fit_document({"cases": CASES, "scenario_limit": 4})["scenario_limit"] == 4
    assert timebox.fit_document(CASES, scenario_limit=1)["fits"] is False
    with pytest.raises(HarnessError, match="'cases' list"):
        timebox.fit_document({"cases": "nope"})


def test_cli(tmp_path, capsys):
    plan = write_json(tmp_path / "plan.json", {"time_box_minutes": 55, "cases": CASES})
    assert timebox.main(["--plan", str(plan)]) == 0
    assert len(json.loads(capsys.readouterr().out)["cut"]) == 4
    listing = write_json(tmp_path / "cases.json", CASES)
    assert timebox.main(["--plan", str(listing), "--time-box", "200", "--limit", "5"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert len(out["kept"]) == 5 and out["scenario_limit"] == 5
    assert timebox.main(["--plan", str(tmp_path / "missing.json")]) == 2
    assert capsys.readouterr().err.startswith("Error: ")
    bad = write_json(tmp_path / "bad.json", {"plan": []})
    assert timebox.main(["--plan", str(bad)]) == 2
    assert "'cases' list" in capsys.readouterr().err


def test_runs_as_a_script(tmp_path):
    listing = write_json(tmp_path / "cases.json", CASES)
    proc = subprocess.run([sys.executable, str(REPO / "scripts/test_design/timebox.py"), "--plan", str(listing),
                           "--limit", "2"], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["fits"] is False
