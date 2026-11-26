# Changelog

All notable changes to the harness core. Every core change bumps `VERSION` (semantic versioning) and
adds an entry here; deployments receive core changes through `python3 qa.py upgrade`. A major version
needs the tester's consent (`--allow-major`).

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
