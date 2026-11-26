import json
import subprocess
import sys

import pytest

from conftest import REPO, write_json
from scripts.common import HarnessError
from scripts.test_design import boundaries


def values(items):
    return [item["value"] for item in items]


def test_integer_two_value_boundaries_and_partitions():
    spec = {"name": "quantity", "type": "integer", "min": 1, "max": 99}
    parts = boundaries.partitions(spec)
    assert [(p["id"], p["valid"], p["representative"]) for p in parts] == [
        ("EP1", False, -10), ("EP2", True, 50), ("EP3", False, 110)]
    assert parts[0]["description"] == "below the minimum: less than 1"
    bounds = boundaries.boundary_values(spec)
    assert values(bounds) == [0, 1, 99, 100]
    assert bounds[0] == {"value": 0, "class": "EP1", "valid": False, "boundary": "min", "role": "neighbour"}
    assert bounds[1] == {"value": 1, "class": "EP2", "valid": True, "boundary": "min", "role": "boundary"}
    assert bounds[3]["class"] == "EP3" and bounds[3]["boundary"] == "max"


def test_three_value_adds_inner_neighbours():
    bounds = boundaries.boundary_values({"name": "q", "type": "integer", "min": 1, "max": 99}, three_value=True)
    assert values(bounds) == [0, 1, 2, 98, 99, 100]
    assert {b["value"]: b["role"] for b in bounds}[2] == "neighbour"


def test_min_equal_max_deduplicates_and_prefers_the_boundary_role():
    bounds = boundaries.boundary_values({"name": "q", "type": "integer", "min": 5, "max": 5}, three_value=True)
    assert values(bounds) == [4, 5, 6]
    assert [b["role"] for b in bounds] == ["neighbour", "boundary", "neighbour"]
    assert [b["class"] for b in bounds] == ["EP1", "EP2", "EP3"]
    adjacent = boundaries.boundary_values({"name": "q", "type": "integer", "min": 5, "max": 6}, three_value=True)
    assert [(b["value"], b["role"]) for b in adjacent] == [(4, "neighbour"), (5, "boundary"), (6, "boundary"), (7, "neighbour")]


def test_decimal_uses_exact_arithmetic_and_strings():
    spec = {"name": "price", "type": "decimal", "min": "0.01", "max": "999.99"}
    assert values(boundaries.boundary_values(spec, three_value=True)) == ["0.00", "0.01", "0.02", "999.98", "999.99", "1000.00"]
    parts = boundaries.partitions(spec)
    assert [p["representative"] for p in parts] == ["-0.10", "500.00", "1000.10"]
    floats = {"name": "rate", "type": "decimal", "min": 0.1, "max": 0.3, "step": 0.1}
    assert values(boundaries.boundary_values(floats, True)) == ["0.0", "0.1", "0.2", "0.3", "0.4"]
    whole = {"name": "fee", "type": "decimal", "min": 1, "step": "0.5"}
    assert values(boundaries.boundary_values(whole)) == ["0.5", "1.0"]
    assert [p["description"] for p in boundaries.partitions(whole)] == ["below the minimum: less than 1.0", "in range: 1.0 or more"]


def test_length_has_empty_class_and_samples():
    spec = {"name": "nickname", "type": "length", "min": 3, "max": 20}
    parts = boundaries.partitions(spec)
    assert [p["description"] for p in parts] == ["empty value (length 0)", "too short: lengths 1 to 2",
                                                 "in range: lengths 3 to 20", "too long: more than 20"]
    assert parts[0]["sample"] == "" and parts[0]["valid"] is False
    assert all(len(p["sample"]) == p["representative"] for p in parts)
    bounds = boundaries.boundary_values(spec)
    assert values(bounds) == [2, 3, 20, 21]
    assert all(len(b["sample"]) == b["value"] and b["sample"].isascii() for b in bounds)
    assert bounds[0]["class"] == "EP2"


def test_length_minimum_one_and_two_and_open_minimum():
    one = boundaries.boundary_values({"name": "n", "type": "length", "min": 1, "max": 3})
    assert [(b["value"], b["class"]) for b in one] == [(0, "EP1"), (1, "EP2"), (3, "EP2"), (4, "EP3")]
    two = boundaries.partitions({"name": "n", "type": "length", "min": 2, "max": 3})
    assert two[1]["description"] == "too short: length 1"
    open_min = {"name": "n", "type": "length", "max": 5}
    assert values(boundaries.boundary_values(open_min)) == [0, 5, 6]  # -1 is not a length
    assert boundaries.partitions(open_min)[0]["description"] == "in range: lengths 0 to 5"


