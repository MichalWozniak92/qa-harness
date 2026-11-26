# Rubric: UX/UI finding

Judges one UX, UI or accessibility finding. Score each criterion from 1 to 5. Levels 2 and 4 lie between
the described levels. Judge only what the finding says; never reward length.

## heuristic_or_wcag: Heuristic or WCAG criterion

- 1: No named basis; personal taste.
- 3: A general principle is named ("consistency", "accessibility") without the specific heuristic or
  success criterion.
- 5: Names the specific heuristic (for example a Nielsen heuristic or platform guideline section) or WCAG
  success criterion with its number and level.

## evidence: Evidence

- 1: No evidence; the screen or state cannot be identified.
- 3: The screen is named, but the evidence (screenshot, measured value, accessibility tree entry) is
  missing or does not show the exact state.
- 5: Points to evidence that shows the exact state: screenshot or crop, measured value (contrast ratio,
  target size, label text) and the build and device.

## severity: Severity

- 1: No severity, or a severity that contradicts the described impact.
- 3: A severity is given without the reason or the affected users.
- 5: A severity with the reason: who is affected, what they cannot do and whether a workaround exists.

```json
{"rubric": "ux-finding", "criteria": [
  {"id": "heuristic_or_wcag", "name": "Heuristic or WCAG criterion"},
  {"id": "evidence", "name": "Evidence"},
  {"id": "severity", "name": "Severity"}
]}
```
