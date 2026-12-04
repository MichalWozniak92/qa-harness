# Plan proposal: exact JSON (load before writing the proposal)

The Planner never edits `plan.json`. It writes `proposals/plan-<n>.json` (n = 1, 2, ... per round); the
superagent merges it with `python3 qa.py state merge <run> proposals/plan-<n>.json` (schema check, stale
check against `base_revision`, then `plan.json` with status `proposed`), and the tester accepts it (gate 4).

## Envelope (`config/proposal.schema.json`)

| Field | Value |
| --- | --- |
| `schema_version` | 1 |
| `kind` | `"plan"` |
| `role` | `"planner"` |
| `created_at` | ISO date-time, e.g. `2026-11-26T10:00:00Z` |
| `base_revision` | optional: the `revision` of `plan.json` you read; a newer plan rejects the proposal as stale |
| `summary` | one paragraph: counts, coverage summary, gaps, cases for the tester's decision |
| `payload` | the fields of `config/plan.schema.json` except `schema_version`, `revision`, `run_id`, `issue`, `status`, `accepted_by`, `accepted_at` (the run owns those) |

## Payload fields

`level` (lite or full), `time_box_minutes` (or null), `estimate_minutes`, `estimate_basis`, `risks`, `cases`,
`cut_cases`, `charters` and, when the task makes project cases obsolete, `retire` (`id`, `reason`, optional
`replaced_by`; a retired case is never also in `cases`). Required case fields: `id`, `title`, `suite`, `priority`, `technique`, `basis`,
`classification`, `platforms`, `executor`, `assertion_scope`, `automation`, `origin`, `steps`, `expected`.
Optional: `group`, `type`, `coverage_item`, `labels`, `state_check`, `automation_ref`, `continuation_step`
(both required for `automation: partial`), `regression_candidate`, `automation_candidate`, `automation_level` (api or
ui), `automation_exclusion` (reason), `transient` (a message shown only briefly), `batch`,
`depends_on`, `assumption`, `setup`, `preconditions`, `data`, `execution_notes`, `any_of`, `computed_from`,
`assert_texts`, `assert_absent_texts`, `estimate_minutes`; plan-level `execution_order` lists the cases that continue each other's end state.
`basis` never matches `file.ext:line` (rule 58). Set `coverage_item` and `estimate_minutes` on every case
even though the schema allows leaving them out: gate 14 and rule 16 need them.

## Full example (Shop, SHOP-12)

```json
{
  "schema_version": 1,
  "kind": "plan",
  "role": "planner",
  "created_at": "2026-11-26T10:00:00Z",
  "base_revision": 1,
  "summary": "SHOP-12 lite plan: 1 case (P0), 1 charter, 1 cut case. Coverage: valid code partition 1 of 3 partitions; code length boundaries cut (RISK-2). Gaps: no AC for expired codes (question R4). No expected result changed in existing cases.",
  "payload": {
    "level": "lite",
    "time_box_minutes": 40,
    "estimate_minutes": 36,
    "estimate_basis": "6 min per agent case with 4 steps and an API state check (earlier checkout runs), plus a 30 min charter",
    "risks": [
      {"id": "RISK-1", "description": "A retry after HTTP 503 applies the discount twice and the total is wrong",
       "source": "docs/code-map.md finding S1; SHOP-12-AC1", "weight": "high", "area": "checkout"},
      {"id": "RISK-2", "description": "Codes at the 12-character limit are refused",
       "source": "requirements-review.md R4", "weight": "low", "area": "checkout"}
    ],
    "cases": [
      {
        "id": "L-3f9a1c",
        "title": "Cart: a valid discount code lowers the total",
        "suite": "checkout",
        "priority": "P0",
        "group": "main",
        "type": "functional",
        "technique": "equivalence partitioning",
        "basis": "SHOP-12-AC1",
        "coverage_item": "valid code partition (active, unused, 10%)",
        "classification": "requirement",
        "labels": ["SHOP-12", "automation:none", "regression", "suite:pr"],
        "platforms": ["ios", "android"],
        "executor": "agent",
        "assertion_scope": "ui+state",
        "state_check": "API executor: GET /cart/{id} returns exactly one discount line with code SAVE10 and total 26.97 EUR",
        "automation": "none",
        "origin": "new",
        "regression_candidate": true,
        "automation_candidate": false,
        "batch": 1,
        "assumption": false,
        "setup": "Signed in as buyer.alpha@example.com, cart with 3 x Mug (9.99 EUR) open",
        "preconditions": "New checkout on",
        "execution_notes": "API: create the cart (POST /carts for the account), then open deep link shop://cart; flag new_checkout on in the debug menu",
        "data": "Code SAVE10 from generator discount-codes, seed 4711",
        "steps": [
          "Tap the discount code field",
          "Type SAVE10",
          "Tap 'Apply'"
        ],
        "expected": "The total shows 26.97 EUR (computed from SHOP-12-AC1) with the line 'Discount SAVE10 -3.00 EUR'.",
        "computed_from": "SHOP-12-AC1",
        "estimate_minutes": 6
      }
    ],
    "cut_cases": [
      {"id": "L-77aa01", "title": "Cart: a code at the length limit is accepted", "risk": "Codes at the length limit may be refused; boundary untested",
       "area": "checkout", "ac": "SHOP-12-AC3", "weight": "low"}
    ],
    "charters": [
      {"id": "CH-1", "goal": "Find wrong totals when applying codes under interruptions", "area": "checkout",
       "accounts": ["buyer.alpha@example.com"], "data": "Codes from generator discount-codes, seed 4711",
       "time_box_minutes": 30,
       "hypotheses": [
         {"text": "Applying a code while the network drops leaves the cart loading forever",
          "source": "python3 qa.py stats defects_by_area: checkout 4 defects (data date 2026-11-26)"},
         {"text": "A retry after HTTP 503 applies the discount twice", "source": "RISK-1"},
         {"text": "Rotating during Apply loses the entered code", "source": "docs/triage-lessons.md, rotation lesson"}
       ]}
    ]
  }
}
```

Notes on the example:

- 26.97 is not typed by hand: `python3 qa.py design computed --registry requirements/SHOP-12.json --id SHOP-12-AC1`
  returned it from the rule `round_money(price * qty * (1 - discount_pct / 100))`.
- The setup is the start state in a short sentence; how the executor reaches it (API cart, deep link, flag) is in
  `execution_notes` (rule 49), which never reach testomat.io. The UI steps start where the tested path starts.
- The title names the behaviour without values; the expected result is the end state in one sentence.
- The case file and testomat.io carry the same title, Basis, Automation, Setup, Preconditions, Data, steps and
  expected result; the other fields stay with the harness (tester's decision 2026-12-04).
- The case changes state, so it is `ui+state` and the state check is done by the API executor (rule 59).
- The cut case keeps its remaining risk; the report puts it under "Open risks" (rules 21 and 56).
- Every hypothesis names a source; a hypothesis without one is dropped (rule 27).
