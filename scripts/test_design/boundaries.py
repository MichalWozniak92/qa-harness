"""Equivalence partitions and boundary values of one input field (ISTQB CTFL 4.0, 4.2.1 and 4.2.2).

The Planner describes a field; this script computes:

- partitions: the valid class and the invalid classes below the minimum and above the maximum (for a length
  also the empty value when the minimum is above 0). Each class must be covered at least once and invalid
  classes are tested one at a time;
- boundary values: two-value BVA by default (each boundary and its closest neighbour in the adjacent class),
  three-value BVA for P0 (each boundary and both neighbours).

Field spec: {"name": "quantity", "type": "integer"|"decimal"|"length"|"date", "min": ..., "max": ..., "step": ...}.
Either min or max may be absent (open range); a length without min starts at 0. Default step: 1 for integer
and length, 0.01 for decimal, 1 day for date (dates are YYYY-MM-DD, the step is a number of days). Decimals use
decimal.Decimal and are returned as strings; lengths are integers with a sample string of that length.
Class representatives: the middle of a closed class, 10 steps away from the closed end of a half-open class.

Usage: python3 scripts/test_design/boundaries.py --spec field.json [--three-value]
"""
from __future__ import annotations

import argparse
import json
import re
import string
import sys
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.common import HarnessError, read_json  # noqa: E402

TYPES = ("integer", "decimal", "length", "date")
DEFAULT_STEP = {"integer": 1, "length": 1, "decimal": Decimal("0.01"), "date": 1}
SAMPLE_ALPHABET = string.ascii_lowercase + string.digits
SAMPLE_LIMIT = 10_000  # longer samples are left out (null); generate them with scripts/test_data.py
OPEN_OFFSET = 10
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MIN_ORDINAL, MAX_ORDINAL = date.min.toordinal(), date.max.toordinal()


class Field:
    """A parsed field spec. Dates are kept as ordinals so every type shares the same arithmetic."""

    def __init__(self, spec: dict):
        if not isinstance(spec, dict):
            raise HarnessError("The field spec must be a JSON object")
        name = spec.get("name")
        if not isinstance(name, str) or not name.strip():
            raise HarnessError("The field spec needs a non-empty 'name'")
        kind = spec.get("type")
        if kind not in TYPES:
            raise HarnessError(f"Field {name}: unknown type {kind!r}; choose one of {', '.join(TYPES)}")
        self.name, self.kind = name, kind
        self.low = self._value(spec.get("min"), "min")
        self.high = self._value(spec.get("max"), "max")
        raw_step = spec.get("step")
        self.step = DEFAULT_STEP[kind] if raw_step is None else self._number(raw_step, "step")
        if self.step <= 0:
            raise HarnessError(f"Field {name}: step must be greater than 0")
        if kind == "length":
            self.low = 0 if self.low is None else self.low
            if self.low < 0:
                raise HarnessError(f"Field {name}: a length cannot be negative")
        if self.low is None and self.high is None:
            raise HarnessError(f"Field {name}: give at least one of min or max")
        if self.low is not None and self.high is not None and self.low > self.high:
            raise HarnessError(f"Field {name}: min is greater than max")
        exponents = [v.as_tuple().exponent for v in (self.low, self.high, self.step) if isinstance(v, Decimal)]
        self.quantum = Decimal(1).scaleb(min([0, *exponents])) if kind == "decimal" else None

    def _number(self, raw, what: str):
        if isinstance(raw, bool):
            raise HarnessError(f"Field {self.name}: {what} must be a number, not a boolean")
        if self.kind == "decimal":
            try:
                value = Decimal(str(raw).strip())
            except InvalidOperation:
                raise HarnessError(f"Field {self.name}: {what} {raw!r} is not a decimal number") from None
            if not value.is_finite():
                raise HarnessError(f"Field {self.name}: {what} must be finite")
            return value
        if isinstance(raw, float) and raw.is_integer():
            return int(raw)
        if isinstance(raw, int) or (isinstance(raw, str) and re.fullmatch(r"\s*-?\d+\s*", raw)):
            return int(raw)
        raise HarnessError(f"Field {self.name}: {what} {raw!r} is not a whole number")

    def _value(self, raw, what: str):
        if raw is None:
            return None
        if self.kind != "date":
            return self._number(raw, what)
        if not isinstance(raw, str) or not DATE_PATTERN.match(raw):
            raise HarnessError(f"Field {self.name}: {what} {raw!r} is not a date in YYYY-MM-DD form")
        try:
            return date.fromisoformat(raw).toordinal()
        except ValueError:
            raise HarnessError(f"Field {self.name}: {what} {raw!r} is not a valid date") from None

    def representable(self, value) -> bool:
        if self.kind == "length":
            return value >= 0
        if self.kind == "date":
            return MIN_ORDINAL <= value <= MAX_ORDINAL
        return True

    def output(self, value):
        if self.kind == "decimal":
            return format(value.quantize(self.quantum), "f")
        if self.kind == "date":
            return date.fromordinal(value).isoformat()
        return value

    def text(self, value) -> str:
        return str(self.output(value))


