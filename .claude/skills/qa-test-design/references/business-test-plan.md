# Business test plan draft (load only in discovery)

In discovery (step 8 of `/qa-init`) the Planner fills the model of the business test plan as
`test-plan.json` in the discovery run folder. The tester reviews it; the superagent promotes it with
`python3 qa.py state promote <run> test-plan` and a script renders HTML and PDF from
`templates/test_plan_generator_v7.html`. Schema: `config/test-plan.schema.json` (read it first).

## Shape

```json
{
  "schema_version": 1,
  "language": "en",
  "model": { "...": "every field the schema requires, exactly the editor's model" },
  "sources": {
    "/objectives": "docs/source/shop-prd.md, p. 2",
    "/modules": "docs/code-map.md, Modules and screens",
    "/risks/0": "docs/code-map.md, Risk spots (checkout churn 41)",
    "/environments": "/qa-init interview, environments"
  },
  "assumptions_flagged": ["/milestones/1/date", "/assumptions/0"]
}
```

## Rules

- Every item of an enabled section has a source: a pointer in `sources` to the item or to its whole list
  (`/risks` covers every risk). Sources are materials with file and page, the code map, the interview or
  a ticket (rule 27). Nothing generic: a risk or objective you cannot trace is left out.
- Unknown dates stay `DD.MM.YYYY` and their pointer goes to `assumptions_flagged`; so does any other
  content that is an assumption waiting for an answer (rule 19). Add the matching closed question with its
  addressee from `docs/process-map.md` to `clarification-questions.md` in the discovery run.
- Sections without content are disabled through their `...Enabled` flag instead of being filled with
  placeholders. `accessibilityTarget` is required when the accessibility section is enabled.
- Modules and test types follow the enabled harness modules and the interview; platforms, OS versions and
  devices come from the interview, never from guesses.
- Language: `artifact_language` from the profile (default `en`, rule 47).
- Check with `python3 qa.py validate test-plan <run>/test-plan.json` until it passes, and list its
  warnings (open assumptions, facts without a source) in the report.
