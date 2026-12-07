# Exploration phase 2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Agent exploratory sessions (charters) on the physical iPhone and Android phone inside explore runs, with the
variant A, B or C chosen at session start, a project exploration log with a coverage summary, a smoke preset, and agent
findings that become defect drafts only after the tester reproduced them.

**Architecture:** Mobile charters reuse the web charter path end to end: `exec charter` queues a charter batch,
`exec_queue.write_order` renders a mobile charter order, the `exec-ios`/`exec-android` pane explores through
agent-device and writes `charters[]`, and `state._merge_charter` writes `exploration/` plus one row of
`ledger/exploration.jsonl`. `qa.py explore` gains `scope` (variant, smoke preset), `coverage` (log summary) and
`promote` (a reproduced candidate becomes `findings/F-<n>.json`, so the phase 1 Reporter path writes the draft).

**Tech Stack:** Python 3.11+ standard library, pytest (`.venv/bin/python -m pytest`), JSON Schema (`jsonschema_lite`),
Markdown skills.

**Spec:** `docs/harness/specs/2026-12-07-exploration-mode-design.md`, phase P2 only: sections 7.3 (G3), 7.4 (G4), 7.6
(G6), 7.7 (G7), the explore budget of 7.1, constraints in 5 and decisions in 10.

## Global Constraints

- Every file here is `[core]`; the work happens in the template repository, delivered with `python3 qa.py upgrade`.
- Version `0.7.3` (exploration is still build step 7; `0.8.0` belongs to build step 8).
- No sessions on the iOS simulator or the Android emulator; executors never install apps.
- Findings are candidates: no draft until the tester reproduced one (rule 22); then the Reporter writes the draft from
  the finding as in phase 1.
- Forbidden actions default list, verbatim: completing a payment, deleting an account, changing an account's email or
  sign-in, sending a message in the support chat, changing consent for a real person. Redeeming rewards and spending
  loyalty points are allowed. Enforcement is the executor's instruction only, no hook (section 10, rule 24 exception).
- Limits: the charter's time box plus 20%; tool calls 30 plus a per-minute allowance of the time box; the run budget at
  every batch boundary (rule 44).
- No new roles (7.8). The exploration log is written by the merge script, never by a model.
- Choosing variant C is the tester's decision for that run, recorded with `python3 qa.py state consent`.
- Core files never name the project (contamination test); skills in `SKILLS` of `tests/test_skills_content.py` stay at
  most 180 lines (long material goes to `references/`).
- `scripts/guards.py` changes are a patch the tester applies and commits (deny rule anchored to the session directory).

## Review Focus

1. Variant C without its consent, or a variant change after the plan was accepted: refused with the command that fixes
   it. Test: `test_scope_refuses_c_without_consent_and_changes_after_acceptance` (Task 1).
2. A mobile charter result whose finding has no `steps` or `attempts`: the merge refuses the whole result and names the
   field. Test: `test_mobile_charter_finding_needs_steps_and_attempts` (Task 4).
3. Promoting a candidate twice, an unknown candidate, or one whose evidence masking deleted: refused, refused, and the
   finding lists the missing file under `deleted` and asks for attachments.
   Test: `test_promote_refuses_twice_and_unknown_and_reports_missing_evidence` (Task 6).
4. Coverage with no log, an empty log or a malformed line: every critical path reported as never explored and stale, the
   malformed line counted, no crash. Test: `test_coverage_survives_missing_and_malformed_log` (Task 5).
5. A charter's `allowed_actions` naming an action outside the forbidden list: the order is refused; a valid one is
   removed from the order's forbidden list. Test: `test_allowed_actions_must_come_from_the_forbidden_list` (Task 2).

---

### Task 1: Explore budget, scope command and variant gate

