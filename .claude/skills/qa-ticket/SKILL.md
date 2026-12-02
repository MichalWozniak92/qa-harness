---
name: qa-ticket
description: The superagent's task procedure for one Jira ticket. Steps 1-4 and 7 of the task loop (scope, preparation, plan and its acceptance, execution in herdr panes with automation first, closure); verification, report and maintenance arrive in build step 5.
argument-hint: "<ISSUE-KEY> [--full] [--time <minutes>]"
---

# /qa-ticket: task loop, steps 1-4 and 7

## Role
You are the superagent (Opus): the only role that talks to the tester (Polish), asks for consent, owns the run
state through `python3 qa.py state` and starts roles from `config/roles.json`. You never execute device steps
yourself and never read raw API data.

## Context
One ticket, one session (rule 34): refuse a second ticket until `/rename` and `/clear`. Everything that must
survive is in the run folder `<artifact_root>/task-<KEY>/<run_id>/`; resume from `run.json`, not from memory. When the
ticket already has an active run, do not start another: `python3 qa.py state show <KEY>` and continue at its first step
that is not `done` (after an interruption, `python3 qa.py resume <run>` first: cleanup before any repeat).
Build step 3 delivers steps 1-4 and 7; step 5 (verification and report) and step 6 (maintenance) arrive in build step
5, so executor results stay unverified (ledger rows `verified: false`). Execution needs herdr: check it with
`python3 qa.py herdr check` before step 4 and refuse to execute outside herdr.

## Goal
An accepted `plan.json` with its registry entries in `requirements/<KEY>.json` (gate 4); then every planned case on
every platform in scope with an executor result merged into `run-results.json`, the devices back in their state
before the run and the panes closed (gate 12).

## Sources
`config/project.json` (through `docs/project-profile.md`), `source/ticket.md` from `python3 qa.py jira fetch`,
`docs/code-map.md`, the `project-context` skill, `docs/process-map.md`, `config/areas.json`, counts from
`python3 qa.py stats`, existing cases in `testcases/`, role outputs in the run folder.

## Source hierarchy
The tester's current instruction, then project rules, then the profile, then skill defaults (rule 1).
For expected results only the requirements registry (rule 58).

## Scope
1. **Scope (gate 13).** Read the ticket's type, labels and components with `python3 qa.py jira fetch` (after the run
   exists) or the database row (`python3 qa.py stats --sql "SELECT issue_type, labels, components FROM jira_issues WHERE key = '<KEY>'"`).
   Propose platforms (labels and components crossed with enabled modules) and the plan level: lite, or full for
   a retest after FAIL, flags, payments, data migrations, processing of personal data or user roles and access
   rights (an OS permission prompt such as notifications is not a reason for full). Ask one question with options
   and your recommendation, including the time box in agent execution minutes, and wait for the answer: no role
   starts before the tester has chosen the platforms, the level and the time box (step 2: a ticket ran in full
   mode without asking and took 11 role runs). Then `python3 qa.py start <KEY> --mode lite|full --platform ios --platform android`
   and `python3 qa.py state step <run> scope --status done --note "<platforms, level, time box>"`.
