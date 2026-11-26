# Rubric: bug report

Judges one defect draft. Score each criterion from 1 to 5. Levels 2 and 4 lie between the described
levels. Judge only what the draft says; never reward length.

## reproducible_steps: Reproducible steps

- 1: No steps, or steps another person cannot repeat (missing start state, data or the triggering action).
- 3: The steps reproduce the defect for someone who knows the app; a precondition or value is implied.
- 5: Numbered steps, one action each, with the start state, account and data written out; a person new
  to the app reaches the defect.

## expected_with_source: Expected result with a source

- 1: No expected result, or an opinion without a source.
- 3: The expected result is clear, but the source is vague ("as in the ticket") or missing.
- 5: The expected result is exact and names its source: a requirement registry ID, specification
  section or design frame.

## user_impact: User impact

- 1: No impact, or only "this is a bug".
- 3: Impact is named in general terms ("users cannot pay") without who, how often or a workaround.
- 5: Says who is affected, what they cannot do, whether a workaround exists; numbers have a source or
  are marked ASSUMPTION.

## facts_vs_hypothesis: Hypothesis separated from facts

- 1: Causes are presented as facts, or observations and guesses are mixed in one sentence.
- 3: Mostly factual, but one cause or claim lacks evidence or a marker.
- 5: Observed facts cite evidence (log line, screenshot, build); every guess is labelled as a hypothesis
  or ASSUMPTION and kept apart from the facts.

```json
{"rubric": "bug-report", "criteria": [
  {"id": "reproducible_steps", "name": "Reproducible steps"},
  {"id": "expected_with_source", "name": "Expected result with a source"},
  {"id": "user_impact", "name": "User impact"},
  {"id": "facts_vs_hypothesis", "name": "Hypothesis separated from facts"}
]}
```
