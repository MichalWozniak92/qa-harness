# Exploration Mode, Phase 1 (Ticketless Run and Tester Intake): Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A run kind `explore` that needs no issue key, and an intake that turns the tester's inbox folders (a title
and attachments) into findings with masked evidence, open questions and a Reporter-ready source for a defect draft.

**Architecture:** `run_folder.create_run` learns mode/kind `explore` (folder `runs/explore/<run_id>/`); the guards
treat that folder like any run folder. A new module `scripts/explore_intake.py` (reached as `qa.py explore`) copies
`exploration-inbox/<title>/` into the run under evidence names with finding IDs `F-<n>`, masks test account
identifiers with `account_mask.mask_run`, and writes `findings/F-<n>.json`. Evidence names, recording frames and
`defect link` accept a finding ID; the superagent's procedure `qa-explore` and the Reporter's `qa-bug-report` use it.

**Tech Stack:** Python 3 standard library, argparse, JSON Schema files in `config/`, pytest (`.venv/bin/python -m pytest`).

**Spec:** `docs/harness/specs/2026-12-07-exploration-mode-design.md` (sections 7.1 and 7.2; phase P1 in section 8).
Task 6 copies it into the template from the deployment draft, with project names removed.

## Global Constraints

- Work in the template repository on a feature branch `feat/exploration-p1`; deployments get it through
  `python3 qa.py upgrade`. Version `0.7.2` (a fix within build step 7; 0.8.0 belongs to build step 8).
- Changes to `scripts/guards.py` go through a patch the tester reviews, applies and commits (the deployment session's
  deny rule and guard block edits of it). Other commits follow the tester's 0.7.1 decision: `--no-verify` only after
  the pre-commit test command shows no failure outside the known sandbox-bound ones; confirm it again at execution.
- Mode `explore` maps to kind `explore`; steps in this order: `scope` "Scope: platforms, variant, budget, trigger",
  `prepare` "Preparation: provenance, devices, environment check", `explore` "Exploration: tester intake and agent
  sessions", `triage` "Triage: reproduction of agent findings, defect drafts", `close` "Closure: cleanup, knowledge,
  exploration log". Owners: superagent, superagent, superagent, superagent, superagent.
- Folder `<artifact_root>/explore/<run_id>/`; `run.json` has `issue: null` and `trigger: "attended"`
  (schema enum `attended`, `nightly`; optional, so older runs stay valid).
- The explore run's budget is the profile's `run_budget` (no new profile key in P1).
- One active attended explore run at a time unless `--parallel`.
- Finding IDs `F-<n>`, `n` from 1 within a run (`F-[1-9][0-9]*`).
- Inbox `exploration-inbox/` at the harness root, a `[project]` path ignored by git; one folder per finding, the
  folder name is the title verbatim; optional `note.txt` with free text and recognised lines (case-insensitive
  prefix) `platform:`, `build:`, `frequency:`, `steps:`, `expected:`.
- Routing by suffix (case-insensitive): `.png .jpg .jpeg` to `screenshots/`, `.mp4 .mov` to `recordings/`,
  `.log .txt` (except `note.txt`) to `logs/`; any other file is not copied and is listed as refused.
- Evidence file names `F-<n>-<run_id>-<platform>-<label><suffix>` through `evidence_names.stem`; the label is the
  source file stem made ASCII (`unicodedata` NFKD, non-ASCII dropped), lowercased, runs of other characters to `-`,
  at most 40 characters, unique within the finding (`-2`, `-3`, ... on a clash).
- Imported inbox folders move to `exploration-inbox/imported/<run_id>/<title>/`; nothing is deleted.
- With no platform known at import, a finding's files are copied to `findings/F-<n>/` under their labels (evidence
  names need a platform); answering `platform` moves them to the evidence folders under evidence names.
- Open questions per finding, in this order: `platform` (not in the note, not in a file name and the profile has more
  than one mobile platform), `attachments` (no file copied or all deleted by masking), `steps` (no recording and no
  `steps:` line), `frequency` (no `frequency:` line), `build` (no `build-provenance.json` in the run and no `build:`
  line).
- Run state changes only through `scripts/state.py` functions (rule 61); findings files are written by the intake
  script only.
