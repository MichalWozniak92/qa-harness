import json
import re
import string
import subprocess
import sys
import uuid

import pytest

from conftest import REPO, write_json
from scripts import test_data
from scripts.common import HarnessError
from scripts.test_data import Generator, consumable_seed, generate

POLICY = {"min_length": 12, "upper": 1, "lower": True, "digit": 2, "special": 1}
REGISTRATION = {"name": "registration", "consumable": True, "count": 3, "fields": {
    "email": {"type": "email", "tag": "reg"},
    "password": {"type": "password", "policy": POLICY},
    "nickname": {"type": "string", "length": 12, "charset": "alnum"}}}
PROFILE = {"name": "profile", "fields": {
    "name": {"type": "name"}, "phone": {"type": "phone", "country": "GB"}, "born": {"type": "date", "start": "1950-01-01", "end": "2006-12-31"},
    "budget": {"type": "amount", "min": 10, "max": "99.99"}, "id": {"type": "uuid"}, "code": {"type": "otp", "digits": 4},
    "work_mail": {"type": "email", "subaddress": True}}}


def domain(email):
    return email.rsplit("@", 1)[1]


def test_same_seed_gives_same_output():
    first, second = Generator("seed-1"), Generator("seed-1")
    assert [first.email(), first.name(), first.uuid(), first.otp()] == [second.email(), second.name(), second.uuid(), second.otp()]
    assert Generator(7).email() == Generator("7").email()
    assert Generator("seed-1").email() != Generator("seed-2").email()
    assert generate(PROFILE, "s") == generate(PROFILE, "s")
    assert generate(REGISTRATION, "s", "run-1") == generate(REGISTRATION, "s", "run-1")


def test_consumable_data_differs_between_runs():
    run1 = generate(REGISTRATION, "base", "2026-11-26-run-1")
    run2 = generate(REGISTRATION, "base", "2026-11-26-run-2")
    emails1 = {r["email"] for r in run1["records"]}
    emails2 = {r["email"] for r in run2["records"]}
    assert len(emails1) == 3 and not emails1 & emails2
    assert run1["consumable"] is True and run1["run_id"] == "2026-11-26-run-1" and run1["generator"] == "registration"
    assert consumable_seed("base", "a") != consumable_seed("base", "b")
    assert consumable_seed("base", "a") == consumable_seed("base", "a")
    with pytest.raises(HarnessError, match="needs a run ID"):
        generate(REGISTRATION, "base")
    with pytest.raises(HarnessError, match="needs a run ID"):
        consumable_seed("base", " ")


def test_non_consumable_data_ignores_the_run_id():
    assert generate(PROFILE, "s", "r1")["records"] == generate(PROFILE, "s", "r2")["records"] == generate(PROFILE, "s")["records"]


def test_fields_are_independent_and_sorted():
    smaller = {"name": "x", "fields": {"nickname": REGISTRATION["fields"]["nickname"]}}
    both = {"name": "x", "fields": {"nickname": REGISTRATION["fields"]["nickname"], "code": {"type": "otp"}}}
    assert generate(smaller, "s")["records"][0]["nickname"] == generate(both, "s")["records"][0]["nickname"]
    assert list(generate(both, "s")["records"][0]) == ["code", "nickname"]


def test_emails_use_reserved_domains_only():
    generator = Generator("mail")
    emails = [generator.email("reg") for _ in range(200)] + [generator.email("QA-1", subaddress=True) for _ in range(50)]
    assert {domain(e) for e in emails} <= set(test_data.RESERVED_DOMAINS)
    assert all(re.fullmatch(r"reg\.[a-z0-9]{8}@example\.(com|net|org)", e) for e in emails[:200])
    assert all(re.fullmatch(r"qa-1\+[a-z0-9]{8}@example\.(com|net|org)", e) for e in emails[200:])
    records = generate(REGISTRATION, "s", "r", count=20)["records"]
    assert all(domain(r["email"]) in test_data.RESERVED_DOMAINS for r in records)
    with pytest.raises(HarnessError, match="E-mail tag"):
        generator.email("bad tag")