**Files:**
- Modify: `config/project.schema.json`, `config/project.defaults.json` (block `explore`; key `exec.mobile_charter_tool_calls_per_minute`)
- Modify: `config/run.schema.json` (optional `explore` object)
- Modify: `scripts/run_folder.py` (`create_run`: explore budget)
- Modify: `scripts/state.py` (new `set_explore_scope`; `accept_plan` gate)
- Modify: `scripts/explore_intake.py` (new `scope`; `main` op `scope`)
- Test: `tests/test_explore_scope.py` (new)

**Interfaces:**
- Consumes: `run_folder.create_run(root, mode="explore")`, `state.has_consent(run, action)`, `state.accept_plan`.
- Produces:
  - profile `explore`: `{"budget": {"tokens","cost_usd","minutes"} | null (null: run_budget), "forbidden_actions": [str],
    "critical_path_max_age_days": int (default 14)}`; `exec.mobile_charter_tool_calls_per_minute` (int 1-20, default 3).
  - run.json `explore`: `{"variant": "A"|"B"|"C", "preset": "smoke"|null, "base": str|null, "by": str, "at": iso}`.
  - `state.set_explore_scope(run_dir: Path, scope: dict, root: Path = ROOT) -> dict` (under the state lock).
  - `explore_intake.scope(run_dir, variant: str, by: str, preset: str | None = None, base: str | None = None, root=ROOT) -> dict`.
  - Consent action name `explore-variant-c`.

- [ ] **Step 1: Write the failing tests** in `tests/test_explore_scope.py`:

```python
def test_explore_run_uses_the_explore_budget(deployed):
    set_profile(deployed, explore={"budget": {"tokens": 1000, "cost_usd": 2, "minutes": 30}})
    run = read_json(run_folder.create_run(deployed, mode="explore") / "run.json")
    assert run["budget"]["limits"] == {"tokens": 1000, "cost_usd": 2, "minutes": 30}

def test_explore_budget_defaults_to_run_budget(deployed):
    run = read_json(run_folder.create_run(deployed, mode="explore") / "run.json")
    assert run["budget"]["limits"] == profile.load(deployed)["run_budget"]

def test_scope_records_the_variant_and_the_smoke_preset(explore_run, deployed):
    got = explore_intake.scope(explore_run, "B", "Tester", preset="smoke", base="abc123", root=deployed)
    assert (got["variant"], got["preset"], got["base"], got["by"]) == ("B", "smoke", "abc123", "Tester")
    assert read_json(explore_run / "run.json")["explore"]["variant"] == "B"
    with pytest.raises(HarnessError, match="--base"):
        explore_intake.scope(explore_run, "B", "Tester", preset="smoke", root=deployed)
    with pytest.raises(HarnessError, match="--preset smoke"):
        explore_intake.scope(explore_run, "B", "Tester", base="abc123", root=deployed)

def test_scope_refuses_c_without_consent_and_changes_after_acceptance(explore_run, deployed):
    with pytest.raises(HarnessError, match="state consent .* --action explore-variant-c"):
        explore_intake.scope(explore_run, "C", "Tester", root=deployed)
    state.add_consent(explore_run, "explore-variant-c", "variant C for this run", "Tester", root=deployed)
    assert explore_intake.scope(explore_run, "C", "Tester", root=deployed)["variant"] == "C"
    # merge a charter-only plan proposal and accept it, then:
    with pytest.raises(HarnessError, match="plan is accepted"):
        explore_intake.scope(explore_run, "A", "Tester", root=deployed)

def test_accept_plan_in_an_explore_run_needs_the_scope_first(explore_run, deployed):
    # merge a charter-only plan proposal (cases: [], one charter), then:
    with pytest.raises(HarnessError, match="python3 qa.py explore scope"):
        state.accept_plan(explore_run, "Tester", deployed)
```