- English in code, docs, messages and skills.

## Review Focus

1. A title with spaces, diacritics or 200 characters becomes a safe label while the title stays verbatim.
   Test: `test_titles_with_diacritics_and_spaces_give_safe_labels` (Task 4).
2. Running the import twice, or on a missing or empty inbox, never duplicates findings and says what happened.
   Test: `test_import_twice_and_empty_inbox_add_nothing` (Task 4).
3. Two source files whose labels collide (`screen 1.png`, `screen-1.png`) both survive under unique names.
   Test: `test_colliding_labels_get_unique_names` (Task 4).
4. Masking deletes an attachment it cannot mask: the finding drops that path, lists it with the reason and asks for
   attachments when none is left. Test: `test_masking_deletions_update_the_finding` (Task 4).
5. Unsupported files (`.heic`, `.zip`) are refused and reported, never copied.
   Test: `test_unsupported_files_are_refused_and_listed` (Task 4).

---

### Task 1: Run kind `explore`

**Files:**
- Modify: `config/run-steps.json` (kind `explore`, mode `explore`), `config/run.schema.json` (`kind` and `mode`
  enums, optional `trigger`), `scripts/run_folder.py` (`create_run`)
- Test: `tests/test_explore_run.py` (create)

**Interfaces:**
- Consumes: nothing new.
- Produces: `run_folder.EXPLORE_DIR = "explore"`; `create_run(root, issue=None, mode="explore", ...)` returns
  `<artifact_root>/explore/<run_id>`; `run.json` fields `kind == "explore"`, `issue is None`, `trigger == "attended"`.

- [ ] **Step 1: Write the failing tests** (fixture `deployed` from `tests/conftest.py`):

```python
def test_explore_run_needs_no_issue_and_lives_under_explore(deployed):
    run = run_folder.create_run(deployed, mode="explore")
    data = json.loads((run / "run.json").read_text())
    assert run.parent.name == "explore" and run.parent.parent == deployed / "runs"
    assert (data["kind"], data["mode"], data["issue"], data["trigger"]) == ("explore", "explore", None, "attended")
    assert [s["id"] for s in data["steps"]] == ["scope", "prepare", "explore", "triage", "close"]
    assert not list(run.glob("task-*-test-plan.md"))

def test_explore_run_refuses_an_issue_key(deployed):
    with pytest.raises(HarnessError, match="no issue key"):
        run_folder.create_run(deployed, "QAT-1", mode="explore")

def test_one_attended_explore_run_at_a_time(deployed):
    run_folder.create_run(deployed, mode="explore")
    with pytest.raises(HarnessError, match="explore run"):
        run_folder.create_run(deployed, mode="explore")
    assert run_folder.create_run(deployed, mode="explore", allow_parallel=True)

def test_explore_run_resolves_by_run_id_and_closes_with_close(deployed):
    run = run_folder.create_run(deployed, mode="explore")
    assert run_folder.resolve_run(deployed, run.name) == run.resolve()
    for step in ("scope", "prepare", "explore", "triage", "close"):
        state.set_step(run, step, "done", root=deployed)
    assert state.load(run, "run.json", deployed)["status"] == "closed"

def test_older_runs_without_trigger_stay_valid(run_dir, deployed):
    data = json.loads((run_dir / "run.json").read_text())
    assert "trigger" not in data and state.load(run_dir, "run.json", deployed)
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_explore_run.py -q --no-cov -p no:cacheprovider`
Expected: FAIL (`Unknown mode 'explore'`).

- [ ] **Step 3: Implement**: the kind and mode in `config/run-steps.json` with the steps from Global Constraints;
  `explore` in both enums of `config/run.schema.json` and an optional `"trigger": {"enum": ["attended", "nightly"]}`;
  in `create_run`: for kind `explore` refuse an issue (`HarnessError("An explore run has no issue key")`), skip the
  issue requirement, apply the `run_budget` check as for `TASK_MODES`, refuse a second active attended explore run
  unless `allow_parallel` (message names "explore run" and the existing folder), use folder `base / EXPLORE_DIR /
  run_id`, and set `trigger: "attended"` in `run.json` for this kind only.

