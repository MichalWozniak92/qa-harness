"""Defect draft validator (rules 18, 37 and 58): structure, title, steps, sources, evidence, secrets."""
import json

import pytest

from conftest import REPO
from scripts import validate_bug_report as vbr
from scripts.common import HarnessError

GOOD = """# Checkout: total ignores the discount code when the cart has 3 items

## Preconditions

Account buyer.alpha@example.com (role: customer), cart with 3 items, flag new_checkout on.

## Environment

Build 1.4.0 (812), commit 3f2a9c1d7e0b; iPhone 15, iOS 18.1; backend staging.

## Steps to reproduce

1. Open the cart
2. Enter the code SAVE10 in the discount field
3. Tap Apply

## Expected result

Total drops by 10% to 26.97 EUR (computed from SHOP-12-AC2).
Classification: Requirement

## Actual result

Total stays 29.97 EUR; the API answers HTTP 422 (logs/app.log:2). Always, 3 of 3 attempts.

## User impact

Who: every customer with a discount code on iOS. Blocked: the discount at checkout. Workaround: none.
About 30% of orders use a code (ASSUMPTION: no analytics source).

## Logs

```
POST /cart/discount 422 Unprocessable Entity (logs/app.log:2)
```

## Attachments

- `screenshots/L-1a2b3c-run1-total.png`
- `logs/app.log`

## Priority

P1 proposal: checkout is a critical path.

## Related

SHOP-7 (possible duplicate, the tester decides).
"""


@pytest.fixture
def run(tmp_path):
    folder = tmp_path / "run"
    (folder / "screenshots").mkdir(parents=True)
    (folder / "logs").mkdir()
    (folder / "defect-handoff").mkdir()
    (folder / "screenshots/L-1a2b3c-run1-total.png").write_bytes(b"png")
    (folder / "logs/app.log").write_text("start\nPOST /cart/discount 422 Unprocessable Entity\nend\n")
    return folder


def errors_for(text, run):
    return vbr.validate_text(text, run)


def test_a_complete_draft_passes(run):
    assert errors_for(GOOD, run) == []


def test_structure_order_unknown_duplicates_and_missing(run):
    text = GOOD.replace("## Environment", "## Notes").replace("## Priority", "## Logs")
    errors = errors_for(text, run)
    assert any("unknown section '## Notes'" in e for e in errors)
    assert any("appears twice" in e for e in errors) and "missing section '## Environment'" in errors
    swapped = GOOD.replace("## Expected result", "## TMP").replace("## Actual result", "## Expected result").replace("## TMP", "## Actual result")
    assert any("out of order" in e for e in errors_for(swapped, run))
    empty = GOOD.replace("Build 1.4.0 (812), commit 3f2a9c1d7e0b; iPhone 15, iOS 18.1; backend staging.", "")
    assert "section '## Environment' is empty" in errors_for(empty, run)
    assert "the draft must start with '# <title>'" in errors_for("No title\n" + GOOD, run)
    extra = GOOD.replace("## Preconditions", "stray text\n\n## Preconditions").replace("## Related", "# Again\n## Related")
    found = errors_for(extra, run)
    assert any("text between the title" in e for e in found) and any("a second '# ' title" in e for e in found)


@pytest.mark.parametrize("title, message", [
    ("Checkout is broken", "must read"),
    ("Checkout: payment not working after tapping Pay", "vague ('not working')"),
    ("Login: an issue when the password is wrong", "vague ('issue')"),
    ("Cart: " + "x" * 260 + " when empty", "longer than"),
])
def test_title_rules(run, title, message):
    text = GOOD.replace("# Checkout: total ignores the discount code when the cart has 3 items", f"# {title}")
    assert any(message in e for e in errors_for(text, run)), title


