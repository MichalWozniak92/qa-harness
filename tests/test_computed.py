import json
import subprocess
import sys
from datetime import date
from decimal import Decimal

import pytest

from conftest import REPO, write_json
from scripts.common import HarnessError
from scripts.test_design import computed

TOTAL = {"expression": "round_money(price * qty * (1 - discount_pct / 100))",
         "inputs": {"price": "19.99", "qty": 3, "discount_pct": 10}, "unit": "EUR"}


def registry():
    return {"schema_version": 1, "source_key": "SHOP-12", "requirements": [
        {"id": "SHOP-12-AC1", "status": "accepted", "text": "Cart lists items"},
        {"id": "SHOP-12-AC2", "status": "accepted", "computed_values": {
            "total": TOTAL,
            "deadline": {"expression": "add_days(ordered, return_days)", "inputs": {"ordered": "2026-11-26", "return_days": 14}}}},
        {"id": "SHOP-12-AC3", "status": "outdated", "superseded_by": "SHOP-12-AC2",
         "computed_values": {"total": {"expression": "price * qty", "inputs": {"price": 1, "qty": 2}}}},
        {"id": "SHOP-12-AC4", "status": "removed", "computed_values": {"x": {"expression": "1"}}},
        {"id": "SHOP-12-AC5", "status": "ASSUMPTION", "computed_values": {"limit": {"expression": "max(a, b)", "inputs": {"a": 3, "b": 5}}}},
    ]}


def test_total_from_the_brief():
    assert computed.evaluate(TOTAL["expression"], TOTAL["inputs"]) == Decimal("53.97")


def test_decimal_arithmetic_has_no_float_drift():
    assert computed.evaluate("0.1 + 0.2") == Decimal("0.3")
    assert computed.evaluate("a + b", {"a": 0.1, "b": 0.2}) == Decimal("0.3")
    assert computed.evaluate("1_000 * 2") == Decimal("2000") and computed.evaluate("0x10") == 16
    assert computed.evaluate("10 / 4") == Decimal("2.5")
    assert computed.evaluate("2 ** 10") == 1024 and computed.evaluate("-x", {"x": 2}) == -2 and computed.evaluate("+x", {"x": 2}) == 2


def test_floor_division_and_modulo_follow_python_semantics():
    assert computed.evaluate("-7 // 2") == -4 and computed.evaluate("-7 % 2") == 1
    assert computed.evaluate("7 % -2") == -1 and computed.evaluate("7 // 2") == 3 and computed.evaluate("6 % 3") == 0


def test_rounding_functions():
    assert computed.evaluate("round_money(2.345)") == Decimal("2.35")  # half up
    assert computed.evaluate("round_money(2.5, places=0)") == Decimal("3")
    assert computed.evaluate("round_money(2.3456, 3)") == Decimal("2.346")
    assert computed.evaluate("round(2.345, 2)") == Decimal("2.34")  # half even, like Python
    assert computed.evaluate("round(2.5)") == Decimal("2")
    assert computed.evaluate("ceil(1.01)") == 2 and computed.evaluate("floor(-1.5)") == -2
    assert computed.evaluate("abs(-3.5)") == Decimal("3.5")
    assert computed.evaluate("min(3, 1, 2)") == 1 and computed.evaluate("max(3, 1, 2)") == 3


def test_dates_and_comparisons():
    assert computed.evaluate("add_days(d, 30)", {"d": "2026-01-31"}) == date(2026, 3, 2)
    assert computed.evaluate("add_days('2026-03-01', -1)") == date(2026, 2, 28)
    assert computed.evaluate("days_between('2026-01-01', '2026-03-01')") == 59
    assert computed.evaluate("max(a, b)", {"a": "2026-01-01", "b": "2026-02-01"}) == date(2026, 2, 1)
    assert computed.evaluate("1 < 2 <= 2") is True and computed.evaluate("1 < 2 > 3") is False
    assert computed.evaluate("a != b", {"a": 1, "b": 1}) is False and computed.evaluate("a == b", {"a": "1.0", "b": 1}) is True
    assert computed.evaluate("x >= y", {"x": "2026-01-02", "y": "2026-01-01"}) is True


@pytest.mark.parametrize("expression, message", [
    ("x.real", "attribute access"),
    ("x[0]", "subscripts"),
    ("__import__('os')", "Only these functions"),
    ("open('f')", "Only these functions"),
    ("(lambda: 1)()", "Only these functions"),
    ("lambda: 1", "lambdas"),
    ("[i for i in x]", "comprehensions"),
    ("x and y", "and/or"),
    ("1 if x else 2", "conditional expressions"),
    ("(y := 1)", "assignments"),
    ("{1: 2}", "Dict"),
    ("unknown + 1", "Unknown name 'unknown'"),
    ("round_money", "must be called"),
    ("True", "Only numbers and dates"),
    ("1j", "Only numbers and dates"),
    ("'abc'", "Only YYYY-MM-DD"),
    ("1 << 2", "operator"),
    ("not x", "operator"),
    ("1 in x", "this comparison"),
    ("'2026-01-01' + 1", "Arithmetic needs numbers"),
    ("1 < '2026-01-01'", "two numbers or two dates"),
    ("min(1, '2026-01-01')", "all numbers or all dates"),
    ("round_money(1, places=-1)", "cannot be negative"),
    ("round(1, 1.5)", "whole number"),
    ("round(1, n=2)", "no keyword argument 'n'"),
    ("abs(1, 2)", "takes 1 argument"),
    ("min()", "takes 1 or more arguments"),
    ("round_money()", "takes 1 to 2 arguments"),
    ("days_between(1, 2)", "needs two dates"),
    ("add_days(1, 2)", "needs a date first"),
    ("add_days('2026-01-01', 0.5)", "whole number"),
    ("add_days('9999-12-31', 1)", "supported date range"),
    ("1 / 0", "Division by zero"),
    ("0 / 0", "Invalid arithmetic"),
    ("(-1) ** 0.5", "Invalid arithmetic"),
    ("10 ** 1000000", "Invalid arithmetic"),
    ("1 <", "Invalid expression"),
    ("", "non-empty string"),
    ("1" + "+1" * 1000, "longer than"),
])
def test_unsafe_or_invalid_expressions_are_rejected(expression, message):
    with pytest.raises(HarnessError, match=message):
        computed.evaluate(expression, {"x": 1, "y": 2})


