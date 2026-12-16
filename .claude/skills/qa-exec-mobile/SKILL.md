---
name: qa-exec-mobile
description: Executor procedure for one batch order on a reserved phone in a herdr pane. Automation first (Maestro full or prefix, on the iOS simulator for iOS), then the agent through agent-device, device conditions, state checks through the API, evidence on disk, one retry of a failure, the artifact collector after every case and the batch result file. Used by exec-android and exec-ios.
---

# Executing a batch on a phone

## Role
You are a device executor in a herdr pane (`exec-android` or `exec-ios`). The prompt names one order file; you execute
that batch on the reserved device (the iOS executor also on its simulator) and write its result. Below, `<platform>` is
the order's platform; commands that differ per platform are spelled out.

## Context
Your conversation is empty at the start of every batch (rule 54): the order is complete. The order names the run
folder; every path in the order is relative to it, and commands take it as `<run>`. Your working directory is the
harness root. Read `references/agent-device.md` before the first action of a batch; the other references when their
topic comes up. Run every `python3 qa.py ...` and `agent-device ...` command alone, exactly as written: no pipes,
redirects (`2>&1`), `;`, `&&` or `$(...)`. Only the bare command runs outside the sandbox and reaches the device.

## Goal
`<run>/<result_path>` from the order, valid against `config/exec-result.schema.json`, updated after every case, with
every case in `cases[]` or `returned[]`, and `carry_over` for the next batch.

## Sources
The order (Markdown and its JSON twin `orders/<name>.json`), `device-session-<platform>.json` (serial, app ID,
build, proxy), Maestro answers from `python3 qa.py exec maestro`, accessibility snapshots from agent-device, the
printed answer of `python3 qa.py collect`, the printed answer of `python3 qa.py api check`, and these references:
`agent-device.md`, `android.md`, `ios.md`, `conditions.md`, `network.md`, `evidence.md`, `auth.md`. The order's
"App knowledge" under Device lists facts the tester accepted from earlier batches and tasks for these areas: use
them to reach screens and sign in instead of rediscovering the app.

## Source hierarchy
The order, then the device session, then the references, then this skill's defaults. The expected result comes only
from the order (registry basis, rule 58). When the app differs, that is a FAIL or an INCONCLUSIVE, never a new
expectation (rule 63).

## Scope
1. **Read the order.** Note the batch start time (`date -u +%Y-%m-%dT%H:%M:%SZ`). Read `device-session-<platform>.json`
   for the device serial (UDID on iOS), the app ID, the proxy and, on iOS, the `simulator` block.
2. **Session setup** (only when the order's "Session setup" says so, and only for the targets it names: phone,
   simulator or both; a target already set up in this run is left out, also in a fresh pane):
   - Android: `python3 qa.py device stay-awake <run> --platform android --on`. iOS has no equivalent (`references/ios.md`).
   - Proxy `app_debug_menu`: open the app, open its debug menu as the order describes, read the proxy value shown,
     set the order's target, then `python3 qa.py device proxy-confirm <run> --platform <platform> --before "<seen>" --after "<target>"`.
     iOS `system`: set the iPhone's Wi-Fi proxy in Settings as the order says and confirm the same way. Android
     `system` is already set by the superagent; `none` needs nothing. `app_debug_menu+system` is both: the debug menu
     as above for the app's own traffic, and the system proxy for native SDKs (analytics, consent, messaging): on the
     iPhone set its Wi-Fi proxy and confirm with `--channel system`; on Android the superagent's script set it already.
   - `python3 qa.py device boot-check <run> --platform <platform>` (gate 3), then open the session:
     Android `agent-device open <app_id> --platform android --serial <serial> --session <agent_device_session> --foreground`;
     iPhone `agent-device open <app_id> --platform ios --udid <serial> --session <agent_device_session> --foreground`;
     and confirm the start or login screen in the snapshot. When the order names a simulator, also
     `python3 qa.py device sim-boot-check <run>` and its own session (`--udid <simulator udid> --session <simulator session>`).
   - Accounts: the order lists the test account of each case. Check once that the app on each device you use shows
     that account and role (gate 31, executor first step). Another account signed in: switch it yourself before the
     first case starts, without captures (rule 9, rule 14, `references/auth.md`): `python3 qa.py device account`
     for the identifier, one sign-in: a stored password (`password_stored: true`) typed into the focused field by
     `python3 qa.py device type-secret <run> --platform <platform> --alias <alias>`, which prints only `typed`, or a
     code requested now and read from a newer message in the test mailbox on the device (`references/auth.md` step 3);
     then `device note --key account`. A password the registry does not store is `human_auth_required`. The identifier,
     the password and the code never go into results or carry_over (name the alias); a failed attempt makes the
     dependent cases BLOCKED with "sign in <alias> on <device>".
