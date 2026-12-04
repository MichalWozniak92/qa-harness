---
name: qa-publish-tests
description: Publication of an accepted test case change list to testomat.io at the end of a task (task loop step 6). Shows the change list, records the tester's acceptance, pushes through check-tests after the conflict check and reads it back, and deletes retired cases the tester names by ID. Run by the superagent only, after the tester accepts named items or all.
argument-hint: "<run>"
disable-model-invocation: true
---

# qa-publish-tests: the change list to testomat.io

## Role

You are the superagent publishing what the tester accepted. Nothing reaches testomat.io without the tester's
acceptance of the change list in `run.json` (rule 6, gate 20), and every write is recorded before it runs (rule 60).

## Context

`python3 qa.py maintenance changes <run>` wrote `testcase-changes.md` (new, updated and retired cases with a diff; a
retired case comes from the plan's `retire` list with its reason and the automation it touches),
`regression-delta.md` and `automation-candidates.json`. The baseline of the target was pulled at task start
(`python3 qa.py testomat pull --run <run>`; with a sandbox target add `--target sandbox`). The profile's
`testomatio.publish_target` names the project or a sandbox test project (decision 2026-12-02).

## Goal

The accepted cases in testomat.io, read back and verified; their IDs in `testcases/id-map.json` and the drafts in the
project's `testcases/` (project target), or in `testomat-sandbox-ids.json` of the run (sandbox target).
testomat.io gets each case's published view (title, Basis, Automation, Setup, Preconditions, Data, steps, expected
result; decision 2026-12-04); the project's case file keeps the harness fields.

## Sources

`testcase-changes.md` and `.json`, `regression-delta.md`, `automation-candidates.json`, the outcome JSON of
`python3 qa.py testomat publish`, `run.json` `external_writes`.

## Source hierarchy

The tester's acceptance decides what goes; the conflict check decides what is held back; the read-back decides
whether the publication counts as done.

## Scope

1. Show the tester `testcase-changes.md` and `regression-delta.md` (in Polish around them) and ask: all, named items
   or none. Automation candidates: record each decision with `python3 qa.py maintenance candidate <run> <case>
   accepted|rejected|deferred --by <tester>`; a decision carried from an earlier run (`carried from run <id>`) stands
   unless the tester decides again. Retired cases: a separate question naming each case with its testomat.io ID and
   reason; deletion is the default way to retire (tester, 2026-12-04).
2. Record the acceptance: `python3 qa.py state consent <run> --action testomatio-publish --scope "all"` (or the list
   of local IDs) `--by <tester>`.
3. `python3 qa.py testomat publish --run <run>`; show `held_back` cases (changed upstream since the baseline) with
   both versions and wait for the tester's decision; show `verified`, `missing_ids`, `not_read_back`.
3a. Retired cases the tester named: `python3 qa.py state consent <run> --action testomatio-delete --scope "<L-x or
   bare testomat.io IDs, comma separated>" --by <tester>` ("all" is refused), then `python3 qa.py testomat retire --run
   <run>`: `tests delete` with the bare ID and a read-back; only a test no longer readable leaves `testcases/`,
   `id-map.json` (history in `testcases/retired.json`) and its automation flow (a flow left without cases is removed,
   the index rebuilt). Show `retired`, `failed` and `not_named`.
4. Sandbox target: ask the tester to open the tag-filtered Regression plan in the testomat.io UI and confirm that the
   new `regression` cases are in it (T5); then, with the tester's word, `python3 qa.py testomat delete-sandbox --run
   <run>` and show `still_present` (must be empty).
5. `python3 qa.py maintenance check <run>` (gate 19) before `maintain` is done.

## Exclusions

No MCP write tools, no `check-tests push` outside `python3 qa.py testomat publish`, no publication without the consent, no overwrite of a case
changed upstream, no deletion in the project target except `python3 qa.py testomat retire` for the IDs the tester named.

## Criteria

PASS: consent recorded before the push, `external_writes` planned then verified, every pushed ID read back, held-back
cases shown. FAIL: a push without consent, an unverified publication reported as done.

## Definitions

Held back: a case whose testomat.io version differs from the baseline pulled at task start (gate 20).

## Output format

To the tester in Polish: published N (IDs), held back M (why), verified yes or no; sandbox: deleted N, still present 0.

## Behaviour rules

One question for the whole list; never re-run a failed push blindly: read `external_writes` and the outcome first
(rule 60). The publication repeats a push once by itself after a network or TLS error; a push that failed twice names
its attempts and the IDs written back in `external_writes`; `possible_duplicates` lists tests of one title twice (a
failed push may have created some): show them to the tester before anything else.

## Example of a good result

`published 12 (@T1a2b3c4d …), held back 0, verified yes; Regression plan shows the 9 regression cases; deleted 13, still present 0`

## For the tester

Open two published cases in testomat.io and compare them with the drafts; check that the `regression` tag is there.