Use the existing helpers (`set_profile`, the plan proposal fixtures of `tests/conftest.py`); a charter-only proposal
helper goes into `tests/conftest.py` as `charter_plan_payload(charters)` for Tasks 2 and 4.

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_explore_scope.py -q --no-cov -p no:cacheprovider`
Expected: FAIL (`explore_intake.scope` missing; budget equals run_budget in the first test).

- [ ] **Step 3: Implement** the schema blocks and defaults (forbidden list verbatim from Global Constraints);
`create_run` takes `explore.budget` for kind `explore` when set; `scope` validates variant in `{"A","B","C"}`, preset only
`smoke` with `base` (and `base` only with the preset), C only with `has_consent(run, "explore-variant-c")`, refuses once
`plan.json` is accepted, and writes through `state.set_explore_scope`; `accept_plan` refuses in an explore run without
`run["explore"]` and stores `plan["variant"]`; `main` op `scope <run> --variant --by [--preset --base]`.

- [ ] **Step 4: Run the tests and the neighbours**

Run: `.venv/bin/python -m pytest tests/test_explore_scope.py tests/test_explore_run.py tests/test_explore_intake.py tests/test_run_folder_and_state.py -q --no-cov -p no:cacheprovider -n auto`
Expected: PASS.

- [ ] **Step 5: Commit** `feat(core): explore budget, explore scope with variants and the smoke preset (exploration P2)`.

### Task 2: Mobile charter batches and orders

**Files:**
- Modify: `config/plan.schema.json` (charter: optional `critical_path`, `heuristics`, `allowed_actions`, `rationale`)
- Modify: `scripts/exec_queue.py` (`queue_charter`, `write_order`, `_limits`, `render_order`)
- Modify: `scripts/exec_cli.py` (`exec charter` help text)
- Modify: `scripts/validate_orders.py` only if gate 21 refuses a mobile charter order
- Test: `tests/test_mobile_charter.py` (new)

**Interfaces:**
- Consumes: Task 1 profile keys (`explore.forbidden_actions`, `exec.mobile_charter_tool_calls_per_minute`).
- Produces:
  - `queue_charter(run_dir, charter_id, platform, root, minutes)` accepts `ios` and `android` when the run has the
    platform; batch `executor: exec-<platform>`, `kind: charter`.
  - Mobile charter order JSON: `kind: "charter"`, `cases: []`, `charter: {...plan charter, time_box_minutes}`,
    `forbidden_actions: [str]` (profile list minus the charter's `allowed_actions`), `accounts` from the charter,
    `cleanup: true`.
  - `MOBILE_CHARTER_CALLS_PER_MINUTE = 3` in `exec_queue.py`.

- [ ] **Step 1: Write the failing tests** in `tests/test_mobile_charter.py` (fixture: an explore run with variant B,
an accepted charter-only plan `CH-1` of 30 minutes on ios, the iPhone reserved with `FakeDevice`):

```python
def test_a_charter_queues_on_a_phone(chartered, deployed):
    batch = exec_queue.queue_charter(chartered, "CH-1", "ios", deployed)
    assert (batch["executor"], batch["kind"], batch["cases"]) == ("exec-ios", "charter", [])
    with pytest.raises(HarnessError, match="not a platform of this run"):
        exec_queue.queue_charter(chartered, "CH-1", "android", deployed)

def test_the_mobile_charter_order_carries_box_limits_forbidden_actions_and_cleanup(chartered, deployed):
    batch = exec_queue.queue_charter(chartered, "CH-1", "ios", deployed)
    order = exec_queue.write_order(chartered, batch["id"], deployed)
    assert order["kind"] == "charter" and order["charter"]["time_box_minutes"] == 30 and order["cleanup"] is True
    assert order["limits"]["minutes"] == 36.0 and order["limits"]["tool_calls"] == 30 + 3 * 30
    assert "completing a payment" in order["forbidden_actions"]
    text = (chartered / f"orders/{Path(order['result_path']).stem}.md").read_text()
    assert "exploratory session (skill section Charter)" in text and "--charter CH-1" in text
    assert "Forbidden actions" in text and "not_checked" in text

