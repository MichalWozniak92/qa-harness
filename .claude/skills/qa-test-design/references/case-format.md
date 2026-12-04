# Case drafts: check-tests Markdown (load before writing drafts)

One file per case: `testcases/<suite>/<L-id>.test.md` inside the run folder, where `<suite>` is the suite
name in lowercase with hyphens and `<L-id>` comes from `python3 qa.py new-id --suite <suite> --title "<title>"`.
The file name is the stable local ID; the testomat.io ID is kept only in `testcases/id-map.json`, never in
the draft. The format is the testomat.io Markdown of `check-tests`: a `<!-- suite -->` block before the `#`
suite heading and a `<!-- test -->` block before the `##` case title. testomat.io accepts the priorities
`high`, `normal` and `low`: P0 is `high`, P1 `normal`, P2 `low`. Tags carry the labels (`regression`,
`smoke`, `suite:pr|nightly|rc`, `automation:full|partial|none`, the Jira key).

## Template

```markdown
<!-- suite -->
# checkout

<!-- test
priority: high
tags: SHOP-12, automation:none, regression, suite:pr
-->
## Cart: a valid discount code lowers the total

- **Group:** main
- **Type:** functional
- **Technique:** equivalence partitioning
- **Basis:** SHOP-12-AC1
- **Coverage item:** valid code partition (active, unused, 10%)
- **Classification:** requirement
- **Platforms:** ios, android
- **Executor:** agent
- **Assertion scope:** ui+state
- **State check:** API executor: GET /cart/{id} returns exactly one discount line with code SAVE10 and total 26.97 EUR
- **Automation:** none
- **Setup:** Signed in as buyer.alpha@example.com, cart with 3 x Mug (9.99 EUR) open
- **Preconditions:** New checkout on
- **Data:** Code SAVE10 from generator discount-codes, seed 4711
- **Computed from:** SHOP-12-AC1

### Steps

1. Tap the discount code field
2. Type SAVE10
3. Tap 'Apply'

### Expected result

The total shows 26.97 EUR (computed from SHOP-12-AC1) with the line 'Discount SAVE10 -3.00 EUR'.
```

testomat.io receives the published view of this file (`testcase_files.public_text`): the title, Basis,
Automation, Setup, Preconditions, Data, the steps and the expected result. Group, type, technique, coverage
item, classification, platforms, executor, assertion scope, state check, automation ref and computed from stay
in the case file and the plan for the harness (tester's decision 2026-12-04). An assumption-based case is
published with "(assumption, not confirmed yet)" after its Basis.

## Rules

The form is a short regression checklist entry (tester's decision 2026-12-04, calibration round 3): a tester
who has never seen the ticket reads it in testomat.io and runs it without asking.

- Field lines use exactly the labels above (`- **Label:** value`), in that order; leave a line out when it
  does not apply; an assumption-based case adds `- **ASSUMPTION:** yes`.
- Partial automation adds `- **Automation ref:** <flow path>` and names the continuation step in the plan.
- Title: the behaviour as a user sees it, in plain words, never its data values, states or technical names
  ("Saved choices load after reopening Settings", not "... (Order updates on, Promotions off)" or
  "... keeps newsletter_opt_in=false").
- Setup and Preconditions: the start state as a short phrase or sentence each, like a checklist ("Signed in,
  OS notifications allowed", "Fresh install", "Guest, both optional services denied"): the named test account,
  the start values, the screen to start on. No case IDs ("end of L-..."), document, code map, app knowledge or
  question references: the order of cases goes into `depends_on` or the plan's `execution_order`, and how the
  executor gets there (debug menu, proxy, API, platform differences) into `execution_notes`, which reach the
  executor's order but never the case file or testomat.io. A case for one platform says so here ("Android
  only").
- Devices by role: a case on two devices says "device A" and "device B" in setup and steps, unless the case is
  about a platform difference; the plan's `execution_notes` say which phone plays which role.
- Steps: numbered, a few (usually one to four), one action each with data written out; a navigation path is one
  step with the app's labels ("Profile → Settings", "Profile → Order history"). Every step says where to act: a
  feature or screen that is not on the current screen comes with its path in the step, never only in
  `execution_notes`. The path comes from `docs/code-map.md` or `docs/app-knowledge.md`; when neither shows it,
  the case is an ASSUMPTION with a question, never a guess. No case IDs inside steps; the first step starts
  where the tested path starts (everything before it is Setup, rule 49). Something the case expects to see (an
  error message) is the expected result, never a step; restoring the start state is not a step (it belongs to
  the batch cleanup); no wait with a duration that no requirement gives ("wait until the toggles show values").
- A behaviour that is the same for every option of one control group on one screen is one case: the steps say
  "any toggle in the Notifications section" and the plan's `any_of` lists the options; each run's order picks
  one at random. Different features (a chat, a reviews page, a map) are never one `any_of` group, even when one
  requirement names them together: each gets its own case or the plan cuts all but one with the remaining risk.
  A separate case that changes all options together is allowed; one case per option is a duplicate.
- One goal: one behaviour, one trigger, one end state. The expected result describes only the state after the
  last step, never "after step 2 ... after step 4 ..."; a state after an earlier step that matters is a case of
  its own (its end state), and a second trigger (signing out and in) is another case.
- Expected result: one or two short sentences of the end state with the visible value ("The newsletter
  switch is still on after reopening Settings", never "changes are saved correctly"); UI texts in single quotes only where
  the case is about the text; values computed by the script marked "computed from <REQ-ID>"; nothing about what
  should not appear unless the absence is the behaviour under test, and then in a sentence of its own ("No dialog
  'Privacy preferences' appears") next to a visible text of the end state, because absence alone proves nothing. When the behaviour is a state the screen
  does not show (analytics not sent, a value stored on the server), one plain sentence says where the tester
  sees it ("The debug menu log shows 'Event not sent' for the screen views"); the script or API check itself is
  the plan's `state_check`.
- No Pass/Fail line: a case passes when the expected result is observed (the order carries the pass rule).
- The same content goes into the case in the plan proposal; the draft and the plan never disagree.
- Run `python3 qa.py validate testcases <run>` after writing (gate 14) and fix its style warnings unless the
  summary says why a case needs the longer form.
