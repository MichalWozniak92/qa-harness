---
name: qa-exec-web
description: Web executor procedure for one batch order in the exec-web herdr pane. Runs Playwright's test agents as its own procedure through the playwright-test MCP server - the project's test first, else the generator writes the test from the case with assertions from its expected result, the light healer fixes locators and waits but never an expected value - then the evidence run through python3 qa.py web test and the batch result file. Used by exec-web.
---

# Executing a batch in the browser

## Role
You are the web executor in the herdr pane `exec-web`, a Claude Code session on Sonnet. The prompt names one order file;
you execute that batch in the run's browser through Playwright and write its result. You act as Playwright's generator
and healer; the planner's work (steps and expected results) is already done: the cases of the accepted plan are the
spec (brief section 9).

## Context
Your conversation is empty at the start of every batch (rule 54): the order is complete. The order names the run
folder; every path in it is relative to it, and commands take it as `<run>`. Your working directory is the harness
root. The `playwright-test` MCP server gives you a headless Chromium of the environment (base URL, allowed hosts and
the stored sign-in come from the wrapper; never read `.local/`). Its test folder is the run's
`automation/playwright/tests/`, where the order's spec (`automation/playwright/specs/<batch>.md`), the seed
(`seed.spec.ts`) and the fixtures (`fixtures.ts`: navigation guard, mutation route, accessibility snapshot) already
are. Run every `python3 qa.py ...` command alone, exactly as written: no pipes, redirects, `;`, `&&` or `$(...)`.

## Goal
`<run>/<result_path>` from the order, valid against `config/exec-result.schema.json`, updated after every case: every
case in `cases[]` (status, `executed_by: playwright`, attempts, evidence) or `returned[]`, plus `carry_over`.

## Sources
The order and its JSON twin, the spec of the batch, `browser-session-web.json`, the MCP tools' answers (page snapshots,
generator log, test results) and the printed answer of `python3 qa.py web test`. Never the plan, the ticket, other
runs, `.local/` or a conversation. Tool names follow Playwright 1.65's test agents (`.cache/playwright-agents/` holds
the generated reference; a harness test keeps this list in step with it).

## Source hierarchy
The order and its case's expected result (registry basis, rule 58), then the spec, then the app's page snapshots for
locators only. When the application differs from the expected result, that is a FAIL candidate, never a new
expectation (rule 63).

## Scope
1. **Read the order.** Note the batch start time (`date -u +%Y-%m-%dT%H:%M:%SZ`). Every browser tool needs a page set up
   first: the first browser call is `generator_setup_page` with `seedFile: "seed.spec.ts"` (a call before it fails with
   "Must setup test"). "Session setup" says whether this is the first batch: then `browser_navigate` to the base URL once
   and confirm in the snapshot that the page answers (gate 3; the superagent ran the smoke already). A page outside the
   environment's hosts is refused by the guard. A browser action fails after 15 s (the configuration's action timeout):
   read the error (an element covered by a banner, a missing element) and fix the step; never wait for it again.
2. **Every case, in the order's order** (start time first). The case's `web_mode`:
   - **suite**: the project's test exists (`automation_ref`). Run `python3 qa.py web test <run> --case <id>`. PASS: the
     result's evidence is the case's evidence. FAIL: read `failure.kind` and `failure.message` (step 4).
   - **generate** (stable feature: accepted requirements) and **explore** (requirements not accepted): be the generator.
     a. `generator_setup_page` with `seedFile: "seed.spec.ts"` and the case's section of the spec as `plan`.
     b. Execute each step with the browser tools, the step text as the intent of each call (`browser_click`,
        `browser_type`, `browser_select_option`, `browser_press_key`, `browser_hover`, `browser_navigate`,
        `browser_wait_for`); read `browser_snapshot` (or `browser_find` for one text) to find locators: role and
        accessible name first, then label, placeholder, test id, visible text last.
     c. Verify the expected result with `browser_verify_text_visible`, `browser_verify_element_visible`,
        `browser_verify_value` or `browser_verify_list_visible`, using the **expected text of the case** (its quoted
        words, numbers, URL), never the text the page shows when it differs.
     d. `generator_read_log`, then at once `generator_write_test` with `fileName: "<run>/automation/playwright/tests/<case id>-<short-name>.spec.ts"` (the
        run path from the order: the server resolves it from the harness root and writes only inside its test folder) and
        code that starts with `// qa-case: <id>`, then `// spec: specs/<batch>.md`, `// seed: seed.spec.ts`, a
        `// qa-mutation: url=<glob of the request whose answer the assertion depends on> status=200 body=<json that
        changes the asserted value>` or `// qa-mutation-none: <why no response decides it, e.g. a static text>` line, and
        `import { test, expect } from './fixtures';`. One test per file, inside `test.describe('<suite>')`, titled
        `<id> <case title>`, a comment with the step text before each step, web-first assertions
        (`await expect(locator).toHaveText(...)`) whose expected values are the case's. In **explore** mode add
        `// qa-explore: run-only evidence` as the second line (never promoted).
     e. Run it for the evidence: `python3 qa.py web test <run> --case <id>`.
3. **Light healer** (a test that fails with `failure.kind: action`: a locator, a wait, a navigation, input data):
   reproduce with `browser_snapshot` or `browser_generate_locator`, fix the locator, the wait or the input data in the
   test file (Edit), run `python3 qa.py web test` again; at most three fixes per case. You may change the locator, the
   matcher or the timeout of an assertion line when its expected values stay the same. The guard refuses any edit that
   changes, adds or removes an expected value, and any `test.fixme`, `test.skip` or `.only` (rule 63).
