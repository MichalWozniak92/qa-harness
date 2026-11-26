import json
import subprocess
import sys

import pytest

from conftest import REPO, write_json
from scripts.common import HarnessError
from scripts.test_design import decision_table

SHIPPING = {
    "conditions": [{"name": "member", "values": [True, False]}, {"name": "total_over_100", "values": [True, False]}],
    "actions": ["free_shipping"],
    "rules": [{"when": {"member": True, "total_over_100": True}, "then": {"free_shipping": True}}],
    "default": {"free_shipping": False},
}


def conditions_of(result):
    return [column["conditions"] for column in result["columns"]]


def test_collapses_columns_whose_condition_does_not_change_the_actions():
    result = decision_table.build(SHIPPING)
    assert conditions_of(result) == [{"member": True, "total_over_100": True},
                                     {"member": True, "total_over_100": False},
                                     {"member": False, "total_over_100": "-"}]
    assert [c["id"] for c in result["columns"]] == ["R1", "R2", "R3"]
    assert [c["actions"]["free_shipping"] for c in result["columns"]] == [True, False, False]
    assert result["columns"][2]["covers"] == 2
    assert result["columns"][2]["example"] == {"member": False, "total_over_100": True}
    assert result["coverage_items"] == 3
    assert result["undefined"] == result["conflicts"] == result["collapsed_impossible"] == []
    assert decision_table.build(SHIPPING) == result  # deterministic


def test_impossible_columns_are_dropped_and_allow_dont_care():
    table = {"conditions": [{"name": "guest"}, {"name": "member"}, {"name": "coupon", "values": ["none", "10%", "20%"]}],
             "actions": ["discount"],
             "rules": [{"when": {"member": True}, "then": {"discount": 10}},
                       {"id": "SHOP-1-AC3", "when": {"guest": True, "member": True}, "then": {"discount": 10}}],
             "default": {"discount": 0},
             "impossible": [{"guest": True, "member": True}]}
    result = decision_table.build(table)
    assert len(result["collapsed_impossible"]) == 3
    assert result["collapsed_impossible"][0] == {"guest": True, "member": True, "coupon": "none"}
    assert conditions_of(result) == [{"guest": "-", "member": False, "coupon": "-"},
                                     {"guest": False, "member": True, "coupon": "-"}]
    assert result["unreachable_rules"] == [{"rule": 2, "id": "SHOP-1-AC3", "when": {"guest": True, "member": True},
                                            "then": {"discount": 10}}]


def test_missing_value_that_is_feasible_blocks_the_merge():
    table = {"conditions": [{"name": "tier", "values": ["basic", "plus", "pro"]}, {"name": "annual"}],
             "rules": [{"when": {"tier": "pro"}, "then": {"price": "B"}}],
             "default": {"price": "A"}}
    result = decision_table.build(table)
    assert result["actions"] == ["price"]  # derived from rules and default
    assert conditions_of(result) == [{"tier": "basic", "annual": "-"}, {"tier": "plus", "annual": "-"},
                                     {"tier": "pro", "annual": "-"}]
    # basic and plus share actions but merging them would claim "pro" too, which has different actions
    assert result["coverage_items"] == 3


def test_undefined_actions_become_questions():
    table = {"conditions": [{"name": "member"}, {"name": "express"}],
             "actions": ["free_shipping", "fee"],
             "rules": [{"when": {"member": True}, "then": {"free_shipping": True, "fee": 0}},
                       {"when": {"member": False, "express": False}, "then": {"free_shipping": False}}]}
    result = decision_table.build(table)
    assert result["undefined"] == [
        {"column": "R2", "conditions": {"member": False, "express": True}, "missing_actions": ["free_shipping", "fee"]},
        {"column": "R3", "conditions": {"member": False, "express": False}, "missing_actions": ["fee"]}]
    assert result["columns"][1]["actions"] == {"free_shipping": None, "fee": None}


def test_conflicting_rules_are_reported_not_resolved_silently():
    table = {"conditions": [{"name": "member"}, {"name": "total_over_100"}],
             "actions": ["discount", "gift"],
             "rules": [{"id": "SHOP-2-AC1", "when": {"member": True}, "then": {"discount": 10}},
                       {"id": "SHOP-2-AC2", "when": {"total_over_100": True}, "then": {"discount": 5, "gift": True}},
                       {"when": {"member": True, "total_over_100": True}, "then": {"discount": 10}}],
             "default": {"discount": 0, "gift": False}}
    result = decision_table.build(table)
    assert len(result["conflicts"]) == 2
    first = result["conflicts"][0]
    assert [r["rule"] for r in first["rules"]] == [1, 2] and first["rules"][0]["id"] == "SHOP-2-AC1"
    assert first["actions"] == ["discount"]
    assert first["conditions"] == [{"member": True, "total_over_100": True}]
    assert [r["rule"] for r in result["conflicts"][1]["rules"]] == [2, 3]
    # first matching rule wins per action; other actions still come from later matching rules
    assert result["columns"][0]["actions"] == {"discount": 10, "gift": True}