- [ ] **Step 4: Run the tests to verify they pass**, then the neighbours:

Run: `.venv/bin/python -m pytest tests/test_explore_run.py tests/test_run_folder_and_state.py -q --no-cov -p no:cacheprovider -n auto`
Expected: all PASS.

- [ ] **Step 5: Commit** `feat(core): ticketless explore run kind (exploration P1)`.

### Task 2: Guards treat explore run folders as run folders

**Files:**
- Modify: `scripts/guards.py` (`is_state_file` around line 240, `_in_run_folder` around line 269) through a patch
  file the tester applies
- Test: `tests/test_guards.py`

**Interfaces:**
- Consumes: the folder layout from Task 1.
- Produces: nothing new for later tasks.

- [ ] **Step 1: Write the failing test**

```python
def test_explore_run_folders_are_run_folders(deployed):
    state_file = str(deployed / "runs/explore/20261207T120000Z-ab12/run.json")
    shot = str(deployed / "runs/explore/20261207T120000Z-ab12/screenshots/F-1-x.png")
    assert denied(call(deployed, "Write", {"file_path": state_file, "content": "{}"}), "state file")
    assert denied(call(deployed, "Read", {"file_path": shot}), "never views screenshots")
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_guards.py -q --no-cov -p no:cacheprovider -k explore_run_folders`
Expected: FAIL (both calls return None today).

- [ ] **Step 3: Write the patch** (hunks end with a context line, or git anchors them at the end of the file):
  `is_state_file` accepts `parts[-3] in {"discovery", "explore"}` besides `task-*`; `_in_run_folder` accepts a part
  equal to `"discovery"` or `"explore"` besides `task-*`. Check it with `git apply --check`; the tester applies it.

- [ ] **Step 4: Run the guard tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_guards.py tests/test_step3_guards.py -q --no-cov -p no:cacheprovider -n auto`
Expected: all PASS.

- [ ] **Step 5: Commit** (the tester, with the patch) `feat(core): guards know explore run folders (exploration P1)`.

### Task 3: Finding IDs in evidence names and recording frames

**Files:**
- Modify: `scripts/evidence_names.py` (`stem`, `artifacts_dir`), `scripts/frames.py` (`extract` accepts a finding
  ID), `scripts/exec_cli.py` (`image frames --finding`)
- Test: `tests/test_evidence_names.py` (create if missing, else extend), `tests/test_frames.py` (extend if present)

**Interfaces:**
- Consumes: nothing new.
- Produces: `evidence_names.FINDING = re.compile(r"F-[1-9][0-9]*")`; `stem(case_id, run_id, platform, label)` and
  `artifacts_dir(run_dir, case_id, platform)` accept an `L-<hex>` case ID or an `F-<n>` finding ID (parameter names
  unchanged); `frames.extract(run_dir, case_id, ...)` the same; CLI `python3 qa.py image frames <run> --finding F-<n>
  --platform <p> --recording <path>` (exactly one of `--case`, `--finding`).

- [ ] **Step 1: Write the failing tests**

```python
def test_stem_and_artifacts_dir_accept_finding_ids(tmp_path):
    assert evidence_names.stem("F-3", "20261207T120000Z-ab12", "ios", "cart total") == "F-3-20261207T120000Z-ab12-ios-cart-total"
    assert evidence_names.artifacts_dir(tmp_path, "F-3", "android") == tmp_path / "artifacts/F-3/android"
    for bad in ("F-0", "F-01", "F-x", "X-3"):
        with pytest.raises(HarnessError):
            evidence_names.stem(bad, "20261207T120000Z-ab12", "ios", "x")

def test_image_frames_takes_exactly_one_of_case_and_finding(monkeypatch, run_dir):
    seen = {}
    monkeypatch.setattr(frames, "extract", lambda run, item, platform, recording, fps: seen.setdefault("item", item) or {})
    exec_cli.main(["image", "frames", str(run_dir), "--finding", "F-2", "--platform", "ios", "--recording", "recordings/a.mp4"])
    assert seen["item"] == "F-2"
    for extra in ([], ["--case", "L-1a2b3c", "--finding", "F-2"]):
        with pytest.raises(HarnessError, match="--case or --finding"):
            exec_cli.main(["image", "frames", str(run_dir), "--platform", "ios", "--recording", "recordings/a.mp4", *extra])
