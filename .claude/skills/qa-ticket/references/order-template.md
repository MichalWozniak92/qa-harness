# Order file template

Every role run gets one order file in `<run>/orders/<role>-<n>.md`. It is complete on its own: the role has no
conversation history (rule 54). Paths are relative to the harness root unless they start with `<run>/`.

```markdown
# Order <role>-<n>

- Role: requirements | static-analysis | planner | consultant
- Run: <run folder>
- Ticket: <KEY> (or "discovery")
- Mode / pass: task | review | discovery | static; pass all | ambiguity | gaps | contradictions | edge-cases | merge
- Plan level and time box: lite | full; <minutes or none>

## Goal
<one sentence: what file(s) to produce>

## Inputs (read only these)
- <run>/source/ticket.md
- docs/code-map.md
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
