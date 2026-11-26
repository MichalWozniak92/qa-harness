# Static mode: review techniques and code lenses (load in static mode)

Source: Techniki testowania 2.0, testerzy.pl (groups 1 and 4 of the taxonomy); review types and their
purpose as in ISTQB CTFL 4.0, chapter 3. Static mode runs on request, without a build and outside the task
loop (rule 40). Output: `static-findings.md` in the run folder.

## Group 1: techniques for documents

| Technique | When | What you do |
| --- | --- | --- |
| Informal review (default) | Any document on request | One pass for ambiguity, gaps, contradictions; findings with quotes |
| Walkthrough | The tester wants a guided read of a flow | Follow the flow step by step as a user would; at each step note the next screen, data and error path; findings where the document cannot answer |
| Technical review | Specifications, API contracts, architecture notes | Check consistency with the code map and other materials: endpoints, fields, states, limits; findings name both sides |
| Inspection | High-risk documents (payments, personal data, permissions) on explicit request | Checklist-driven: every requirement testable, measurable, unambiguous, complete for errors, permissions and states; record each checklist item as passed or a finding |

## Group 4: lenses for code or a diff

Use them as reading lenses; the harness does not measure code coverage.

| Lens | Question you ask of the code |
| --- | --- |
| Data flow | Where is a value defined, changed and used; can it be used before it is set or after it is cleared? |
| Condition testing | Which conditions decide the branch; which combinations would a test need to see both outcomes? |
| Statement coverage | Which statements no flow in the requirements would reach (dead or untested code)? |
| Path testing | Which paths through the function differ in outcome; are error paths reachable from the UI? |
| Mutation thinking | Which small change (operator, boundary, constant) would no planned case detect? |
| Control flow | Loops, early returns, retries and their exits; can a retry run forever or duplicate a write? |
| Call graph | Who calls this changed function (use `python3 qa.py deps impact --repo <app repo> --component <path>`), which screens are affected? |

For a diff, read only the changed files and their direct callers; name the base and head commits at the top.

## static-findings.md

```markdown
# Static findings: <scope> (commit <head>, base <base> when a diff)

Technique: informal review | walkthrough | technical review | inspection; lenses: data flow, call graph

| ID | Area | Finding | Citation | Impact on testing |
| --- | --- | --- | --- | --- |
| S1 | checkout | Retry on 503 repeats POST /orders without an idempotency key | lib/api/order_client.dart:57@1a2b3c4d5e6f (OrderClient.create) | Add a case: one order after a 503 and retry (ui+state) |
| S2 | checkout | Spec gives no limit for the code field | "Customers enter a discount code" (docs/source/checkout-spec.md, p. 3) | Boundary cases blocked until the limit is known |

## Potential defects
| ID | Hypothesis | Citation | Confidence 0-10 | How to confirm |

## Questions
Closed questions grouped by addressee from docs/process-map.md.

## Limitations
```

Each finding cites code (`path:line@<commit> (Symbol)`) or quotes the document with its location; run
`python3 qa.py validate citations <run>/static-findings.md --run <run>` until it passes.