def sample(length: int) -> str | None:
    """A deterministic string of the given length from a safe ASCII alphabet (None above SAMPLE_LIMIT)."""
    if length > SAMPLE_LIMIT:
        return None
    return (SAMPLE_ALPHABET * (length // len(SAMPLE_ALPHABET) + 1))[:length]


def _classes(field: Field) -> list[dict]:
    """Classes in ascending order with inclusive internal bounds lo/hi (None = unbounded)."""
    low, high, step, unit = field.low, field.high, field.step, ("lengths " if field.kind == "length" else "")
    classes = []
    if field.kind == "length":
        if low > 0:
            classes.append({"valid": False, "lo": 0, "hi": 0, "description": "empty value (length 0)"})
        if low > 1:
            span = "length 1" if low == 2 else f"lengths 1 to {low - 1}"
            classes.append({"valid": False, "lo": 1, "hi": low - 1, "description": f"too short: {span}"})
    elif low is not None:
        below = "earlier than" if field.kind == "date" else "less than"
        classes.append({"valid": False, "lo": None, "hi": low - step,
                        "description": f"below the minimum: {below} {field.text(low)}"})
    if low is not None and high is not None:
        valid = f"in range: {unit}{field.text(low)} to {field.text(high)}"
    elif low is not None:
        valid = f"in range: {unit}{field.text(low)} or more"
    else:
        valid = f"in range: {field.text(high)} or less"
    classes.append({"valid": True, "lo": low, "hi": high, "description": valid})
    if high is not None:
        if field.kind == "length":
            above = f"too long: more than {high}"
        else:
            above = f"above the maximum: {'later than' if field.kind == 'date' else 'more than'} {field.text(high)}"
        classes.append({"valid": False, "lo": high + step, "hi": None, "description": above})
    for number, item in enumerate(classes, 1):
        item["id"] = f"EP{number}"
    return classes


def _representative(field: Field, item: dict):
    lo, hi, step = item["lo"], item["hi"], field.step
    if lo is not None and hi is not None:
        return lo + ((hi - lo) // step // 2) * step
    value = lo + OPEN_OFFSET * step if hi is None else hi - OPEN_OFFSET * step
    if field.representable(value):
        return value
    return lo if hi is None else hi  # pragma: no cover - only at the edges of the calendar


def _class_of(classes: list[dict], value) -> dict:
    for item in classes:
        if (item["lo"] is None or value >= item["lo"]) and (item["hi"] is None or value <= item["hi"]):
            return item
    raise HarnessError(f"Value {value} is off the step grid of the field")  # pragma: no cover - defensive


def partitions(spec: dict) -> list[dict]:
    """Equivalence classes: [{"id": "EPn", "valid", "description", "representative"(, "sample")}]."""
    field = Field(spec)
    result = []
    for item in _classes(field):
        value = _representative(field, item)
        entry = {"id": item["id"], "valid": item["valid"], "description": item["description"],
                 "representative": field.output(value)}
        if field.kind == "length":
            entry["sample"] = sample(value)
        result.append(entry)
    return result


def boundary_values(spec: dict, three_value: bool = False) -> list[dict]:
    """Boundary values sorted ascending: [{"value", "class", "valid", "boundary", "role"(, "sample")}]."""
    field = Field(spec)
    classes = _classes(field)
    step = field.step
    candidates = []
    if field.low is not None:
        candidates += [(field.low, "min", "boundary"), (field.low - step, "min", "neighbour")]
        if three_value:
            candidates.append((field.low + step, "min", "neighbour"))
    if field.high is not None:
        candidates += [(field.high, "max", "boundary"), (field.high + step, "max", "neighbour")]
        if three_value:
            candidates.append((field.high - step, "max", "neighbour"))
    chosen: dict = {}
    for value, boundary, role in candidates:
        if not field.representable(value):
            continue
        current = chosen.get(value)
        if current is None or (current[1] == "neighbour" and role == "boundary"):
            chosen[value] = (boundary, role)
    result = []
    for value in sorted(chosen):
        boundary, role = chosen[value]
        item = _class_of(classes, value)
        entry = {"value": field.output(value), "class": item["id"], "valid": item["valid"],
                 "boundary": boundary, "role": role}
        if field.kind == "length":
            entry["sample"] = sample(value)
        result.append(entry)
    return result


def analyse(spec: dict, three_value: bool = False) -> dict:
    field = Field(spec)
    return {"field": field.name, "type": field.kind, "rule": "three-value" if three_value else "two-value",
            "partitions": partitions(spec), "boundaries": boundary_values(spec, three_value)}


def _load(path: Path):
    if not Path(path).is_file():
        raise HarnessError(f"{path}: file not found")
    return read_json(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--spec", required=True, type=Path, help="JSON file with the field spec")
    parser.add_argument("--three-value", action="store_true", help="Three-value BVA (both neighbours), for P0")
    args = parser.parse_args(argv)
    try:
        result = analyse(_load(args.spec), args.three_value)
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
