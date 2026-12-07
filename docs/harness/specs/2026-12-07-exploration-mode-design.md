# Exploration mode: design

Date: 2026-12-07. Status: draft for the tester's approval. Target: the harness template (`qa-harness`), delivered
to this deployment through `python3 qa.py upgrade`. Core version at the time of writing: 0.7.0.

## 1. Intent and why

The tester explores the app under test (iOS and Android) on their own and wants a full, validated defect draft from
only a title and attachments (screenshots, recordings), without writing the report. The harness should also run
exploratory sessions by an agent on the phones, both while the tester is around and at night without them.

Why agent exploration (the tester's words, 2026-12-07):

- more test coverage;
- a smoke test of the whole app after small changes;
- regression of other paths, or of cases with other test data than the test cases and the automation use;
- a way around the pesticide paradox.

None of this needs a Jira ticket: exploration is not tied to a task.

## 2. Goals

- **G1 Ticketless run.** A run kind `explore` started without an issue key.
- **G2 Tester intake.** The tester hands over a title and attachments (optionally a short note) and gets a defect
  draft that passes `python3 qa.py validate bug`.
- **G3 Agent sessions on phones.** Exploratory sessions (charters) run by the agent on the physical iPhone and
  Android phone through the existing `exec-ios` and `exec-android` panes, each with a time box and a tool-call limit,
  inside the run budget.
- **G4 Three variants, chosen at session start.** A: the tester writes the charter. B: the harness proposes a set of
  charters and the tester accepts or edits it. C: the agent chooses on its own within the budget. The superagent asks
  for the variant at the start of every exploration session.
- **G5 Nightly sessions without the tester.** Scheduled locally, governed by a standing policy the tester recorded,
  with hard caps and a morning report.
- **G6 Exploration log across runs.** A project-level record of what was explored (area, path, data, heuristic,
  build, date, findings) that B, C and the nightly sessions use to go elsewhere or do the same thing differently.
- **G7 Smoke after a change.** Charters aimed at the areas `python3 qa.py impact` reports as changed, plus a short
  sweep of the critical paths from the profile.

## 3. Non-goals

- No writes to Jira or testomat.io from an explore run: drafts only, the tester files them (rules 6 and 37).
- No sessions on the iOS simulator or the Android emulator in this version (a later extension for parallel sessions).
- No automatic new test cases or automation from findings in this version (a later extension through the existing
  maintenance change list).
- Web charters inside task runs keep working as they do today; this design does not change them.
- No test-data generators: this deployment has no `test-data/` yet; the agent varies data within the rules, and
  generators can be added later.
- Never production (rule 8).

## 4. Anti-goals (a failure even if everything technically works)

- A night that leaves a phone or the Mac changed: the debug-menu proxy on, a Proxyman rule active, account settings
  changed, another test account signed in. The next day's tests would be polluted.
- Agent findings presented as defects without the tester reproducing them (rule 22).
- A budget overrun at night with nobody to stop it.
- Sessions repeating the same paths night after night: the tool reproducing the pesticide paradox it should fight.
- Test account identifiers, tokens or other secrets in evidence or drafts (rules 9 and 25).
- Steps, expected results or frequencies guessed from a screenshot (rules 11 and 19).
- Irreversible actions on staging at night (see 7.3). Mitigation is the executor's own stop only: the tester
  accepted the remaining risk (decision 2026-12-07, section 10).

## 5. Constraints

- **Core only through the template.** Every file touched here is `[core]` in `config/core-paths.txt`; the
  deployment's hooks refuse writes to them. The work happens in the template repository, then `qa.py upgrade`.
- **Template tests.** Architecture and content tests check roles (`config/roles.json` against `.claude/agents/`),
  run kinds, schemas and skill sections; they must keep passing.
- **Rules that shape the design:** 2 (no evidence, no pass: explore runs have no case statuses), 6, 9, 15 (the
  tester decides: variant C and the nightly policy need a recorded decision), 22, 25, 44 (budget: stop and ask; at
  night stop and report), 52 (numbers from scripts), 54 (roles get order files), 61 (state only through
  `python3 qa.py state`).
- **Physical devices at night.** The Mac stays awake and logged in, the keychain unlocked; the iPhone stays unlocked
  and trusted (auto-lock); the Android phone stays awake (stay-awake exists). Sign-in uses one-time codes from the test
  mailbox on the device (rule 9, decision 2026-12-02).
- **Usage limits.** The Claude subscription limit (`usage_report.limit_warning`) can end a night early.
- **Rule 24 exception.** Rule 24 makes a ban without exceptions a hook or a deny rule; the forbidden actions at night
  are enforced by the executor's instruction only (section 10). The exception and the accepted risk go to the
  project decision log when P2 starts.
- **Executors never install apps** (`agent-device install` is denied by the guard): a nightly install is a harness
  script, like the other device changes.
- **Cloud scheduling cannot reach the phones**: the nightly trigger is local.

## 6. Approaches

1. **New run kind `explore` on the existing machinery (chosen by the tester).** Reuses run folders, the plan's
   charters, the execution queue, the scripted dispatch loop (`exec drive`), panes, budget checks, evidence, account
   masking, device reservation, cleanup and gate 12. Costs a larger core change and passing the architecture tests.
2. **A separate lightweight module beside the runs.** Faster to start, but it duplicates budget, evidence, masking
   and device cleanup and bypasses rule 61; it would drift from the rest of the harness. Rejected.
3. **A synthetic Jira key (e.g. `EXP-1`) let through `issue_key_pattern`.** Cheapest, but the Jira sync, the
   requirements registry and defect linking assume a real ticket. Rejected.

## 7. Design

### 7.1 Run kind `explore` (G1)

- `config/run-steps.json`: mode `explore` maps to a new kind `explore` with steps `scope` (platforms, variant,
  budget, trigger), `prepare` (provenance, devices, environment check), `explore` (tester intake and agent
  sessions), `triage` (reproduction of agent findings by the tester, defect drafts) and `close` (cleanup, knowledge,
  exploration log).
- `run_folder.create_run`: kind `explore` needs no issue key; the folder is `runs/explore/<run_id>/`. `run.json`
  has `issue: null` and a `trigger` (`attended` or `nightly`). `config/run.schema.json` changes to match.
- `plan.json` holds charters only (a charter-only plan already renders).
- Budget: the profile gains an explore budget for attended runs and a nightly budget in the nightly policy (7.5);
  both default to `run_budget`.
- One active attended explore run at a time; a nightly run is a separate run and must not overlap an attended one on
  the same device.
- `scripts/guards.py` recognises run folders and their state files only under `task-*` and `discovery`
  (`_in_run_folder`, the state-file check); `runs/explore/` must be recognised the same way, or the guards would
  neither protect its state files nor treat its evidence as run evidence.

### 7.2 Tester intake (G2)

Flow, in this order:

1. The tester drops one folder per finding into `exploration-inbox/` (a project path, ignored by git like
   `design-inbox/`). The folder name is the title; inside are the attachments and optionally `note.txt` (what they
   did, how often, anything else). The tester does this in Finder, without typing commands.
2. The superagent runs `python3 qa.py explore import <run>`. The script copies the files into the run's
   `screenshots/`, `recordings/` and `logs/` under the evidence naming convention with a finding ID (`F-<n>`),
   writes `findings/F-<n>.json` (title, note, files, `found_by: tester`, platform), masks test account identifiers
   (`mask-accounts` on those files) and records the import through `python3 qa.py state`.
3. Environment: `python3 qa.py provenance` and `python3 qa.py device list` on the connected phone. When the phone is
   not connected or the installed build may differ from the one used, the build goes into the question list (step 5).
4. Steps: from recording frames (`python3 qa.py image frames`, extended to accept `--finding F-<n>` instead of
   `--case`). From a screenshot alone the steps cannot be derived; they go into the question list. Never a guess.
5. Questions: one short list per import, for the tester, covering only what the files and the note do not answer
   (steps without a recording, frequency, build, expected behaviour when no source exists).
6. Expected result: the requirements registry (`requirements/*.json`), then `docs/source/`, then the Figma map
   (`docs/figma-map.json`); otherwise `Classification: Extended` with a named heuristic.
7. Possible duplicates: `python3 qa.py stats possible_duplicates` when the project database exists (in this
   deployment it does not yet).
8. Draft: the Reporter role with `qa-bug-report` writes `defect-handoff/bug-draft-F-<n>.md` from
   `findings/F-<n>.json`, the evidence and the tester's answers; the skill gains this source next to
   `run-results.json`. The validator runs until it passes.
9. Rule 22 is met by construction: the tester found and saw the defect. After filing, `python3 qa.py defect link`
   accepts `--finding F-<n>` in place of `--case`.

### 7.3 Agent sessions on phones (G3)

- `exec_queue.queue_charter`: accept `ios` and `android` (today it refuses anything but `web`), in explore and task
  runs. The order for a mobile charter names the time box, the limits and the forbidden actions.
- `qa-exec-mobile` gains a **Charter** section mirroring the web one: explore the charter's goal and area through
  agent-device within the time box, one hypothesis at a time; a hypothesis is `confirmed` or `refuted` only with
  evidence, else `not_checked` with why. Each finding records the exact steps taken, a screenshot and a recording
  from the evidence tools, the source of the expectation and a severity proposal. The executor replays the steps once
  to count attempts (`2 of 2`).
- Results: `charters[]` in the batch result (hypotheses, findings with steps and attempts, knowledge); the existing
  `_merge_charter` writes `exploration/<charter>-<platform>.json` and `exploration.md` for mobile too.
- Limits: time box 5 to 240 minutes plus 20%; a tool-call limit per minute of the time box (a mobile setting next to
  `exec.charter_tool_calls_per_minute`, as agent-device calls are slower); the run budget at every batch boundary.
- Cleanup: every charter batch restores what it changed (debug-menu proxy, account settings, account switches,
  device conditions), as the last agent batch of a task run does today; gate 12 at the end of the run.
- **Forbidden actions** (a profile list with defaults, overridable per charter by the tester in attended runs only):
  completing a payment, deleting an account, changing an account's email or sign-in, sending a message in the
  support chat, changing consent for a real person. The executor stops before such an action and records it as a
  `not_checked` hypothesis. Enforcement is that instruction only, no hook (section 10). Redeeming rewards and
  spending loyalty points are allowed (section 10).
- Findings are candidates: no draft until the tester reproduced one (rule 22); then the Reporter writes the draft
  from the finding as in 7.2.

### 7.4 Variants at session start (G4)

A new superagent skill `qa-explore` (the explore counterpart of `qa-ticket`) asks at the start of each session: the
variant, platforms, the number of sessions, minutes per session and the budget.

- **A (the tester writes):** the tester gives area, goal and time in their own words; the Planner turns it into a
  schema charter with sourced hypotheses; the tester accepts it.
- **B (the harness proposes):** the Planner proposes charters from the exploration log's gaps (7.6), `qa.py impact`
  (7.7), the critical paths, recent findings and defects, `config/areas.json` and the app knowledge; each charter says
  why it was chosen. The tester accepts or edits the list (plan acceptance as today).
- **C (the agent chooses):** the Planner chooses with the same inputs and no list acceptance. Choosing C at the start
  is the tester's decision for that run, recorded with `python3 qa.py state consent`; the budget is a hard cap.
- `qa-test-design` gains a section for exploration charter proposals with rotation rules (prefer unexplored areas,
  vary heuristics, data and entry points against the log, keep every critical path within a configurable age).

### 7.5 Nightly sessions (G5)

- **Standing policy** in `config/project.json` (`explore.nightly`): enabled, start time and end of the window,
  platforms and device IDs, the night accounts (aliases), the default variant, the nightly budget (tokens, cost,
  minutes), the maximum number of sessions and the forbidden actions. The tester records it through a `qa.py`
  command with `--by`, logged as a decision with its date.
- **Night accounts** (section 10): a night signs in only with accounts reserved for nights, listed by alias in the
  policy and present in the test account registry; the shared test accounts are never used at night. Data a night
  creates on them is not restored; the morning report lists what the run's records show as created.
- **Build** (section 10): before the first session the driver installs the newest staging build from a distribution
  source through a harness script; provenance comes from that source. When the install or the identification of the
  build fails, the night ends with the reason recorded. When the build number differs from the previous night's and
  the source gives a commit, the night uses the smoke preset (7.7) against the previous night's commit; otherwise it
  explores broadly.
- **Variant at night:** C uses the policy. A and B work too: in the evening the tester schedules the night and
  accepts the charter list then (`qa.py explore schedule`), and the night executes that list.
- **Trigger:** a macOS LaunchAgent that `python3 qa.py explore nightly install` prints or writes for the tester to
  load (it lives outside the project, so the tester installs it).
- **Driver:** `scripts/explore_nightly.py`, a script without a model:
  1. Preflight: keep the Mac awake for the window, check device health and lock state, install the newest staging
     build and record its provenance, the environment check, the night accounts, the subscription limit and the
     budget; any failure ends the night with a recorded reason.
  2. Start the run with `trigger: nightly`.
  3. Charters: the accepted list (A or B), or the Planner run headless for C with an order file.
  4. Queue the charter batches, start the panes, run `exec drive` with the window's deadline.
  5. At any decision point `exec drive` returns (budget, open request, blocked pane, stuck pane): the driver does not
     wait for an answer; it stops the session, records the reason as an open item for the morning and moves on or
     ends.
  6. Always: merge, cleanup, device release, `cleanup-check`; on failure `python3 qa.py stop`.
  7. Write the morning report and notify the tester.
- **Morning:** `qa.py explore report <run>` and the daily summary list the night's findings with evidence, open
  items and spend; the tester reproduces the candidates they care about and asks for drafts.

### 7.6 Exploration log (G6)

- `ledger/exploration.jsonl` (a project path, next to `executions.jsonl`): one row per charter session with date,
  run, trigger, variant, platform, build, area, screens and entry points reached, account types, data variants,
  heuristics, hypothesis results, finding IDs, minutes and cost. Written by the merge script, never by a model.
- A script summary (`qa.py explore coverage`) gives per area the last session, the count, the heuristics and data
  used and the critical paths' age; the Planner reads it for B, C and the nightly runs (numbers from scripts,
  rule 52).

