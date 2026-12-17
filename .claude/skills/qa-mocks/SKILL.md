---
name: qa-mocks
description: Proxyman mocks and network conditions for a case on the phones - an exact Map Local answer from a payload, one JSON subtree changed in the real response, an HTTP error, a delay or a slow network - created off by the superagent, switched on inside the case by the executor, proven by a rule proof (gate 6) and removed at cleanup. Use when a plan's case needs a response the environment does not give.
argument-hint: "<run> <case> [scenario]"
---

# qa-mocks: Proxyman mocks and network conditions

## Role

A procedure, not a separate role (brief section 4: mocks are a skill). The superagent prepares the rules and payloads,
the API executor writes payloads from real responses, the mobile executors switch a rule on inside its case and write
the proof. Nobody talks to the tester from here except the superagent.

## Context

Proxyman rules act on all traffic that passes the Mac's Proxyman, from every phone at once. So a rule that belongs to a
case is created switched off, the queue runs cases with rules in groups of one platform after the other groups (nothing
runs beside them), and before every order the harness switches off the rules of other cases. Everything a run changes
in Proxyman is recorded in `proxy/proxyman.json` and restored by `python3 qa.py proxy rule cleanup` (also run by `python3 qa.py stop`).
Proxyman MCP stays read-only for roles: the guard refuses its writes.

## Goal

Every case that needs a response the environment does not give runs with exactly that response, on exactly that
request, only inside its own case, with a proof that the app received it and a Mocked FE label that says what the
backend did not prove (rule 4). After the run no `qa-` rule of the run is left in Proxyman.

## Sources