def test_steps_numbered_one_action_each(run):
    text = GOOD.replace("2. Enter the code SAVE10 in the discount field\n3. Tap Apply",
                        "3. Enter the code SAVE10 and tap Apply\n- Wait\n4. Scroll; check the total")
    errors = errors_for(text, run)
    assert any("step number 3, expected 2" in e for e in errors)
    assert sum("one action per step" in e for e in errors) == 2
    assert any("every step is a numbered line" in e for e in errors)


def test_expected_result_needs_source_classification_and_no_code(run):
    no_source = GOOD.replace("(computed from SHOP-12-AC2)", "")
    assert any("expected result needs a source" in e for e in errors_for(no_source, run))
    code = GOOD.replace("(computed from SHOP-12-AC2)", "(lib/cart/total.dart:42)")
    errors = errors_for(code, run)
    assert any("never code (rule 58)" in e for e in errors) and any("needs a source" in e for e in errors)
    unclassified = GOOD.replace("Classification: Requirement", "")
    assert any("Classification: Requirement' or" in e for e in errors_for(unclassified, run))
    heuristic = no_source.replace("Classification: Requirement", "Classification: Extended\nHeuristic: platform guidelines")
    assert errors_for(heuristic, run) == []
    req_heuristic = no_source.replace("Classification: Requirement", "Classification: Requirement\nHeuristic: platform guidelines")
    assert any("needs a source" in e for e in errors_for(req_heuristic, run))
    for source in ("docs/source/checkout-spec.md, p. 4", "https://www.figma.com/design/abc/Shop?node-id=12-34", "spec section 3.2"):
        assert errors_for(GOOD.replace("computed from SHOP-12-AC2", source), run) == [], source


def test_actual_result_frequency_and_mocked_fe(run):
    text = GOOD.replace("Always, 3 of 3 attempts.", "Sometimes.")
    assert any("how often" in e for e in errors_for(text, run))
    assert any("impossible" in e for e in errors_for(GOOD.replace("Always, 3 of 3 attempts.", "4 of 3 attempts."), run))
    assert any("impossible" in e for e in errors_for(GOOD.replace("Always, 3 of 3 attempts.", "0 of 3 attempts."), run))
    assert errors_for(GOOD.replace("Always, 3 of 3 attempts.", "2 of 5 attempts."), run) == []
    mocked = GOOD.replace("flag new_checkout on.", "flag new_checkout on, Proxyman rule qa-discount returns a mocked 200.")
    assert any("Mocked FE" in e for e in errors_for(mocked, run))
    assert errors_for(mocked.replace("Always, 3 of 3", "Mocked FE. Always, 3 of 3"), run) == []


def test_user_impact_workaround_and_numbers(run):
    text = GOOD.replace("Workaround: none.", "").replace(" (ASSUMPTION: no analytics source)", "")
    errors = errors_for(text, run)
    assert any("workaround" in e for e in errors) and any("number without a source" in e for e in errors)
    sourced = GOOD.replace("(ASSUMPTION: no analytics source)", "(Source: docs/source/kpi.md, p. 2)")
    assert errors_for(sourced, run) == []


def test_error_codes_need_evidence_on_the_line_or_in_logs(run):
    no_ref = GOOD.replace("HTTP 422 (logs/app.log:2)", "HTTP 422")
    assert errors_for(no_ref, run) == []  # the same code is quoted in Logs with a reference
    unknown = GOOD.replace("HTTP 422 (logs/app.log:2)", "error code CART_LOCKED")
    errors = errors_for(unknown, run)
    assert [e for e in errors if "has no evidence reference" in e] == [
        "line 24: 'error code CART_LOCKED' has no evidence reference on its line or in Logs (rule 18); "
        "cite e.g. logs/app.log:120 or leave the code out"]
    logs_without_ref = GOOD.replace("422 Unprocessable Entity (logs/app.log:2)", "422 Unprocessable Entity")
    assert any("Logs quote" in e for e in errors_for(logs_without_ref, run))
    attachment_name = GOOD.replace("HTTP 422 (logs/app.log:2)", "status 500 (see app.log)")
    assert errors_for(attachment_name, run) == []