def test_allowed_actions_must_come_from_the_forbidden_list(chartered_with, deployed):
    run = chartered_with(allowed_actions=["completing a payment"])  # fixture factory: CH-1 with these allowed actions
    order = exec_queue.write_order(run, exec_queue.queue_charter(run, "CH-1", "ios", deployed)["id"], deployed)
    assert "completing a payment" not in order["forbidden_actions"]
    run = chartered_with(allowed_actions=["flying a drone"])
    with pytest.raises(HarnessError, match="flying a drone"):
        exec_queue.write_order(run, exec_queue.queue_charter(run, "CH-1", "ios", deployed)["id"], deployed)
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_mobile_charter.py -q --no-cov -p no:cacheprovider`
Expected: FAIL with "Charter batches run on web in core 0.7.0".

- [ ] **Step 3: Implement.** `queue_charter`: drop the web-only refusal. `write_order` for a mobile `kind: charter`
batch: the plan charter (with the batch's `minutes` when set), `forbidden_actions`, the charter's accounts (locked like
case accounts), `cleanup: true`. `_limits`: a mobile charter uses `exec.mobile_charter_tool_calls_per_minute`.
`render_order`: a charter section mirroring `render_web_order` (goal, area, time box, data, accounts, hypotheses with
sources) plus "Forbidden actions (stop before them; record the hypothesis as not_checked with why)" and Outputs naming
`python3 qa.py device shot|tree|record <run> --platform <p> --charter CH-<n>` (Task 3), `charters[]` with each finding's
`steps`, `attempts` (replay the steps once: "2 of 2") and evidence, and the session's `screens`, `entry_points`,
`accounts`, `data_variants`, `heuristics` (Task 4).

- [ ] **Step 4: Run the tests and the neighbours**

Run: `.venv/bin/python -m pytest tests/test_mobile_charter.py tests/test_exec_queue.py tests/test_step7_web.py -q --no-cov -p no:cacheprovider -n auto`
Expected: PASS.

- [ ] **Step 5: Commit** `feat(core): charter batches and orders on phones (exploration P2)`.

### Task 3: Charter evidence on the device

**Files:**
- Modify: `scripts/evidence_names.py` (`CHARTER`, `ITEM`)
- Modify: `scripts/exec_cli.py` (`device shot|tree|record`: `--case` or `--charter`, exactly one)
- Modify: `scripts/devices.py` only where it checks the item against `CASE`
- Test: `tests/test_evidence_names.py`, `tests/test_device_charter_evidence.py` (new)

**Interfaces:**
- Produces: `CHARTER = re.compile(r"CH-[1-9][0-9]*")`; `ITEM = CASE|FINDING|CHARTER`; evidence
  `screenshots/CH-<n>-<run_id>-<platform>-<label>.png` and the same stem for trees and recordings.
- `case_of`, `platform_of`, `belongs` stay case-only (as in phase 1).

- [ ] **Step 1: Write the failing tests**

```python
def test_charter_ids_name_evidence():
    assert evidence_names.stem("CH-2", RUN, "ios", "basket") == f"CH-2-{RUN}-ios-basket"
    assert evidence_names.case_of(f"CH-2-{RUN}-ios-basket.png") is None

def test_device_shot_takes_a_charter(chartered_with_device, deployed):
    path = devices.shot(chartered_with_device, "ios", "CH-1", "basket", deployed, runner=fake_runner)
    assert path.name.startswith(f"CH-1-{chartered_with_device.name}-ios-basket")