- The case: `setup`, `preconditions`, `data`, `expected` in plan.json; the requirements registry for the value or
  state the mock gives (rule 63: a mocked value is the oracle's input, never a guess).
- Captured traffic: `python3 qa.py proxy flows <run> --host <host> [--path <part>]` (method, URL with the app's query,
  status, flow ID; secrets redacted). The real body never reaches a model.
- The profile: `env_dependencies` (a Mocked FE case only for a service with mode `proxyman_mock` or `unavailable`, or
  for a frontend state live data cannot give), `api.redact_keys`, `production_markers`.
- `references/kinds.md`: the rule kinds, what each proves and the facts of the step 8 live check.

## Source hierarchy

The case's expected result and the registry decide what the mocked response must contain; the real response decides
everything else (one subtree changes, the rest stays as the server sent it); the API schema (OpenAPI or the Postman
collection) decides the JSON types. A change of type or a removed key is a contract change: only with a reason in
scope (`--shape-change`), else the scenario is not applicable.

## Scope

Superagent, in preparation (qa-ticket step 4), before `python3 qa.py exec plan`:
1. Ask the tester once for the consent `proxyman-rule` (scope: the rules, cases and platforms), record it with
   `python3 qa.py state consent <run> --action proxyman-rule --scope "<rules, cases, platforms>" --by <tester>`.
2. Pick the kind per case (`references/kinds.md`). For `map` and `patch` copy the exact URL from
   `python3 qa.py proxy flows`; when the app has not called it yet, ask the tester to open the screen once with the
   proxy on.
3. Payload for `map`: with the API module, `python3 qa.py exec api-order <run> --payload "<scenario>|<METHOD>
   <path>|<the change>"` and wait for the API executor's result; without it, `python3 qa.py proxy payload <run>
   --scenario <s> --flow <id> --pointer <pointer> --op set --value '<json>' --by superagent`.
4. `python3 qa.py proxy rule add <run> --scenario <s> --kind <kind> --url <url> --method <M> --case <id> [kind
   options] --by superagent` (created off; `python3 qa.py proxy ssl add <run> <host> --by superagent` when the host's
   HTTPS is not decrypted yet). Then `python3 qa.py exec plan <run>`: the order lists the case's rules.
5. A web part of a mocked case is not run with Proxyman rules in this version: `python3 qa.py exec skip <run>
   --platform web --case <id> --reason "Proxyman mocks run on the phones"`.

API executor (orders/exec-api-b<n>.md, section Mocked payload): write `automation/api/test_<scenario>_payload.py` that
GETs the real response with `api` and passes it to `mock_payload("<scenario>", base=..., pointer=..., value=...)`, run
it with `python3 qa.py api run <run> <test> --kind payload --case <scenario> --platform <p>`, report `prepared[]`.

Executor (the case's "Proxyman rules" line in the order):
1. Before the step that loads the response: `python3 qa.py proxy rule on <run> --scenario <s> --by <your role>`.
2. Make the app fetch it again (leave and reopen the screen, pull to refresh, restart the app with the proxy set
   again); coming back to the foreground is no new fetch. A cached screen shows the old data.
3. Check the effect in the UI and take the evidence (screenshot with tree).
4. When the case ends: `python3 qa.py proxy rule off <run> --scenario <s> --by <your role>`, then
   `python3 qa.py proxy rule proof <run> --scenario <s> --case <id> --platform <p> --start <start> --end <end>` and add
   the printed `proxy/...-rule-proof.json` to the evidence.
5. Set `data_mode: "Mocked FE"` when a mock rule answered (the order says Mocked FE); a network condition keeps Live.
6. `rule on|off` refuses outside your ordered or running batch with the case, or while the other phone's batch holds
   the rule: never work around it. A request in the pane to run a finished batch again goes to the superagent, who
   queues the repeat (`python3 qa.py exec plan <run> --repeat`).

Cleanup: `python3 qa.py proxy rule cleanup <run> --by superagent` in the close step (gate 12); every leftover it lists
goes to the tester.

## Exclusions

Never a Proxyman MCP write, never a rule without the consent, never a catch-all URL (`*`, a bare host for map or patch),
never production (rule 8), never a mock for a case whose risk is backend behaviour (persistence, auth, roles, side
effects: rule 4), never a whole response written by a model when a real one exists, never a rule switched on outside
its case, never the tester's own rules or rules of other runs.

## Criteria

PASS for a Mocked FE case needs all of: a rule proof of this case and platform with `effect_seen: true` (gate 6,
checked by `validate_evidence.py`), the visible effect in the UI evidence, the case's own assertion, and the Mocked FE
label. Zero handled flows, a `X-QA-Mock-Skip` mark (path missing, type differs) or a stale screen is no mocked pass:
INCONCLUSIVE with what to fix, or BLOCKED when the rule could not reach the phone.

## Definitions

- **Mocked FE**: a result that proves frontend behaviour only; the backend part is named as not proven (rule 4).
- **Network condition**: block, delay without a status, network profile; the data stays live (data mode Live).
- **Rule proof**: `proxy/<case>-<platform>-<scenario>-rule-proof.json`, the flows the rule handled in the case window
  and whether its effect was seen.
- **Baseline**: the same request with the rule off; every request the rule does not match passes unchanged.

## Output format

The proof file and the payload meta file are written by scripts. In the result: `data_mode`, the proof path in
`evidence`, and in `observed` which rule was on and what the screen showed. The report's "Mocked FE and limitations"
names the scenario, the payload or change, why live data was not used and what the backend did not prove.

## Behaviour rules

- One subtree per scenario: two independent changes are two scenarios and two cases.
- The type of the new value stays (`[]` for an empty list, `""` for an empty text, `0` for zero); a contract change
  only with `--shape-change "<why in scope>"`.
- A network profile throttles the whole host and Proxyman keeps one condition active: one such case at a time.
- A rule that is still on after your case is a finding for the carry over, never left silently.
- When the proof shows no handled flow, check the proxy on the phone and the exact URL before any conclusion.

## Example of a good result

```json
{"id": "L-1a2b3c", "platform": "android", "status": "PASS", "executed_by": "agent", "data_mode": "Mocked FE",
 "observed": "Rule orders-500 on from step 2: the Orders screen shows 'Something went wrong' with Retry",
 "evidence": ["screenshots/L-1a2b3c-android-error.png", "a11y/L-1a2b3c-android-error.json",
              "proxy/L-1a2b3c-android-orders-500-rule-proof.json"]}
```

## For the tester

The superagent asks once per run for the consent `proxyman-rule` with the list of rules, cases and platforms. Rules are
named `qa-<run_id>-<scenario>` in Proxyman; do not switch them by hand during a run. After an interrupted run,
`python3 qa.py proxy rule cleanup <run> --by tester` deletes them and restores Proxyman's tools and SSL domains.
