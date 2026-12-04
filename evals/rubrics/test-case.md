# Rubric: test case

Judges one test case, or a set of cases as a whole (then the weakest case sets the score and the quote
comes from it), as it is published to the test management tool: the title, the fields Basis, Automation, Setup,
Preconditions and Data, the steps and the expected result. The harness keeps more fields in the case file;
they are not part of what is judged. A good case reads like a short regression checklist entry: plain words,
a short starting state, a few steps and the end state. Score each criterion from 1 to 5. Levels 2 and 4 lie
between the described levels. Judge only what the artifact says; never reward length.

## steps_logic: Logic and order of steps

- 1: Steps are missing, out of order or cannot be followed (a step needs a state no earlier step creates, or
  opens a feature or screen that neither the setup nor a step says how to reach).
- 3: Steps can be followed, but one step mixes several actions, the order needs guessing, a step names its
  target without the way to reach it, or a step or wait is not needed for the check (a wait with a duration no
  requirement gives, restoring the start state as a step, an expected observation such as an error message
  written as a step).
- 5: One action per step (a navigation path such as "Profile → Settings" counts as one), each step says where to
  act (the screen or the path), in an order that reaches the tested state directly (shortest path to the state),
  with no step or wait the check does not need; observations are in the expected result, never in the steps.

## single_goal: One goal

- 1: Several behaviours: separate checks after several steps that could each fail on their own (for example a
  card shown, a tap refused and a button opening a screen), or unrelated behaviours; a failure would not say
  what broke.
- 3: One main behaviour plus one more check: a state after an earlier step, a second trigger (signing out and
  in, leaving and reopening a screen), or a side check the behaviour does not need (another dialog that should
  not appear).
- 5: Exactly one behaviour is checked with one trigger, and the expected result describes only the state after
  the last step; the title names it. An option group that behaves the same written as "any toggle" (one picked
  per run) or data variants of one case count as one goal.

## observable_result: Observable expected result with a basis

- 1: The expected result is vague ("works", "is saved correctly", "nothing unusual happens") or missing, and
  no requirement is named.
- 3: The result is observable but only partly exact (no value, no message text where the case is about the
  text), a state the screen does not show is expected without saying where the tester sees it, or the basis is
  a general reference instead of a registry ID, specification section or named heuristic.
- 5: The result names the end state the tester sees with its value (a switch on or off, the screen shown, a
  text in quotes where the case is about the text); a state the screen does not show (data sent, a value stored
  on the server) has one sentence on where the tester sees it (a log line, a request in the proxy, a second
  device); the Basis names a requirement registry ID, specification section or named heuristic.

## explicit_data: Data given explicitly

- 1: Data is implied ("a valid user", "some product") and the tester must invent it.
- 3: Most data is given, but one value or account state is left implicit, the account is described by its
  state without naming which test account to use, or a device is fixed to a platform where the case only needs
  a second device.
- 5: Every input, the named test account and every data state are written out (or named as a generated value
  with its rule); devices are named by role (device A, device B) unless the case is about a platform.

## readability: Readability

- 1: Hard to follow: identifiers from code or data in the title or steps (attribute, field, request or class names
  such as `opt_in=false` or `POST /carts`; names the app's screens show are not identifiers), jargon, long
  sentences, mixed languages or unexplained abbreviations.
- 3: Readable with effort: some long or ambiguous sentences; setup or preconditions longer than a short
  sentence each or carrying references to other cases, documents, the code map or questions; an expected
  result longer than two short sentences or listing what should not happen; data values in the title.
- 5: Plain words a new tester can execute without asking, with the app's own labels; the title names the
  behaviour as a user sees it, without values or technical names; setup and preconditions a short phrase or
  sentence each (for example "Signed in, OS notifications allowed"); a few short steps; the expected result in
  one or two short sentences.

```json
{"rubric": "test-case", "view": "published-case", "criteria": [
  {"id": "steps_logic", "name": "Logic and order of steps"},
  {"id": "single_goal", "name": "One goal"},
  {"id": "observable_result", "name": "Observable expected result with a basis"},
  {"id": "explicit_data", "name": "Data given explicitly"},
  {"id": "readability", "name": "Readability"}
]}
```