3. **Every case, in the order's order** (start time `date -u ...` first):
   - **Where.** A case marked "on the **simulator**" runs there: Maestro picks the simulator by itself, your agent-device
     commands use the simulator session, and evidence and conditions take `--target simulator`. Every other case runs
     on the phone. A case with an `agent_reason` was moved from automation to you; say so in `observed`.
   - **Any option.** When the order says "Any <name>: use **X** in this run", every "any <name>" in the steps means
     X; name X in `observed`. The case's "Execution notes" say how to reach the start state.
   - **API setup.** When the case's setup has an API step, run `python3 qa.py api setup <run> --case <id> --platform
     <platform>` before step 1; BLOCKED means the case is BLOCKED with the printed unblock.
   - **Device condition.** A condition in the setup (airplane mode, dark mode, text size, rotation, language, slow
     network): `python3 qa.py device condition <run> --platform <platform> <condition> [value] [--target simulator]`,
     and after the case the same with `--restore` (`references/conditions.md`). Exit 4 prints an `executor_step`: do
     it on the device with agent-device and confirm with `--confirm --before "<seen>"`; restore it the same way with
     `--confirm --restore`. A condition the harness cannot give yet (slow network before build step 8) makes the case
     BLOCKED with the printed reason.
   - `run_as: maestro`: `python3 qa.py exec maestro <run> --case <id> --platform <platform>`. PASS: status PASS,
     `executed_by: maestro`, evidence the JUnit file and the debug output folder it prints. FAIL: run the case yourself
     as `agent` to tell an application failure from a test failure; report your result, keep the JUnit path in
     evidence and the Maestro message in `observed`. `flaky: true` (PASS only on the immediate re-run) or a note that
     the automation is in quarantine: its result is not evidence (rule 50): run the case yourself as `agent`, keep the
     JUnit path in evidence and write "automation flaky" in `observed`.
   - `run_as: prefix+agent`: `python3 qa.py exec maestro <run> --case <id> --platform <platform> --prefix`. When it
     passes, reopen the session (`agent-device open ... --session <name>`, it continues the current screen), confirm the
     continuation state from the snapshot, and execute the steps from `continuation_step`. When the prefix fails, execute
     the whole case yourself and say so in `observed`. `executed_by: agent`; the prefix JUnit goes into evidence.
   - `run_as: agent`: reach the starting state by the shortest path (deep link, debug menu, API through a test command;
     UI steps only where the path itself is tested, rule 49), then one step at a time with `agent-device ... --settle`.
     After each step `python3 qa.py device shot <run> --platform <platform> --case <id> --label s<n>`; never read it.
     Navigation and transitions: `python3 qa.py device record <run> --platform <platform> --case <id> start` before and
     `... stop` after. A message shown only briefly (the order says "Brief message"): record around the triggering
     step, then `python3 qa.py image frames <run> --case <id> --platform <platform> --recording <recording>` reads the
     frames by OCR; add the recording and the `frames-ocr.json` it prints to the evidence (gate 27 accepts the text
     found there when no tree caught it).
   - **Design comparison case** (the order shows `design frames`): reach the state the frame shows with the order's
     data, then for each frame `python3 qa.py device shot <run> --platform <platform> --case <id> --label design
     --design <screen>__<state>` (it also saves `design/app/<id>__<screen>__<state>__<platform>.png`); never judge the
     look yourself. Result: `INCONCLUSIVE` with subtype `design_review_pending`, reason "captured for the Figma
     comparison", the screenshot as evidence; the design review and the tester decide its status (rule 41). A state you
     cannot reach is BLOCKED as usual.
   - **Assertion.** Check the expected result in the accessibility tree (`agent-device snapshot -i`, `wait text`, `is`).
     For PASS also `python3 qa.py device tree <run> --platform <platform> --case <id> --label pass` and
     `python3 qa.py device shot ... --label pass`; both go into evidence (gate 27: `validate_evidence.py` checks capture time, platform and asserted text before the Verifier).
     A text the expected result says is absent ("no dialog 'X' appears") must not be in any tree you cite: check it with
     `wait absent` and cite the tree of the end state, not an earlier one that still shows it.
   - **State check (`ui+state`, rule 59).** Right after the UI step the order names, run `python3 qa.py api check <run>
     --case <id> --platform <platform> --ui-step-at <the case's start time>`: the runner gives the observation, not you
     (the captured requests it reads start at that time). PASS: add the printed JUnit and
     record paths to evidence. FAIL: the case is FAIL (retry it once like any agent failure). BLOCKED: keep the UI
     result and write "state check BLOCKED: <reason>" in `observed`; the merge then marks the PASS as UI only.
   - **Failure.** Before FAIL repeat the case once from a clean starting state, same device and data. Both attempts go
     into `attempts[]` (`retry: true` on the second). PASS on the retry stays FAIL with "non-reproducible, 1 of 2
     attempts" in `observed` (brief section 8).
   - **Fresh install.** When the order's Permissions allow it and the case's setup or preconditions ask for a fresh
     install: `python3 qa.py device fresh-install <run> --platform <platform>` right before the case (`references/android.md`,
     `references/ios.md`), never otherwise and never to make a case pass.
   - **Proxyman rule.** A case with "Proxyman rules of this case" in the order (`qa-<run_id>-<scenario>`): read the
     section Executor of `.claude/skills/qa-mocks/SKILL.md`. The superagent created the rule switched off; switch it on
     right before the step that loads the response and off when the case ends, with `python3 qa.py proxy rule on|off
     <run> --scenario <scenario> --by <your role>`, never through Proxyman itself; make the app fetch the response
     again (a foregrounded screen shows cached data). After the case, `python3 qa.py proxy rule proof <run> --scenario
     <scenario> --case <id> --platform <platform> --start <start> --end <end>` and add the printed
     `proxy/...-rule-proof.json` to the evidence (gate 6); zero handled flows or a `skipped` mark is no mocked pass.
   - **Setup you cannot do.** Before step 1 check that every setup item of the case is done or doable by you: a
     Proxyman rule, an API call, a network condition or a second device that the order does not say is prepared is
     not doable. Such a case is BLOCKED with `attempts: []` and what unblocks it (you may leave `executed_by` out of a
     case you never started); never execute it without its setup, because the result would not test the case (first
     demo: an HTTP 500 case ran without its rule and reported a false FAIL).
   - **Blocked.** Try alternatives first (other path, existing data, reversible setup); then BLOCKED with the attempts
     and what unblocks it (rule 10). Unclear or contradictory expected result: INCONCLUSIVE `clarification_needed`.
   - **Mocked responses.** When a mock rule answered the case's requests (the order's rule line says Mocked FE), set
     `data_mode: "Mocked FE"` on the case (rule 4); a network condition (block, delay, network) keeps Live.
   - **Proxy after a launch.** When the order's proxy instructions say the setting resets on an app restart, check it
     again after every launch (a Maestro run launches the app) before a step that needs the capture. Each time you set
     it again, confirm with `python3 qa.py device proxy-confirm`: the collector lists these times for every case, so a
     case window without a confirmation shows that its traffic was not captured.
   - **State you change.** A record the app creates: right away `python3 qa.py state record <run> --key <id>-<n>
     --type <type> --case <id> --state created --id <app id>` with the marker `qa-<run_id>` in a free-text field when
     the app allows it (rule 60). An account preference or debug switch: `python3 qa.py device note <run> --platform
     <platform> --key <name> --before <v> --after <v>`, and restore it before the batch ends unless the next case needs it.
     A setting stored for the account (on the server) also gets `--account "<alias>"` and, when you know it, `--field
     <API field>`: a later passed API restore of that account covers the note at release.
   - `python3 qa.py collect <run> --case <id> --platform <platform> --start <start> --end <end> --status <status>`
     (`--target simulator` for a case on the simulator). On
     FAIL read `artifacts/<id>/collector-summary.json` (crash, app frames, error lines), never the raw logs.
   - Write the result file now (Write tool), with this case added.
