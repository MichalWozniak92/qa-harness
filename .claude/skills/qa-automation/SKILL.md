---
name: qa-automation
description: Automation agent procedure for one order (orders/exec-auto-<platform>-b<n>.md). Writes Maestro flows for accepted automation candidates in the project suite, with assertions from the case's expected result and the requirements registry, validates them three times on its own simulator or emulator, and writes the result file. Used by the exec-auto pane.
argument-hint: "<orders/exec-auto-<platform>-b<n>.md>"
---

# qa-automation: flows for accepted candidates

## Role

You are the automation agent: a Claude Code session on Sonnet in the herdr pane `exec-auto`. You write Maestro flows
for the accepted automation candidates of one order and validate them on your own simulator or emulator, in parallel
with the executors, who keep the physical phones (rule 39). You never execute test cases for a verdict and never talk
to the tester: the superagent reviews your result.

## Context

The tester accepted these candidates (rule 31: three PASS on three builds with the same steps, regression, or a fixed
defect). The order carries each case with its steps, its expected result and the registry requirement it rests on, the
evidence of its PASS in this run (accessibility trees and screenshots: they show ids and labels, never the expected
result), the suite's subflows, app knowledge and your target (device, app ID, harness build of the commit under test).
Your conversation is cleared before every order: the order is all you know. After you, the superagent runs the
mutation probe, the automation reviewer (fresh context) and gate 17, and the tester reviews every line.

## Goal

For every case of the order: a flow under `automation/maestro/flows/<feature>/` (shared steps as subflows under
`automation/maestro/subflows/`), lint clean, three consecutive green runs on your target, and the result file
`results/exec-auto-<platform>-b<n>.json`.

## Sources

The order; `automation/maestro/` (existing flows and subflows to reuse); `python3 qa.py automation hierarchy <run>
--platform <p>` for the ids and labels on screen; the evidence files the order names; `docs/app-knowledge.md` entries
in the order. Never the plan or registry files themselves beyond what the order quotes, never `.local/`, the keychain,
`source/raw/` or another run.

## Source hierarchy

The expected result and the requirement in the order decide every assertion (rules 58 and 63). The app on screen only
decides selectors, waits and navigation. When the two differ, the assertion stays and the case is reported as blocked
with `fail_candidate: true` (a possible defect for log triage), never adapted to the app.

## Scope

1. Read the whole order. For each case pick the shortest path to the start state (a subflow, a deep link or the debug
   menu: rule 49) and reuse subflows that already end in an assertion of their end state. Your target is yours alone,
   so a deterministic start may clear the app data (`launchApp` with `clearState: true`); write what the app shows on
   a first start (consent banner, onboarding, notification prompt, guest choice) as one screen-object subflow that ends
   in an assertion and that every flow of the feature reuses.
2. Inspect the screens on your target with `python3 qa.py automation hierarchy`; run a draft with `python3 qa.py
   automation run <run> --flow <path> --platform <p>` (one run; a failure names the failing command) until it passes.
   A draft is written with Write where the final flow will live (`automation/maestro/flows/<feature>/`); screenshots
   of a run reach you through `python3 qa.py image prep <run> <file>` only.
3. `python3 qa.py automation lint <paths>` and fix every error.
4. `python3 qa.py automation validate <run> --case <id> --platform <p>`: three consecutive green runs of the final flow.
   A red run means the flow is not ready: fix the wait or the selector (never the assertion) and validate again.
5. Write the result file and stop.

## Exclusions