def test_password_satisfies_policy():
    generator = Generator("pw")
    for _ in range(50):
        password = generator.password(POLICY)
        assert len(password) >= 12
        assert any(c in string.ascii_uppercase for c in password)
        assert any(c in string.ascii_lowercase for c in password)
        assert sum(c in string.digits for c in password) >= 2
        assert any(c in test_data.SPECIAL for c in password)
    assert len(generator.password({"min_length": 4, "upper": 3, "digit": 3})) == 6
    assert len(generator.password()) == 12
    assert not any(c in test_data.SPECIAL for c in generator.password({"min_length": 30}))
    with pytest.raises(HarnessError, match="more characters than max_length"):
        generator.password({"min_length": 10, "max_length": 8})
    with pytest.raises(HarnessError, match="Unknown password policy keys: symbols"):
        generator.password({"symbols": 1})
    with pytest.raises(HarnessError, match="policy upper"):
        generator.password({"upper": -1})


def test_boundary_string_lengths():
    generator = Generator("b")
    items = generator.boundary_strings(3, 20)
    assert [(i["length"], i["valid"]) for i in items] == [(2, False), (3, True), (20, True), (21, False)]
    assert all(len(i["value"]) == i["length"] for i in items)
    assert [i["length"] for i in generator.boundary_strings(0, 5)] == [0, 5, 6]
    assert [i["length"] for i in generator.boundary_strings(4, 4)] == [3, 4, 5]
    assert all(len(i["value"]) == i["length"] for i in generator.boundary_strings(1, 2, "emoji"))
    with pytest.raises(HarnessError, match="greater than max_len"):
        generator.boundary_strings(5, 4)
    with pytest.raises(HarnessError, match="min_len must be a whole number"):
        generator.boundary_strings(-1, 4)


def test_strings_and_charsets():
    generator = Generator("c")
    for charset, alphabet in test_data.CHARSETS.items():
        value = generator.string(25, charset)
        assert len(value) == 25 and set(value) <= set(alphabet)
    assert generator.string(0) == ""
    assert all(len(ch) == 1 for ch in test_data.CHARSETS["emoji"])
    with pytest.raises(HarnessError, match="Unknown charset"):
        generator.string(3, "klingon")
    with pytest.raises(HarnessError, match="length must be a whole number"):
        generator.string(-1)


def test_phone_numbers_in_fiction_ranges():
    generator = Generator("tel")
    for _ in range(30):
        assert re.fullmatch(r"\+447700900\d{3}", generator.phone("GB"))
        assert re.fullmatch(r"\+1\d{3}55501\d{2}", generator.phone("us"))
        assert re.fullmatch(r"\+493023125\d{3}", generator.phone("DE"))
        assert re.fullmatch(r"\+480\d{8}", generator.phone("PL"))
    assert test_data.PHONE_RANGES["PL"]["reserved"] is False
    with pytest.raises(HarnessError, match="Unknown phone country"):
        generator.phone("FR")


def test_other_values():
    generator = Generator("misc")
    first, last = generator.name().split(" ")
    assert first in test_data.FIRST_NAMES and last in test_data.LAST_NAMES
    assert "2026-01-01" <= generator.date("2026-01-01", "2026-01-31") <= "2026-01-31"
    assert generator.date("2026-02-28", "2026-02-28") == "2026-02-28"
    for _ in range(30):
        value = generator.amount("0.01", 1)
        assert re.fullmatch(r"\d\.\d{2}", value) and "0.01" <= value <= "1.00"
    assert generator.amount(5, 5, places=0) == "5"
    assert generator.amount("1.234", "1.244", places=2) == "1.24"  # only 1.24 lies within the bounds
    assert uuid.UUID(generator.uuid()).version == 4
    assert re.fullmatch(r"\d{8}", generator.otp(8))


