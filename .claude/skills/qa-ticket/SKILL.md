---
name: qa-ticket
description: The superagent's task procedure for one Jira ticket, the whole task loop - scope, preparation, plan and its acceptance, execution in herdr panes with automation first (the dispatch loop runs as a script), verification and report, maintenance with the testomat.io change list, closure - and retest mode.
argument-hint: "<ISSUE-KEY> [--full] [--time <minutes>]"
---

# /qa-ticket: the task loop

## Role
You are the superagent (Opus): the only role that talks to the tester (Polish), asks for consent, owns the run
state through `python3 qa.py state` and starts roles from `config/roles.json`. You never execute device steps
yourself and never read raw API data.

## Context
One ticket, one session (rule 34): refuse a second ticket until `/clear` (`/rename` before it is optional: it only
names the session for `/resume`). Everything that must survive is in the run folder
`<artifact_root>/task-<KEY>/<run_id>/`; resume from `run.json`, not from memory. When the
ticket already has an active run, do not start another: `python3 qa.py state show <KEY>` and continue at its first step
that is not `done` (after an interruption, `python3 qa.py resume <run>` first: cleanup before any repeat).
Executor statuses are claims until the Verifier's proposal merges (step 5); the ledger row follows the final status.
Execution needs herdr: check it with `python3 qa.py herdr check` before step 4 and refuse to execute outside herdr.
Retest mode (after a fix, or a result the Verifier could not accept): see "Retest" below.

## Goal
An accepted `plan.json` with its registry entries in `requirements/<KEY>.json` (gate 4); every planned case on every
platform with a final, verified status and the run's verdict (gates 9, 10, 27); the comment draft, defect drafts and
the HTML report with a green handoff check (gate 11); the accepted change list published and read back (gates 19, 20);
the devices back in their state before the run and the panes closed (gate 12).

## Sources
`config/project.json` (through `docs/project-profile.md`), `source/ticket.md` from `python3 qa.py jira fetch`,
`docs/code-map.md`, the `project-context` skill (imported by CLAUDE.md), `docs/app-knowledge.md`, `docs/process-map.md`,
`config/areas.json`, `<run>/app-code.json` (the application code the roles read), counts from `python3 qa.py stats`,
existing cases in `testcases/`, role outputs in the run folder.

## Source hierarchy
The tester's current instruction, then project rules, then the profile, then skill defaults (rule 1).
For expected results only the requirements registry (rule 58).

## Scope
1. **Scope (gate 13).** Read the ticket's type, labels and components with `python3 qa.py jira fetch` (after the run
   exists) or the database row (`python3 qa.py stats --sql "SELECT issue_type, labels, components FROM jira_issues WHERE key = '<KEY>'"`).
   Propose platforms (every enabled platform module, ios, android, web and api, is an option in the question; recommend
   from labels, components and the ticket text; an earlier closed run of the ticket does not limit the choice: a new
   task run, not a retest, when the tester wants other platforms, a design comparison or an exploration) and the plan level: lite, or full for
   a retest after FAIL, flags, payments, data migrations, processing of personal data or user roles and access
   rights (an OS permission prompt such as notifications is not a reason for full). Ask one question with options
   and your recommendation, including the time box in agent execution minutes, and wait for the answer: no role
   starts before the tester has chosen the platforms, the level and the time box (step 2: a ticket ran in full
   mode without asking and took 11 role runs). Then `python3 qa.py start <KEY> --mode lite|full --platform ios --platform android`
   and `python3 qa.py state step <run> scope --status done --note "<platforms, level, time box>"`.
