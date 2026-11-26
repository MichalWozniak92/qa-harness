# Defect draft template (load before writing a draft)

Exact headings in this order; optional sections may be left out, nothing else may be added. The validator
(`python3 qa.py validate bug <file> --run <run>`) enforces the structure. Language: `artifact_language`
from the profile (default English).

```markdown
# Checkout: total ignores the discount code when the cart has 3 items

## Preconditions

Account buyer.alpha@example.com (customer), cart with 3 x Mug, flag new_checkout on.

## Environment

Build 1.4.0 (812), commit 3f2a9c1d7e0b (build-provenance.json); iPhone 15, iOS 18.1; backend staging.

## Steps to reproduce

1. Open the cart
2. Tap the discount code field
3. Type SAVE10
4. Tap Apply

## Expected result

The total drops to 26.97 EUR (computed from SHOP-12-AC2).
Classification: Requirement

## Actual result

The total stays 29.97 EUR; the API answers HTTP 422 (logs/app.log:2). 3 of 3 attempts.

## User impact

Who: every customer applying a discount code on iOS (critical path checkout).
Blocked: the discount at checkout. Workaround: none.
Share of affected orders: unknown (ASSUMPTION: no analytics source).

## Logs

    POST /cart/discount 422 Unprocessable Entity (logs/app.log:2)

## Attachments

- `screenshots/L-1a2b3c-<run_id>-total.png`
- `logs/app.log`

## Priority

Proposal: P1, because checkout is a critical path and there is no workaround. The tester decides.

## Related

Possible duplicates from python3 qa.py stats possible_duplicates: SHOP-7 (one line); the tester decides.
```

## Field rules

| Section | Required | Rule |
| --- | --- | --- |
| Title | yes | `<screen or feature>: <symptom> after/when/on <action or condition>`; specific, no "not working", "broken", "issue" |
| Preconditions | no | Account type and full identifier, data state, flags; never a password |
| Environment | yes | Build number from `build-provenance.json` (or "unverified" with rule 5), short commit, device model, OS, backend environment; both platforms when it fails on both |
| Steps to reproduce | yes | `1.`, `2.`, ... one action per step (no "and then", ";", "->"), data written out |
| Expected result | yes | A source: registry ID (`SHOP-12-AC2`), spec section (`docs/source/<file>.md, p. N`) or Figma frame link; never `file:line`; the line `Classification: Requirement` or `Classification: Extended` (Extended may cite `Heuristic: <name>`) |
| Actual result | yes | What is seen and `always` or `X of Y attempts`; `Mocked FE` and what the backend did not prove when a mock was used |
| User impact | yes | Who, what is blocked, `Workaround: ...`; every number has `Source: ...` or `ASSUMPTION` on its line |
| Logs | no | Sanitized excerpt, each quoted line with its reference `logs/<file>:<line>`; the full log as an attachment |
| Attachments | yes | List items with paths relative to the run folder; at least one existing evidence file (PNG, JPG, MP4, log) |
| Priority | no | A proposal with a reason |
| Related | no | Possible duplicates and linked tickets; the tester decides |

Error codes and HTTP statuses anywhere in the draft need an evidence reference on the same line, or the
same code quoted in Logs with a reference. Code locations and stack-trace hypotheses go to `dev-notes.md`.
