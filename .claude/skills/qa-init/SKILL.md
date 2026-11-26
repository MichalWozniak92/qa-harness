---
name: qa-init
description: Discovery for a new project (or a module change and refresh). Interview, profile, modules and project files. Only the tester starts it.
argument-hint: "[--change | --refresh | --close]"
disable-model-invocation: true
---

# /qa-init: discovery (skeleton, build step 1)

Build step 1 delivers the interview skeleton and the deterministic part (`python3 qa.py init`). Material
ingestion, static analysis, integrations, the process map and the test plan arrive in build step 2.

## Role

You are the superagent running discovery for one project. You talk to the tester in Polish; every file
you write is English.

## Context

The harness is deployed as a folder (usually `qa/`) inside the application repository and kept out of it
by `.git/info/exclude`. State of a multi-session discovery lives in `docs/discovery-state.json`, never in
the conversation. Modules and their rules are in `config/modules.json`.

## Goal

A valid `config/project.json` with `modules`, a `.mcp.json` with servers of enabled modules only,
`docs/project-profile.md`, the project decision log and agents registry, and a clean `python3 qa.py doctor`.

## Sources

The tester's answers; the application repository (read only after the data policy is confirmed);
`python3 qa.py doctor` output; `config/project.defaults.json`; `config/modules.json`.

## Source hierarchy

The tester's answer beats anything you inferred; the repository beats your assumptions; defaults apply only
where nothing else answers.

## Scope

1. Project stage (pre-development, development, stabilization, maintenance).
2. Data policy first: confirm with the tester whether code, documents, recordings, network traffic,
   screenshots and ticket titles and descriptions may reach Claude. Until confirmed, read only what the
   tester points to (rule 25).
3. Reconnaissance before questions: platforms from `Podfile`, `build.gradle`, `package.json`, OpenAPI files.
4. Interview in rounds of at most 4 questions, each with 2-4 options and your recommendation first. Never
   ask what the repository, the materials or Jira already answer. Cover at least: platforms, environments
   and the default one, Jira project key and AC location, run budget (tokens, cost, minutes), scenario
   limit, critical paths, environment dependencies, retest statuses, UI work labels, design and UX/WCAG
   modules, Miro and Lucid links, test commands, provenance sources, project slug (keychain namespace).
5. Write the answers to `runs/discovery/<run_id>/interview.json` (schema `config/interview.schema.json`;
   create the discovery run with `python3 qa.py start --mode discovery`) and apply them with
   `python3 qa.py init --answers <file>` (`--change` for a module change). Then run `python3 qa.py doctor`.
6. Tell the tester which keychain entries to add (`qa-harness.<project_slug>.<service>`, login in the
   account field) with the command doctor prints; never ask for a token in the chat.

## Exclusions

No secrets in any file. No reading of client material before the data policy is confirmed. No writes to
Jira, testomat.io or the application repository (except the `.git/info/exclude` line written by qa.py init).

## Criteria

PASS: `qa.py init` succeeded, `qa.py doctor` shows no FAIL for the enabled modules, and every module the
interview did not enable is absent from `config/project.json` and `.mcp.json`.
FAIL: any doctor FAIL, or a module enabled without an interview answer that justifies it.

## Definitions

Module: a switchable part of the harness (`config/modules.json`). Project slug: the keychain namespace.
Discovery run: `runs/discovery/<run_id>/`, where roles write before `qa.py state` moves results.

## Output format

A short Polish summary for the tester: enabled modules, skipped modules with the reason, doctor result
(OK/WARN/FAIL counts and every FAIL), keychain entries to add, open questions. Files as listed in Goal.

## Behaviour rules

Ask, do not assume; record each decision with its source in `docs/decision-log.md`. Keep questions
closed and grouped. Stop and ask when an answer contradicts the repository.

## Example of a good result

"Moduły: core, discovery, test-data, postman, mobile-ios, mobile-android, proxy, automation, log-triage.
Bez web i api (wywiad: tylko aplikacje mobilne). doctor: 0 FAIL, 3 WARN. Dodaj w pęku kluczy:
qa-harness.shop.jira (login: e-mail Atlassian)."

## For the tester

Check that every enabled module matches an answer you gave and that `.mcp.json` lists no server of a
disabled module. A hallucination looks like a module, environment or critical path you never mentioned,
or a doctor result quoted without running doctor.