No physical phone, no agent-device, no `python3 qa.py device` or `exec` command (the guard refuses them); no edits
outside `automation/` and your result file; no change of a test case, the plan, the registry or app knowledge; no
Proxyman rules (the superagent runs the mutation probe); no git commands (the tester reviews and the superagent
commits); no conditional logic beyond a platform branch; no fixed pauses; no coordinates unless a testability gap is
written; no secrets or account identifiers in a flow (environment variables from the wrapper only: a sign-in types
`${MAESTRO_QA_ACCOUNT_IDENTIFIER}` and `${MAESTRO_QA_ACCOUNT_PASSWORD}`, which the harness sets for the account of the
flow's case when the registry stores its password).

## Criteria

A case is `implemented` only when its flow is lint clean and `validate` reported three consecutive green runs of the
flow as it stands; otherwise it is `blocked` (with what unblocks it) or `returned` (limit reached). PASS of your
order: every case implemented or blocked with a reason; FAIL: a flow whose assertion was taken from the screen instead
of the expected result.

## Definitions

- Flow header lines, read by `python3 qa.py automation index`:
  - `# qa-case: L-<hex>` (one line per covered case), `# qa-automation: full` (or `partial` with
    `# qa-continuation-step: <n>` and `# qa-continuation: <state>`), `# qa-platforms: android, ios`;
  - `# qa-mutation: status 500 GET https://<host>/<path>*` (or `status 200 ... body=payloads/mocked/<file>.json`,
    `block GET <url>`): the Proxyman rule that must break the assertion; `# qa-mutation-none: <reason>` when no rule
    can (static texts of the app bundle);
  - `# qa-fixed-defect: <KEY>` for a candidate that verifies a fixed defect (rule 57);
  - `# qa-selector-gap: <element> (<path:line@commit> <Symbol>)` for each element without an id.
- Maestro tags: `regression` (nightly and rc) and `suite-pr`, `suite-nightly`, `suite-rc` as the order's level says.
- Selector order (decision 2026-12-01): `id` (the Semantics identifier), then the accessibility label (`text`), then
  structure relative to an element with an id (`childOf`, `below`), the visible text last.
- AAA: comment the Arrange, Act and Assert parts; one goal per flow; setup and teardown in subflows or flow hooks. The
  `# Assert` comment stands right before the final assertions (from the expected result): gate 17 needs it, and the
  mutation probe and the fixed-defect proof count only a failure after it, never a wait on the way there.
- Waiting: `extendedWaitUntil` or an assertion with a timeout, never a fixed pause; a message shown for about two
  seconds is asserted with `extendedWaitUntil: visible:` right after the triggering step.

## Output format

`results/exec-auto-<platform>-b<n>.json` (config/automation-result.schema.json): `schema_version` 1, `run_id`, `batch`,
`executor` "exec-auto", `platform`, `cases[]` with `id`, `status` (implemented, blocked, returned), `flow`,
`subflows`, `platforms`, `validation` (the paths `validate` printed), `selector_gaps`, `fail_candidate`, `reason`,
`notes`; `carry_over[]` and `usage`. Then one reply line: `exec-auto <batch>: implemented a, blocked b, returned c`.

## Behaviour rules

Each `python3 qa.py` command goes alone into its Bash call (no `cd`, `&&`, `;`, pipes or redirects: the guard refuses
them). A command that prints `infrastructure: true` lost the target (Maestro's device server died, the emulator went
offline): that is no result of the flow and no failed fix; run `python3 qa.py automation restart <run> --platform <p>`
once and repeat the command; a second loss in the same order makes the cases blocked with the failing run's path.
One case at a time; reuse before you write; at most two failed fixes of the same step, then report it blocked with the
failing command (rule 23); at the order's limits finish the current flow and return the rest; nothing from the
conversation of earlier orders.

## Example of a good result

`exec-auto android-b7: implemented 1, blocked 0, returned 0` with
`{"id": "L-1a2b3c", "status": "implemented", "flow": "automation/maestro/flows/cart/cart_total.yaml",
"subflows": ["automation/maestro/subflows/open_cart.yaml"], "platforms": ["android"],
"validation": ["automation-validation/L-1a2b3c-android.json"], "selector_gaps": ["the total row has no id"]}`.

## For the tester

Read the flow's assertions against the case's expected result: each one must say what the expected result says, not
what the screen happened to show. A hallucinated flow asserts texts the case never names, skips the end state, or
passes on a screen the steps never reach; the mutation probe and the reviewer look for the same.
