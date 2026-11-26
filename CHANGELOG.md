# Changelog

All notable changes to the harness core. Every core change bumps `VERSION` (semantic versioning) and
adds an entry here; deployments receive core changes through `python3 qa.py upgrade`. A major version
needs the tester's consent (`--allow-major`).

## 0.1.2 (2026-11-26, build step 2 in progress: roles, registry, validators, evals)

- Subagent definitions `requirements`, `static-analysis`, `planner`, `consultant`; skills `qa-ticket` (task steps 1-3), full `qa-init`, `qa-requirements-review`, `qa-static-analysis`, `qa-test-design`, `qa-test-data`, `qa-bug-report`, `qa-log-triage`, `qa-consult`.
- Requirements registry through `qa.py state merge|accept-plan|accept-requirements`; discovery promotion `qa.py state promote`.
- Validators: `qa.py validate citations|testcases|test-plan|bug`; gate 1 `qa.py preflight`; `qa.py capabilities`.
- `qa.py design`, `testdata`, `new-id`, `deps`, `checks`, `logs`, `ingest`, `testplan`, `testomat`, `eval`, `judge`.
- doctor warns about CLAUDE.md of the application repository; fetch and push URLs of remotes checked separately.

## 0.1.1 (2026-11-26, build step 2 in progress: Jira data and discovery scripts)

- Jira reads without a model: `jira_api.py` (gateway client, read calls only), `jira_sync.py` (`qa.py sync`), `jira_count.py` and `jira_fetch.py` (`qa.py jira count|fetch`, `source/ticket.md` with AC change history), ADF to Markdown and sanitization.
- Enrichment on Haiku through an isolated `claude -p` (`qa.py enrich`, pilot run with a budget proposal, review sample), `prompts/enrich.md`, `config/enrichment.schema.json`.
- `qa.py stats` syncs first when the data is stale; `qa.py upgrade --remote/--branch` for a local build remote.
- Discovery scripts: `docs_ingest.py`, `code_deps.py`, localization checks in `passive_checks.py`, test design scripts (`scripts/test_design/`), seeded test data (`test_data.py`), test plan rendering (`render_test_plan.py`, `templates/test_plan_generator_v7.html`, `config/test-plan.schema.json`).
- Profile fields `data_rules`, `process_map`, `user_roles`, `materials`, `figma_links`, `ci`.

## 0.1.0 (2026-11-26, build step 1: skeleton)

- Project profile: `config/project.defaults.json` (core) merged with `config/project.json` (project), validated by `config/project.schema.json`; `modules` field and all section 15 fields.
- `qa.py` commands: `doctor`, `init`, `start`, `state`, `budget`, `stats`, `db init`, `update --check`, `upgrade`, `version`.
- Run folder (0700) with `run.json` step state, `plan.json`, `run-results.json` v2, `created-records.jsonl`, `risk-acceptance.json`, `usage.json`.
- `qa.py state` as the only writer of state files, with schemas for state files, executor results, proposals and requests, and the status dictionary.
- Hooks: guard (fork, unregistered subagents, `.claude/agents/`, `source/raw/`, `.local/`, state files, keychain, Jira and testomat.io writes, Atlassian search limits, skill changes during a task, protected files, pane loop and context limits), post-write validation, fork stop at session start, status line metrics; pre-commit hook.
- Keychain namespace `qa-harness.<project_slug>.<service>` (`scripts/keychain.py`) and `scripts/secrets_exec.py` for test commands.
- SQLite schema with migrations, named queries and read-only `qa.py stats` (at most 50 rows, SELECT/WITH only).
- `usage_report.py` (tokens and list-price cost per role from transcripts, run budget), `tool_versions.py`, `assertion_guard.py`.
- Template versioning: `VERSION`, `CHANGELOG.md`, `config/core-paths.txt`, `migrations/`, `qa.py upgrade`.
- Rules file, gates file, role table, `CLAUDE.md`, `/qa-init` skeleton, README (What it is, Architecture, Requirements, Installation).