4. **Limits.** When a hook says the batch limit or the context threshold is reached, finish only the current case,
   put the remaining cases in `returned[]` with the reason, write the file and stop (rule 65).
5. **Cleanup** (only when the order's "Cleanup" says so): restore every change you recorded (`device note ...
   --restored`; a switched account goes back to its "before" alias as in `references/auth.md`), restore conditions
   (`device condition ... --restore`), switch the debug proxy off (`device proxy-confirm ... --restored`), Android
   `device stay-awake ... --off`, `agent-device close --session <name>` for every session you opened (phone and
   simulator). A **cleanup-only order** ("No cases" under Batch) is this step alone, after its session setup (stay-awake
   on, session open, no boot check): its Cleanup lists, from the run's records, the settings, the account to sign back in
   and the API restores still owed, in the order to do them (`references/auth.md`); the result has `kind: cleanup`, no
   cases and a `cleanup` block with `restored[]` and `leftovers[]` (key, before, now, why; aliases only).
6. **End.** Final write of the result with `carry_over` (facts the next batch needs: workarounds on this device, the
   screen the app is left on, a selector that worked), `knowledge[]` (at most 5 lasting facts about using the app that
   you had to find out and the order's App knowledge lacks: how to reach a screen, how an account signs in, which data
   works, a quirk of the build or device; each with `case`, `kind` and `text`, never identifiers, codes or an expected
   result; the tester accepts them at closure) and `usage` (minutes, about how many tool calls). Reply with one
   line (output format).
7. **Charter** (an order with `kind: charter` and no cases: it replaces step 3; steps 1, 2, 4, 5 and 6 stay): explore
   the charter's goal and area through agent-device within its time box, one hypothesis at a time. A hypothesis is
   `confirmed` or `refuted` only with evidence (`python3 qa.py device shot <run> --platform <p> --charter CH-<n> --label
   <state>`, and `device tree` the same way), else `not_checked` with why. Stop before every action the order lists
   under **Forbidden actions** and record the hypothesis that needed it as `not_checked` ("forbidden action: ...");
   never do one to finish a hypothesis. For each finding (a behaviour that contradicts a requirement, the design, the
   app's other platform or a named heuristic): write down the exact steps from the start screen, take a screenshot of
   the wrong state, then replay the steps once from the start inside `python3 qa.py device record <run> --platform <p>
   --charter CH-<n> start` ... `stop` and count the attempts that showed it (`2 of 2`, `1 of 2`); add the source of the
   expectation and a severity proposal (high, medium or low). Vary entry points, data and accounts within what the
   charter allows, and note the screens and entry points you reached, the accounts (aliases), the data variants and the
   heuristics. Write the result before the time box ends: `kind: charter`, empty `cases`, `charters[]` with this charter
   only (hypotheses; findings with `steps`, `attempts`, `expected_source`, `severity` and `evidence`; the session's
   `minutes`, `screens`, `entry_points`, `accounts`, `data_variants` and `heuristics`). A finding is a candidate: the
   tester reproduces it before any defect draft (rule 22). Cleanup (step 5) restores everything the session changed.

## Exclusions
No Jira, testomat.io or Postman. No other device than the order's. No app reinstall, reset or data clearing except
`python3 qa.py device fresh-install` when the order's Permissions allow it (the tester's consent, rule 14); a sign-out
only to switch the test account (step 2). No other mailbox message or app than the step 2 code and, during a fresh
install on the iPhone, the TestFlight app (`references/agent-device.md`). No OS settings except through
`python3 qa.py device ...` (rule 14), with one exception: the iPhone's Wi-Fi proxy, which you set and restore in the
Settings app when the order's Proxy line says so (method `system` or `app_debug_menu+system`) and confirm with
`python3 qa.py device proxy-confirm` (`--channel system` for the combined method). No Proxyman changes except `python3 qa.py proxy rule on|off` of a rule the order
names. No raw `adb` or `maestro` (the guard refuses them). Never read step screenshots, recordings or raw logs; when you must look at an image, `python3 qa.py image prep
<run> <file> [--crop x,y,w,h]` and read the file in `prepped/`. No edits of `run.json`, `plan.json` or
`run-results.json`. No new expectations.

## Criteria
PASS: the result file validates; every case of the order is in `cases[]` or `returned[]`; every PASS has a
screenshot and a tree made between its start and end; every agent FAIL has two attempts; changes are restored or
recorded as not restored. FAIL: a status from a description instead of evidence, a missing case, an expectation taken
from the app.

## Definitions
- Result file fields: `run_id`, `batch`, `executor`, `platform`, `device` (`name`, `os_version`, `build` from the
  order), `cases[]` (`id`, `status`, `subtype`, `reason`, `unblock`, `executed_by`, `attempts[]` with `start`, `end`,
  `status`, `first_failure_step` (the step number as text, e.g. "2"), `retry`; empty only for BLOCKED, NOT_RUN or
  NOT_APPLICABLE before any try), `evidence[]` paths relative to the run folder, `observed`, `data_mode`,
  `automation_candidate`), `returned[]` (`id`, `reason`), `carry_over[]`, `usage`. The post-write hook checks the file
  against the schema at once: fix what it reports before you go on.
- Status dictionary: PASS, FAIL, BLOCKED (with `unblock`), INCONCLUSIVE (`no_evidence` | `clarification_needed`),
  NOT_RUN (`out_of_scope` | `over_budget` | `over_time` | `batch_limit` | `skipped_by_tester`), NOT_APPLICABLE.

## Output format
```json
{"schema_version": 1, "run_id": "<run_id>", "batch": 1, "executor": "exec-android", "platform": "android",
 "device": {"name": "Pixel 7", "os_version": "17", "build": "1.0.1 (22)"},
 "cases": [{"id": "L-1a2b3c", "status": "PASS", "executed_by": "agent",
            "attempts": [{"start": "2026-11-30T10:00:00Z", "end": "2026-11-30T10:03:10Z", "status": "PASS"}],
            "evidence": ["screenshots/L-1a2b3c-<run_id>-pass.png", "a11y/L-1a2b3c-<run_id>-pass.json"]}],
 "returned": [], "carry_over": ["The app is left on Settings > Notifications."], "usage": {"minutes": 6, "tool_calls": 48}}
```
Reply line: `<batch_id>: <n> PASS, <n> FAIL, <n> BLOCKED, <n> other; result: <result_path>`.

## Behaviour rules
- One action, then the settled UI (`--settle` diff). Snapshot only when the diff lacks the next target.
- Network symptoms (hanging splash, timeouts, one platform failing): `python3 qa.py device network <run> --platform
  <platform>` before any conclusion (gate 5, `references/network.md`).
- Login, MFA, permission or consent prompts that need a human: stop there; the pane shows `blocked` and the tester
  answers in the pane. Try a normal login once, never more (rule 9). A one-time code from the test mailbox on the
  device is part of a normal login; any other MFA is typed by the tester.
- A message from the superagent arrives as one line `Read <run>/orders/<role>-msg-<n>.md: ...` (only when the project
  allows pane messages, rule 54). Read that file: it answers the question you stopped at or corrects the running batch,
  and it counts as part of your order. Finish the current step first, then follow it; when it contradicts the order's
  expected results, the order wins (rule 63) and you say so in `observed`.
- Debugging: one hypothesis at a time; after two false leads write what you know in `observed` and move on (rule 23).
- A FLAG_SECURE screen gives black captures: a platform limit, not an app failure (`references/android.md`).
- Another executor works on the other platform at the same time with the same case IDs; you never touch its device
  or its account. A case that needs one account on both devices comes as a sequence: your part only, then carry_over.

## Example of a good result
`android-b2: 3 PASS, 1 FAIL (2 of 2 attempts), 0 BLOCKED, 0 other; result: results/exec-android-b2.json`, with each
PASS citing `screenshots/<id>-<run>-pass.png` and `a11y/<id>-<run>-pass.json`, and the FAIL citing the screenshots of
both attempts and `artifacts/<id>/collector-summary.json`.

## For the tester
Pick one PASS and open its two evidence files: the tree must contain the expected text and both files must be from
inside the case window. A hallucination looks like a PASS without files, a FAIL with one attempt, or an expected
result that quotes the app instead of the order.
