"""Seeded, reproducible synthetic test data (rule 36).

The same seed always gives the same data, so a failing run can be repeated with identical inputs. Consumable
data (registration e-mails, one-time codes) must be fresh in every run: a consumable generator combines its
seed with the run ID (consumable_seed), so two runs never reuse the same records. Nothing here is a copy of
production data: e-mails use the reserved example.com / example.net / example.org domains and phone numbers
use ranges reserved for fiction where a country has one.

Generator files (later test-data/generators/<name>.json):
  {"name": "registration", "consumable": true, "count": 3,
   "fields": {"email": {"type": "email", "tag": "reg"},
              "password": {"type": "password", "policy": {"min_length": 12, "upper": 1, "digit": 1, "special": 1}},
              "nickname": {"type": "string", "length": 12, "charset": "alnum"}}}
Field types: email (tag, subaddress), phone (country), name, string (length, charset), password (policy),
date (start, end), amount (min, max, places), uuid, otp (digits). Every field of every record has its own
derived seed, so adding a field does not change the values of the others.

Usage: python3 scripts/test_data.py --spec generator.json --seed SEED [--run-id RUN_ID] [--count N]
"""
from __future__ import annotations

import argparse
import json
import random
import re
import string
import sys
import uuid as uuid_module
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, InvalidOperation
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.common import HarnessError, read_json, sha256_text  # noqa: E402

RESERVED_DOMAINS = ("example.com", "example.net", "example.org")  # RFC 2606
TAG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SPECIAL = "!#$%&*+-=?@^_"
CHARSETS = {
    "ascii": string.ascii_letters + string.digits + string.punctuation,
    "alnum": string.ascii_letters + string.digits,
    "unicode": "ąćęłńóśźżÄÖÜßéèñçøåŁŻαβγδΩЖЯжя日本語中文한국",
    "emoji": "\U0001F600\U0001F603\U0001F604\U0001F601\U0001F389\U0001F44D\U0001F680\U0001F370\U0001F30D"
             "\U0001F525\U0001F4A1\U0001F4E6\U0001F6D2✅",
    "rtl": "אבגדהוזחטיכלמנסעפצקרשת" "ابتثجحخدذرزسشصضطظعغفقكلمنهوي",
    "whitespace": " \t\n  　",
}
# Lengths count code points; every emoji above is a single code point.
PHONE_RANGES = {
    "GB": {"reserved": True, "note": "Ofcom drama range 07700 900000 to 900999"},
    "US": {"reserved": True, "note": "NANP fictional range 555-0100 to 555-0199 (any area code)"},
    "DE": {"reserved": True, "note": "Bundesnetzagentur drama range (030) 23125 000 to 999"},
    "PL": {"reserved": False, "note": "no published fiction range; the national number starts with 0, "
                                      "which is never assigned to subscribers, so it cannot reach a real person"},
}
US_AREA_CODES = ("202", "212", "312", "415", "503", "617", "702", "808")
FIRST_NAMES = ("Alex", "Anna", "Avery", "Casey", "Eva", "Jamie", "Jan", "Jordan", "Leo", "Mia", "Morgan", "Noah",
               "Riley", "Robin", "Sam", "Taylor", "Zoë", "Łucja")
LAST_NAMES = ("Brown", "García", "Jensen", "Kowalski", "Martin", "Müller", "Novak", "Nowak", "Rossi", "Schmidt",
              "Silva", "Smith")
PASSWORD_CLASSES = {"upper": string.ascii_uppercase, "lower": string.ascii_lowercase, "digit": string.digits,
                    "special": SPECIAL}
FIELD_OPTIONS = {
    "email": {"tag", "subaddress"}, "phone": {"country"}, "name": set(), "string": {"length", "charset"},
    "password": {"policy"}, "date": {"start", "end"}, "amount": {"min", "max", "places"}, "uuid": set(),
    "otp": {"digits"},
}
MAX_COUNT = 10_000
MAX_LENGTH = 1_000_000


def _seed_number(seed) -> int:
    return int(sha256_text(str(seed)), 16)


def consumable_seed(base_seed, run_id) -> str:
    """The seed for consumable data: the generator seed combined with the run ID, so every run differs."""
    if run_id is None or not str(run_id).strip():
        raise HarnessError("Consumable data needs a run ID, so every run gets fresh records (rule 36)")
    return sha256_text(f"{base_seed}\n{run_id}")[:16]


