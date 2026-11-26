"""Decision table testing (ISTQB CTFL 4.0, 4.2.3): build, check and collapse a decision table.

Input: {"conditions": [{"name": "member", "values": [true, false]}, ...], "actions": ["free_shipping", ...],
        "rules": [{"when": {"member": true, "total_over_100": true}, "then": {"free_shipping": true}}, ...],
        "default": {"free_shipping": false}, "impossible": [{"guest": true, "member": true}]}

Conditions without "values" are boolean. Every combination of condition values is a column, in a stable order
(conditions in the given order, values in the given order). Columns matching an "impossible" partial assignment
are dropped (collapsed_impossible). For each action the first matching rule that sets it wins, then the default;
an action with neither is undefined, so the Planner asks a question. Two matching rules that set the same action
to different values are a requirements contradiction and are reported in conflicts, never resolved silently.
Rules that match no feasible column are reported in unreachable_rules.

Columns that differ only in one condition and have the same actions are collapsed into one column with "-"
(don't care) for that condition, last condition first, repeated until stable. A merge needs every value of that condition to be either
present in the merged columns or impossible with the other condition values. Coverage items = remaining columns;
each column has an "example" with concrete values to test it.

Usage: python3 scripts/test_design/decision_table.py --table table.json
"""
from __future__ import annotations

import argparse
import json
import sys
from itertools import combinations, product
from math import prod
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.common import HarnessError, read_json  # noqa: E402

DONT_CARE = "-"
MAX_COMBINATIONS = 4096


def _key(value) -> str:
    """Type-aware identity of a value, so True and 1 are different values."""
    return f"{type(value).__name__}:{json.dumps(value, sort_keys=True, ensure_ascii=False)}"


class Table:
    """A validated decision table with conditions, rules and impossible combinations as value indexes."""

    def __init__(self, table: dict):
        if not isinstance(table, dict):
            raise HarnessError("The decision table must be a JSON object")
        conditions = table.get("conditions")
        if not isinstance(conditions, list) or not conditions:
            raise HarnessError("The decision table needs a non-empty 'conditions' list")
        self.names: list[str] = []
        self.values: list[list] = []
        for number, item in enumerate(conditions, 1):
            if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"]:
                raise HarnessError(f"Condition {number} needs a 'name'")
            name, values = item["name"], item.get("values", [True, False])
            if name in self.names:
                raise HarnessError(f"Condition {name!r} is listed twice")
            if not isinstance(values, list) or not values:
                raise HarnessError(f"Condition {name!r} needs a non-empty list of values")
            keys = [_key(v) for v in values]
            if len(set(keys)) != len(keys):
                raise HarnessError(f"Condition {name!r} has duplicate values")
            if DONT_CARE in values:
                raise HarnessError(f"Condition {name!r}: {DONT_CARE!r} is reserved for don't care")
            self.names.append(name)
            self.values.append(values)
        total = prod(len(v) for v in self.values)
        if total > MAX_COMBINATIONS:
            raise HarnessError(f"{total} combinations exceed the limit of {MAX_COMBINATIONS}; split the table")
        self.default = {} if table.get("default") is None else table["default"]
        if not isinstance(self.default, dict):
            raise HarnessError("'default' must be an object: action -> value")
        rules = [] if table.get("rules") is None else table["rules"]
        if not isinstance(rules, list):
            raise HarnessError("'rules' must be a list")
        actions = table.get("actions")
        if actions is None:
            found = set(self.default)
            for rule in rules:
                if isinstance(rule, dict) and isinstance(rule.get("then"), dict):
                    found |= set(rule["then"])
            actions = sorted(found)
        if not isinstance(actions, list) or not actions or not all(isinstance(a, str) for a in actions):
            raise HarnessError("'actions' must be a non-empty list of action names")
        if len(set(actions)) != len(actions):
            raise HarnessError("'actions' has duplicate names")
        self.actions = actions
        for name in self.default:
            if name not in actions:
                raise HarnessError(f"default: unknown action {name!r}")
        self.rules = []
        for number, rule in enumerate(rules, 1):
            label = f"Rule {number}"
            if not isinstance(rule, dict) or not isinstance(rule.get("then"), dict) or not rule["then"]:
                raise HarnessError(f"{label} needs 'then': an object action -> value")
            for name in rule["then"]:
                if name not in actions:
                    raise HarnessError(f"{label}: unknown action {name!r}")
            when = self._compile(rule.get("when", {}), label)
            self.rules.append({"number": number, "when": when, "rule": rule})
        impossible = [] if table.get("impossible") is None else table["impossible"]
        if not isinstance(impossible, list):
            raise HarnessError("'impossible' must be a list of partial assignments")
        self.impossible = [self._compile(item, f"Impossible combination {n}", allow_empty=False)
                           for n, item in enumerate(impossible, 1)]

    def _compile(self, assignment, label: str, allow_empty: bool = True) -> dict[int, int]:
        if not isinstance(assignment, dict) or (not assignment and not allow_empty):
            raise HarnessError(f"{label} must be a non-empty object: condition -> value")
        compiled = {}
        for name, value in assignment.items():
            if name not in self.names:
                raise HarnessError(f"{label}: unknown condition {name!r}")
            position = self.names.index(name)
            keys = [_key(v) for v in self.values[position]]
            if _key(value) not in keys:
                raise HarnessError(f"{label}: condition {name!r} has no value {value!r}")
            compiled[position] = keys.index(_key(value))
        return compiled

    @staticmethod
    def matches(assignment: dict[int, int], combo: tuple) -> bool:
        return all(combo[p] == v for p, v in assignment.items())

    def conditions(self, cells) -> dict:
        return {name: (DONT_CARE if cell == DONT_CARE else self.values[p][cell])
                for p, (name, cell) in enumerate(zip(self.names, cells))}

    def rule_ref(self, entry: dict) -> dict:
        rule = entry["rule"]
        ref = {"rule": entry["number"]}
        if "id" in rule:
            ref["id"] = rule["id"]
        ref.update({"when": rule.get("when", {}), "then": rule["then"]})
        return ref