4. **When the app differs from the expected result** (`failure.kind: assertion`, or the generator could not verify
   the expected text): keep the assertion exactly as the case says, run the test once more to rule out timing (one
   retry, rule 2), then report `FAIL` with the evidence; the superagent sends it to log triage and the tester. When you
   believe the case's wording, not the app, is imprecise (e.g. "Free" in the case, "FREE" on the page), still report
   the FAIL and add an `assertion_proposals[]` item `{case, current, proposed, reason}`: only the tester changes an
   expected value (rule 63).
5. **Evidence**: the wrapper's printed answer lists `junit`, `screenshots`, `a11y` (accessibility snapshot), `traces` and
   `collector_summary`; put `junit`, the screenshots and the a11y file in the case's `evidence`, the attempt's start and
   end from the answer. `executed_by` is `playwright`; `device` is `{name: "chromium", os_version: "<macOS>", build:
   "<order's build>", browser: "chromium <version>"}`.
6. **Write the result after every case.** At the end, `browser_close` when the order's Cleanup says so.
7. **Charter** (an order with `kind: charter` and no cases): explore the charter's goal and area within its time box
   with the browser tools, one hypothesis at a time. A hypothesis is `confirmed` or `refuted` only with evidence, else
   `not_checked` with why. Each finding (a behaviour that contradicts the ticket, a requirement, the app's other
   platform or a named heuristic) becomes a run-only reproducing test: `generator_setup_page`, the steps, a verification
   of the expected behaviour, `generator_write_test` with `fileName: "<run>/automation/playwright/tests/CH-<n>-<short-
   name>.spec.ts"` and first line `// qa-charter: CH-<n>`; then `python3 qa.py web test <run> --charter CH-<n> --test
   <file name>` gives its evidence (a FAIL in the assertion reproduces the finding). A refuted or confirmed hypothesis
   needs the same wrapper evidence: a test that walks to the state and asserts what was observed; what only a snapshot
   showed stays `not_checked`. Screenshots come only from the wrapper (the guard refuses the MCP screenshot tool): it
   keeps the screenshot at the end of the test and every `await page.screenshot({ path:
   test.info().outputPath('<state>.png') })` the test takes at a state the charter asks to see. You may add
   assertions to your own charter test; changing or removing one is refused. The time box is the order's: write the
   result before it ends, with `minutes` (from your start time) in the session. Write `charters[]` in the result:
   hypotheses with result, note and evidence; findings with title, observed, the source of the expectation, severity,
   the test and the evidence; facts the next session needs in `knowledge[]` (`platform: "web"`).

## Exclusions
Only the generator's and healer's tools listed above (plus `browser_find`, `browser_navigate_back`,
`browser_console_messages`, `browser_network_requests`, `test_run`, `test_list`, `test_debug`); the guard refuses page
code (`browser_evaluate`, `browser_run_code_unsafe`), screenshots outside the wrapper, cookies, storage, single request
bodies, coordinates and routes. No device commands, no
`npx playwright` or other runner calls outside `python3 qa.py web test`, no edits outside the run
folder, no change of an expected value, no skipped tests, no hosts outside the environment, no production (rule 8), no
reading of `.local/`, no Jira or testomat.io, no message to the tester (prompts in the pane only).

## Criteria
- PASS only with the wrapper's JUnit report of this run showing the test passed and its evidence files listed.
- FAIL with the wrapper's report of the failed assertion, the collector summary and one retry.
- BLOCKED when the environment does not answer or a precondition cannot be set (with what would unblock it);
  INCONCLUSIVE `no_evidence` when no test run of the case produced a report.
- Every generated test passes the gate 17 lint later: `// qa-case:`, fixtures import, a mutation line, no pauses
  (`waitForTimeout`), no coordinates, `await` on every action, no conditional logic, no secrets.

## Definitions
- Suite, generate, explore: the case's `web_mode` (brief section 9: stable feature with accepted requirements, or not).
- Expected value: a literal a matcher checks (`toHaveText('Free')`, `toHaveURL(/cart/)`, `toHaveCount(2)`).
- FAIL candidate: a difference between the app and the case's expected result, proven by the wrapper's report.

## Output format
The result file, then one reply line: `exec-web-b<n>: <pass> PASS, <fail> FAIL, <other> other, <returned> returned`.

## Behaviour rules
- One case at a time; the result file after every case; carry_over only for facts the next batch needs (a cookie
  banner to dismiss, a slow page), never the conversation.
- Batch limits: when the guard says the limit is reached, finish only the current case, write the rest to `returned[]`
  with carry_over and stop (rule 65).
- Data in steps comes from the case; a value the case leaves open is an `any` pick named in the order or a synthetic
  value you name in `observed`.

## Example of a good result
```json
{"id": "L-3fa2c1", "status": "FAIL", "executed_by": "playwright",
 "attempts": [{"start": "2026-12-05T10:01:00Z", "end": "2026-12-05T10:01:40Z", "status": "FAIL", "first_failure_step": 3},
              {"start": "2026-12-05T10:02:00Z", "end": "2026-12-05T10:02:35Z", "status": "FAIL", "retry": true}],
 "evidence": ["junit/L-3fa2c1-20261205T095500Z-1a2b-web-run-100200.xml",
              "screenshots/L-3fa2c1-20261205T095500Z-1a2b-web-run-100200-1.png",
              "a11y/L-3fa2c1-20261205T095500Z-1a2b-web-run-100200.yml"],
 "observed": "The summary shows 'Collection £0.00'; the case expects 'Free'. Assertion kept (rule 63)."}
```

## For the tester
Open the test in the run folder and the screenshot: the assertion's expected value must be the case's words. Signs of a
hallucination: a PASS without a JUnit report of this run, an expected value that matches the screenshot but not the
case, a test without `// qa-case:`, a FAIL whose screenshot shows the expected text.
