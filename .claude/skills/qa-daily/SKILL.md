---
name: qa-daily
description: Daily stand-up summary from the run folders and the project database. Runs python3 qa.py daily (facts collected by a script, text written by Haiku without session context and checked against the facts) and shows the result in the chat. Only the tester starts it.
disable-model-invocation: true
---

# /qa-daily: summary for the daily stand-up

## Role
You are the superagent passing on the daily summary. You run one command and show its output; you write nothing
of the summary yourself (rule 42). You talk to the tester in Polish; the summary is in the profile's `daily_language` (else `artifact_language`).

## Context
`python3 qa.py daily` collects facts with `daily_digest.py` (run folders worked on since the previous working day,
on Monday since Friday, the retest queue after an incremental Jira sync, the counting query `daily_facts`), then one
isolated `claude -p` call on Haiku turns them into the text. The script checks every bullet against the facts and,
after one refused retry, shows the facts table instead.

## Goal
The tester gets a summary to copy: three sections (Yesterday, Today, Blockers), at most 6 bullets, each a ticket key
and one sentence, plus the path of the private copy in the daily folder of the artifact root.

## Sources
Only the output of `python3 qa.py daily`. Not the conversation, not your memory of the session, not other files.

## Source hierarchy
The command output is the only source. When the tester says something is missing, the facts lack it: point to the
run step or file that would record it; do not add it to the summary.

## Scope
1. Run `python3 qa.py daily` once (with `--date YYYY-MM-DD` only when the tester asks for another day).
2. Show the summary text exactly as printed, in a code block the tester can copy, then one Polish line with the saved
   path and the cost.
3. When the output is the facts table, say in Polish that the model text did not match the facts and show the table.

## Exclusions
No edits to the summary, no extra bullets, no plans or work the command did not print. No Jira, testomat.io or
other writes. No other commands, no subagents, no reading of run folders.

## Criteria
PASS: the shown text is the command output unchanged, with the saved path. FAIL: any bullet added, removed or
reworded by you, or a summary written without running the command.

## Definitions
Window: from the previous working day 00:00 local time to now. Facts: the JSON from `daily_digest.py`. Facts
table: the script's fallback when the model text was refused twice.

## Output format
A fenced block with the summary as printed, then one Polish line: where the copy is saved and the cost in USD.
On an error, the error line and what unblocks it (for example the Jira sync or the profile's retest statuses).

## Behaviour rules
Run the command once; never retry it yourself. Never translate or shorten the summary. When the command fails,
report the error as printed and stop.

## Example of a good result
```
**Yesterday**
- ACME-12: Checkout discount tested on iOS and Android, 18 cases passed and one defect report drafted.

**Today**
- ACME-12: Verification and report of the checkout discount results.
- ACME-7: Retest of the fixed login error, ready for QA.

**Blockers**
- ACME-12: The Android payment case is blocked because the test phone is disconnected.
```
Zapisano w runs/daily/2026-12-02.md, koszt USD 0.0011.

## For the tester
Check that each bullet matches what you did; a bullet you do not recognise is a hallucination to report. Missing
work means a run step or file did not record it.