def _feasible_match(feasible: list[tuple], cells: list) -> bool:
    return any(all(cell == DONT_CARE or combo[p] == cell for p, cell in enumerate(cells)) for combo in feasible)


def _collapse(columns: list[dict], counts: list[int], feasible: list[tuple]) -> list[dict]:
    changed = True
    while changed:
        changed = False
        for position in reversed(range(len(counts))):  # last condition first: earlier conditions stay concrete
            groups: dict[tuple, list[dict]] = {}
            for column in columns:
                if column["cells"][position] == DONT_CARE:
                    continue
                others = tuple(None if p == position else c for p, c in enumerate(column["cells"]))
                groups.setdefault((others, column["actions_key"]), []).append(column)
            merged_ids = set()
            new_columns = []
            for members in groups.values():
                if len(members) < 2:
                    continue
                present = {m["cells"][position] for m in members}
                missing_ok = True
                for value in range(counts[position]):
                    if value in present:
                        continue
                    probe = list(members[0]["cells"])
                    probe[position] = value
                    if _feasible_match(feasible, probe):
                        missing_ok = False
                        break
                if not missing_ok:
                    continue
                cells = list(members[0]["cells"])
                cells[position] = DONT_CARE
                new_columns.append({"cells": cells, "actions": members[0]["actions"],
                                    "actions_key": members[0]["actions_key"], "missing": members[0]["missing"],
                                    "members": sorted(i for m in members for i in m["members"])})
                merged_ids |= {id(m) for m in members}
            if new_columns:
                changed = True
                columns = [c for c in columns if id(c) not in merged_ids] + new_columns
                columns.sort(key=lambda c: c["members"][0])
    return columns


def build(table: dict) -> dict:
    """Columns after dropping impossible ones and collapsing don't-care conditions, plus findings."""
    model = Table(table)
    counts = [len(v) for v in model.values]
    combos = list(product(*(range(n) for n in counts)))
    columns, collapsed_impossible, feasible = [], [], []
    conflicts: dict[tuple[int, int], dict] = {}
    used_rules = set()
    for number, combo in enumerate(combos):
        if any(model.matches(item, combo) for item in model.impossible):
            collapsed_impossible.append(model.conditions(combo))
            continue
        feasible.append(combo)
        matching = [entry for entry in model.rules if model.matches(entry["when"], combo)]
        used_rules |= {entry["number"] for entry in matching}
        actions, missing = {}, []
        for action in model.actions:
            setters = [entry for entry in matching if action in entry["rule"]["then"]]
            if setters:
                actions[action] = setters[0]["rule"]["then"][action]
            elif action in model.default:
                actions[action] = model.default[action]
            else:
                actions[action] = None
                missing.append(action)
            for first, second in combinations(setters, 2):
                if _key(first["rule"]["then"][action]) != _key(second["rule"]["then"][action]):
                    item = conflicts.setdefault((first["number"], second["number"]),
                                                {"pair": (first, second), "actions": set(), "combos": []})
                    item["actions"].add(action)
                    if not item["combos"] or item["combos"][-1] != number:
                        item["combos"].append(number)
        columns.append({"cells": list(combo), "actions": actions, "missing": missing, "members": [number],
                        "actions_key": json.dumps(actions, sort_keys=True, ensure_ascii=False)})
    columns = _collapse(columns, counts, feasible)
    result_columns, undefined = [], []
    for position, column in enumerate(columns, 1):
        column_id = f"R{position}"
        conditions = model.conditions(column["cells"])
        result_columns.append({"id": column_id, "conditions": conditions, "actions": column["actions"],
                               "covers": len(column["members"]),
                               "example": model.conditions(combos[column["members"][0]])})
        if column["missing"]:
            undefined.append({"column": column_id, "conditions": conditions, "missing_actions": column["missing"]})
    conflict_list = [{"rules": [model.rule_ref(item["pair"][0]), model.rule_ref(item["pair"][1])],
                      "actions": sorted(item["actions"]),
                      "conditions": [model.conditions(combos[n]) for n in item["combos"]]}
                     for _, item in sorted(conflicts.items())]
    unreachable = [model.rule_ref(entry) for entry in model.rules if entry["number"] not in used_rules]
    return {"conditions": model.names, "actions": model.actions, "columns": result_columns,
            "collapsed_impossible": collapsed_impossible, "undefined": undefined, "conflicts": conflict_list,
            "unreachable_rules": unreachable, "coverage_items": len(result_columns)}


def _load(path: Path):
    if not Path(path).is_file():
        raise HarnessError(f"{path}: file not found")
    return read_json(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--table", required=True, type=Path, help="JSON file with conditions, actions and rules")
    args = parser.parse_args(argv)
    try:
        result = build(_load(args.table))
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