```

  Note: check how `exec_cli` is entered in its existing tests (its `main` or `qa.py` routing) and call it the same way.

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_evidence_names.py tests/test_frames.py -q --no-cov -p no:cacheprovider -k "finding"`
Expected: FAIL (`Evidence names start with the local case ID`).

- [ ] **Step 3: Implement**: `FINDING`, and an internal `ITEM` alternation used by `stem` and `artifacts_dir`
  (error text names both forms); `case_of`, `platform_of` and `belongs` stay case-only (findings are never matched as
  case evidence). In `exec_cli`, `image frames` takes `--finding` and refuses neither or both with
  `HarnessError("image frames takes --case or --finding")`.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_evidence_names.py tests/test_frames.py tests/test_validate_evidence.py -q --no-cov -p no:cacheprovider -n auto`
Expected: all PASS.

- [ ] **Step 5: Commit** `feat(core): finding IDs in evidence names and recording frames (exploration P1)`.

### Task 4: Tester intake (`qa.py explore import | answer | list`)

**Files:**
- Create: `scripts/explore_intake.py`
- Modify: `qa.py` (`PASSTHROUGH["explore"]`), `config/core-paths.txt` (`[project]`: `exploration-inbox/`),
  `.gitignore` (`exploration-inbox/`)
- Test: `tests/test_explore_intake.py`; fixtures in `tests/conftest.py` (`explore_run`, `explore_run_with_finding`,
  helpers `inbox`, `no_mask`, constant `PNG` with a minimal valid PNG), shared with Task 5

**Interfaces:**
- Consumes: `run_folder.create_run(..., mode="explore")` (Task 1), `evidence_names.stem` with `F-<n>` (Task 3),
  `account_mask.mask_run(run_dir, root) -> dict` (keys used: `"deleted"`: list of `{"file", "reason"}`),
  `state.set_step(run_dir, step_id, status, note=None, output=None, root=ROOT)`, `state.load(run_dir, "run.json", root)`.
- Produces (used by Tasks 5 and 6):
  - `INBOX = "exploration-inbox"`, `ANSWER_FIELDS = ("platform", "steps", "frequency", "build", "expected")`
  - `import_inbox(run_dir: Path, root: Path = ROOT, mask=None) -> list[dict]` (new findings; `mask` defaults to
    `account_mask.mask_run`)
  - `answer(run_dir: Path, finding_id: str, field: str, text: str) -> dict`
  - `findings(run_dir: Path) -> list[dict]`
  - `label(text: str, taken: set[str]) -> str`
  - `main(argv: list[str]) -> int`: `import <run>`, `answer <run> --finding F-n --field F --text T`, `list <run>`
  - `findings/F-<n>.json`: `{"id", "title", "note", "platform", "files", "refused", "deleted", "found_by": "tester",
    "source_folder", "imported_at", "questions", "answers"}`; `files` are paths relative to the run folder.

- [ ] **Step 1: Write the fixtures and the failing tests** (`explore_run`: `create_run(deployed, mode="explore")`;
  `inbox(deployed, title, files: dict[name, bytes], note: str | None)` writes `exploration-inbox/<title>/`; `no_mask`
  returns `{"deleted": []}`; `explore_run_with_finding`: `explore_run` after importing one inbox folder with
  `platform: ios` and one PNG through `no_mask`):

```python
def test_import_copies_masks_and_writes_findings(deployed, explore_run):
    inbox(deployed, "Basket: total wrong after removing an item", {"cart.png": PNG, "flow.mp4": b"v"},
          note="platform: ios\nfrequency: 2 of 2\nTotal stays at 30.")
    calls = []
    found = explore_intake.import_inbox(explore_run, deployed, mask=lambda run, root: calls.append(run) or {"deleted": []})
    f = found[0]
    assert f["id"] == "F-1" and f["title"] == "Basket: total wrong after removing an item" and f["platform"] == "ios"
    assert sorted(Path(p).parent.name for p in f["files"]) == ["recordings", "screenshots"]
    assert all(Path(p).name.startswith(f"F-1-{explore_run.name}-ios-") for p in f["files"])
    assert all((explore_run / p).is_file() for p in f["files"]) and calls == [explore_run]
    assert f["questions"] == ["build"]          # recording present, frequency given, no provenance yet
    assert json.loads((explore_run / "findings/F-1.json").read_text()) == f
    assert (deployed / "exploration-inbox/imported" / explore_run.name / f["title"]).is_dir()
    assert state.load(explore_run, "run.json", deployed)["steps"][2]["status"] == "in_progress"