def test_long_samples_are_left_out():
    parts = boundaries.partitions({"name": "body", "type": "length", "min": 0, "max": boundaries.SAMPLE_LIMIT})
    assert parts[-1]["sample"] is None
    assert len(boundaries.sample(40)) == 40 and boundaries.sample(boundaries.SAMPLE_LIMIT + 1) is None


def test_dates_and_open_ranges():
    spec = {"name": "delivery", "type": "date", "min": "2026-02-27", "max": "2026-03-01"}
    assert values(boundaries.boundary_values(spec, True)) == ["2026-02-26", "2026-02-27", "2026-02-28", "2026-03-01", "2026-03-02"]
    descriptions = [p["description"] for p in boundaries.partitions(spec)]
    assert descriptions[0] == "below the minimum: earlier than 2026-02-27"
    assert descriptions[2] == "above the maximum: later than 2026-03-01"
    weekly = {"name": "d", "type": "date", "max": "2026-01-10", "step": 7}
    assert values(boundaries.boundary_values(weekly)) == ["2026-01-10", "2026-01-17"]
    parts = boundaries.partitions(weekly)
    assert [(p["description"], p["representative"]) for p in parts] == [
        ("in range: 2026-01-10 or less", "2025-11-01"), ("above the maximum: later than 2026-01-10", "2026-03-28")]
    upward = boundaries.partitions({"name": "q", "type": "integer", "min": 0})
    assert [p["representative"] for p in upward] == [-11, 10]
    assert values(boundaries.boundary_values({"name": "q", "type": "integer", "min": "3", "step": 2.0})) == [1, 3]


def test_deterministic_output():
    spec = {"name": "q", "type": "decimal", "min": "1.5", "max": "2.5"}
    assert boundaries.analyse(spec, True) == boundaries.analyse(dict(reversed(list(spec.items()))), True)


@pytest.mark.parametrize("spec, message", [
    ([], "JSON object"),
    ({"type": "integer", "min": 1}, "'name'"),
    ({"name": "q", "type": "text", "min": 1}, "unknown type"),
    ({"name": "q", "type": "integer"}, "at least one of min or max"),
    ({"name": "q", "type": "integer", "min": 5, "max": 1}, "greater than max"),
    ({"name": "q", "type": "integer", "min": 1.5}, "not a whole number"),
    ({"name": "q", "type": "integer", "min": True}, "not a boolean"),
    ({"name": "q", "type": "integer", "min": 1, "step": 0}, "step must be greater than 0"),
    ({"name": "q", "type": "decimal", "min": "abc"}, "not a decimal number"),
    ({"name": "q", "type": "decimal", "min": "Infinity"}, "finite"),
    ({"name": "q", "type": "length", "min": -1}, "cannot be negative"),
    ({"name": "q", "type": "date", "min": "26-01-01"}, "YYYY-MM-DD"),
    ({"name": "q", "type": "date", "min": "2026-02-30"}, "not a valid date"),
])
def test_invalid_specs(spec, message):
    with pytest.raises(HarnessError, match=message):
        boundaries.analyse(spec)


def test_cli(tmp_path, capsys):
    spec = write_json(tmp_path / "field.json", {"name": "quantity", "type": "integer", "min": 1, "max": 10})
    assert boundaries.main(["--spec", str(spec)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["field"] == "quantity" and out["rule"] == "two-value" and len(out["boundaries"]) == 4
    assert boundaries.main(["--spec", str(spec), "--three-value"]) == 0
    assert json.loads(capsys.readouterr().out)["rule"] == "three-value"
    assert boundaries.main(["--spec", str(tmp_path / "missing.json")]) == 2
    assert capsys.readouterr().err.startswith("Error: ")
    bad = write_json(tmp_path / "bad.json", {"name": "q", "type": "integer"})
    assert boundaries.main(["--spec", str(bad)]) == 2
    assert "at least one of min or max" in capsys.readouterr().err


def test_runs_as_a_script(tmp_path):
    spec = write_json(tmp_path / "field.json", {"name": "nickname", "type": "length", "min": 1, "max": 2})
    proc = subprocess.run([sys.executable, str(REPO / "scripts/test_design/boundaries.py"), "--spec", str(spec)],
                          capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["boundaries"][0]["sample"] == ""