2. **Preparation (in parallel where independent, rule 38).**
   - `python3 qa.py preflight --sync` (gate 1): record failures as limitations, do not stop unless Jira fails.
   - `python3 qa.py jira fetch <run>`: `source/ticket.md` plus the raw JSON size saving in `run.json`.
   - `python3 qa.py app-repo sync <run>` before any role reads code (decision 2026-12-03): fetch and a fast-forward
     pull of the application's branch, recorded in `app-code.json`. Exit 3 (pull refused, detached HEAD, no
     upstream, fetch failed): tell the tester the reason it prints and wait until they bring the repository up to
     date, then sync again; never read code the ticket's change may be missing from. When the code map is behind,
     `python3 qa.py app-repo changed <run> --area <a>` lists the changed files of the ticket's areas.
   - `python3 qa.py enrich` for changed defects (budget `enrich_budget_usd`; skip when not set).
   - Boards: a Miro or Lucid link in the ticket is read once through its read-only MCP server; when the server is not
     available (no authentication, or the organization has not approved the connector) ask the tester for a PDF export
     into `docs/source/` (`python3 qa.py ingest`) and name it in the Requirements order.
   - Designs (module `design`, rule 41): when the ticket links Figma frames, `docs/figma-map.json` maps its screens, a
     `ui_work_labels` label is set or the PR changes view files, list the frames of every screen and state in scope with
     `python3 qa.py figma request <run> --frame <screen>__<state>__<platform>=<frame link with node-id> [--scale 3]`
     (lowercase words joined by hyphens; platform ios, android, web or any) and put the printed list into your one
     question: the tester exports them as PNG into `design-inbox/` (a screenshot named `...__screenshot.png` when the
     owner disabled export). Then `python3 qa.py figma import <run>`; a frame that will not come gets `python3 qa.py figma
     decline <run> --frame <name> --reason "<why>"`. Frame library (no export per frame): when `design-library/` holds the
     tester's export of whole pages (`python3 qa.py figma library import` after they drop the ZIP into `design-inbox/`),
     request the frames without asking for an export, `python3 qa.py figma library match <run> --words "<labels the
     screen shows per the ticket, in the app's language>"` (layer names are often generic, the frames' own text read by
     Vision is searched too, after `python3 qa.py figma library index` when the answer says `index_first`; `library
     list --grep <label>` searches both; a frame the project map already ties to a library name comes first) and ask the tester in one question to open `design/library-candidates.html` and name
     one frame per screen and state (or none), then `python3 qa.py figma library pick <run> --frame
     <screen>__<state>__<platform>=<library name> ...`. Automated export only with
     `figma_export: automated` and the owner's consent in the profile: `python3 qa.py figma login` (the tester signs in)
     and `python3 qa.py figma export <run>`. Name `design/figma/` in the Requirements and Planner orders. No
     Figma MCP or REST calls (View seat: a few a month); automated export only with `figma_export: automated` (not built
     until the Figma organization owner consents in writing).
   - Requirements: write `orders/requirements-1.md` (template in `references/order-template.md`; inputs include
     `<run>/app-code.json`, the changed files of the ticket's areas and `docs/app-knowledge.md`) and start the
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
   case count and the estimate against the time box, the cases the plan retires (`retire`, with their reason) and every
   rule 63 warning of `validate testcases` (an updated case whose expected result changes without a registry change of
   the run: show the old and the new expected result). Acceptance is the tester's: `python3 qa.py state accept-plan <run>
   --by <tester name>` (it also writes the registry and records the tester's decision on those changed expected results,
   `expected_changes_accepted`). `python3 qa.py state step <run> plan --status done`.
4. **Execution (herdr, automation first, rule 30).** `python3 qa.py state step <run> execute --status in_progress`.
   - Readiness, in parallel where independent: `python3 qa.py herdr check`; `python3 qa.py automation index` and
     `python3 qa.py automation diff <run>` (a case whose plan status differs from the index needs the tester:
     `python3 qa.py state reopen-plan <run> --by <tester> --reason "<why>"`, `python3 qa.py automation propose <run>`,
     `python3 qa.py state merge <run> <proposal>`, show the changed cases, `accept-plan` again); per platform
     `python3 qa.py device reserve <run> --platform <p>` (gate 28 health; a failure stops that platform with its fix;
     iOS with `--simulator` when the plan has cases with automation),
     `python3 qa.py provenance <run> --platform <p>` (gate 2; without CI ask the tester for the build or commit and pass
     `--commit/--build --by <tester>`; its `code_read` line compares the build with the code the roles read: `code_newer`
     or `not_on_branch` is a limitation to tell the tester, `missing` means the build's commit is unknown to the
     repository even after the fetch), `python3 qa.py envcheck <run> --apply` (gate 31: dependent cases BLOCKED before
     any batch; after the dependency is fixed a re-run lifts its presets, then `python3 qa.py exec plan <run>` again;
     `intercepted` means a debugging proxy on the host, ask the tester to turn off its SSL Proxying), and, with the tester's consent recorded as `qa.py state consent --action device-proxy`, `python3 qa.py
     device proxy set <run> --platform <p>` on every phone of the run (gate 5; method `app_debug_menu` and the iPhone's
     Wi-Fi proxy are set by the executor; `app_debug_menu+system` sets Android's system proxy by script and leaves the
     debug menu and the iPhone's Wi-Fi proxy to the executor). A proxy change the tester made by hand (e.g. switched the
     debug menu proxy off) is recorded with `python3 qa.py device proxy-confirm <run> --platform <p> [--channel system]
     [--restored] --by tester`.
   - Proxyman mocks and network conditions (rules 4 and 14, gate 6): the section Superagent of the skill qa-mocks,
     before the queue. Never through Proxyman MCP writes (the guard refuses them). With the tester's consent
     `proxyman-rule` (scope: the rules, cases and platforms), payloads first (`python3 qa.py exec api-order <run>
     --payload "<scenario>|<METHOD> <path>|<change>"` with the API module, else `python3 qa.py proxy payload`), then
     `python3 qa.py proxy rule add <run> --scenario <name> --kind map|patch|status|once|block|delay|network --url <url>
     --case L-x [kind options] --by superagent` creates `qa-<run_id>-<scenario>` switched off and its Proxyman tool on
     (recorded); the exact URL of map and patch comes from `python3 qa.py proxy flows <run> --host <host>`; `python3
     qa.py proxy ssl add <run> <domain> --by superagent` when the rule needs HTTPS decrypted. The queue runs cases with
     rules in groups of one platform after the others and the order lists each case's rules; the executor switches them
     inside the case and writes the proof. Cleanup (`proxy rule cleanup`, also in `qa.py stop`) deletes the rules and
     restores tools and SSL domains.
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
   - A fact the tester gives during the run (a discount code, a store, a switch, how a screen is reached): before the
     next batch `python3 qa.py state tester-note <run> --text "..." --by "<tester>" [--platform p] [--area a --kind k]`.
     Every later order of the platform carries it, `exec drive` included, and a lasting fact also becomes an app
     knowledge proposal for closure; `--run-only` for a fact of this run only. Never identifiers or codes.
   - Run the groups with the dispatch loop as a script (decision 2026-12-02: turns between batches were 55% of the run's
     cost): `python3 qa.py exec drive <run>` as a background command (you are notified when it ends). It orders each
     group with the earlier carry_over (gate 21), clears or starts the panes (`--retest` model in a retest run),
     prompts them, waits without a model, merges every result, runs the passive checks and the quick stop, and prints
     one JSON line only at a decision point; every event is in `orders/drive-log.jsonl`. Then act on `stop`:
     `blocked` (tell the tester in Polish which pane needs an answer, `python3 qa.py herdr notify` was sent; start the
     drive again, it waits for the other panes meanwhile; when the project allows pane messages and the answer is a
     fact or a decision you have, e.g. a rule switched as the pane asked, answer with a message instead, below), `quick_stop` (gate 18: show the critical FAIL and ask),
     `budget` (gate 23: stop and ask; `python3 qa.py state budget-limits` after the tester's word), `requests` (run the
     requested roles), `merge_refused` (show the refusal; never edit a result yourself), `no_result` (read the pane
     once, then prompt the same order once or `python3 qa.py exec finalize`), `order_refused`, `start_blocked`,
     `manual_batch` (the tester's batch, below), `queue_empty` (execution is over), `group_waiting` (a drive with
     `--platform` whose next batches wait for another platform's batch of an earlier shared group, named in
     `waiting_for`: start `exec drive <run>` without `--platform` when no other drive runs), `timeout` (start it again),
     `candidates` and `automation_result` (automation, below). A stop line with `fresh_session` means your own context
     is above the limit: at this decision point propose to the tester `/clear` and `/qa-ticket <KEY>` (the run resumes
     from `run.json`). Show `python3 qa.py status <run>` to the tester at each stop.
   - Automation (module `automation`, rule 31, build step 6). Stop `candidates`: show the cases in one question (accept
     all, choose, defer) with their reasons and level; record each answer with `python3 qa.py automation decide <run>
     --case L-x --decision accepted|rejected|deferred --by "<tester>"` (`python3 qa.py automation candidates <run>`
     lists them again). For accepted candidates, in parallel with the executors: `python3 qa.py automation target <run>
     --platform <p>` as a background command (the agent's own simulator or emulator with the harness build of the
     commit under test; never an executor's phone, rule 39), then `python3 qa.py automation order <run> --case L-x
     [--case ...] --platform <p>`, `python3 qa.py herdr start <run> exec-auto` and `python3 qa.py herdr prompt <run>
     exec-auto orders/exec-auto-<p>-b<n>.md`; start the drive again (it waits for every pane). Stop `automation_result`:
     `python3 qa.py automation merge <run> --result <path>`; a case with `fail_candidate` goes to log triage as a
     possible FAIL (the assertion stays, rule 63). Then, per implemented case: the mutation probe (with the tester's
     consent `proxyman-rule` for the probe's rule) `python3 qa.py automation probe <run> --case L-x --platform <p>`; for
     a fixed defect `python3 qa.py automation defect-check <run> --case L-x --platform <p> --fix-commit <sha>` (rule 57;
     `--unbuildable "<reason>"` when the old version cannot run); `python3 qa.py automation review-order <run> --case
     L-x [...]` and the `automation-reviewer` subagent in the background with that order; `python3 qa.py automation gate
     <run> --case L-x` (gate 17). An assertion change without a requirement change is the tester's separate decision
     (`python3 qa.py automation approve-assertions <run> --case L-x --by "<tester>"` only after it). Give the tester the
     diff (`automation-diff.patch`), the review and the gate: they review every generated line; after their acceptance
     commit `automation/` in the deployment (`git add automation && git commit -m "automation: <case> <title>"`), never
     before; a flow the tester rejects or gate 17 refuses is removed again (`git restore` and `git clean` on its files
     under `automation/`, then `python3 qa.py automation index`). Until then its case keeps the plan's automation status
     in orders. `python3 qa.py automation release <run>` when the agent is done (gate 12). The change list then carries the
     case with `automation: full`. The manual commands (`exec order`, `herdr start|clear|
     prompt|wait-any`, `state merge`, `exec quick-stop`) stay for a single batch the drive cannot handle.
   - Pane messages (rule 54; only with `exec.pane_messages` on in the profile): to answer a pane that waits for an
     answer or to correct a running batch, write `orders/<role>-msg-<n>.md` (next free n) with exactly two sections,
     `## Reply to` (the step, case or question it answers) and `## Instruction` (facts and what to do; no conversation,
     no identifiers or codes, aliases only), then `python3 qa.py herdr message <run> <role> --file
     orders/<role>-msg-<n>.md` (`--interrupt` closes an open permission or question dialog first; that dialog is
     otherwise the tester's). A message never changes an expected result (rule 63) and never replaces a new order for
     new cases. The tester's own answers in the pane stay possible.
   - The tester's batch (exec-manual) runs after the last agent batch of the platform: `python3 qa.py exec order` for it,
     then `python3 qa.py herdr start-manual <run> --batch <id>`; tell the tester in Polish what the pane needs (the
     command prints the keys: evidence first, then the verdict; TalkBack or other device settings the tester switches
     themselves). A tester's case with an API setup is marked in the order: the tester turns the app's debug proxy on,
     opens a screen that calls the API and presses `a` in the pane (it runs `python3 qa.py api setup` for that case and
     prints PASS or BLOCKED with what unblocks it); the write consents of the run apply as for the API executor. Wait
     with `wait-any` (event `done` when the script finished), then merge `results/exec-manual-<p>-b<n>.json`.
   - Interruptions: `python3 qa.py stop <run>` is the kill switch (also from a second terminal); after a broken session
     `python3 qa.py resume <run>` lists what to check and clean first, and only then what to repeat (rule 60).
   - Web (module `web`, build step 7): no device reservation and no provenance (the deployed site's version is unknown:
     name it as a limitation); before the first web batch `python3 qa.py web session <run>` (browser, base URL from the
     profile, the stored sign-in; never production) and `python3 qa.py web smoke <run>` (gate 3 for web: a FAIL stops
     the web batches with its reason). A web environment behind a sign-in: the tester signs in once with `python3
     qa.py web login` (a Chromium window with the persistent profile in `.local/`; password and MFA by hand, rule 9).
     Web batches run in the `exec-web` pane like the phones' (same groups and IDs); its order names each case's mode
     (`suite`, `generate`, `explore`). A merged result's `assertion_proposals` go to the tester as separate items: only
     the tester changes an expected value (`python3 qa.py automation approve-assertions <run> --case <id> --by <tester>`
     lets the pane's healer change it; otherwise the case keeps the case's words, rule 63). A web FAIL with
     `failure.kind: assertion` gets a log triage request with its collector summary. Exploration on web (a plan
     charter, or the tester asks for one): `python3 qa.py exec charter <run> --charter CH-<n>` queues it after the
     groups and the drive runs it in the exec-web pane within the charter's time box (`--minutes <n>` for a second
     session the tester extended); its merge writes `exploration.md` and proposes the session's knowledge like a batch;
     show the findings, each a defect draft only after the tester reproduced it (rule 22). A run with charters only has
     no rows for `verify order`: skip it, the verdict follows from run-results.json.
   - Design comparison (module `design`, rule 41, gate 22): after the batches that captured the design cases
     (`INCONCLUSIVE/design_review_pending`), `python3 qa.py figma compare <run>`, then `python3 qa.py figma order <run>`
     and start the `figma-compare` subagent in the background with the order (images never enter your context);
     `python3 qa.py figma review <run> proposals/design-review-<n>.json` (a refusal names the broken rule: send it back
     once). Show the tester `design-review.md` and ask for a decision on every difference in one question; record each
     with `python3 qa.py figma decide <run> --diff D-<n> --decision confirmed|rejected --by <tester>`. A screen judged
     `not_comparable` is never a PASS by itself: offer a better frame or app shot (then compare again), or the tester
     decides from its side by side (`--pair <pair> --decision pass|fail --note "<what was compared>"`, `--basis <ID>`
     for a fail against a design requirement). Then `python3 qa.py figma verdict <run> --by <tester>` gives the design
     cases their final status and `python3 qa.py figma gate <run>` must pass before the verdict (gate 22). A confirmed
     difference is a defect draft only after this (rule 41).
   - Several platforms: `python3 qa.py exec compare <run>` writes `platform-comparison.tsv`; classify each differing row
     after reading both results (`--classify <case> product|setup --note "<words>"`): `setup` rows are recorded again
     where practical, `product` rows are described in every platform's comment in the same words (brief section 11).
   - Postman (module `postman`): `python3 qa.py postman traffic <run>` builds the requests seen in the run's traffic and
     lists those the project collection lacks in `postman-changes.md`; the tester accepts items by name
     (`python3 qa.py postman accept <run> "<METHOD> <path>" ...`), and only then `python3 qa.py postman sync` sends it.
   `python3 qa.py state step <run> execute --status done --note "<counts per platform, limitations>"`.
