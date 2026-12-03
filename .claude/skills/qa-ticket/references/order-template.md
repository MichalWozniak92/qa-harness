# Order file template

Every role run gets one order file in `<run>/orders/<role>-<n>.md`. It is complete on its own: the role has no
conversation history (rule 54). Paths are relative to the harness root unless they start with `<run>/`.

```markdown
# Order <role>-<n>

- Role: requirements | static-analysis | planner | consultant
- Run: <run folder>
- Ticket: <KEY> (or "discovery")
- Mode: task | review | discovery | static; second look: yes | no
- Plan level and time box: lite | full; <agent minutes, answered by the tester at scope>

## Goal
<one sentence: what file(s) to produce>

## Inputs (read only these)
- <run>/source/ticket.md
- <run>/app-code.json (the commit the code is read at; Requirements, Planner, Static analysis)
- docs/code-map.md, and the files of the ticket's areas changed since it (`python3 qa.py app-repo changed <run> --area <a>`)
- docs/app-knowledge.md (entries of the ticket's areas: `python3 qa.py knowledge list --area <a>`)
- requirements/<KEY>.json (if it exists)
- ...

## Outputs (write only these)
- <run>/requirements-review.md
- <run>/proposals/requirements-<KEY>.json

## Limits
- Budget: <USD> and <minutes>; stop and report when reached.
- Report: at most 15 lines (status, paths, limitations).

## Pass/Fail
PASS when <validator command> passes and every output exists; FAIL otherwise, with the reason in the report.
```