def test_titles_with_diacritics_and_spaces_give_safe_labels():
    taken = set()
    assert explore_intake.label("Zrzut ekranu – koszyk ŻÓŁTY", taken) == "zrzut-ekranu-koszyk-zolty"
    assert len(explore_intake.label("x" * 200, taken)) == 40

def test_colliding_labels_get_unique_names(deployed, explore_run):
    inbox(deployed, "Two shots", {"screen 1.png": PNG, "screen-1.png": PNG}, note="platform: android")
    f = explore_intake.import_inbox(explore_run, deployed, mask=no_mask)[0]
    assert sorted(Path(p).name.rsplit("-android-", 1)[1] for p in f["files"]) == ["screen-1-2.png", "screen-1.png"]

def test_unsupported_files_are_refused_and_listed(deployed, explore_run):
    inbox(deployed, "Odd files", {"a.heic": b"x", "b.zip": b"x", "c.png": PNG}, note="platform: ios")
    f = explore_intake.import_inbox(explore_run, deployed, mask=no_mask)[0]
    assert sorted(f["refused"]) == ["a.heic", "b.zip"] and len(f["files"]) == 1
    assert not list((explore_run / "screenshots").glob("*heic*"))

def test_masking_deletions_update_the_finding(deployed, explore_run):
    inbox(deployed, "Account screen", {"me.png": PNG}, note="platform: ios\nsteps: open Account\nfrequency: always")
    def mask(run, root):
        shot = next((run / "screenshots").glob("F-1-*"))
        shot.unlink()
        return {"deleted": [{"file": shot.relative_to(run).as_posix(), "reason": "identifier could not be masked"}]}
    f = explore_intake.import_inbox(explore_run, deployed, mask=mask)[0]
    assert f["files"] == [] and f["deleted"][0]["reason"] == "identifier could not be masked"
    assert f["questions"][0] == "attachments"

def test_platform_question_when_unknown(deployed, explore_run):
    inbox(deployed, "No platform", {"x.png": PNG}, note=None)
    f = explore_intake.import_inbox(explore_run, deployed, mask=no_mask)[0]
    assert f["platform"] is None and f["questions"][:1] == ["platform"]
    assert Path(f["files"][0]).parts[:2] == ("findings", "F-1")

def test_answering_the_platform_moves_files_to_evidence_names(deployed, explore_run):
    inbox(deployed, "No platform", {"x.png": PNG}, note=None)
    explore_intake.import_inbox(explore_run, deployed, mask=no_mask)
    f = explore_intake.answer(explore_run, "F-1", "platform", "android")
    assert f["platform"] == "android" and "platform" not in f["questions"]
    assert f["files"] == [f"screenshots/F-1-{explore_run.name}-android-x.png"]
    assert (explore_run / f["files"][0]).is_file() and not list((explore_run / "findings/F-1").glob("*"))
    with pytest.raises(HarnessError):
        explore_intake.answer(explore_run, "F-1", "platform", "windows")

def test_import_twice_and_empty_inbox_add_nothing(deployed, explore_run):
    assert explore_intake.import_inbox(explore_run, deployed, mask=no_mask) == []      # no inbox at all
    inbox(deployed, "Once", {"x.png": PNG}, note="platform: ios")
    assert len(explore_intake.import_inbox(explore_run, deployed, mask=no_mask)) == 1
    assert explore_intake.import_inbox(explore_run, deployed, mask=no_mask) == []
    assert [f["id"] for f in explore_intake.findings(explore_run)] == ["F-1"]