def _date(value, what: str) -> date:
    if not isinstance(value, str) or not DATE_PATTERN.match(value):
        raise HarnessError(f"{what} must be a date in YYYY-MM-DD form")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise HarnessError(f"{what} {value!r} is not a valid date") from None


def _whole(value, what: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise HarnessError(f"{what} must be a whole number from {low} to {high}")
    return value


class Generator:
    """Synthetic values from random.Random seeded with the SHA-256 of the seed (str(seed), so 7 and "7" match)."""

    def __init__(self, seed: str | int):
        self.seed = seed
        self._rng = random.Random(_seed_number(seed))

    def _pick(self, alphabet: str, length: int) -> str:
        return "".join(self._rng.choice(alphabet) for _ in range(length))

    def email(self, tag: str = "qa", subaddress: bool = False) -> str:
        """tag.random@reserved-domain, or tag+random@reserved-domain as the subaddress variant."""
        tag = str(tag).lower()
        if not TAG_PATTERN.match(tag):
            raise HarnessError(f"E-mail tag {tag!r} must be 1-32 characters: a-z, 0-9, '-' or '_'")
        local = f"{tag}{'+' if subaddress else '.'}{self._pick(string.ascii_lowercase + string.digits, 8)}"
        return f"{local}@{self._rng.choice(RESERVED_DOMAINS)}"

    def phone(self, country: str = "GB") -> str:
        """An E.164 number in a range reserved for fiction (see PHONE_RANGES; PL has none)."""
        country = str(country).upper()
        if country == "GB":
            return f"+447700900{self._rng.randrange(1000):03d}"
        if country == "US":
            return f"+1{self._rng.choice(US_AREA_CODES)}55501{self._rng.randrange(100):02d}"
        if country == "DE":
            return f"+493023125{self._rng.randrange(1000):03d}"
        if country == "PL":
            return f"+480{self._rng.randrange(10 ** 8):08d}"
        raise HarnessError(f"Unknown phone country {country!r}; choose one of {', '.join(sorted(PHONE_RANGES))}")

    def name(self) -> str:
        return f"{self._rng.choice(FIRST_NAMES)} {self._rng.choice(LAST_NAMES)}"

    def string(self, length: int, charset: str = "ascii") -> str:
        """A string of `length` code points from one of CHARSETS."""
        length = _whole(length, "length", 0, MAX_LENGTH)
        if charset not in CHARSETS:
            raise HarnessError(f"Unknown charset {charset!r}; choose one of {', '.join(CHARSETS)}")
        return self._pick(CHARSETS[charset], length)

    def boundary_strings(self, min_len: int, max_len: int, charset: str = "alnum") -> list[dict]:
        """Strings of length min-1 (when min > 0), min, max and max+1: [{"length", "valid", "value"}]."""
        min_len = _whole(min_len, "min_len", 0, MAX_LENGTH)
        max_len = _whole(max_len, "max_len", 0, MAX_LENGTH)
        if min_len > max_len:
            raise HarnessError("min_len is greater than max_len")
        lengths = sorted({n for n in (min_len - 1, min_len, max_len, max_len + 1) if n >= 0})
        return [{"length": n, "valid": min_len <= n <= max_len, "value": self.string(n, charset)} for n in lengths]

    def password(self, policy: dict | None = None) -> str:
        """A password meeting {"min_length", "max_length", "upper", "lower", "digit", "special"} (bool or count)."""
        policy = dict(policy or {})
        unknown = set(policy) - {"min_length", "max_length", *PASSWORD_CLASSES}
        if unknown:
            raise HarnessError(f"Unknown password policy keys: {', '.join(sorted(unknown))}")
        required = {}
        for name in PASSWORD_CLASSES:
            value = policy.get(name, False)
            required[name] = int(value) if isinstance(value, bool) else _whole(value, f"policy {name}", 0, 64)
        min_length = _whole(policy.get("min_length", 12), "policy min_length", 1, 1024)
        chars = [self._rng.choice(PASSWORD_CLASSES[name]) for name, count in required.items() for _ in range(count)]
        length = max(min_length, len(chars))
        max_length = policy.get("max_length")
        if max_length is not None and length > _whole(max_length, "policy max_length", 1, 1024):
            raise HarnessError("The password policy needs more characters than max_length allows")
        pool = CHARSETS["alnum"] + (SPECIAL if required["special"] else "")  # classes not required are not forbidden
        chars += [self._rng.choice(pool) for _ in range(length - len(chars))]
        self._rng.shuffle(chars)
        return "".join(chars)

    def date(self, start: str, end: str) -> str:
        """A YYYY-MM-DD date between start and end (inclusive)."""
        first, last = _date(start, "start"), _date(end, "end")
        if first > last:
            raise HarnessError("start is after end")
        return date.fromordinal(self._rng.randint(first.toordinal(), last.toordinal())).isoformat()

    def amount(self, min, max, places: int = 2) -> str:  # noqa: A002 - names match the generator file keys
        """A decimal amount between min and max (inclusive) with `places` decimals, as a string."""
        places = _whole(places, "places", 0, 6)
        try:
            low, high = Decimal(str(min)), Decimal(str(max))
        except InvalidOperation:
            raise HarnessError("amount min and max must be numbers") from None
        if isinstance(min, bool) or isinstance(max, bool) or not (low.is_finite() and high.is_finite()):
            raise HarnessError("amount min and max must be numbers")
        scale = Decimal(10) ** places
        first = int((low * scale).to_integral_value(ROUND_CEILING))
        last = int((high * scale).to_integral_value(ROUND_FLOOR))
        if first > last:
            raise HarnessError("amount min is greater than max")
        return format(Decimal(self._rng.randint(first, last)).scaleb(-places), "f")

    def uuid(self) -> str:
        return str(uuid_module.UUID(int=self._rng.getrandbits(128), version=4))

    def otp(self, digits: int = 6) -> str:
        return self._pick(string.digits, _whole(digits, "digits", 4, 10))


def _field_value(generator: Generator, name: str, field) -> str | list:
    if not isinstance(field, dict) or "type" not in field:
        raise HarnessError(f"Field {name!r} needs a 'type'")
    kind = field["type"]
    if kind not in FIELD_OPTIONS:
        raise HarnessError(f"Field {name!r}: unknown type {kind!r}; choose one of {', '.join(sorted(FIELD_OPTIONS))}")
    options = {k: v for k, v in field.items() if k != "type"}
    unknown = set(options) - FIELD_OPTIONS[kind]
    if unknown:
        raise HarnessError(f"Field {name!r}: unknown options for {kind}: {', '.join(sorted(unknown))}")
    if kind == "string" and "length" not in options:
        raise HarnessError(f"Field {name!r}: a string needs a 'length'")
    if kind in ("date", "amount"):
        needed = ("start", "end") if kind == "date" else ("min", "max")
        missing = [key for key in needed if key not in options]
        if missing:
            raise HarnessError(f"Field {name!r}: {kind} needs {' and '.join(missing)}")
    return getattr(generator, kind)(**options)


def generate(spec: dict, seed, run_id=None, count: int | None = None) -> dict:
    """Records from a generator file; consumable generators need a run ID and differ between runs."""
    if not isinstance(spec, dict):
        raise HarnessError("The generator spec must be a JSON object")
    name = spec.get("name")
    if not isinstance(name, str) or not name:
        raise HarnessError("The generator spec needs a 'name'")
    fields = spec.get("fields")
    if not isinstance(fields, dict) or not fields:
        raise HarnessError(f"Generator {name}: 'fields' must be a non-empty object")
    if seed is None or not str(seed).strip():
        raise HarnessError("A seed is required, so the data can be reproduced")
    consumable = spec.get("consumable") is True
    total = _whole(count if count is not None else spec.get("count", 1), "count", 1, MAX_COUNT)
    effective = consumable_seed(seed, run_id) if consumable else str(seed)
    records = []
    for index in range(total):
        records.append({field: _field_value(Generator(f"{effective}|{index}|{field}"), field, fields[field])
                        for field in sorted(fields)})
    return {"generator": name, "consumable": consumable, "seed": seed, "run_id": run_id, "records": records}


def _load(path: Path):
    if not Path(path).is_file():
        raise HarnessError(f"{path}: file not found")
    return read_json(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--spec", required=True, type=Path, help="Generator file (test-data/generators/<name>.json)")
    parser.add_argument("--seed", required=True, help="Seed; the same seed gives the same data")
    parser.add_argument("--run-id", help="Run ID; required for consumable generators")
    parser.add_argument("--count", type=int, help="Number of records (default: the file's count or 1)")
    args = parser.parse_args(argv)
    try:
        result = generate(_load(args.spec), args.seed, args.run_id, args.count)
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
