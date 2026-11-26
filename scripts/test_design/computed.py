"""Expected values computed from a rule in the requirements registry (rule 63).

An expected computed value (sum, discount, limit, deadline) is never copied from the app or the code: it is
computed here from the rule stored with the requirement and the case records it as "computed from <ID>".

Registry entries may carry computed values:
  "computed_values": {"total": {"expression": "round_money(price * qty * (1 - discount_pct / 100))",
                                "inputs": {"price": "19.99", "qty": 3, "discount_pct": 10}, "unit": "EUR"}}

The expression is evaluated by a small safe evaluator built on ast, entirely in decimal.Decimal. Allowed:
numbers, names from inputs, + - * / // % ** (// and % follow Python's floor semantics), unary - and +,
parentheses, comparisons (< <= > >= == !=), ISO date literals ('2026-11-26'), and the functions
round_money(x, places=2) (ROUND_HALF_UP), round(x, n=0) (ROUND_HALF_EVEN, like Python), min, max, abs, ceil,
floor, days_between(a, b) (days from a to b) and add_days(date, n). Everything else (attributes, subscripts,
other calls, lambdas, comprehensions, unknown names) is rejected. Inputs are numbers, numeric strings or
YYYY-MM-DD dates. Outdated or removed requirements are not used.

Usage: python3 scripts/test_design/computed.py --registry requirements/KEY.json [--id REQ-ID]
"""
from __future__ import annotations

import argparse
import ast
import decimal
import json
import re
import sys
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.common import HarnessError, read_json  # noqa: E402

MAX_EXPRESSION = 2000
MAX_PLACES = 12
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
INACTIVE = ("outdated", "removed")
CONTEXT = decimal.Context(prec=28, rounding=ROUND_HALF_EVEN,
                          traps=[decimal.InvalidOperation, decimal.DivisionByZero, decimal.Overflow])
# name -> (minimum arguments, maximum arguments or None for any, allowed keywords)
FUNCTIONS = {
    "round_money": (1, 2, ("places",)), "round": (1, 2, ()), "min": (1, None, ()), "max": (1, None, ()),
    "abs": (1, 1, ()), "ceil": (1, 1, ()), "floor": (1, 1, ()), "days_between": (2, 2, ()), "add_days": (2, 2, ()),
}
OPERATORS = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/", ast.FloorDiv: "//", ast.Mod: "%", ast.Pow: "**"}
COMPARISONS = {ast.Lt: lambda a, b: a < b, ast.LtE: lambda a, b: a <= b, ast.Gt: lambda a, b: a > b,
               ast.GtE: lambda a, b: a >= b, ast.Eq: lambda a, b: a == b, ast.NotEq: lambda a, b: a != b}
FORBIDDEN = {
    "Attribute": "attribute access", "Subscript": "subscripts", "Lambda": "lambdas", "ListComp": "comprehensions",
    "SetComp": "comprehensions", "DictComp": "comprehensions", "GeneratorExp": "comprehensions",
    "BoolOp": "and/or", "IfExp": "conditional expressions", "NamedExpr": "assignments", "Starred": "unpacking",
}