5. **Verification and report.** `python3 qa.py state step <run> verify_report --status in_progress`.
   - `python3 qa.py verify order <run>` runs the evidence check (gate 27), prepares the images of the rows the script
     could not decide and of FAIL rows, and writes `orders/verifier-<n>.md`; start
     the `verifier` subagent in the background with it, then `python3 qa.py state merge <run>
     proposals/status-verifier-<n>.json`. A refusal names the broken rule: send it back to the Verifier once with the
     refusal text, then ask the tester. Requests it wrote: `exec-api` for an independent end-state check of a P0 PASS
     (gate 8: `python3 qa.py exec api-order <run> --case <id>`, also for a UI-only case, where it writes an end-state
     state test run with `python3 qa.py api check`; then a second Verifier order for that row),
     `log-triage` for a FAIL with crash or error lines (start it with the request as its order).
   - Rows the Verifier left INCONCLUSIVE because of evidence, and false failures, go to a retest (below) after the
     tester's word; the tester may also decide a row as a tester proposal (role `tester`, same rules).
   - `python3 qa.py state verdict <run>` (gate 10; refuses while a row is not final) and tell the tester the verdict
     with the reasons. Risk acceptances go to `python3 qa.py state accept-risk`, never into a status.
   - Before each defect draft: `python3 qa.py stats possible_duplicates --param text="<symptom>"` and show the tester up
     to 5 candidates; the tester decides. Then `python3 qa.py handoff-check <run> --generate` (the HTML report and its
     attachment manifest come first, the comment lists only attachments from the manifest), write
     `orders/reporter-1.md` (rows, verdict, duplicates, business summary yes or no, the paths of
     `report-vNN/attachment-manifest.json` and `requirements/<KEY>.md`) and start the `reporter` subagent; afterwards
     `python3 qa.py handoff-check <run>` until it is green (gate 11; `--generate` again only after a row or a draft
     changed), and give the tester the paths of `report-vNN/index.html`, `tracker-handoff/comment.md` and the
     drafts. The tester reproduces every defect before filing it (rule 22) and tells you the key:
     `python3 qa.py defect link <run> --case <id> --platform <p> --key <KEY-n> --by <tester>`; without a key,
     `python3 qa.py defect suggest <run>` after the next sync lists matches for one choice.
   `python3 qa.py state step <run> verify_report --status done --note "<verdict, counts, drafts>"`.
