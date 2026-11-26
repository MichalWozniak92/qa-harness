"""All-pairs (pairwise) and full combinatorial test design (ISTQB CTFL 4.0, combinatorial testing).

Pairwise is the default: every value of every parameter is combined at least once with every value of every
other parameter. Full combinations are allowed only for small P0 sets (at most 256 combinations).

A constraint is a partial assignment that cannot happen, e.g. {"os": "iOS 17", "browser": "Chrome"}; no row
contains a forbidden combination. A pair that only appears in forbidden rows is reported as uncoverable.

Generation is a deterministic greedy (AETG-style) row selection: for every pair of parameters that still has
an uncovered pair, a candidate row is built from that pair and filled value by value with the value covering
the most uncovered pairs (while the row can still be completed without a forbidden combination); the candidate
covering the most uncovered pairs is kept. Rows made redundant by later rows are dropped at the end.
The seed only changes tie-breaking (0 keeps the declared order).

Usage: python3 scripts/test_design/pairwise.py --params params.json [--constraints constraints.json] [--full] [--seed N]
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from itertools import combinations, product
from math import prod
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.common import HarnessError, read_json  # noqa: E402

MAX_FULL = 256

Pair = tuple[tuple[int, int], tuple[int, int]]


def _key(value) -> str:
    """Type-aware identity of a value, so True and 1 are different values."""
    return f"{type(value).__name__}:{json.dumps(value, sort_keys=True, ensure_ascii=False)}"


def _index(values: list, value) -> int | None:
    wanted = _key(value)
    for position, candidate in enumerate(values):
        if _key(candidate) == wanted:
            return position
    return None


class Model:
    """Parameters and constraints compiled to indexes: parameter p, value index v."""

    def __init__(self, parameters: dict, constraints: list | None = None):
        if not isinstance(parameters, dict) or not parameters:
            raise HarnessError("parameters must be a non-empty object: name -> list of values")
        self.names = list(parameters)
        self.values = []
        for name in self.names:
            values = parameters[name]
            if not isinstance(values, list) or not values:
                raise HarnessError(f"Parameter {name!r} needs a non-empty list of values")
            if len({_key(v) for v in values}) != len(values):
                raise HarnessError(f"Parameter {name!r} has duplicate values")
            self.values.append(list(values))
        self.counts = [len(v) for v in self.values]
        if constraints is not None and not isinstance(constraints, list):
            raise HarnessError("constraints must be a list of partial assignments")
        self.constraints: list[dict[int, int]] = []
        for number, item in enumerate(constraints or [], 1):
            if not isinstance(item, dict) or not item:
                raise HarnessError(f"Constraint {number} must be a non-empty object: parameter -> value")
            compiled = {}
            for name, value in item.items():
                if name not in self.names:
                    raise HarnessError(f"Constraint {number}: unknown parameter {name!r}")
                position = self.names.index(name)
                index = _index(self.values[position], value)
                if index is None:
                    raise HarnessError(f"Constraint {number}: parameter {name!r} has no value {value!r}")
                compiled[position] = index
            self.constraints.append(compiled)
        self.constrained = sorted({p for item in self.constraints for p in item})
        self._cache: dict[tuple, bool] = {}

    def violates(self, assignment: dict[int, int]) -> bool:
        return any(all(assignment.get(p) == v for p, v in item.items()) for item in self.constraints)

    def completable(self, assignment: dict[int, int]) -> bool:
        """True when the partial assignment extends to a full row without a forbidden combination."""
        if self.violates(assignment):
            return False
        relevant = {p: v for p, v in assignment.items() if p in self.constrained}
        key = tuple(sorted(relevant.items()))
        if key not in self._cache:
            self._cache[key] = self._search(dict(relevant))
        return self._cache[key]

    def _search(self, assignment: dict[int, int]) -> bool:
        if self.violates(assignment):
            return False
        free = [p for p in self.constrained if p not in assignment]
        if not free:
            return True
        parameter = free[0]
        for value in range(self.counts[parameter]):
            assignment[parameter] = value
            if self._search(assignment):
                return True
            del assignment[parameter]
        return False

    def all_pairs(self) -> list[Pair]:
        return [((i, a), (j, b)) for i, j in combinations(range(len(self.names)), 2)
                for a in range(self.counts[i]) for b in range(self.counts[j])]

    def pair_dict(self, pair: Pair) -> dict:
        (i, a), (j, b) = pair
        return {self.names[i]: self.values[i][a], self.names[j]: self.values[j][b]}

    def row_dict(self, row: dict[int, int]) -> dict:
        return {self.names[p]: self.values[p][row[p]] for p in range(len(self.names))}

    def row_indexes(self, row: dict) -> dict[int, int]:
        indexes = {}
        for position, name in enumerate(self.names):
            if name not in row:
                raise HarnessError(f"Row {row!r} has no value for {name!r}")
            index = _index(self.values[position], row[name])
            if index is None:
                raise HarnessError(f"Row {row!r}: parameter {name!r} has no value {row[name]!r}")
            indexes[position] = index
        return indexes


def _pairs_of(row: dict[int, int]) -> set[Pair]:
    return {((i, row[i]), (j, row[j])) for i, j in combinations(sorted(row), 2)}


def _generate(model: Model, seed: int) -> list[dict[int, int]]:
    preference = [list(range(count)) for count in model.counts]
    if seed:
        rng = random.Random(seed)
        for order in preference:
            rng.shuffle(order)
    rank = [{v: position for position, v in enumerate(order)} for order in preference]
    if len(model.names) == 1:
        return [{0: v} for v in preference[0] if model.completable({0: v})]
    uncovered = {pair for pair in model.all_pairs() if model.completable(dict(pair))}
    fill_order = sorted(range(len(model.names)), key=lambda p: (-model.counts[p], p))

    def sort_key(pair: Pair):
        (i, a), (j, b) = pair
        return (i, j, rank[i][a], rank[j][b])

    def build(start: Pair, potential: Counter) -> dict[int, int]:
        row = dict(start)
        for parameter in fill_order:
            if parameter in row:
                continue
            best = None
            for value in preference[parameter]:
                row[parameter] = value
                if model.completable(row):
                    gain = sum(1 for other, chosen in row.items() if other != parameter and
                               (((other, chosen), (parameter, value)) if other < parameter
                                else ((parameter, value), (other, chosen))) in uncovered)
                    score = (gain, potential[(parameter, value)])
                    if best is None or score > best[0]:
                        best = (score, value)
                del row[parameter]
            row[parameter] = best[1]
        return row

    rows = []
    while uncovered:
        best_row, best_gain, seen = None, -1, set()
        potential = Counter(element for pair in uncovered for element in pair)
        for pair in sorted(uncovered, key=sort_key):
            parameters = (pair[0][0], pair[1][0])
            if parameters in seen:
                continue
            seen.add(parameters)
            row = build(pair, potential)
            gain = len(_pairs_of(row) & uncovered)
            if gain > best_gain:
                best_row, best_gain = row, gain
        rows.append(best_row)
        uncovered -= _pairs_of(best_row)
    return _drop_redundant(rows)


def _drop_redundant(rows: list[dict[int, int]]) -> list[dict[int, int]]:
    """Remove rows (latest first) whose every pair is also covered by another kept row."""
    counts = Counter(pair for row in rows for pair in _pairs_of(row))
    kept = list(rows)
    for row in reversed(rows):
        pairs = _pairs_of(row)
        if all(counts[pair] > 1 for pair in pairs):
            kept.remove(row)
            counts.subtract(pairs)
    return kept


def uncoverable_pairs(parameters: dict, constraints: list | None = None) -> list[dict]:
    """Pairs that appear only in forbidden rows, in parameter and value order."""
    model = Model(parameters, constraints)
    return [model.pair_dict(pair) for pair in model.all_pairs() if not model.completable(dict(pair))]


def uncovered_pairs(rows: list[dict], parameters: dict, constraints: list | None = None) -> list[dict]:
    """Coverable pairs that the rows do not cover (self-check; empty for a complete all-pairs set)."""
    model = Model(parameters, constraints)
    covered = set()
    for row in rows:
        covered |= _pairs_of(model.row_indexes(row))
    return [model.pair_dict(pair) for pair in model.all_pairs()
            if pair not in covered and model.completable(dict(pair))]


def forbidden_rows(rows: list[dict], parameters: dict, constraints: list | None = None) -> list[dict]:
    """Rows that contain a forbidden combination (self-check; empty for generated sets)."""
    model = Model(parameters, constraints)
    return [row for row in rows if model.violates(model.row_indexes(row))]


def all_pairs(parameters: dict[str, list], constraints: list[dict] | None = None, seed: int = 0) -> list[dict]:
    """Rows covering every coverable value pair of every two parameters, with no forbidden combination."""
    model = Model(parameters, constraints)
    rows = [model.row_dict(row) for row in _generate(model, seed)]
    if uncovered_pairs(rows, parameters, constraints):  # pragma: no cover - self-check of the generator
        raise HarnessError("Internal error: the generated rows leave coverable pairs uncovered")
    return rows


def full_combinations(parameters: dict[str, list], constraints: list[dict] | None = None) -> list[dict]:
    """Every combination without a forbidden one; refused above MAX_FULL combinations (before constraints)."""
    model = Model(parameters, constraints)
    total = prod(model.counts)
    if total > MAX_FULL:
        raise HarnessError(f"{total} combinations exceed the limit of {MAX_FULL} for full combinations; use pairwise")
    rows = []
    for combo in product(*(range(count) for count in model.counts)):
        row = dict(enumerate(combo))
        if not model.violates(row):
            rows.append(model.row_dict(row))
    return rows


def design(parameters: dict, constraints: list | None = None, full: bool = False, seed: int = 0) -> dict:
    model = Model(parameters, constraints)
    rows = full_combinations(parameters, constraints) if full else all_pairs(parameters, constraints, seed)
    uncoverable = uncoverable_pairs(parameters, constraints)
    total = len(model.all_pairs())
    return {"mode": "full" if full else "pairwise", "rows": rows, "row_count": len(rows), "pairs_total": total,
            "pairs_covered": total - len(uncoverable), "uncoverable": uncoverable}


def _load(path: Path):
    if not Path(path).is_file():
        raise HarnessError(f"{path}: file not found")
    return read_json(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--params", required=True, type=Path, help="JSON object: parameter -> list of values")
    parser.add_argument("--constraints", type=Path, help="JSON list of forbidden partial assignments")
    parser.add_argument("--full", action="store_true", help="All combinations (small P0 sets only)")
    parser.add_argument("--seed", type=int, default=0, help="Tie-breaking seed (0 keeps the declared order)")
    args = parser.parse_args(argv)
    try:
        constraints = _load(args.constraints) if args.constraints else None
        result = design(_load(args.params), constraints, args.full, args.seed)
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