def _as_date(text: str) -> date | None:
    if not DATE_PATTERN.match(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def to_value(raw, name: str = "value"):
    """Convert an input to Decimal or date. Floats go through their shortest repr, so 0.1 stays 0.1."""
    if isinstance(raw, bool) or raw is None:
        raise HarnessError(f"Input {name!r} must be a number or a YYYY-MM-DD date, not {raw!r}")
    if isinstance(raw, (int, float)):
        value = Decimal(repr(raw)) if isinstance(raw, float) else Decimal(raw)
    elif isinstance(raw, str):
        parsed = _as_date(raw.strip())
        if parsed is not None:
            return parsed
        try:
            value = Decimal(raw.strip())
        except decimal.InvalidOperation:
            raise HarnessError(f"Input {name!r} must be a number or a YYYY-MM-DD date, not {raw!r}") from None
    else:
        raise HarnessError(f"Input {name!r} must be a number or a YYYY-MM-DD date, not {type(raw).__name__}")
    if not value.is_finite():
        raise HarnessError(f"Input {name!r} must be a finite number")
    return value


def format_value(value) -> str:
    """Decimal as plain digits (no exponent, no negative zero), date as YYYY-MM-DD, bool as true/false."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, date):
        return value.isoformat()
    if value == 0:
        value = abs(value)
    return format(value, "f")


class _Evaluator:
    def __init__(self, expression: str, inputs: dict):
        self.expression = expression
        self.inputs = {name: to_value(raw, name) for name, raw in inputs.items()}

    def fail(self, node, message: str):
        segment = ast.get_source_segment(self.expression, node) or ""
        raise HarnessError(f"{message} at '{segment}'" if segment else message)

    def visit(self, node):
        handler = getattr(self, f"visit_{type(node).__name__}", None)
        if handler is None:
            kind = FORBIDDEN.get(type(node).__name__, type(node).__name__)
            self.fail(node, f"Not allowed in a computed value: {kind}")
        return handler(node)

    def visit_Expression(self, node):
        return self.visit(node.body)

    def visit_Constant(self, node):
        value = node.value
        if isinstance(value, str):
            parsed = _as_date(value)
            if parsed is None:
                self.fail(node, "Only YYYY-MM-DD date strings are allowed as text")
            return parsed
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            self.fail(node, "Only numbers and dates are allowed as literals")
        segment = (ast.get_source_segment(self.expression, node) or "").replace("_", "")
        try:
            return Decimal(segment)
        except decimal.InvalidOperation:
            return Decimal(repr(value) if isinstance(value, float) else value)

    def visit_Name(self, node):
        if node.id in self.inputs:
            return self.inputs[node.id]
        if node.id in FUNCTIONS:
            self.fail(node, f"Function {node.id} must be called")
        known = ", ".join(sorted(self.inputs)) or "none"
        self.fail(node, f"Unknown name {node.id!r} (inputs: {known})")

    def number(self, node, value):
        if not isinstance(value, Decimal):
            self.fail(node, "Arithmetic needs numbers")
        return value

    def visit_BinOp(self, node):
        if type(node.op) not in OPERATORS:
            self.fail(node, "Not allowed in a computed value: operator")
        left = self.number(node.left, self.visit(node.left))
        right = self.number(node.right, self.visit(node.right))
        op = type(node.op)
        if op is ast.Add:
            return left + right
        if op is ast.Sub:
            return left - right
        if op is ast.Mult:
            return left * right
        if op is ast.Div:
            return left / right
        if op is ast.Pow:
            return left ** right
        quotient, remainder = divmod(left, right)
        if remainder and (remainder < 0) != (right < 0):  # Decimal truncates; follow Python's floor semantics
            quotient, remainder = quotient - 1, remainder + right
        return quotient if op is ast.FloorDiv else remainder

    def visit_UnaryOp(self, node):
        if not isinstance(node.op, (ast.USub, ast.UAdd)):
            self.fail(node, "Not allowed in a computed value: operator")
        value = self.number(node.operand, self.visit(node.operand))
        return -value if isinstance(node.op, ast.USub) else +value

    def visit_Compare(self, node):
        left = self.visit(node.left)
        for op, comparator in zip(node.ops, node.comparators):
            right = self.visit(comparator)
            if type(op) not in COMPARISONS:
                self.fail(node, "Not allowed in a computed value: this comparison")
            if not (isinstance(left, Decimal) and isinstance(right, Decimal)) and \
                    not (isinstance(left, date) and isinstance(right, date)):
                self.fail(node, "Comparisons need two numbers or two dates")
            if not COMPARISONS[type(op)](left, right):
                return False
            left = right
        return True

    def integer(self, node, value, what: str, low: int, high: int) -> int:
        if not isinstance(value, Decimal) or value != value.to_integral_value() or not low <= value <= high:
            self.fail(node, f"{what} must be a whole number from {low} to {high}")
        return int(value)

    def visit_Call(self, node):
        if not isinstance(node.func, ast.Name) or node.func.id not in FUNCTIONS:
            self.fail(node, "Only these functions can be called: " + ", ".join(sorted(FUNCTIONS)))
        name = node.func.id
        low, high, keywords = FUNCTIONS[name]
        args = [self.visit(arg) for arg in node.args]
        for keyword in node.keywords:
            if keyword.arg not in keywords:
                self.fail(node, f"{name}() has no keyword argument {keyword.arg!r}")
            args.append(self.visit(keyword.value))
        if len(args) < low or (high is not None and len(args) > high):
            count = f"{low}" if high == low else f"{low} or more" if high is None else f"{low} to {high}"
            self.fail(node, f"{name}() takes {count} argument{'' if high == 1 else 's'}")
        if name in ("round_money", "round"):
            value = self.number(node, args[0])
            default = 2 if name == "round_money" else 0
            places = self.integer(node, args[1], "places", -MAX_PLACES, MAX_PLACES) if len(args) > 1 else default
            if name == "round_money" and places < 0:
                self.fail(node, "round_money places cannot be negative")
            return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP if name == "round_money" else ROUND_HALF_EVEN)
        if name in ("min", "max"):
            if not (all(isinstance(a, Decimal) for a in args) or all(isinstance(a, date) for a in args)):
                self.fail(node, f"{name}() needs all numbers or all dates")
            return min(args) if name == "min" else max(args)
        if name == "abs":
            return abs(self.number(node, args[0]))
        if name in ("ceil", "floor"):
            return self.number(node, args[0]).to_integral_value(ROUND_CEILING if name == "ceil" else ROUND_FLOOR)
        if name == "days_between":
            if not all(isinstance(a, date) for a in args):
                self.fail(node, "days_between() needs two dates")
            return Decimal((args[1] - args[0]).days)
        if not isinstance(args[0], date):
            self.fail(node, "add_days() needs a date first")
        days = self.integer(node, args[1], "days", -3_000_000, 3_000_000)
        try:
            return args[0] + timedelta(days=days)
        except OverflowError:
            self.fail(node, "add_days() leaves the supported date range")


def evaluate(expression: str, inputs: dict | None = None):
    """Evaluate a rule expression safely; returns Decimal, date or bool."""
    if not isinstance(expression, str) or not expression.strip():
        raise HarnessError("The expression must be a non-empty string")
    if len(expression) > MAX_EXPRESSION:
        raise HarnessError(f"The expression is longer than {MAX_EXPRESSION} characters")
    if inputs is not None and not isinstance(inputs, dict):
        raise HarnessError("inputs must be an object: name -> value")
    try:
        tree = ast.parse(expression.strip(), mode="eval")
    except SyntaxError as exc:
        raise HarnessError(f"Invalid expression: {exc.msg}") from None
    evaluator = _Evaluator(expression.strip(), inputs or {})
    try:
        with decimal.localcontext(CONTEXT):
            return evaluator.visit(tree)
    except decimal.DivisionByZero:
        raise HarnessError("Division by zero") from None
    except decimal.DecimalException as exc:
        raise HarnessError(f"Invalid arithmetic ({type(exc).__name__})") from None
    except RecursionError:
        raise HarnessError("The expression is nested too deeply") from None


def expected_text(result: dict) -> str:
    """The expected-result wording for a case, e.g. 'total = 53.97 EUR (computed from SHOP-12-AC2)'."""
    unit = f" {result['unit']}" if result.get("unit") else ""
    return f"{result['name']} = {result['value']}{unit} (computed from {result['computed_from']})"


def compute_requirement(requirement: dict) -> dict[str, dict]:
    """All computed values of one requirement: name -> {name, value, unit, computed_from, expression, inputs, expected}."""
    if not isinstance(requirement, dict) or not isinstance(requirement.get("id"), str) or not requirement["id"]:
        raise HarnessError("A requirement needs an 'id'")
    requirement_id = requirement["id"]
    values = {} if requirement.get("computed_values") is None else requirement["computed_values"]
    if not isinstance(values, dict):
        raise HarnessError(f"{requirement_id}: computed_values must be an object")
    result = {}
    for name in sorted(values):
        item = values[name]
        if not isinstance(item, dict) or "expression" not in item:
            raise HarnessError(f"{requirement_id} {name}: needs an 'expression'")
        inputs = item.get("inputs") or {}
        unit = item.get("unit")
        if unit is not None and not isinstance(unit, str):
            raise HarnessError(f"{requirement_id} {name}: unit must be text")
        try:
            value = evaluate(item["expression"], inputs)
        except HarnessError as exc:
            raise HarnessError(f"{requirement_id} {name}: {exc}") from None
        entry = {"name": name, "value": format_value(value), "unit": unit, "computed_from": requirement_id,
                 "expression": item["expression"], "inputs": inputs, "status": requirement.get("status")}
        entry["expected"] = expected_text(entry)
        result[name] = entry
    return result


def compute_registry(registry: dict, requirement_id: str | None = None) -> dict:
    """Computed values of a registry document {"requirements": [...]}, or of one requirement by ID."""
    requirements = registry.get("requirements") if isinstance(registry, dict) else None
    if not isinstance(requirements, list):
        raise HarnessError("The registry needs a 'requirements' list")
    if requirement_id is not None:
        found = [r for r in requirements if isinstance(r, dict) and r.get("id") == requirement_id]
        if not found:
            raise HarnessError(f"{requirement_id} is not in the registry")
        requirement = found[0]
        if requirement.get("status") in INACTIVE:
            replacement = f" (superseded by {requirement['superseded_by']})" if requirement.get("superseded_by") else ""
            raise HarnessError(f"{requirement_id} is {requirement['status']}{replacement}; compute from the current requirement")
        if not requirement.get("computed_values"):
            raise HarnessError(f"{requirement_id} has no computed_values")
        selected, skipped = [requirement], []
    else:
        with_values = [r for r in requirements if isinstance(r, dict) and r.get("computed_values")]
        selected = [r for r in with_values if r.get("status") not in INACTIVE]
        skipped = [{"id": r.get("id"), "status": r.get("status")} for r in with_values if r.get("status") in INACTIVE]
    return {"source_key": registry.get("source_key"),
            "values": {r["id"]: compute_requirement(r) for r in selected}, "skipped": skipped}


def _load(path: Path):
    if not Path(path).is_file():
        raise HarnessError(f"{path}: file not found")
    return read_json(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--registry", required=True, type=Path, help="requirements/KEY.json")
    parser.add_argument("--id", dest="requirement_id", help="Only this requirement")
    args = parser.parse_args(argv)
    try:
        result = compute_registry(_load(args.registry), args.requirement_id)
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