def test_merging_iterates_until_stable():
    table = {"conditions": [{"name": n} for n in ("a", "b", "c")], "actions": ["x"],
             "rules": [{"when": {"a": True, "b": True, "c": True}, "then": {"x": 1}}], "default": {"x": 0}}
    result = decision_table.build(table)
    assert result["coverage_items"] == 4 and sum(c["covers"] for c in result["columns"]) == 8
    assert conditions_of(result) == [{"a": True, "b": True, "c": True}, {"a": True, "b": True, "c": False},
                                     {"a": True, "b": False, "c": "-"}, {"a": False, "b": "-", "c": "-"}]
    constant = decision_table.build({"conditions": [{"name": "a"}, {"name": "b"}], "default": {"x": 1}})
    assert conditions_of(constant) == [{"a": "-", "b": "-"}] and constant["columns"][0]["covers"] == 4


@pytest.mark.parametrize("table, message", [
    ([], "JSON object"),
    ({"conditions": []}, "non-empty 'conditions'"),
    ({"conditions": [{"values": [1]}]}, "Condition 1 needs a 'name'"),
    ({"conditions": [{"name": "a"}, {"name": "a"}]}, "listed twice"),
    ({"conditions": [{"name": "a", "values": []}]}, "non-empty list of values"),
    ({"conditions": [{"name": "a", "values": [1, 1]}]}, "duplicate values"),
    ({"conditions": [{"name": "a", "values": ["-", "x"]}]}, "reserved"),
    ({"conditions": [{"name": f"c{i}"} for i in range(13)]}, "exceed the limit"),
    ({"conditions": [{"name": "a"}], "default": []}, "'default' must be an object"),
    ({"conditions": [{"name": "a"}], "rules": {}}, "'rules' must be a list"),
    ({"conditions": [{"name": "a"}]}, "'actions' must be a non-empty list"),
    ({"conditions": [{"name": "a"}], "actions": ["x", "x"]}, "duplicate names"),
    ({"conditions": [{"name": "a"}], "actions": ["x"], "default": {"y": 1}}, "default: unknown action 'y'"),
    ({"conditions": [{"name": "a"}], "actions": ["x"], "rules": [{"when": {"a": True}}]}, "Rule 1 needs 'then'"),
    ({"conditions": [{"name": "a"}], "actions": ["x"], "rules": [{"then": {"y": 1}}]}, "Rule 1: unknown action 'y'"),
    ({"conditions": [{"name": "a"}], "actions": ["x"], "rules": [{"when": {"b": True}, "then": {"x": 1}}]},
     "unknown condition 'b'"),
    ({"conditions": [{"name": "a"}], "actions": ["x"], "rules": [{"when": {"a": 1}, "then": {"x": 1}}]},
     "has no value 1"),
    ({"conditions": [{"name": "a"}], "actions": ["x"], "impossible": {}}, "'impossible' must be a list"),
    ({"conditions": [{"name": "a"}], "actions": ["x"], "impossible": [{}]}, "Impossible combination 1"),
])
def test_invalid_tables(table, message):
    with pytest.raises(HarnessError, match=message):
        decision_table.build(table)


def test_cli(tmp_path, capsys):
    path = write_json(tmp_path / "table.json", SHIPPING)
    assert decision_table.main(["--table", str(path)]) == 0
    assert json.loads(capsys.readouterr().out)["coverage_items"] == 3
    assert decision_table.main(["--table", str(tmp_path / "missing.json")]) == 2
    assert capsys.readouterr().err.startswith("Error: ")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert decision_table.main(["--table", str(bad)]) == 2
    assert "invalid JSON" in capsys.readouterr().err


def test_runs_as_a_script(tmp_path):
    path = write_json(tmp_path / "table.json", SHIPPING)
    proc = subprocess.run([sys.executable, str(REPO / "scripts/test_design/decision_table.py"), "--table", str(path)],
                          capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["columns"][2]["conditions"]["total_over_100"] == "-"