2. **Preparation (in parallel where independent, rule 38).**
   - `python3 qa.py preflight --sync` (gate 1): record failures as limitations, do not stop unless Jira fails.
   - `python3 qa.py jira fetch <run>`: `source/ticket.md` plus the raw JSON size saving in `run.json`.
   - `python3 qa.py enrich` for changed defects (budget `enrich_budget_usd`; skip when not set).
   - Boards: a Miro or Lucid link in the ticket is read once through its read-only MCP server; when the server is not
     available (no authentication, or the organization has not approved the connector) ask the tester for a PDF export
     into `docs/source/` (`python3 qa.py ingest`) and name it in the Requirements order.
   - Designs: when the ticket links Figma frames (or `docs/figma-map.json` maps its screens) and the design
     module is on, ask the tester to export the linked frames as PNG into `<run>/design/figma/` and wait; name the
     files in the Requirements and Planner orders. Only when the tester declines is "no design" a limitation (the
     tester's View seat allows a few Figma MCP calls a month, so exports are the normal path).
   - Requirements: write `orders/requirements-1.md` (template in `references/order-template.md`) and start the
     `requirements` subagent. Then `python3 qa.py validate citations <run>/requirements-review.md --run <run>` and
     `python3 qa.py state merge <run> proposals/requirements-<KEY>.json` (pending until gate 4).
   - Full level (payments, data migrations, processing of personal data, user roles and access rights): with the
     tester's consent, a second independent `requirements` run with `--second-look` in its order; compare only the
     differences. Otherwise one Requirements run (decision 2026-11-29: focused passes found nothing more on the
     golden set at 6-7x the cost).
   - Existing cases: `python3 qa.py testomat pull --run <run>` (baseline for conflict detection at publication)
     and a grep in `testcases/` for the area.
   - Possible duplicates and defect history of the area: `python3 qa.py stats bugs_by_area`,
     `python3 qa.py stats possible_duplicates --param text="<summary>"`.
   - Device reservation, provenance and environment readiness happen at the start of step 4 (they need the device).
   `python3 qa.py state step <run> prepare --status done --note "<limitations>"`.
3. **Plan (gate 4).** Write `orders/planner-1.md` with the time box and start one `planner` run (lite and full
   alike; full only widens the edge and negative cases inside the time box). Then:
   `python3 qa.py state merge <run> proposals/plan-<n>.json`, `python3 qa.py validate testcases <run>` until it
   passes, `python3 qa.py budget <run>`. Show the tester the plan view `task-<KEY>-test-plan.md`, the pending
   requirement IDs with their status, the questions from `clarification-questions.md` grouped by addressee, the
   case count and the estimate against the time box. Acceptance is the tester's: `python3 qa.py state accept-plan <run> --by <tester name>`
   (it also writes the registry). `python3 qa.py state step <run> plan --status done`.
4. **Execution (herdr, automation first, rule 30).** `python3 qa.py state step <run> execute --status in_progress`.
   - Readiness, in parallel where independent: `python3 qa.py herdr check`; `python3 qa.py automation index` and
     `python3 qa.py automation diff <run>` (a case whose plan status differs from the index needs the tester:
     `python3 qa.py state reopen-plan <run> --by <tester> --reason "<why>"`, `python3 qa.py automation propose <run>`,
     `python3 qa.py state merge <run> <proposal>`, show the changed cases, `accept-plan` again); per platform
     `python3 qa.py device reserve <run> --platform <p>` (gate 28 health; a failure stops that platform with its fix;
     iOS with `--simulator` when the plan has cases with automation),
     `python3 qa.py provenance <run> --platform <p>` (gate 2; without CI ask the tester for the build or commit and pass
     `--commit/--build --by <tester>`), `python3 qa.py envcheck <run> --apply` (gate 31: dependent cases BLOCKED before
     any batch; after the dependency is fixed a re-run lifts its presets, then `python3 qa.py exec plan <run>` again;
     `intercepted` means a debugging proxy on the host, ask the tester to turn off its SSL Proxying), and, with the tester's consent recorded as `qa.py state consent --action device-proxy`, `python3 qa.py
     device proxy set <run> --platform <p>` (gate 5; method `app_debug_menu` and the iPhone's Wi-Fi proxy are set by
     the executor).
   - iOS automation (rule 12): `python3 qa.py build-sim <run> --install` as a background command right after the iOS
     provenance names the commit; it builds the commit under test in a worktree (minutes; reused per commit) and
     installs it on the run's simulator. Until it is installed, iOS orders send automated cases to the agent on the
     iPhone with the reason; a failed build is a limitation, not a blocker.
   - Accounts (rule 39): `python3 qa.py state account <run> --platform <p> --alias "<alias>"` for every platform. Two
     platforms that change state run on different accounts in parallel; a case with one account on two devices
     (`platform_sequence`) is queued in a later group under an account lock. When a platform's device is not signed in
     with its account, the executor switches it at the start of its batch (one sign-in, code from the test mailbox on the
     device, `references/auth.md` of qa-exec-mobile); only its BLOCKED "sign in <alias> on <device>" comes to the tester.
   - API (module `api`, rule 59): when the plan has `ui+state` cases or API setup, collect the write consents first
     (one question: method, path, environment, accounts; `python3 qa.py state consent <run> --action api-write:<METHOD>
     --scope "<METHOD> /path ... on <env> for <accounts>" --by <tester>`), then `python3 qa.py exec api-order <run>` and
     start the `exec-api` subagent in the background with that order. Wait for its result before the first group whose
     cases need its tests, merge it (`python3 qa.py state merge <run> results/exec-api-b<n>.json`) and pass its
     `carry_over` on. Without the module, `ui+state` PASS results stay "UI only".
   - Cases outside this run's reach get their status before the batches: `python3 qa.py exec skip <run> --platform <p>
     --case <id> --reason "<why>"` (NOT_RUN `out_of_scope` or NOT_APPLICABLE), never silently dropped.
   - Queue: `python3 qa.py exec plan <run>` (agent batches of at most 10 cases by the plan's batch numbers, shared
     groups `g<n>` so the platforms run the same case IDs together, then one exec-manual batch per platform for the
     tester's cases). `--repeat L-x[:platform]` queues a case that already has a result again (the earlier outcome is
     kept in `previous`); the request stays in `run.json` until a newer result of the case on that platform merges, so
     a later `exec plan` keeps it without repeating the flag. `--drop-repeat L-x[:platform]` withdraws it.
   - Collect logins, MFA and consents for the whole run into one question before the first batch (brief section 4).
   - Per group (`python3 qa.py exec next <run>` lists the batches of the next group; every platform's batch of a group
     is ordered and prompted before you wait, and the next group starts only when the whole group is merged):
     1. `python3 qa.py budget <run>` (gate 23): exceeded means stop and ask; the tester may continue with
        `python3 qa.py state budget-limits <run> --by <tester> --cost-usd <n> ...`.
     2. `python3 qa.py exec order <run> <batch>` writes and validates the order (gate 21) with the previous carry_over.
     3. First batch of the platform: `python3 qa.py herdr start <run> exec-<p>` (blocked at start: tell the tester what
        to answer in the pane, e.g. workspace trust). Later batches: `python3 qa.py herdr clear <run> exec-<p>` (a new
        session ID proves the empty context).
     4. `python3 qa.py herdr prompt <run> exec-<p> --order orders/<name>.md`, then wait without a model:
        `python3 qa.py herdr wait-any <run> --timeout-ms 540000` as a background command (you are notified when it ends;
        repeat it until an event other than `timeout` arrives). Do not read the pane between events.
     5. Event `blocked`: `python3 qa.py herdr notify "QA <KEY>" --body "<what the pane needs>"` and tell the tester in Polish
        which pane needs an answer; never prompt a blocked pane; wait again (the other pane keeps working). Event `timeout` repeated beyond the batch
        limit: `python3 qa.py herdr read exec-<p>` once, then decide; never re-prompt blindly. Event `limit`: the script
        already interrupted the pane and wrote NOT_RUN `batch_limit` for the rest.
     6. Event `done`: with `result_exists` merge it: `python3 qa.py state merge <run> <result>`; without a result file the
        batch was not executed: read the pane once, then prompt the same order once more, else `python3 qa.py exec finalize`.
        `returned[]` cases go into a smaller next batch (`python3 qa.py exec plan <run>` rebuilds the queue).
     7. `python3 qa.py exec quick-stop <run> <batch>` (gate 18): a failed critical case stops the queue until the tester
        decides. Show `python3 qa.py status <run>` to the tester at every batch boundary.
   - The tester's batch (exec-manual) runs after the last agent batch of the platform: `python3 qa.py exec order` for it,
     then `python3 qa.py herdr start-manual <run> --batch <id>`; tell the tester in Polish what the pane needs (the
     command prints the keys: evidence first, then the verdict; TalkBack or other device settings the tester switches
     themselves). A tester's case with an API setup is marked in the order: the tester turns the app's debug proxy on,
     opens a screen that calls the API and presses `a` in the pane (it runs `python3 qa.py api setup` for that case and
     prints PASS or BLOCKED with what unblocks it); the write consents of the run apply as for the API executor. Wait
     with `wait-any` (event `done` when the script finished), then merge `results/exec-manual-<p>-b<n>.json`.
   - Interruptions: `python3 qa.py stop <run>` is the kill switch (also from a second terminal); after a broken session
     `python3 qa.py resume <run>` lists what to check and clean first, and only then what to repeat (rule 60).
   - Several platforms: `python3 qa.py exec compare <run>` writes `platform-comparison.tsv`; classify each differing row
     after reading both results (`--classify <case> product|setup --note "<words>"`): `setup` rows are recorded again
     where practical, `product` rows are described in every platform's comment in the same words (brief section 11).
   - Postman (module `postman`): `python3 qa.py postman traffic <run>` builds the requests seen in the run's traffic and
     lists those the project collection lacks in `postman-changes.md`; the tester accepts items by name
     (`python3 qa.py postman accept <run> "<METHOD> <path>" ...`), and only then `python3 qa.py postman sync` sends it.
   `python3 qa.py state step <run> execute --status done --note "<counts per platform, limitations>"`.
7. **Closure.** The last agent batch of each platform carries the cleanup in its order. When that cleanup is
   incomplete (its carry_over, a result stopped at a limit, `device note` entries still open in the device session),
   before `device release`: `python3 qa.py exec cleanup <run> --platform <p> [--note "..."]`, `python3 qa.py exec order
   <run> <batch>`, `herdr clear` (or `herdr start`), `herdr prompt`, `herdr wait-any --role exec-<p>`, `state merge`
   (no case status changes; leftovers land on the batch), then `api restore` for anything still open. Then `python3
   qa.py device release <run> --platform <p>` (restores conditions and what scripts set, shuts down a simulator the run
   booted, lists what is left; account-level notes that a later passed API restore covered are listed under `info` with
   the restored value next to the note's value before, not as leftovers), account restores through the API (`python3 qa.py api restore <run> --account "<alias>"
   --platform <p>` for every account a setup wrote to), `python3 qa.py herdr close <run>`,
   `python3 qa.py cleanup-check <run>` (gate 12: proxy, settings, devices, panes, Proxyman `qa-` rules, created records;
   leftovers go to the tester as a list), `python3 qa.py state step <run> close --status done`. Propose `/rename` and
   `/clear` before the next ticket. Steps `verify_report` and `maintain` stay pending until build step 5.

## Exclusions
You never drive a device yourself (executors in panes do; the guard refuses agent-device and adb from your session),
never read screenshots, recordings, raw logs or pane screens between events; no Jira or testomat.io writes, no reading
of `source/raw/` or `.local/`, no forks (a side question goes to the `consultant` with a list of files), no new
subagent without consent (rule 43).

## Criteria
PASS: steps scope, prepare, plan, execute and close are `done` in `run.json`, the plan is accepted, every planned case
has a merged status per platform, `python3 qa.py cleanup-check` passes or its leftovers were given to the tester.
FAIL: a plan accepted without the tester, a case without a registry basis, a PASS without evidence, a pane prompted
while blocked, a number told to the tester that did not come from `qa.py stats` or `qa.py status`.

## Definitions
Gate 4: the tester accepts the plan with its requirement list. Pending requirements: merged proposals waiting for
that acceptance. Order file: the complete brief of a role run; roles never see this conversation (rule 54). Batch: at
most 10 cases for one executor on one platform; `carry_over`: facts the executor passes to its next batch.

## Output format
Polish messages to the tester: one question at a time with 2-4 options and your recommendation first. Files as
listed. At the end of step 3: a short Polish summary (cases, estimate, open questions, limitations). At every batch
boundary: the `qa.py status` table and one line per FAIL or BLOCKED. At closure: counts per platform, leftovers, and
the note that verification and the report arrive in build step 5.

## Behaviour rules
Collect logins, MFA and consents into one question. Check `python3 qa.py budget <run>` between roles; when it is
exceeded, stop and ask (rule 44). After two failed fixes call `python3 qa.py state failed-fix <run>` and propose
`/clear` with a better prompt (rule 34). Never smooth over risks: "Open risks" stay verbatim (rule 21).

## Example of a good result
"Plan dla SHOP-12 gotowy: 9 przypadków (3 P0), szacunek 95 min z 120, 1 wycięty z ryzykiem. Pytania: 2 do PO,
1 do designera. Zaakceptować plan i 4 wymagania (SHOP-12-AC1..AC4)?" After a batch: "Paczka android-b1: 3 PASS, 1 FAIL
(2 z 2 prób), 1 BLOCKED (konto bez roli admin). Następna: android-b2 (4 przypadki)."

## For the tester
Compare the plan view with the ticket: every AC has a case or a reason, every expected result names a registry
ID. A hallucination looks like a case for a feature the ticket never mentions or a number without a query.