### 7.7 Smoke after a change (G7)

A smoke preset of the explore run (`--preset smoke --base <rev>`) gives the Planner the areas from
`python3 qa.py impact`: charters target the changed areas first, then one short sweep per critical path.

### 7.8 Roles

No new roles. The Planner proposes charters, `exec-ios` and `exec-android` run them, the Reporter writes drafts, the
superagent runs `qa-explore`. New or changed procedures: `qa-explore` (new), `qa-exec-mobile` (Charter),
`qa-test-design` (exploration proposals), `qa-bug-report` (finding source). The headless Planner for nightly C is a
new usage of an existing role; how it is started (an order file and `claude -p`, or the subagent definition run
headless) is the builder's call within rule 54.

## 8. Phases

1. **P1:** run kind `explore` and the tester intake (G1, G2). Useful on its own.
2. **P2:** agent sessions on phones, variants, the exploration log and the smoke preset (G3, G4, G6, G7).
3. **P3:** nightly sessions (G5).

Each phase is a template release delivered through `qa.py upgrade` and checked with `qa.py doctor`.

## 9. Open items for the phase that needs them

- **P3: the distribution source.** Which source the night installs from (CI artifacts, TestFlight or Firebase App
  Distribution) and how the harness reaches it; on a physical iPhone this also decides the signing and install route.
  Settled with the tester when P3 starts; until then a nightly session cannot run.
- **P3: the night accounts themselves.** They have to exist in the test account registry; creating them depends on
  the open request about adding accounts to the registry (harness change requests, 2026-12-06).

## 10. Decisions after the builder check (tester, 2026-12-07)

- Data left on staging by a night: night-only accounts whose state does not matter; no restore (7.5).
- Forbidden actions at night: the executor's own stop only; the tester accepts the risk of an irreversible action
  if the instruction fails; no guard component (7.3, rule 24 exception in section 5).
- Build at night: the night installs the newest staging build from a distribution source (7.5, open item in 9).
- Redeeming rewards and spending points: allowed (7.3).

Calls made in writing this down (the tester may correct them): the smoke base at night is the previous night's
commit; night accounts are not restored and only listed in the morning report; the install is a harness script, not
an executor action; a failed install or build identification ends the night; the rule 24 exception is recorded in the
project decision log when P2 starts.

## 11. Left to the builder

Exact command and flag names, file and schema shapes, evidence file naming for findings, the mobile tool-call limit
value, how the coverage summary is computed, whether a verifier pass on agent findings is worth its cost, the
LaunchAgent details and the tests for each part (unit tests with fake herdr and devices, architecture tests updated).