def test_answer_records_and_closes_a_question(deployed, explore_run):
    inbox(deployed, "Q", {"x.png": PNG}, note="platform: ios")
    explore_intake.import_inbox(explore_run, deployed, mask=no_mask)
    f = explore_intake.answer(explore_run, "F-1", "frequency", "3 of 3")
    assert f["answers"]["frequency"] == "3 of 3" and "frequency" not in f["questions"]
    for bad in (("F-9", "frequency"), ("F-1", "colour")):
        with pytest.raises(HarnessError):
            explore_intake.answer(explore_run, bad[0], bad[1], "x")

def test_import_refuses_a_task_run(run_dir, deployed):
    with pytest.raises(HarnessError, match="explore run"):
        explore_intake.import_inbox(run_dir, deployed, mask=no_mask)
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_explore_intake.py -q --no-cov -p no:cacheprovider`
Expected: FAIL (`No module named 'scripts.explore_intake'`).

- [ ] **Step 3: Implement `scripts/explore_intake.py`** with the interfaces above and the Global Constraints values.
  Finding numbers continue from the highest `findings/F-*.json`. The note's recognised lines fill `platform` and
  close the matching questions; `build:` closes `build`, `expected:` is kept in `answers`. After copying all folders,
  call `mask` once, apply its deletions to the findings, recompute questions, write the JSON files, move the inbox
  folders to `imported/<run_id>/`, then `state.set_step(run_dir, "explore", "in_progress", note="imported F-a..F-b")`.
  `main` prints JSON for `import` and `answer`, and one line per finding with its open questions for `list`.

- [ ] **Step 4: Add `qa.py` routing and the project path**: `PASSTHROUGH["explore"] = ("Exploration run: import the
  tester's inbox findings, answer their questions, list them (exploration P1)", "scripts.explore_intake")`;
  `exploration-inbox/` in `config/core-paths.txt` `[project]` and in `.gitignore`.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_explore_intake.py tests/test_core_paths_and_upgrade.py -q --no-cov -p no:cacheprovider -n auto`
Expected: all PASS.

- [ ] **Step 6: Commit** `feat(core): tester intake for explore runs, qa.py explore (exploration P1)`.

### Task 5: `defect link` for findings

**Files:**
- Modify: `scripts/defect_link.py` (new `link_finding`), `scripts/report_cli.py` (`defect link` arguments, lines 91-92
  and the handler at line 40)
- Test: `tests/test_defect_link.py` (extend; create if missing)

**Interfaces:**
- Consumes: `findings/F-<n>.json` from Task 4.
- Produces: `defect_link.link_finding(run_dir: Path, finding_id: str, key: str, by: str, root: Path = ROOT) -> dict`
  returning `{"key", "finding", "defect_links_rows"}`; the finding file gains `jira_key`, `linked_by`, `linked_at`.

- [ ] **Step 1: Write the failing tests**

```python
def test_link_finding_writes_the_key(deployed, explore_run_with_finding):
    got = defect_link.link_finding(explore_run_with_finding, "F-1", "QAT-1", "Tester", deployed)
    data = json.loads((explore_run_with_finding / "findings/F-1.json").read_text())
    assert got["finding"] == "F-1" and (data["jira_key"], data["linked_by"]) == ("QAT-1", "Tester")
    with pytest.raises(HarnessError):
        defect_link.link_finding(explore_run_with_finding, "F-9", "QAT-2", "Tester", deployed)

def test_defect_link_takes_case_with_platform_or_finding(deployed, explore_run_with_finding, monkeypatch):
    run = str(explore_run_with_finding)
    monkeypatch.setattr(report_cli, "ROOT", deployed)
    assert report_cli.main(["defect", "link", run, "--finding", "F-1", "--key", "QAT-1", "--by", "Tester"]) == 0
    for argv in (["--case", "L-1a2b3c"], ["--case", "L-1a2b3c", "--finding", "F-1", "--platform", "ios"]):
        with pytest.raises((HarnessError, SystemExit)):
            report_cli.main(["defect", "link", run, *argv, "--key", "QAT-2", "--by", "Tester"])
```

  If `report_cli` is entered differently in its existing tests (not `main(argv)`), call it the same way they do; the
  assertions stay.

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_defect_link.py -q --no-cov -p no:cacheprovider -k finding`
Expected: FAIL (`link_finding` missing).

- [ ] **Step 3: Implement** `link_finding` (a `defect_links` row with `case_id` = the finding ID, the finding's
  platform, `build` NULL and the first file as `evidence_path`, when the database exists) and the argument rules in
  `report_cli` (`--case` and `--finding` mutually exclusive, one required; `--platform` required with `--case`).

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_defect_link.py tests/test_retest.py -q --no-cov -p no:cacheprovider -n auto`
Expected: all PASS (skip `tests/test_retest.py` from the command if the file does not exist).

- [ ] **Step 5: Commit** `feat(core): defect link for exploration findings (exploration P1)`.

### Task 6: Procedures, rules, docs and the version

**Files:**
- Create: `.claude/skills/qa-explore/SKILL.md`, `docs/harness/specs/2026-12-07-exploration-mode-design.md`
- Modify: `.claude/skills/qa-bug-report/SKILL.md`, `tests/test_skills_content.py` (`SKILLS` and the non-role set gain
  `qa-explore`), `CLAUDE.md` (hard rule 3), `config/qa-workflow-rules.md` (rule 34 row), `README.md`, `CHANGELOG.md`,
  `VERSION`, `docs/harness/decision-log.md`
- Test: the whole suite

**Interfaces:**
- Consumes: the commands of Tasks 1, 3, 4 and 5.
- Produces: nothing for later tasks.

- [ ] **Step 1: Write the texts**:
  - `qa-explore` (superagent procedure; every section of `config/roles.json` `prompt_template_sections`; frontmatter
    keys from `skill_frontmatter.allowed_keys`): start `python3 qa.py start --mode explore`; in `prepare` run
    `python3 qa.py provenance <run>` with the phone connected; the tester drops folders into `exploration-inbox/`;
    `python3 qa.py explore import <run>`; before each draft `python3 qa.py stats possible_duplicates --param
    text="<title>"` when the project database exists; ask the tester the open questions in Polish and
    record each with `python3 qa.py explore answer`; order the Reporter (`orders/reporter-<n>.md` naming the findings);
    `python3 qa.py validate bug <draft> --run <run>`; the tester files the defect and
    `python3 qa.py defect link <run> --finding F-<n> --key <KEY> --by <tester>`; close the run. Rule 22 is met for
    tester findings; agent sessions arrive in phase 2.
  - `qa-bug-report`: argument hint `<run folder> <case ID or finding ID> [<platform>]`; Sources gain
    `findings/F-<n>.json` (title, note, tester answers: a source for steps, actual result and frequency, ranked after
    evidence files); Goal names `defect-handoff/bug-draft-F-<n>.md`.
  - `CLAUDE.md` hard rule 3 and rule 34: "One ticket, one session" becomes "One ticket or one explore run, one session".
  - `README.md`: a short "Explore runs (phase 1)" paragraph with the inbox layout and the three commands.
  - Copy the design from the deployment into `docs/harness/specs/` with project names replaced by "the app".
  - `docs/harness/decision-log.md`: a row for the explore run kind and the tester intake (source: the design, owner
    the tester, review in three months).
  - `VERSION` `0.7.2`; `CHANGELOG.md` section `## 0.7.2 (<date>, exploration phase 1)` with one bullet per task.

- [ ] **Step 2: Run the whole suite**

Run: `.venv/bin/python -m pytest -q -p no:cacheprovider -n auto`
Expected: PASS apart from the known sandbox-bound failures; coverage at least 80%. A failing content, contamination
or core-paths test means a text disagrees with a file it is checked against: fix the text.

- [ ] **Step 3: Commit** `docs(core): explore runs and the tester intake; 0.8.0`.

## Delivery (the tester decides each step)

1. Merge or open a pull request in the template; push `main`.
2. Deployment: clean tree, `python3 qa.py upgrade`, `python3 qa.py doctor`.
3. First real use: `python3 qa.py start --mode explore`, one finding in `exploration-inbox/`, the full path to a
   validated draft; the result goes to the harness change requests.
