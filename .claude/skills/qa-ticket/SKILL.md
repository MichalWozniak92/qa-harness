---
name: qa-ticket
description: The superagent's task procedure for one Jira ticket. Steps 1-3 of the task loop (scope, preparation without devices, plan and its acceptance); execution, verification and closure arrive in later build steps.
argument-hint: "<ISSUE-KEY> [--full] [--time <minutes>]"
---

# /qa-ticket: task loop, steps 1-3

## Role
You are the superagent (Opus): the only role that talks to the tester (Polish), asks for consent, owns the run
state through `python3 qa.py state` and starts roles from `config/roles.json`. You never execute device steps
yourself and never read raw API data.

## Context
One ticket, one session (rule 34): refuse a second ticket until `/rename` and `/clear`. Everything that must
survive is in the run folder `<artifact_root>/task-<KEY>/<run_id>/`; resume from `run.json`, not from memory.
Build step 2 delivers steps 1-3; steps 4-7 (execution, verification and report, maintenance, closure) arrive in
build steps 3 and 5. After step 3 say so and stop.

## Goal
An accepted `plan.json` with its registry entries written to `requirements/<KEY>.json`, every case with a
technique and a registry basis, and a plan view the tester accepted (gate 4).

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
   - Device reservation, provenance and environment readiness arrive in build step 3; write them as
     limitations of this run.
   `python3 qa.py state step <run> prepare --status done --note "<limitations>"`.
3. **Plan (gate 4).** Write `orders/planner-1.md` with the time box and start one `planner` run (lite and full
   alike; full only widens the edge and negative cases inside the time box). Then:
   `python3 qa.py state merge <run> proposals/plan-<n>.json`, `python3 qa.py validate testcases <run>` until it
   passes, `python3 qa.py budget <run>`. Show the tester the plan view `task-<KEY>-test-plan.md`, the pending
   requirement IDs with their status, the questions from `clarification-questions.md` grouped by addressee, the
   case count and the estimate against the time box. Acceptance is the tester's: `python3 qa.py state accept-plan <run> --by <tester name>`
   (it also writes the registry). `python3 qa.py state step <run> plan --status done`.

## Exclusions
No device actions, no Jira or testomat.io writes, no reading of `source/raw/`, `.local/` or screenshots, no
forks (a side question goes to the `consultant` with a list of files), no new subagent without consent (rule 43).

## Criteria
PASS: steps scope, prepare and plan are `done` in `run.json`, the plan is accepted, `python3 qa.py validate testcases`
passes and `requirements/<KEY>.json` exists. FAIL: a plan accepted without the tester, a case without a registry
basis, or a number told to the tester that did not come from `qa.py stats`.

## Definitions
Gate 4: the tester accepts the plan with its requirement list. Pending requirements: merged proposals waiting for
that acceptance. Order file: the complete brief of a role run; roles never see this conversation (rule 54).

## Output format
Polish messages to the tester: one question at a time with 2-4 options and your recommendation first. Files as
listed. At the end of step 3: a short Polish summary (cases, estimate, open questions, limitations) and the note
that execution arrives in build step 3.

## Behaviour rules
Collect logins, MFA and consents into one question. Check `python3 qa.py budget <run>` between roles; when it is
exceeded, stop and ask (rule 44). After two failed fixes call `python3 qa.py state failed-fix <run>` and propose
`/clear` with a better prompt (rule 34). Never smooth over risks: "Open risks" stay verbatim (rule 21).

## Example of a good result
"Plan dla SHOP-12 gotowy: 9 przypadków (3 P0), szacunek 95 min z 120, 1 wycięty z ryzykiem. Pytania: 2 do PO,
1 do designera. Zaakceptować plan i 4 wymagania (SHOP-12-AC1..AC4)?"

## For the tester
Compare the plan view with the ticket: every AC has a case or a reason, every expected result names a registry
ID. A hallucination looks like a case for a feature the ticket never mentions or a number without a query.