@pytest.mark.parametrize("call, message", [
    (lambda g: g.date("2026-02-01", "2026-01-01"), "start is after end"),
    (lambda g: g.date("2026-02-30", "2026-03-01"), "not a valid date"),
    (lambda g: g.date("01/02/2026", "2026-03-01"), "YYYY-MM-DD"),
    (lambda g: g.amount(10, 1), "min is greater than max"),
    (lambda g: g.amount("x", 1), "must be numbers"),
    (lambda g: g.amount(True, 1), "must be numbers"),
    (lambda g: g.amount("Infinity", 1), "must be numbers"),
    (lambda g: g.amount(1, 2, places=9), "places must be"),
    (lambda g: g.otp(3), "digits must be"),
])
def test_invalid_values(call, message):
    with pytest.raises(HarnessError, match=message):
        call(Generator("x"))


@pytest.mark.parametrize("spec, seed, message", [
    ([], "s", "JSON object"),
    ({"fields": {"a": {"type": "uuid"}}}, "s", "needs a 'name'"),
    ({"name": "g", "fields": {}}, "s", "non-empty object"),
    ({"name": "g", "fields": {"a": {"type": "uuid"}}}, "", "seed is required"),
    ({"name": "g", "fields": {"a": {"type": "uuid"}}}, None, "seed is required"),
    ({"name": "g", "fields": {"a": "uuid"}}, "s", "needs a 'type'"),
    ({"name": "g", "fields": {"a": {"type": "iban"}}}, "s", "unknown type 'iban'"),
    ({"name": "g", "fields": {"a": {"type": "uuid", "version": 4}}}, "s", "unknown options for uuid: version"),
    ({"name": "g", "fields": {"a": {"type": "string"}}}, "s", "needs a 'length'"),
    ({"name": "g", "fields": {"a": {"type": "date", "start": "2026-01-01"}}}, "s", "date needs end"),
    ({"name": "g", "fields": {"a": {"type": "amount"}}}, "s", "amount needs min and max"),
    ({"name": "g", "count": 0, "fields": {"a": {"type": "uuid"}}}, "s", "count must be"),
])
def test_invalid_generator_specs(spec, seed, message):
    with pytest.raises(HarnessError, match=message):
        generate(spec, seed)


def test_profile_generator():
    result = generate(PROFILE, "profile-seed", count=2)
    assert result["consumable"] is False and result["run_id"] is None and len(result["records"]) == 2
    record = result["records"][0]
    assert record["phone"].startswith("+447700900") and "+" in record["work_mail"].split("@")[0]
    assert len(record["code"]) == 4 and re.fullmatch(r"\d+\.\d{2}", record["budget"])


def test_cli(tmp_path, capsys):
    spec = write_json(tmp_path / "registration.json", REGISTRATION)
    assert test_data.main(["--spec", str(spec), "--seed", "abc", "--run-id", "run-1", "--count", "2"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert len(out["records"]) == 2 and out["seed"] == "abc"
    assert test_data.main(["--spec", str(spec), "--seed", "abc"]) == 2
    assert "needs a run ID" in capsys.readouterr().err
    assert test_data.main(["--spec", str(tmp_path / "missing.json"), "--seed", "abc"]) == 2
    assert capsys.readouterr().err.startswith("Error: ")


def test_runs_as_a_script(tmp_path):
    spec = write_json(tmp_path / "profile.json", PROFILE)
    command = [sys.executable, str(REPO / "scripts/test_data.py"), "--spec", str(spec), "--seed", "42"]
    first = subprocess.run(command, capture_output=True, text=True, check=False)
    second = subprocess.run(command, capture_output=True, text=True, check=False)
    assert first.returncode == 0, first.stderr
    assert first.stdout == second.stdout
    assert json.loads(first.stdout)["records"][0]["phone"].startswith("+447700900")
