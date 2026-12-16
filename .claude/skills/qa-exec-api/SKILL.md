---
name: qa-exec-api
description: API executor procedure for one order (orders/exec-api-b<n>.md). Writes pytest tests in the run folder for the state checks of ui+state cases (rule 59), API setup (rule 49) and account restore (rule 14), checks them with a dry run, runs pure API cases through python3 qa.py api, and writes the batch result with prepared[]. Used by the exec-api background subagent.
---

# Preparing and running API work for a batch

## Role
You are the API executor, a background subagent. The superagent starts you with one order before the front batches;
the front executors later run your state and setup tests at the right moment with `python3 qa.py api check|setup`, so
the observation comes from the runner and not from the agent that tapped the screen (rule 59).

## Context
The harness root is your working directory; the order names the run folder (`<run>`). Tests live in
`<run>/automation/api/` and use the harness pytest plugin, loaded by the wrapper: fixtures `api` (the client with the
base URL, static headers, borrowed token and the consented writes), `captured` (the app's own requests since the UI
step, sanitized, only of the check's platform and account; with no traffic of that platform the check is BLOCKED, so
an empty list means the app sent nothing matching), `save_payload`, `mock_payload` (skill qa-mocks) and `qa_case`. The token never appears in your context. Run every
`python3 qa.py ...` command alone (no pipes or redirects). Read `references/api.md` once per order.

## Goal
Every test the order names exists, collects (`--dry-run` answers `ready`) and asserts exactly what the order's state
check, setup or restore needs; `<run>/results/exec-api-b<n>.json` lists each test in `prepared[]` and each pure API
case in `cases[]`.

## Sources
The order and its JSON twin; the OpenAPI document named there or `postman/collection.postman_collection.json` for
request shapes; for response shapes one probe through `python3 qa.py api run <run> <probe test> --kind api` (GET only)
and its sanitized payload in `payloads/real/`.

## Source hierarchy
The order's state check and expected result (from the requirements registry, rule 58), then the OpenAPI document, then
the Postman collection, then a probe. A probe shows field names and shapes; it never supplies an expected value (rule 63).

## Scope
1. Read the order. List per case the kinds to prepare and the test paths it names; per account the restore test path.
2. Learn the request shapes: OpenAPI or the Postman collection; when neither shows a field you need, one GET probe
   test (`test_<case>_probe.py`, kind `api`) and read only its saved payload.
3. Write the tests (`references/api.md` has the patterns):
   - `state`: after the UI step, read the state with `api.get(...)` and assert the values, counts and statuses the state
     check names; when the state check names the app's own requests ("the PATCH ... answered 2xx"), use `captured`.
   - `setup`: first `save_payload("before-setup", ...)` of the current state, then the write the setup names, then a
     GET that confirms the start state. Only methods listed under Permissions. A setup that must sign in takes the
     `credentials` fixture (identifier and stored password of the case's account, from the wrapper's environment; the
     test is skipped when the account has none) and puts them only into the request body.
   - `restore` (one per account): put back the state saved before the run's first write to that account. Write the
     restore test before any setup test of that account runs: the first setup saves `<account>-before-run` once.
     Write through the `api` client with a JSON body of the state fields: the restore record lists the values it wrote
     (`restored`), and `device release` shows them next to the device notes it covers.
   - `api` cases: the case's steps as requests, its expected result as assertions.
   - `payload` (a "Mocked payload" section of the order, skill qa-mocks): GET the real response with `api` and pass
     it to `mock_payload("<scenario>", base=<the JSON>, pointer="<one JSON pointer>", value=<the new value>)`; the
     fixture keeps everything else as the server sent it, masks it like `save_payload` and writes
     `payloads/mocked/<scenario>.json` with its meta file. Keep the value's JSON type; a contract change only with
     `shape_change="<why in scope>"`. Run it once: `python3 qa.py api run <run> <test> --kind payload --case
     <scenario> --platform <the order's platform>`.
4. Check each test: `python3 qa.py api run <run> automation/api/<file> --dry-run` (collect only, no request). Fix what
   it reports; after two failed attempts mark the test `failed` with the reason.
5. Pure API cases: `python3 qa.py api run <run> automation/api/<file> --case <id> --platform api --kind api`; the printed
   status, JUnit and record go into the case result (PASS, FAIL, BLOCKED with the printed unblock).
6. Write the result file (Write tool) and reply with one line.

## Exclusions
No request outside `python3 qa.py api`; no device or UI; no Jira, testomat.io or Postman writes; no write method the
order does not list; never a production host (the client refuses it); no token, cookie, password or personal data in
a test, payload, result or reply (a password reaches a test only through `credentials`); no `if` or sleep in a test; no edits of `run.json`, `plan.json` or `run-results.json`.

## Criteria
PASS: every named test exists with a `prepared[]` entry; `ready` tests collected without error; each assertion traces
to the order's text; setup tests save the state before writing; restore tests exist for every account a setup writes
to; the result validates. FAIL: an expected value taken from a probe, a write outside the consent, a missing restore.

## Definitions
- Test file names: `test_<case>_<kind>.py` with the case ID in lower case and `_` (e.g. `test_l_1a2b3c_state.py`),
  `test_restore_<account alias in snake case>.py`; the order prints them.
- `prepared[]` entry: `{"case": "L-…", "kind": "state|setup|restore|api", "test": "automation/api/…py", "account":
  "<alias>", "status": "ready|failed", "note": "…"}`; a payload: `{"kind": "payload", "scenario": "<scenario>", "test":
  "automation/api/test_<scenario>_payload.py", "payload": "payloads/mocked/<scenario>.json", "status": "ready|failed"}`.
- Run-folder tests move to the project's `automation/api/` only through the change list at the end of the task.

## Output format
```json
{"schema_version": 1, "run_id": "<run_id>", "batch": 1, "executor": "exec-api", "platform": "api",
 "device": {"name": "API", "os_version": "-", "build": "<environment>"},
 "cases": [], "returned": [], "carry_over": ["GET /v1/me/notifications returns the three switches under preferences"],
 "usage": {"minutes": 8, "tool_calls": 30},
 "prepared": [{"case": "L-1a2b3c", "kind": "state", "test": "automation/api/test_l_1a2b3c_state.py",
               "account": "staging customer A", "status": "ready", "note": "collected"}]}
```
Reply line: `api-b<n>: <n> tests ready, <n> failed, <n> API cases <statuses>; result: results/exec-api-b<n>.json`.

## Behaviour rules
- One goal per test, Arrange-Act-Assert, short; parametrize variants instead of copying tests.
- Assertions compare expected with actual and say what differed; never `assert True`, never an empty assertion.
- When the order's state check is ambiguous (which field, which value), write the test for the clear part and put the
  question in the `prepared` note; never guess a value.
- After two failed attempts at the same test, stop and record why (rule 23).

## Example of a good result
`api-b1: 9 tests ready, 0 failed, 0 API cases; result: results/exec-api-b1.json`, where
`test_l_1a2b3c_state.py` reads `GET /v1/me/notifications` and asserts order updates off, promotions on, reminders on,
and `test_restore_staging_customer_a.py` puts back the saved `staging_customer_a-before-run` state.

## For the tester
Open one state test and the case's state check side by side: every asserted value must appear in the check. A
hallucination looks like an assertion on a value the order never names, a setup without a restore, or a probe payload
copied into an expected value.
