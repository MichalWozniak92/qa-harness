# Pass gate (gate 10) and failure interpretation (gate 9)

Adapted from the original `references/qa-pass-gate.md` and the evidence interpretation guardrail of
`senior-qa-analysis.md`. The installed build is the default path (brief section 15, fix 4): a build from distribution
needs no branch receipt; the build and commit come from `build-provenance.json`.

## No PASS without evidence (rule 2)

Every PASS points to executed evidence of this run, this platform and this build: an accessibility tree with the
asserted text (and without a text the expected result says is absent) and a screenshot made inside the case window (agent), a JUnit report of this run (Maestro, Playwright,
API framework; rule 12), a passed state check through the API (`ui+state`, rule 59), or the tester's own screenshot or
recording (exec-manual). Missing or broken evidence is INCONCLUSIVE/no_evidence, never PASS. A status never follows
from a description.

## The 14 points before a row is PASS

1. The build under test is known (`build-provenance.json`), or the context says "unverified" (rule 5).
2. The row has its stable local ID and platform.
3. The expected result is written in the plan with its registry basis (rule 58).
4. The executed path is recorded (attempts with start and end).
5. Evidence paths exist and are this row's (platform in the name, capture time inside the window).
6. The evidence proves the expected result, not only that the screen opened.
7. Mocked evidence is labelled Mocked FE and claims nothing about the backend (rule 4, gate 6): the case's rule proof
   (`proxy/<case>-<platform>-<scenario>-rule-proof.json`) shows handled flows and `effect_seen: true`, and the UI
   evidence shows the mocked state; a `skipped` mark or zero handled flows is no mocked pass.
8. The extra layer the risk needs is recorded (gate 8: reload, cold start, payload, platform comparison, another role;
   for P0 an independent end-state check).
9. Screenshots pass the quality gate: no loader, nothing off screen, readable (gate 7).
10. Requirement rows point at registry IDs; extended rows name their heuristic (rule 3).
11. Every platform in scope has rows with an allowed status (no platform hidden in a note).
12. Feature-flag behaviour has off, on and transition rows, or an explicit status with a reason.
13. Gaps are BLOCKED, NOT_RUN, NOT_APPLICABLE or INCONCLUSIVE with a reason, never silent.
14. Intermittent results stay FAIL with both attempts ("X of Y attempts"); keeping only the passing attempt is
    evidence tampering.

## Failure interpretation (gate 9)

Before any FAIL, record:

- **Assertion target**: the exact element, text node, field, payload value or state judged.
- **Requirement source**: the registry ID (or design frame) that defines the expected value.
- **Evidence boundary**: what the screenshot, tree, capture or log proves, and the adjacent facts it does not.
- **Contradiction check**: newer comments or decisions (rule 55), alternative valid states, feature flags, data owned
  by the backend, the other platform's result, the setup the case needed.

If one field cannot be filled, the row is INCONCLUSIVE/clarification_needed (the requirement is unclear) or
INCONCLUSIVE/no_evidence (the evidence is missing or does not belong to the row). A setup the run could not perform
(a Proxyman rule, a second device, a network condition) makes the row BLOCKED with what unblocks it, never FAIL.
One evidence item with several targets is split into several judgements before deciding.

## The run's verdict (`python3 qa.py state verdict`)

The run is PASS only when every requirement, every platform in scope and every P0 case is PASS or NOT_APPLICABLE.
Extended results are reported apart and do not change it by themselves (rule 3); risk acceptances never change it
(brief section 7). In a retest the verdict combines the imported final rows of the parent run (by reference) with the
fresh rows of the retest; a retested row always uses fresh evidence from the build with the fix.

## Wording in the comment draft (rule 15)

Never "pass", "validated", "verified" or "complete" unless the verdict is PASS for that scope. Partial coverage:
"Targeted QA completed for <scope>; remaining gaps are listed below." Mocked: "Mocked FE validation passed for
<state>; backend not proven." Failure: "Targeted QA failed for <scope>; a defect draft and evidence are ready."