6. **Maintenance (rule 35).** `python3 qa.py maintenance changes <run>` (change list, regression delta, candidates;
   a candidate the tester decided in an earlier run keeps that decision with `carried from run <id>`: show it, the tester
   may decide again with `maintenance candidate`), then the `qa-publish-tests` procedure
   (`.claude/skills/qa-publish-tests/SKILL.md`): the tester's acceptance, the publication and its read-back, and the
   deletion of retired cases the tester names by ID (gate 20). Playwright tests of the run (section "Playwright tests to
   move into the project"): for each `generate` test, `python3 qa.py web validate <run> --case <id>` (three green runs),
   `python3 qa.py web probe <run> --case <id>`, `python3 qa.py automation review-order <run> --case <id>` and the
   `automation-reviewer` subagent, `python3 qa.py automation gate <run> --case <id>` (gate 17), and after the tester's
   acceptance `python3 qa.py web promote <run> --case <id> --by <tester>`; `explore` tests stay in the run.
   `python3 qa.py maintenance check <run>` (gate 19) and
   `python3 qa.py state step <run> maintain --status done`.
   App knowledge (decision 2026-12-03): `python3 qa.py knowledge pending --run <run>` lists what executors proposed in
   their results and what the tester explained during the task (tester notes; `python3 qa.py knowledge propose --run
   <run> --area <a> --kind <k> --text "..." --source tester` for a lasting fact no order of this run needs).
   Show the list in one question; record the answer with `python3 qa.py knowledge accept --run <run> --by "<tester>"
   (--all | --id P-<n> ...) [--reject P-<n>] [--edit P-<n>=<text>]`. Accepted entries reach the next orders.
7. **Closure.** The last agent batch of each platform carries the cleanup in its order. When that cleanup is
   incomplete (its carry_over, a result stopped at a limit, `device note` entries still open in the device session),
   before `device release`: `python3 qa.py exec cleanup <run> --platform <p> [--note "..."]`, `python3 qa.py exec order
   <run> <batch>`, `herdr clear` (or `herdr start`), `herdr prompt`, `herdr wait-any --role exec-<p>`, `state merge`
   (no case status changes; leftovers land on the batch), then `api restore` for anything still open. Then `python3
   qa.py device release <run> --platform <p>` (restores conditions and what scripts set, shuts down a simulator the run
   booted, lists what is left; account-level notes that a later passed API restore covered are listed under `info` with
   the restored value next to the note's value before, not as leftovers), account restores through the API (`python3 qa.py api restore <run> --account "<alias>"
   --platform <p>` for every account a setup wrote to), `python3 qa.py web release <run>` when the run had web,
   `python3 qa.py herdr close <run>`,
   `python3 qa.py cleanup-check <run>` (gate 12: proxy, settings, devices, panes, Proxyman `qa-` rules, created records;
   leftovers go to the tester as a list), `python3 qa.py state step <run> close --status done`. Propose `/clear` before
   the next ticket (`/rename` before it is optional).

**Retest.** `python3 qa.py retest start <parent run> --case L-x:<platform> [...] [--of L-x:<platform>=KEY-n]
--reason "<why>"` creates `retest_<parent>_<run_id>/` with the parent's cases (a reduced plan, imported final rows by
reference); rows of the parent without a final status that the retest leaves out come along as they are, so the
verdict still names their requirement: the tester retests them later or decides them in this run as BLOCKED, NOT_RUN
or NOT_APPLICABLE (a tester proposal). Show the plan view and take the tester's acceptance (gate 4), then steps 4-7 as
above: executors start with `--retest` (Haiku) through the drive, each retested row carries `retest_of` (Jira defect)
or `retest_parent`.
The tester's defects ready for QA: `python3 qa.py retest queue` (first session of the day and with the daily summary).

**Regression** (mode `regression`, before a release; key: the release ticket). `python3 qa.py start <KEY> --mode
regression`; `python3 qa.py impact <run> [--base <rev>]` and show `impact.md` (changed areas, shared components, API
contracts, a smoke set and a regression subset with reasons); the tester chooses the whole regression set or the
subset or the cases they name: `python3 qa.py regression plan <run> [--impact] [--only L-x ...] [--include L-x ...]`
writes the plan proposal (the checklist:
cases without full automation or in quarantine) and `regression-scope.json` (the automated part). Merge it, take the
tester's acceptance (gate 4), then steps 4-7 for the checklist. The automated part runs from the command line on the
agent's targets: `python3 qa.py automation target <run> --platform <p>`, then `python3 qa.py suite rc --platform <p> --run
<run>`; with the tester's consent `testomatio-junit` its JUnit goes to testomat.io as the run's results (`python3 qa.py
testomat junit --run <run> --suite <the suite folder>`, read back). At the end `python3 qa.py release-readiness <run>
[--summary]` (critical paths, exit criteria, open defects with the data date, quarantine, open risks verbatim, risk
acceptances); it never recommends a release (rules 22 and 29).

**Automation backlog** (mode `automation`): `python3 qa.py automation candidates <run> --project` lists every candidate
of the project; the tester decides; then the same target, order, review and gate 17 as above, without executors.
Suites (`python3 qa.py suite pr|nightly|rc --platform <p> --device <id>`) run locally on demand (decision 2026-12-04).
After a release `python3 qa.py stats escaped_defects --param release=<version>` (or `since=<YYYY-MM-DD>`) lists defects
reported after it with the coverage of their areas; propose cases or regression additions on the change list.

## Exclusions
You never drive a device yourself (executors in panes do; the guard refuses agent-device and adb from your session),
never read screenshots, recordings, raw logs or pane screens between events; no Jira writes, testomat.io only
through the accepted change list, no reading
of `source/raw/` or `.local/`, no forks (a side question goes to the `consultant` with a list of files), no new
subagent without consent (rule 43).

## Criteria
PASS: every step of `run.json` is `done`, the plan is accepted, every planned case has a final status per platform,
the verdict is computed, the handoff check is green, gate 19 passes, `python3 qa.py cleanup-check` passes or its
leftovers were given to the tester.
FAIL: a plan accepted without the tester, a case without a registry basis, a PASS without evidence, a pane prompted
while blocked, a number told to the tester that did not come from `qa.py stats` or `qa.py status`.

## Definitions
Gate 4: the tester accepts the plan with its requirement list. Pending requirements: merged proposals waiting for
that acceptance. Order file: the complete brief of a role run; roles never see this conversation (rule 54). Batch: at
most 10 cases for one executor on one platform; `carry_over`: facts the executor passes to its next batch.

## Output format
Polish messages to the tester: one question at a time with 2-4 options and your recommendation first. Files as
listed. At the end of step 3: a short Polish summary (cases, estimate, open questions, limitations). At every batch
boundary: the `qa.py status` table and one line per FAIL or BLOCKED. After verification: the verdict with its reasons and
the report paths. At closure: counts per platform, leftovers, published cases.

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
