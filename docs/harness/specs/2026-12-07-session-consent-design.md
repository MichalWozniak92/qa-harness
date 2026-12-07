# Session-scoped consent without a run: short design

Date: 2026-12-07. Status: draft for the tester's approval. Size: a small change. Target: the harness template
(`qa-harness`), delivered through `python3 qa.py upgrade`.

## Intent and why

The tester's consent for a subagent outside the role table, or for a new agent definition (rule 43, gate 24), can
be recorded only inside an active run (`python3 qa.py state consent <run>`), and every run except discovery needs a
Jira key. Work without a ticket (harness and template work, design reviews) therefore cannot start such a subagent
even after the tester consented. On 2026-12-07 a builder check of the exploration design was refused this way.

## Goal

Record the tester's consent for one exact action in the current Claude session without a run; the guard accepts it
only in that session and only until it expires.

## Non-goals

- No standing consent: the registry route (`docs/agents-registry.md`) stays for project agents with a definition.
- Run-scoped consents (`state consent`) stay as they are.
- Publication consents (Jira, testomat.io) stay run-bound: only the actions `subagent:<type>` and
  `agent-definition:<name>` can be recorded this way.

## Anti-goals

- A consent leaking to another session, a pane or a subagent (they have their own session IDs).
- A consent the tester did not give: the trust model stays hard rule 15 (the command runs only after the tester gave
  that decision in this session, and records it as given).
- A forged entry written straight into the file instead of through the command.

## Constraints

- Core change, made in the template; the template's tests keep passing.
- The consent file is project state: it changes only through `qa.py` (rule 61), and the guards refuse direct writes
  to it.
- No personal data beyond the tester's name, as in the decision logs.

## Approaches

1. **Session-scoped project consent (chosen by the tester).** Matches "consent for the exact action in this
   session"; small change.
2. **A ticketless run kind for harness work.** Consents, budget and a trail like any run, but heavier; it shares the
   ticketless run change with exploration phase 1, so it would come later.
3. **Standing consent for built-in agents in `docs/agents-registry.md`.** Simplest, but it loosens rule 43 from one
   action to every use.

## Design

- `python3 qa.py consent add --action <subagent:X|agent-definition:X> --scope "<goal>" --by <tester> [--hours N]`
  reads the session ID from `CLAUDE_CODE_SESSION_ID` (refuses when it is missing) and appends
  `{at, action, scope, by, session, expires_at}` to a project consent file (proposal: `ledger/consents.jsonl`). The
  default expiry is 12 hours, at most 24. `python3 qa.py consent list` shows the active ones.
- `guards.consented` accepts, besides the run consents as today, a project consent with the same action, the same
  `session_id` as the hook input and an expiry in the future. Only the two action prefixes above qualify.
- The guard's refusal names both ways: `state consent <run>` inside a run, `consent add` without one.
- The guards treat the consent file as state: direct writes are refused.
- Rules and docs: rule 43 and gate 24 in `config/qa-workflow-rules.md`, hard rule 15 in `CLAUDE.md` (the decision
  commands list gains `consent add`), `README.md`, an entry in `docs/harness/decision-log.md`.
- Tests: matching and other session, expired, a disallowed action prefix, the missing environment variable, a direct
  write refused, run consents unchanged.

## Left to the builder

The file's final location, exact flags and messages, and the default expiry if 12 hours proves wrong.

## After delivery

Re-run the builder check of `2026-12-07-exploration-mode-design.md` with `consent add`.
