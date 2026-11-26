import json
import subprocess
import sys
from itertools import combinations

import pytest

from conftest import REPO, write_json
from scripts.common import HarnessError
from scripts.test_design import pairwise

FOUR_BY_THREE = {name: ["a", "b", "c"] for name in ("os", "browser", "language", "currency")}
DEVICES = {"os": ["iOS 17", "Android 14"], "browser": ["Safari", "Chrome", "Firefox"], "language": ["en", "pl"]}
FORBIDDEN = [{"os": "iOS 17", "browser": "Chrome"}, {"os": "Android 14", "browser": "Safari"}]


def pairs_in(rows):
    return {tuple(sorted(((a, row[a]), (b, row[b])))) for row in rows for a, b in combinations(row, 2)}


def test_four_parameters_with_three_values_need_far_fewer_than_81_rows():
    rows = pairwise.all_pairs(FOUR_BY_THREE)
    assert len(rows) < 20 and len(rows) <= 12
    assert pairwise.uncovered_pairs(rows, FOUR_BY_THREE) == []
    assert len(pairs_in(rows)) == 6 * 9
    assert all(list(row) == list(FOUR_BY_THREE) for row in rows)


def test_deterministic_and_seed_only_changes_tie_breaking():
    assert pairwise.all_pairs(FOUR_BY_THREE) == pairwise.all_pairs(FOUR_BY_THREE)
    assert pairwise.all_pairs(FOUR_BY_THREE, seed=7) == pairwise.all_pairs(FOUR_BY_THREE, seed=7)
    seeded = pairwise.all_pairs(FOUR_BY_THREE, seed=7)
    assert pairwise.uncovered_pairs(seeded, FOUR_BY_THREE) == []


def test_constraints_are_never_violated_and_uncoverable_pairs_are_reported():
    result = pairwise.design(DEVICES, FORBIDDEN)
    assert pairwise.forbidden_rows(result["rows"], DEVICES, FORBIDDEN) == []
    assert pairwise.uncovered_pairs(result["rows"], DEVICES, FORBIDDEN) == []
    assert result["uncoverable"] == [{"os": "iOS 17", "browser": "Chrome"}, {"os": "Android 14", "browser": "Safari"}]
    assert result["pairs_total"] == 6 + 4 + 6 and result["pairs_covered"] == 14
    assert result["row_count"] == len(result["rows"]) == 6
    assert result["mode"] == "pairwise"


def test_pairs_reachable_only_through_forbidden_rows_are_uncoverable():
    params = {"a": [1, 2], "b": [1, 2], "c": [1, 2]}
    constraints = [{"a": 1, "b": 1, "c": 1}, {"a": 1, "b": 1, "c": 2}]  # a=1,b=1 is never completable
    assert pairwise.uncoverable_pairs(params, constraints) == [{"a": 1, "b": 1}]
    rows = pairwise.all_pairs(params, constraints)
    assert not any(row["a"] == 1 and row["b"] == 1 for row in rows)
    assert pairwise.uncovered_pairs(rows, params, constraints) == []


def test_uncovered_pairs_self_check_finds_gaps_and_forbidden_rows():
    rows = [{"os": "iOS 17", "browser": "Safari", "language": "en"}]
    missing = pairwise.uncovered_pairs(rows, DEVICES, FORBIDDEN)
    assert {"os": "iOS 17", "language": "pl"} in missing
    assert {"os": "iOS 17", "browser": "Chrome"} not in missing  # uncoverable, so not a gap
    bad = [{"os": "iOS 17", "browser": "Chrome", "language": "en"}]
    assert pairwise.forbidden_rows(bad, DEVICES, FORBIDDEN) == bad
    with pytest.raises(HarnessError, match="no value for 'language'"):
        pairwise.uncovered_pairs([{"os": "iOS 17", "browser": "Safari"}], DEVICES)
    with pytest.raises(HarnessError, match="has no value 'Edge'"):
        pairwise.uncovered_pairs([{"os": "iOS 17", "browser": "Edge", "language": "en"}], DEVICES)


def test_types_are_distinguished_and_single_parameter_works():
    params = {"flag": [True, 1, "1"], "mode": ["x", "y"]}
    rows = pairwise.all_pairs(params)
    assert pairwise.uncovered_pairs(rows, params) == []
    assert len(rows) == 6
    assert pairwise.all_pairs({"x": [1, 2, 3]}, [{"x": 2}]) == [{"x": 1}, {"x": 3}]


def test_larger_model_stays_compact():
    params = {f"p{i}": list(range(4)) for i in range(8)}
    rows = pairwise.all_pairs(params)
    assert pairwise.uncovered_pairs(rows, params) == []
    assert len(rows) < 4 ** 8 // 100


def test_full_combinations_for_small_sets_only():
    rows = pairwise.full_combinations(DEVICES, FORBIDDEN)
    assert len(rows) == 12 - 4 and pairwise.forbidden_rows(rows, DEVICES, FORBIDDEN) == []
    assert rows[0] == {"os": "iOS 17", "browser": "Safari", "language": "en"}
    full = pairwise.design(DEVICES, FORBIDDEN, full=True)
    assert full["mode"] == "full" and full["row_count"] == 8
    with pytest.raises(HarnessError, match="exceed the limit of 256"):
        pairwise.full_combinations({n: list(range(3)) for n in "abcdef"})  # 729


@pytest.mark.parametrize("params, constraints, message", [
    ({}, None, "non-empty object"),
    ([], None, "non-empty object"),
    ({"a": []}, None, "non-empty list"),
    ({"a": "xy"}, None, "non-empty list"),
    ({"a": [1, 1]}, None, "duplicate values"),
    ({"a": [1, 2]}, {"a": 1}, "list of partial assignments"),
    ({"a": [1, 2]}, [{}], "Constraint 1 must be"),
    ({"a": [1, 2]}, ["a"], "Constraint 1 must be"),
    ({"a": [1, 2]}, [{"b": 1}], "unknown parameter 'b'"),
    ({"a": [1, 2]}, [{"a": 3}], "has no value 3"),
])
def test_invalid_input(params, constraints, message):
    with pytest.raises(HarnessError, match=message):
        pairwise.all_pairs(params, constraints)


def test_cli(tmp_path, capsys):
    params = write_json(tmp_path / "params.json", DEVICES)
    constraints = write_json(tmp_path / "constraints.json", FORBIDDEN)
    assert pairwise.main(["--params", str(params), "--constraints", str(constraints)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["row_count"] == 6 and len(out["uncoverable"]) == 2
    assert pairwise.main(["--params", str(params), "--full", "--seed", "3"]) == 0
    assert json.loads(capsys.readouterr().out)["row_count"] == 12
    assert pairwise.main(["--params", str(tmp_path / "nope.json")]) == 2
    assert "file not found" in capsys.readouterr().err
    big = write_json(tmp_path / "big.json", {n: list(range(3)) for n in "abcdef"})
    assert pairwise.main(["--params", str(big), "--full"]) == 2
    assert capsys.readouterr().err.startswith("Error: 729 combinations")


def test_runs_as_a_script(tmp_path):
    params = write_json(tmp_path / "params.json", FOUR_BY_THREE)
    proc = subprocess.run([sys.executable, str(REPO / "scripts/test_design/pairwise.py"), "--params", str(params)],
                          capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["pairs_total"] == 54