def test_device_shot_needs_exactly_one_of_case_or_charter():
    # parse "device shot <run> --platform ios --label x" and with both --case and --charter: SystemExit
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_evidence_names.py tests/test_device_charter_evidence.py -q --no-cov -p no:cacheprovider`
Expected: FAIL (`CH-2` refused by `stem`).

- [ ] **Step 3: Implement** the pattern, the mutually exclusive required `--case/--charter` group for `shot`, `tree`
and `record`, and pass the item through.

- [ ] **Step 4: Run the tests and the device neighbours**

Run: `.venv/bin/python -m pytest tests/test_evidence_names.py tests/test_device_charter_evidence.py tests/test_devices.py -q --no-cov -p no:cacheprovider -n auto`
Expected: PASS.

- [ ] **Step 5: Commit** `feat(core): charter evidence on phones (exploration P2)`.

### Task 4: Mobile charter results and the exploration log

**Files:**
- Modify: `config/exec-result.schema.json` (charter item: optional `screens`, `entry_points`, `accounts`,
  `data_variants`, `heuristics` (arrays of strings); finding: optional `steps` (array, minItems 1), `attempts`
  (pattern `^[1-9][0-9]* of [1-9][0-9]*$`))
- Modify: `scripts/state.py` (`_merge_charter`, `_render_exploration`)
- Create: `scripts/explore_log.py`
- Test: `tests/test_explore_log.py` (new)

**Interfaces:**
- Consumes: Task 2 batches and orders; Task 1 `run["explore"]`.
- Produces:
  - `explore_log.LOG = "ledger/exploration.jsonl"`.
  - `explore_log.row(run: dict, batch: dict, session: dict, platform: str, charter: dict | None, build: str | None) -> dict`
    with keys `date, run, trigger, variant, platform, build, charter, area, critical_path, screens, entry_points,
    accounts, data_variants, heuristics, hypotheses ({confirmed, refuted, not_checked} counts), candidates, minutes,
    cost_usd` (`trigger` is `run["trigger"]` or `"task"`; `variant` from `run["explore"]` or null; `cost_usd` null).
  - `explore_log.append(root: Path, row: dict) -> None` (one JSON line, file created on first use).
  - Candidate IDs `CH-<n>-<platform>-<k>` (k = 1-based finding index), shown in `exploration.md` and listed in the row.

- [ ] **Step 1: Write the failing tests** (fixture: the Task 2 fixture with a written ios charter order and evidence
files created under `screenshots/` and `recordings/`):

```python
def test_mobile_charter_merge_writes_exploration_and_one_log_row(ordered_charter, deployed):
    write_result(ordered_charter, charters=[session(findings=[finding(steps=["Open Rewards"], attempts="2 of 2")])])
    got = state.merge_result(ordered_charter, result_path, deployed)
    assert got["kind"] == "charter" and got["findings"] == 1
    rows = [json.loads(l) for l in (deployed / "ledger/exploration.jsonl").read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["candidates"] == ["CH-1-ios-1"] and rows[0]["variant"] == "B"
    assert rows[0]["trigger"] == "attended" and rows[0]["hypotheses"]["confirmed"] == 1
    assert "CH-1-ios-1" in (ordered_charter / "exploration.md").read_text()

def test_mobile_charter_finding_needs_steps_and_attempts(ordered_charter, deployed):
    write_result(ordered_charter, charters=[session(findings=[finding(steps=None, attempts=None)])])
    with pytest.raises(HarnessError, match="steps.*attempts"):
        state.merge_result(ordered_charter, result_path, deployed)
    assert not (deployed / "ledger/exploration.jsonl").exists()

def test_web_charter_merge_logs_a_task_row(web_charter_run, deployed):  # the build step 7 web charter fixtures
    state.merge_result(web_charter_run, web_result_path, deployed)  # a web finding without steps or attempts
    row = json.loads((deployed / "ledger/exploration.jsonl").read_text().splitlines()[-1])
    assert (row["trigger"], row["variant"], row["platform"]) == ("task", None, "web")
```

The merge entry point is `state.merge_result(run_dir, result_path, root)`; the web charter fixtures are in `tests/test_step7_web.py`.

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_explore_log.py -q --no-cov -p no:cacheprovider`
Expected: FAIL (`scripts.explore_log` missing).

- [ ] **Step 3: Implement** the schema fields; in `_merge_charter`, for `ios`/`android` refuse a finding without
`steps` or `attempts` before anything is written, then after `exploration/` is written call
`explore_log.append(root, explore_log.row(...))` once per session; `_render_exploration` prints each finding's
candidate ID.

- [ ] **Step 4: Run the tests and the merge neighbours**

Run: `.venv/bin/python -m pytest tests/test_explore_log.py tests/test_mobile_charter.py tests/test_step7_web.py -q --no-cov -p no:cacheprovider -n auto`
Expected: PASS.

- [ ] **Step 5: Commit** `feat(core): mobile charter results and the exploration log (exploration P2)`.

### Task 5: Coverage summary

**Files:**
- Modify: `scripts/explore_log.py` (`coverage`, `render`)
- Modify: `scripts/explore_intake.py` (`main` op `coverage`, no run argument)
- Test: `tests/test_explore_log.py`

**Interfaces:**
- Consumes: Task 4 rows; profile `critical_paths` names and `explore.critical_path_max_age_days`.
- Produces:
  - `explore_log.coverage(root: Path, data: dict, now: datetime | None = None) -> dict` with `as_of`,
    `areas: [{area, sessions, last, last_build, heuristics, data_variants}]` (sorted by `last`, oldest first),
    `critical_paths: [{name, last, age_days, stale}]` (`stale` when never explored or older than the maximum age),
    `skipped_lines: int`.
  - `explore_log.render(cov: dict) -> str`; `python3 qa.py explore coverage` prints it (rule 52: the Planner's numbers).

- [ ] **Step 1: Write the failing tests**

```python
def test_coverage_counts_areas_and_ages_critical_paths(deployed):
    append rows: area "basket" on 2026-12-01 and 2026-12-05 (critical_path "Purchase"), area "loyalty" on 2026-11-01
    cov = explore_log.coverage(deployed, data_with(critical_paths=["Purchase", "Sign-in"], max_age=14), now=DEC_7)
    assert [a["area"] for a in cov["areas"]] == ["loyalty", "basket"] and cov["areas"][1]["sessions"] == 2
    paths = {p["name"]: p for p in cov["critical_paths"]}
    assert paths["Purchase"]["age_days"] == 2 and paths["Purchase"]["stale"] is False
    assert paths["Sign-in"]["last"] is None and paths["Sign-in"]["stale"] is True

def test_coverage_survives_missing_and_malformed_log(deployed):
    assert explore_log.coverage(deployed, data, now=DEC_7)["areas"] == []
    (deployed / "ledger/exploration.jsonl").write_text('{"area": "x", "date": "2026-12-01T00:00:00Z"}\nnot json\n')
    cov = explore_log.coverage(deployed, data, now=DEC_7)
    assert cov["skipped_lines"] == 1 and all(p["stale"] for p in cov["critical_paths"])
```

- [ ] **Step 2: Run them to verify they fail** — Run: `.venv/bin/python -m pytest tests/test_explore_log.py -q --no-cov -p no:cacheprovider`; Expected: FAIL (`coverage` missing).

- [ ] **Step 3: Implement** `coverage`, `render` and the `coverage` op.

- [ ] **Step 4: Run the tests** — same command; Expected: PASS.

- [ ] **Step 5: Commit** `feat(core): exploration coverage summary (exploration P2)`.

### Task 6: Promote a reproduced candidate to a finding

**Files:**
- Modify: `scripts/explore_intake.py` (`promote`; `main` op `promote`)
- Test: `tests/test_explore_promote.py` (new)

**Interfaces:**
- Consumes: `exploration/CH-<n>-<platform>.json` (Task 4), `_questions`, `_write`, `_next_number` (phase 1).
- Produces: `explore_intake.promote(run_dir, candidate: str, reproduced_by: str, root=ROOT) -> dict` creating
  `findings/F-<n>.json` with the phase 1 keys plus `found_by: "agent"`, `candidate`, `reproduced_by`, `reproduced_at`,
  `expected_source`; `answers.steps` = the steps joined with " > ", `answers.frequency` = `attempts`; `files` = the
  finding's evidence that exists, the rest under `deleted` with reason "missing at promotion".
  CLI: `python3 qa.py explore promote <run> --candidate CH-<n>-<platform>-<k> --reproduced-by <tester>`.

- [ ] **Step 1: Write the failing tests**

```python
def test_promote_turns_a_candidate_into_a_finding(merged_charter, deployed):
    f = explore_intake.promote(merged_charter, "CH-1-ios-1", "Tester", deployed)
    assert (f["id"], f["found_by"], f["candidate"], f["reproduced_by"]) == ("F-1", "agent", "CH-1-ios-1", "Tester")
    assert f["answers"]["steps"] == "Open Rewards > Scroll to Ways to earn" and f["answers"]["frequency"] == "2 of 2"
    assert f["platform"] == "ios" and f["questions"] == []  # provenance exists in the fixture

def test_promote_refuses_twice_and_unknown_and_reports_missing_evidence(merged_charter, deployed):
    explore_intake.promote(merged_charter, "CH-1-ios-1", "Tester", deployed)
    with pytest.raises(HarnessError, match="already F-1"):
        explore_intake.promote(merged_charter, "CH-1-ios-1", "Tester", deployed)
    for bad in ("CH-1-ios-9", "CH-7-ios-1", "F-1"):
        with pytest.raises(HarnessError):
            explore_intake.promote(merged_charter, bad, "Tester", deployed)
    # delete the screenshot of candidate CH-1-ios-2, then promote it:
    f = explore_intake.promote(merged_charter, "CH-1-ios-2", "Tester", deployed)
    assert f["deleted"][0]["reason"] == "missing at promotion" and "attachments" in f["questions"]
```

- [ ] **Step 2: Run them to verify they fail** — Run: `.venv/bin/python -m pytest tests/test_explore_promote.py -q --no-cov -p no:cacheprovider`; Expected: FAIL (`promote` missing).

- [ ] **Step 3: Implement** `promote` (explore runs only, candidate pattern
`CH-[1-9][0-9]*-(ios|android|web)-[1-9][0-9]*`, text masked by phase 1's `_write`) and the op.

- [ ] **Step 4: Run the tests and phase 1's** — Run: `.venv/bin/python -m pytest tests/test_explore_promote.py tests/test_explore_intake.py tests/test_defect_link.py -q --no-cov -p no:cacheprovider -n auto`; Expected: PASS.

- [ ] **Step 5: Commit** `feat(core): promote a reproduced agent finding (exploration P2)`.

### Task 7: Guard protects the exploration log (tester's patch, run last)

**Files:**
- Modify: `scripts/guards.py` (state names: `ledger/(executions|consents|exploration)\.jsonl` wherever phase 0.7.1 listed the two)
- Test: `tests/test_guards.py`

- [ ] **Step 1: Write the failing test**

```python
def test_exploration_log_is_guarded_state(deployed):
    log = str(deployed / "ledger/exploration.jsonl")
    assert denied(call(deployed, "Write", {"file_path": log, "content": "{}"}), "state file")
    assert denied(call(deployed, "Bash", {"command": "echo x >> ledger/exploration.jsonl"}))
```

- [ ] **Step 2: Run it to verify it fails** — Run: `.venv/bin/python -m pytest tests/test_guards.py::test_exploration_log_is_guarded_state -q --no-cov -p no:cacheprovider`; Expected: FAIL.
- [ ] **Step 3: Write the patch** in the plan's workspace (hunks ending with a non-empty context line), `git apply --check` it, and hand the tester one command that applies it, runs `tests/test_guards.py tests/test_step3_guards.py` and commits `scripts/guards.py` with the test.
- [ ] **Step 4: After the tester's commit run** `.venv/bin/python -m pytest tests/test_guards.py tests/test_step3_guards.py -q --no-cov -p no:cacheprovider -n auto`; Expected: PASS.

### Task 8: Procedures and documents

**Files:**
- Modify: `.claude/skills/qa-exec-mobile/SKILL.md` (new step **Charter**, mirroring qa-exec-web step 7)
- Modify: `.claude/skills/qa-explore/SKILL.md` (agent sessions: variant question, scope, Planner order, acceptance,
  queue, drive, merge, candidates, reproduction, promote, Reporter; smoke preset; coverage)
- Create: `.claude/skills/qa-test-design/references/exploration-charters.md`; Modify: `.claude/skills/qa-test-design/SKILL.md` (one pointer, still at most 180 lines)
- Modify: `tests/test_skills_content.py` (QA_COMMANDS gains `exec`, `impact` if the skills name them; content test below)
- Modify: `README.md` (explore section), `CHANGELOG.md` (`## 0.7.3 (<date>, exploration phase 2: agent sessions on phones)`),
  `VERSION` (`0.7.3`), `docs/harness/decision-log.md` (row: forbidden actions enforced by the executor's instruction
  only, the rule 24 exception the tester accepted on 2026-12-07)

- [ ] **Step 1: Write the failing content test**

```python
def test_exploration_p2_procedures_name_their_commands():
    explore = skill_text("qa-explore")
    for text in ("explore scope <run> --variant", "--action explore-variant-c", "exec charter <run>",
                 "explore promote <run> --candidate", "explore coverage", "impact <run> --base"):
        assert text in explore, text
    mobile = (REPO / ".claude/skills/qa-exec-mobile/SKILL.md").read_text()
    assert "**Charter**" in mobile and "--charter CH-<n>" in mobile and "attempts" in mobile
    assert "Forbidden actions" in mobile or "forbidden actions" in mobile
    design = (REPO / ".claude/skills/qa-test-design/references/exploration-charters.md").read_text()
    for text in ("rotation", "critical_path", "smoke", "variant C", "rationale"):
        assert text in design, text
```

- [ ] **Step 2: Run it to verify it fails** — Run: `.venv/bin/python -m pytest tests/test_skills_content.py -q --no-cov -p no:cacheprovider`; Expected: FAIL.

- [ ] **Step 3: Write the procedures.** qa-exec-mobile **Charter**: explore the goal and area through agent-device
within the time box, one hypothesis at a time; `confirmed`/`refuted` only with evidence, else `not_checked` with why;
each finding with exact steps, a screenshot and a recording from `device shot|record --charter`, the source of the
expectation, a severity proposal; replay the steps once for `attempts`; stop before a forbidden action and record it as
`not_checked`; cleanup restores what the session changed. qa-explore: ask variant, platforms, number of sessions,
minutes per session and budget at the start; A (the tester's words become a Planner charter, the tester accepts), B
(the Planner proposes from `explore coverage`, `impact` with the smoke preset, critical paths, recent findings and
defects, `config/areas.json` and app knowledge, each charter with its `rationale`; the tester accepts or edits), C
(consent `explore-variant-c`, then `explore scope`, the plan accepted under that consent, the budget a hard cap);
candidates go to the tester, who reproduces; `explore promote` and the phase 1 steps follow. The reference file holds the
rotation rules (prefer unexplored areas, vary heuristics, data and entry points against the log, keep every critical path
within `explore.critical_path_max_age_days`), the smoke rule (changed areas from `impact.json` first, then one short
sweep per critical path) and the charter fields (`critical_path`, `heuristics`, `allowed_actions`, `rationale`).

- [ ] **Step 4: Run the full suite** — Run: `.venv/bin/python -m pytest -q -p no:cacheprovider -n auto --no-cov`;
Expected: PASS except the known sandbox-bound failures.

- [ ] **Step 5: Commit** `docs(core): exploration phase 2 procedures and documents; 0.7.3`.

## Delivery (the tester decides each step)

1. Final whole-branch review, then merge to `main` and push the template.
2. In the deployment: clean tree, `python3 qa.py upgrade`, `python3 qa.py doctor`.
3. First real use: one attended explore run with variant B on the iPhone, one 15-minute charter; check the order, the
   evidence names, the merge, the log row, `explore coverage` and one promotion through to a validated draft.
