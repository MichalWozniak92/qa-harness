# Exploration charters in an explore run (exploration phase 2)

An explore run has no ticket and no cases: the plan proposal holds `charters` only (`cases: []`, `cut_cases: []`).
The order names the variant, the platforms, the number of sessions, the minutes per session and the budget.

## Charter fields

- `id` (`CH-<n>`), `goal`, `area` (an area of `config/areas.json` where one fits), `time_box_minutes` (5 to 240; the
  session gets 20% over it), `executor: agent`, `accounts` (aliases only), `data`, and `hypotheses`, each with a
  `source` (a requirement, a document, the design, a recent defect or a named heuristic).
- `critical_path`: the profile's critical path the charter sweeps, written exactly as its `path`; the exploration log
  ages critical paths by this field.
- `heuristics`: the named test heuristics the session applies (e.g. CRUD, boundaries, interruptions, state across
  screens, other data, other entry point).
- `rationale`: why this charter now (variants B and C): the gap in the log, the change in `impact.json`, the stale
  critical path or the recent finding it follows.
- `allowed_actions`: only when the tester lifted a forbidden action for this charter in this run; never on your own.

## Variants

- **A:** the tester's area, goal and time in their own words become one schema charter; your hypotheses carry sources;
  do not widen the area.
- **B:** propose a list from the inputs below, each charter with its `rationale`; the tester accepts or edits it.
- **variant C:** choose with the same inputs and rules; nobody accepts the list, so keep the total minutes within the
  order's budget and prefer the rotation rules strictly.

## Rotation (against the pesticide paradox)

Read `python3 qa.py explore coverage` first (areas least recently explored first, critical paths with their age):

1. Prefer areas never explored or explored longest ago.
2. Keep every critical path within `explore.critical_path_max_age_days`: a stale one gets a short sweep charter.
3. In an area explored before, change at least one of: the heuristic, the data variant, the entry point, the account
   type. Never repeat a session's heuristic and data in the same area on the same build.
4. Follow recent findings and defects into neighbouring screens rather than the same screen.

## Smoke preset

With `--preset smoke` the order names `impact.json`: first one charter per directly changed area (the changed screens
and their entry points, short time boxes), then one short sweep per critical path (10 to 15 minutes each). Areas only
reached through a shared component come after the changed areas.

## Never

No expected value without a source (rule 58); no charter that needs a forbidden action unless the tester allowed it;
no simulator or emulator target; no account identifiers in the plan.
