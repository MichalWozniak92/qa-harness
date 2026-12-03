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
## Cart: valid 10% code lowers the total of 3 items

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
- **Setup:** Cart of buyer.alpha@example.com with 3 x Mug (9.99 EUR) open
- **Preconditions:** Flag new_checkout on
- **Data:** Code SAVE10 from generator discount-codes, seed 4711
- **Computed from:** SHOP-12-AC1

### Steps

1. Tap the discount code field
2. Type SAVE10
3. Tap Apply

### Expected result

The total shows 26.97 EUR (computed from SHOP-12-AC1) and the line 'Discount SAVE10 -3.00 EUR' is visible

**Pass:** the expected result is observed exactly and the state check confirms one discount line. **Fail:** anything else.
```

## Rules

- Field lines use exactly the labels above (`- **Label:** value`), in that order; leave a line out when it
  does not apply; an assumption-based case adds `- **ASSUMPTION:** yes`.
- Partial automation adds `- **Automation ref:** <flow path>` and names the continuation step in the plan.
- Title: the behaviour under test, never its data values or states ("Saved choices load after reopening
  Settings", not "... (Order updates on, Promotions off)"); the values go into the expected result.
- Setup and Preconditions: what the tester needs to start, in at most two short sentences each: the named test
  account, the start values, the screen to start on. How the executor gets there (debug menu, proxy, API
  fallback, platform differences, code map and question references) goes into the plan's `execution_notes`,
  which reaches the executor's order but never the case file or testomat.io.
- Steps: numbered, one action each, data written out, no case IDs inside steps; the first step starts
  where the tested path starts (everything before it is Setup, rule 49). Something the case expects to see (an
  error message) is the expected result, never a step; restoring the start state is not a step (it belongs to
  the batch cleanup); no wait with a duration that no requirement gives ("wait until the toggles show values").
- A behaviour that is the same for every option of a group is one case: the steps say "any toggle in the
  Notifications section" and the plan's `any_of` lists the options; each run's order picks one at random. A
  separate case that changes all options together is allowed; one case per option is a duplicate.
- Expected result: from the registry, values computed by the script marked "computed from <REQ-ID>";
  UI texts in single quotes; one to three short sentences of what the tester observes (what is not asserted
  stays out of it).
- The last line is always the explicit `**Pass:** ... **Fail:** ...` line.
- The same content goes into the case in the plan proposal; the draft and the plan never disagree.
- Run `python3 qa.py validate testcases <run>` after writing (gate 14).
