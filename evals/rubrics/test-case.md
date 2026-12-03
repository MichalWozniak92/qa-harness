# Rubric: test case

Judges one test case, or a set of cases as a whole (then the weakest case sets the score and the quote
comes from it). Score each criterion from 1 to 5. Levels 2 and 4 lie between the described levels.
Judge only what the artifact says; never reward length.

## steps_logic: Logic and order of steps

- 1: Steps are missing, out of order or cannot be followed (a step needs a state no earlier step creates).
- 3: Steps can be followed, but one step mixes several actions, the order needs guessing, or a step or wait is
  not needed for the check (a wait with a duration no requirement gives, restoring the start state as a step, an
  expected observation such as an error message written as a step).
- 5: One action per step, in an order that reaches the tested state directly (shortest path to the state), with
  no step or wait the check does not need; observations are in the expected result, never in the steps.

## single_goal: One goal

- 1: The case checks several unrelated behaviours; a failure would not say what broke.
- 3: One main goal plus a side check that belongs in another case.
- 5: Exactly one behaviour is checked with one trigger; the title names it. An option group that behaves the same
  written as "any toggle" (one picked per run) or data variants of one case count as one goal; two triggers
  (signing out and in, leaving and reopening a screen) are two goals.

## observable_result: Observable expected result with a basis

- 1: The expected result is vague ("works", "is correct") or missing, and no requirement is named.
- 3: The result is observable but only partly exact (no value, no message text), or the basis is a
  general reference instead of a registry ID, specification section or named heuristic.
- 5: The result names what the tester sees or what the system state is, with exact values, and points
  to a requirement registry ID, specification section or named heuristic as its basis.

## explicit_data: Data given explicitly

- 1: Data is implied ("a valid user", "some product") and the tester must invent it.
- 3: Most data is given, but one value or account state is left implicit, or the account is described by its
  state without naming which test account to use.
- 5: Every input, the named test account and every data state are written out (or named as a generated value
  with its rule).

## readability: Readability

- 1: Hard to follow: jargon, long sentences, mixed languages or unexplained abbreviations.
- 3: Readable with effort: some long or ambiguous sentences, an expected result longer than about three short
  sentences (a narrative of everything that should not happen), setup or preconditions longer than two short
  sentences or carrying document, code map or question references, or data values in the title.
- 5: Short plain sentences a new tester can execute without asking; setup and preconditions in a sentence or two
  each; the title names the behaviour without values; the expected result fits in one to three short sentences
  with exact values.

```json
{"rubric": "test-case", "criteria": [
  {"id": "steps_logic", "name": "Logic and order of steps"},
  {"id": "single_goal", "name": "One goal"},
  {"id": "observable_result", "name": "Observable expected result with a basis"},
  {"id": "explicit_data", "name": "Data given explicitly"},
  {"id": "readability", "name": "Readability"}
]}
```