def test_evidence_and_attachments_exist_in_the_run(run):
    missing = GOOD.replace("(logs/app.log:2). Always", "(logs/other.log:2). Always")
    assert any("evidence logs/other.log is neither" in e for e in errors_for(missing, run))
    beyond = GOOD.replace("(logs/app.log:2). Always", "(logs/app.log:99). Always")
    assert any("beyond the end of the file (3 lines)" in e for e in errors_for(beyond, run))
    attachments = GOOD.replace("- `logs/app.log`", "- `recordings/missing.mp4`\n- `../outside.png`\n- a note without a path\n- /etc/passwd.txt")
    errors = errors_for(attachments, run)
    assert any("recordings/missing.mp4 does not exist" in e for e in errors)
    assert any("../outside.png must be a path relative" in e for e in errors)
    assert any("attachment without a file path" in e for e in errors)
    assert any("/etc/passwd.txt must be a path relative" in e for e in errors)
    none = GOOD.split("## Attachments")[0] + "## Attachments\n\nsee folder\n"
    assert any("at least one evidence file as a list item" in e for e in errors_for(none, run))
    only_missing = GOOD.replace("- `screenshots/L-1a2b3c-run1-total.png`\n- `logs/app.log`", "- recordings/a.mp4")
    assert any("recordings/a.mp4 does not exist" in e for e in errors_for(only_missing, run))
    assert any("pass --run" in e for e in vbr.validate_text(GOOD, None))


def test_secrets_and_code_references_stay_out_of_the_draft(run):
    secret = GOOD.replace("backend staging.", "backend staging, token=abcd1234secret, owner ann@client-mail.com.")
    assert any("possible secret or personal data (email, key_value_secret)" in e for e in errors_for(secret, run))
    long_commit = GOOD.replace("commit 3f2a9c1d7e0b", "commit " + "a1" * 20)
    assert any("long_hex" in e for e in errors_for(long_commit, run))
    code = GOOD.replace("Total stays 29.97 EUR;", "Total stays 29.97 EUR (bug in lib/cart/total.dart:42@3f2a9c1);")
    assert any("dev-notes.md" in e for e in errors_for(code, run))
    in_logs = GOOD.replace("422 Unprocessable Entity (logs/app.log:2)\n", "422 Unprocessable Entity (logs/app.log:2)\n  at total.dart:42\n")
    assert errors_for(in_logs, run) == []


def test_validate_file_infers_the_run_and_reads_profile_rules(run, deployed):
    draft = run / "defect-handoff/bug-draft.md"
    draft.write_text(GOOD)
    assert vbr.default_run(draft) == run.resolve() and vbr.default_run(run / "x.md") is None
    assert vbr.validate(draft, root=deployed) == []
    assert vbr.validate(draft, run, REPO) == []
    with pytest.raises(HarnessError):
        vbr.validate(run / "missing.md")
    rules = vbr._rules(run)  # no profile there: reserved domains only
    assert rules["keep_email_domains"] == ["example.com", "example.net", "example.org"]


def test_cli_exit_codes_and_json(run, capsys):
    draft = run / "defect-handoff/bug-draft.md"
    draft.write_text(GOOD)
    assert vbr.main(["--file", str(draft)]) == 0 and "PASS" in capsys.readouterr().out
    draft.write_text(GOOD.replace("Always, 3 of 3 attempts.", "Sometimes."))
    assert vbr.main(["--file", str(draft), "--run", str(run)]) == 1 and "how often" in capsys.readouterr().out
    assert vbr.main(["--file", str(draft), "--json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["passed"] is False and data["errors"]
    assert vbr.main(["--file", str(run / "none.md")]) == 2 and "does not exist" in capsys.readouterr().err
    assert vbr.main([str(draft), "--run", str(run)]) == 1  # positional form used by qa.py validate bug
    capsys.readouterr()
    with pytest.raises(SystemExit):
        vbr.main([])
