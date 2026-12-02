# QA comment template

The Reporter writes the Jira comment draft from this template in English (brief section 12) and saves it as `tracker-handoff/comment.md` in the run folder. The format is Markdown for Jira Cloud (`tracker.comment_format: markdown` in the profile): the Jira editor converts it when pasted. The superagent shows the draft in the conversation inside a plain code block so it can be copied as is; it is published only as the profile's `tracker.jira_comment_publish` allows.

The handoff check (`python3 qa.py handoff-check <run>`, gate 11) reads the `##` headings of the comment shape below and refuses a draft whose `##` headings differ from them or come in another order. Keep the headings, their order and the labelled lines; adapt only the content.

## Final outcome only (rule 15)

The comment describes the final agreed result and the deliverables, not the conversation or the investigation history. Leave out rejected findings (they appear only in the HTML report, rule 17), resolved doubts, closed coverage gaps, discussions with the tester, abandoned assumptions, setup or tool repairs and intermediate retest steps. Include only limitations and open points that still affect the final scope; never invent executed evidence.

- Statuses come from `run-results.json` and use the status dictionary (`config/statuses.json`) in capitals: `PASS`, `FAIL`, `BLOCKED`, `INCONCLUSIVE`, `NOT_RUN`, `NOT_APPLICABLE`. A risk acceptance never changes a status.
- The words pass, passed, validated, verified, complete and completed appear only when the verdict of `run-results.json` is PASS. Otherwise state the verdict and the facts; a platform or row status in capitals (`iOS: PASS - ...`) is data and stays allowed outside the first section.
- Name a test account by its alias from the test account registry (identifiers are masked in the run), the build by the build line of `build-provenance.json` (version, build number and short commit; a version alone is not build provenance), and a deployed web or API environment by the version it exposes and where it was read.
- Use the task's wording for requirements and results. A QA interpretation or an extra check is an extended test; when the product shows a different label than the task, keep the task's label and give the observed one beside it.
- Describe setup, debug settings, feature flags and mock selection in words; do not attach screenshots of setup screens.
- No local paths, `file://` links, secrets, chat wording ("you're right", "sorry"), "captured locally" or "not attached" wording, and no unresolved `<...>` placeholders.

## Sections

1. **Outcome and conditions.** `QA result:` with the verdict of `run-results.json` (`not computed` before the verdict), then one labelled line each for device or browser, environment, build, testing run, account, configuration (language, feature flags) and data (Live, Mocked FE or Mixed, with the boundary).
2. **Task tags and platforms.** `Task tags:` with the issue's exact labels and platform components (`none` when absent), then one line per platform of the run: `iOS: <status> - <evidence or reason>`. The status equals the platform verdict.
3. **Requirements** and 4. **Extended test plan**, reported separately (rule 3). Each requirement by its registry ID with its status per platform. On a failure, name `Requirement failure`, `Extended test plan failure` or both, then a failure block per failed case (below).
5. **Mocked FE and limitations.** Whenever a mock was used: which cases used which fixture or response, why live data was unavailable, the result and the backend behaviour not verified (rule 4). Then only the material limitations that remain; `None` when there are none.
6. **Open risks.** Every item of `open_risks` in `run-results.json`, verbatim, one per line (rule 21); `None recorded` when the list is empty. Never reword, merge or drop a risk.
7. **Attachments.** Every attached file by its exact file name (from the report's `attachment-manifest.json`) with a short description, in the manifest order. No folder paths.
8. **Time.** `Estimated execution time:` and `Actual execution time:` (rule 16), with any included overhead named briefly.

## Comment shape

`<...>` marks a value to replace; remove optional lines that do not apply and never deliver a placeholder.

```markdown
## Outcome and conditions
**QA result:** <verdict of run-results.json: PASS, FAIL, BLOCKED, INCONCLUSIVE or NOT_RUN>
**Device/Browser:** <device and OS, or browser and version>
**Environment:** <environment>
**Build:** <build line from build-provenance.json>
**Testing run:** <run id>
**Account:** <account alias from the test account registry>
**Configuration:** <app language, feature configuration>
**Data:** <Live, Mocked FE or Mixed, with the relevant boundary>

## Task tags and platforms
Task tags: <exact labels and platform components, or none>
<Platform>: <PASS | FAIL | BLOCKED | INCONCLUSIVE | NOT_RUN | NOT_APPLICABLE> - <evidence file or reason>

## Requirements
- <requirement ID> <requirement in the task's wording>: <status per platform>

## Extended test plan
- <case title, QA-added risk>: <status per platform>

## Mocked FE and limitations
<cases, fixture or response, why live data was unavailable, result and the backend behaviour not verified; or None>

## Open risks
- <each item of open_risks, verbatim; or None recorded>

## Attachments
- `<file name>` - <what it shows, for which case and platform>

## Time
Estimated execution time: <duration and its basis>
Actual execution time: <duration and included overhead>
```

## Failure block

On a FAIL, put one block per failed case under **Requirements** or **Extended test plan** (whichever the case belongs to). The four interpretation lines come from the Verifier's failure interpretation (gate 9) and are required whenever a row failed. Steps use the task's wording and the product's labels; pair a recording with request and response evidence when the failure involves API data. Keep passed cases short in a rejection: the HTML report holds the full coverage.

```markdown
### Requirement failure: <what does not work>
**Expected:** <exact expected behaviour and its source (registry ID); for an extended check say QA-added and the risk>
1. <reproduction step>
2. <next step>

**Actual:** <observed behaviour, how often it reproduced, and the evidence file>
Assertion target: <the exact element, copy, field, value or interaction judged>
Requirement source: <acceptance criterion, clarification or design state; or the QA-added risk>
Evidence boundary: <what the evidence proves and which adjacent facts it does not>
Contradiction check: <alternative valid states, flags, comments and data ownership checked>
```

Replace every value with the current run's evidence; never copy accounts, builds, outcomes or file names from an earlier task without checking them.