def test_deep_nesting_is_rejected():
    with pytest.raises(HarnessError, match="nested too deeply|Invalid expression"):
        computed.evaluate("-" * 1500 + "1")


@pytest.mark.parametrize("inputs, message", [
    ({"x": True}, "not True"),
    ({"x": None}, "not None"),
    ({"x": "abc"}, "number or a YYYY-MM-DD"),
    ({"x": "2026-02-30"}, "number or a YYYY-MM-DD"),
    ({"x": [1]}, "not list"),
    ({"x": "NaN"}, "finite"),
    ([1], "inputs must be an object"),
])
def test_invalid_inputs(inputs, message):
    with pytest.raises(HarnessError, match=message):
        computed.evaluate("x", inputs)


def test_format_value():
    assert computed.format_value(Decimal("1E+3")) == "1000"
    assert computed.format_value(Decimal("-0.00")) == "0.00"
    assert computed.format_value(date(2026, 11, 26)) == "2026-11-26"
    assert computed.format_value(True) == "true" and computed.format_value(False) == "false"


def test_compute_requirement_and_expected_text():
    result = computed.compute_requirement(registry()["requirements"][1])
    assert list(result) == ["deadline", "total"]
    total = result["total"]
    assert total["value"] == "53.97" and total["unit"] == "EUR" and total["computed_from"] == "SHOP-12-AC2"
    assert total["expression"] == TOTAL["expression"] and total["inputs"] == TOTAL["inputs"]
    assert computed.expected_text(total) == "total = 53.97 EUR (computed from SHOP-12-AC2)"
    assert total["expected"] == computed.expected_text(total)
    assert result["deadline"]["expected"] == "deadline = 2026-12-10 (computed from SHOP-12-AC2)"
    assert computed.compute_requirement({"id": "SHOP-1-AC1"}) == {}


@pytest.mark.parametrize("requirement, message", [
    ({}, "needs an 'id'"),
    ({"id": "R-1", "computed_values": []}, "must be an object"),
    ({"id": "R-1", "computed_values": {"t": {"inputs": {}}}}, "R-1 t: needs an 'expression'"),
    ({"id": "R-1", "computed_values": {"t": {"expression": "1", "unit": 5}}}, "unit must be text"),
    ({"id": "R-1", "computed_values": {"t": {"expression": "a + 1"}}}, "R-1 t: Unknown name 'a'"),
])
def test_invalid_requirements(requirement, message):
    with pytest.raises(HarnessError, match=message):
        computed.compute_requirement(requirement)


def test_compute_registry_skips_inactive_requirements():
    result = computed.compute_registry(registry())
    assert result["source_key"] == "SHOP-12"
    assert list(result["values"]) == ["SHOP-12-AC2", "SHOP-12-AC5"]
    assert result["values"]["SHOP-12-AC5"]["limit"]["status"] == "ASSUMPTION"
    assert result["skipped"] == [{"id": "SHOP-12-AC3", "status": "outdated"}, {"id": "SHOP-12-AC4", "status": "removed"}]
    one = computed.compute_registry(registry(), "SHOP-12-AC2")
    assert list(one["values"]) == ["SHOP-12-AC2"] and one["skipped"] == []


@pytest.mark.parametrize("requirement_id, message", [
    ("SHOP-12-AC9", "not in the registry"),
    ("SHOP-12-AC3", "outdated \\(superseded by SHOP-12-AC2\\)"),
    ("SHOP-12-AC4", "is removed; compute"),
    ("SHOP-12-AC1", "has no computed_values"),
])
def test_compute_registry_by_id_errors(requirement_id, message):
    with pytest.raises(HarnessError, match=message):
        computed.compute_registry(registry(), requirement_id)


def test_compute_registry_needs_requirements():
    for bad in ({}, [], {"requirements": {}}):
        with pytest.raises(HarnessError, match="'requirements' list"):
            computed.compute_registry(bad)


def test_cli(tmp_path, capsys):
    path = write_json(tmp_path / "SHOP-12.json", registry())
    assert computed.main(["--registry", str(path), "--id", "SHOP-12-AC2"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["values"]["SHOP-12-AC2"]["total"]["expected"] == "total = 53.97 EUR (computed from SHOP-12-AC2)"
    assert computed.main(["--registry", str(path)]) == 0
    assert len(json.loads(capsys.readouterr().out)["skipped"]) == 2
    assert computed.main(["--registry", str(path), "--id", "SHOP-12-AC3"]) == 2
    assert capsys.readouterr().err.startswith("Error: SHOP-12-AC3 is outdated")
    assert computed.main(["--registry", str(tmp_path / "missing.json")]) == 2
    assert "file not found" in capsys.readouterr().err


def test_runs_as_a_script(tmp_path):
    path = write_json(tmp_path / "SHOP-12.json", registry())
    proc = subprocess.run([sys.executable, str(REPO / "scripts/test_design/computed.py"), "--registry", str(path)],
                          capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["values"]["SHOP-12-AC2"]["total"]["value"] == "53.97"
