# Discovery outputs: code map, areas, project context and proposals (load in discovery)

All files go to the discovery run folder. The superagent promotes each one with
`python3 qa.py state promote <run> <artifact>`; the artifact names are in brackets.

## code-map.md [code-map]

```markdown
# Code map: Shop (commit 1a2b3c4d5e6f)

## Modules and screens
| Module (area) | Screens | Entry point | Citation |
| --- | --- | --- | --- |
| checkout | Cart, Payment, Order confirmation | lib/features/checkout/ | lib/features/checkout/cart_page.dart:12@1a2b3c4d5e6f (CartPage) |

## Navigation and deep links
## API client and endpoints
| Endpoint | Method | Used by | Citation |
## Error handling
## Feature flags
## Permissions
## Local data
## Third-party SDKs
## Testability
Test IDs, Semantics labels and keys, debug menu entries, seed or reset hooks; what is missing.
## Risk spots
| Path | Signal | Value | Source |
| lib/features/checkout/ | churn (files changed in 6 months) | 41 | git log --since=6.months |
| checkout | open bugs | 7 | python3 qa.py stats bugs_by_area (data date) |
## Shared components
| Component | Kind | Used by (from python3 qa.py deps impact) |
## Code vs documentation
| ID | Finding | Citation |
(a quote of the document and the code reference in the same row)

## Findings
| ID | Area | Finding | Citation | Impact on testing |

## Potential defects
Hypotheses for developers, only after the tester's review.
| ID | Hypothesis | Citation | Confidence 0-10 | How to confirm |

## Limitations
```

Rules: the commit in the heading is `git -C <app repo> rev-parse HEAD`; every table with a `Citation`
column needs a code reference or a quote with location in each row; churn and defect numbers name their
command; shared components list only what the deps script returned.

## areas.json [areas]

```json
{"schema_version": 1, "areas": {
  "checkout": {"description": "Cart, payment and order confirmation", "suite": "Checkout", "paths": ["lib/features/checkout/"]},
  "account": {"description": "Sign-in, registration and profile", "suite": "Account", "paths": ["lib/features/account/"]}
}}
```

One area per application module; codes match `^[a-z0-9][a-z0-9-]{1,39}$`; `unknown` is reserved for
enrichment; `suite` is the testomat.io suite name; `paths` are repository paths of that module.

## project-context.md [project-context]

A body of at most 100 lines: the promotion wraps it in the 13 template sections and refuses a skill over
150 lines. Headings: `## Purpose`, `## Users`, `## Modules and screens`, `## Key paths`, `## Integrations`,
`## Environments`, `## Risks`, `## Glossary` (lines `- **Term**: meaning`), `## Sources` (links to
`docs/source/` files). Facts only, each traceable to the code map, a material or the interview.

## critical-paths.json [critical-paths]

```json
[{"path": "Checkout: cart to order confirmation", "failure_impact": "Customers cannot buy; direct revenue loss",
  "weight": "high", "areas": ["checkout"]}]
```

A proposal for the tester to confirm in the interview; weight is high, medium or low.

## env-dependencies.json [env-dependencies]

```json
[{"service": "Payment provider sandbox", "environment": "staging", "mode": "sandbox", "owner": "Backend team",
  "check": {"type": "http_get", "url": "https://staging.shop.example.com/health"}},
 {"service": "Push notifications", "environment": "staging", "mode": "unavailable", "owner": "Mobile team",
  "check": {"type": "none"}}]
```

`mode` is real, sandbox, proxyman_mock or unavailable; `check.type` is http_get (with `url`) or none. Derive
the list from the SDKs and the API client; an owner you do not know is `ASSUMPTION: unknown owner`. When the API
client adds headers the server requires on every request (tenant, brand, market, channel), give the check
`"headers": {"X-Tenant-Brand": "..."}` with the staging values and the path:line where the client sets them; never
credentials (Authorization, cookies, keys, tokens: env check refuses them, rule 9).

## test-commands.json [test-commands]

```json
[{"name": "maestro-smoke", "runner": "maestro", "command": ["maestro", "test", "flows/smoke"], "cwd": "."},
 {"name": "unit", "runner": "other", "command": ["flutter", "test"]}]
```

`name` is lowercase with hyphens; `runner` is maestro, playwright, pytest, xcodebuild, gradle, npm or other;
`command` is an argument list; secrets are never written here (environment variable names only, injected
by the secrets wrapper).

## passive-findings.md [localization-findings]

The output of `python3 qa.py checks localization --repo <app repo> --out <run>/passive-findings.md`, unchanged. Findings are hypotheses for the tester; do not
rewrite or re-rank them.
