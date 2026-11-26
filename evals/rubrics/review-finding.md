# Rubric: requirements review finding

Judges one finding of a requirements review, or a review table as a whole (then the weakest finding sets
the score and the quote comes from it). Score each criterion from 1 to 5. Levels 2 and 4 lie between the
described levels. Judge only what the finding says; never reward length.

## quote: Verbatim quote with location

- 1: No quote, a paraphrase presented as a quote, or no location.
- 3: A quote is given, but it is longer than the problem needs or the location is imprecise.
- 5: A short verbatim quote of exactly the problematic wording with a precise location (section, AC
  number, comment author and date).

## measurable_problem: Measurable problem

- 1: The problem is a feeling ("unclear", "could be better") with no consequence.
- 3: The problem is named, but what is missing or contradictory is not stated exactly.
- 5: States exactly what is missing, ambiguous or contradictory (value, case, boundary, conflicting
  sources), so the problem can be confirmed by reading the source.

## closed_question: Closed question

- 1: No question, or an open question ("what should happen?").
- 3: A question with an answer space that is not fully closed, or addressed to nobody.
- 5: A closed question (yes or no, or a choice between named options) addressed to the person who decides.

## test_impact: Test impact

- 1: No link to testing.
- 3: Says testing is affected, but not which cases or expected results.
- 5: Names the cases or expected results that depend on the answer and what is blocked until then.

```json
{"rubric": "review-finding", "criteria": [
  {"id": "quote", "name": "Verbatim quote with location"},
  {"id": "measurable_problem", "name": "Measurable problem"},
  {"id": "closed_question", "name": "Closed question"},
  {"id": "test_impact", "name": "Test impact"}
]}
```
