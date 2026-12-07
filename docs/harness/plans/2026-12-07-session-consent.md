# Session-Scoped Consent Without a Run: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the superagent record the tester's consent for a subagent or a new agent definition without a run,
bound to the current Claude session with an expiry, and let the guard accept it only there.

**Architecture:** A new module `scripts/session_consent.py` appends consents to `ledger/consents.jsonl` and answers
"is this action consented in this session now"; `qa.py consent` reaches it through the existing `PASSTHROUGH` table.
`guards.consented` checks run consents as today and, for the superagent only, the session consents of the hook
input's `session_id`. The consent file becomes guarded project state and `consent add` a tester-decision command.

**Tech Stack:** Python 3 (standard library only), argparse, pytest (`testpaths = ["tests"]`).

**Spec:** `docs/harness/specs/2026-12-07-session-consent-design.md` (written in a deployment and committed with Task 1
under `docs/harness/`, a core path, so the spec travels with the code).

## Global Constraints

- All work happens in the template repository `qa-harness` on a feature branch, never in a deployment (the
  deployment's hooks refuse writes to core files). Deployments receive it through `python3 qa.py upgrade`.
- Only actions starting with `subagent:` or `agent-definition:` may be recorded as session consents.
- The session ID comes from the environment variable `CLAUDE_CODE_SESSION_ID`; a missing or empty value is refused.
- Expiry: default 12 hours, at most 24 hours; `--hours` must be greater than 0 and at most 24.
- A record has exactly the fields `at`, `action`, `scope`, `by`, `session`, `expires_at` (timestamps from
  `scripts.common.iso`).
- The file is `ledger/consents.jsonl`, one JSON object per line, appended; the command creates `ledger/` when missing.
- Session consents count only for the superagent role (`guards.role_of(...) == "superagent"`), never for a pane or a
  subagent, even with the same session ID.
- Run consents (`qa.py state consent <run>`) keep working unchanged.
- Errors are `scripts.common.HarnessError`; `qa.py main` already prints them and exits 2.
- Code, docs and messages in English.

## Review Focus

1. A hook input without `session_id` (or `None`) must never match a stored consent: no `None == None` match.
   Test: `test_session_consent_lets_a_builtin_subagent_start_in_that_session_only` (Task 2).
2. A malformed or half-written line in `ledger/consents.jsonl` must not crash the guard or hide the valid lines.
   Test: `test_active_skips_malformed_lines` (Task 1).
3. An expired consent (expiry in the past, compared as timezone-aware datetimes) is refused.
   Tests: `test_active_matches_session_and_expiry` (Task 1), `test_expired_session_consent_is_refused` (Task 2).
4. A background subagent's hook input can carry the parent's session ID; the consent must not reach it.
   Test: `test_session_consent_does_not_reach_subagents_or_panes` (Task 2).
5. `consent add` run from a pane must be refused like every tester decision, and a direct shell write to the file
   refused like every state file. Test: `test_consent_file_is_state_and_consent_add_is_a_tester_decision` (Task 3).

---

### Task 1: Session consent store and the `qa.py consent` command

**Files:**
- Create: `scripts/session_consent.py`
- Modify: `qa.py` (one entry in `PASSTHROUGH`, around line 265)
- Create: `docs/harness/specs/2026-12-07-session-consent-design.md` (copied from the deployment)
- Test: `tests/test_session_consent.py`

**Interfaces:**
- Consumes: `scripts.common.ROOT`, `HarnessError`, `iso(moment: datetime | None = None) -> str`,
  `parse_iso(value: str) -> datetime`.
- Produces (used by Tasks 2 and 3):
  - `CONSENT_FILE = "ledger/consents.jsonl"`
  - `ALLOWED_PREFIXES = ("subagent:", "agent-definition:")`
  - `DEFAULT_HOURS = 12`, `MAX_HOURS = 24`
  - `add(root: Path, action: str, scope: str, by: str, session: str | None, hours: float = DEFAULT_HOURS, now: datetime | None = None) -> dict`
  - `active(root: Path, session: str | None, now: datetime | None = None) -> list[dict]`
  - `has(root: Path, action: str, session: str | None, now: datetime | None = None) -> bool`
  - `main(argv: list[str]) -> int` with `add --action A --scope S --by B [--hours H]` and `list`

- [ ] **Step 1: Write the failing tests** in `tests/test_session_consent.py` (use the `deployed` fixture from
  `tests/conftest.py`; `T = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)`):

```python
def test_add_records_session_and_expiry(deployed):
    entry = session_consent.add(deployed, "subagent:Plan", "builder check", "Tester", "s1", now=T)
    assert set(entry) == {"at", "action", "scope", "by", "session", "expires_at"}
    assert entry["session"] == "s1" and parse_iso(entry["expires_at"]) == T + timedelta(hours=12)
    lines = (deployed / "ledger/consents.jsonl").read_text().splitlines()
    assert [json.loads(l)["action"] for l in lines] == ["subagent:Plan"]

@pytest.mark.parametrize("action", ["testomatio-publish", "jira-comment", "Plan", "", "subagent:", "agent-definition:"])
def test_add_refuses_other_actions(deployed, action):
    with pytest.raises(HarnessError):
        session_consent.add(deployed, action, "x", "Tester", "s1", now=T)

@pytest.mark.parametrize("session", [None, ""])
def test_add_refuses_missing_session(deployed, session):
    with pytest.raises(HarnessError, match="CLAUDE_CODE_SESSION_ID"):
        session_consent.add(deployed, "subagent:Plan", "x", "Tester", session, now=T)

@pytest.mark.parametrize("hours", [0, -1, 24.5, 25])
def test_hours_out_of_range_are_refused(deployed, hours):
    with pytest.raises(HarnessError):
        session_consent.add(deployed, "subagent:Plan", "x", "Tester", "s1", hours=hours, now=T)
    # 24 is allowed
    assert session_consent.add(deployed, "subagent:Plan", "x", "Tester", "s1", hours=24, now=T)

def test_active_matches_session_and_expiry(deployed):
    session_consent.add(deployed, "subagent:Plan", "x", "Tester", "s1", now=T)
    session_consent.add(deployed, "agent-definition:project-x", "y", "Tester", "s2", hours=1, now=T)
    assert [e["action"] for e in session_consent.active(deployed, "s1", now=T)] == ["subagent:Plan"]
    assert session_consent.has(deployed, "agent-definition:project-x", "s2", now=T + timedelta(minutes=59))
    assert not session_consent.has(deployed, "agent-definition:project-x", "s2", now=T + timedelta(hours=1))
    assert not session_consent.has(deployed, "subagent:Plan", "s2", now=T)
    assert session_consent.active(deployed, "s1", now=T + timedelta(hours=13)) == []

def test_active_skips_malformed_lines(deployed):
    session_consent.add(deployed, "subagent:Plan", "x", "Tester", "s1", now=T)
    with (deployed / "ledger/consents.jsonl").open("a") as handle:
        handle.write('{"action": "subagent:Plan", "session": "s1"\n')   # half-written
        handle.write("not json\n")
        handle.write('{"action": "subagent:Plan", "session": "s1", "expires_at": "garbage"}\n')
    assert session_consent.has(deployed, "subagent:Plan", "s1", now=T)

@pytest.mark.parametrize("session", [None, ""])
def test_has_never_matches_without_a_session(deployed, session):
    session_consent.add(deployed, "subagent:Plan", "x", "Tester", "s1", now=T)
    assert not session_consent.has(deployed, "subagent:Plan", session, now=T)

def test_main_reads_the_session_from_the_environment(deployed, monkeypatch, capsys):
    monkeypatch.setattr(session_consent, "ROOT", deployed)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s9")
    assert session_consent.main(["add", "--action", "subagent:Plan", "--scope", "builder check", "--by", "Tester"]) == 0
    assert json.loads(capsys.readouterr().out)["session"] == "s9"
    assert session_consent.main(["list"]) == 0
    assert "subagent:Plan" in capsys.readouterr().out
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    with pytest.raises(HarnessError, match="CLAUDE_CODE_SESSION_ID"):
        session_consent.main(["add", "--action", "subagent:Plan", "--scope", "x", "--by", "Tester"])

def test_qa_py_routes_consent_to_the_module():
    import qa
    assert qa.PASSTHROUGH["consent"][1] == "scripts.session_consent"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python3 -m pytest tests/test_session_consent.py -q`
Expected: FAIL (`ModuleNotFoundError: No module named 'scripts.session_consent'` or import error).

- [ ] **Step 3: Implement `scripts/session_consent.py`** with the interfaces above. `add` validates (prefix in
  `ALLOWED_PREFIXES` with a non-empty name after it, non-empty `scope` and `by`, truthy `session` else a
  `HarnessError` naming `CLAUDE_CODE_SESSION_ID`, `0 < hours <= MAX_HOURS`), creates `ledger/` with
  `mkdir(parents=True, exist_ok=True)` and appends one `json.dumps(entry, ensure_ascii=False)` line. `active` returns
  `[]` for a falsy session, reads line by line and skips any line that is not a JSON object or whose `expires_at`
  does not parse (catch `ValueError`/`TypeError`/`json.JSONDecodeError` per line); a consent is active while
  `now < parse_iso(expires_at)`. `main` prints the new entry as JSON for `add` and one line per active entry
  (`action  scope  by  expires_at`) for `list`; the session is `os.environ.get("CLAUDE_CODE_SESSION_ID")`. Module
  docstring: purpose, rule 43, gate 24, and that only `qa.py consent` writes the file.

- [ ] **Step 4: Add the `qa.py` entry** to `PASSTHROUGH`:
  `"consent": ("Tester consent for a subagent or agent definition without a run, bound to this Claude session: add | list (rule 43, gate 24)", "scripts.session_consent"),`

- [ ] **Step 5: Run the tests to verify they pass**

Run: `python3 -m pytest tests/test_session_consent.py -q`
Expected: all PASS.

- [ ] **Step 6: Commit**

```bash
git add scripts/session_consent.py qa.py tests/test_session_consent.py docs/harness/specs/2026-12-07-session-consent-design.md
git commit -m "feat(core): session-scoped consent store and qa.py consent (rule 43)"
```

### Task 2: The guard accepts session consents for the superagent

**Files:**
- Modify: `scripts/guards.py` (`consented` line 145, `check_agent` line 247, `check_paths` lines 270 and 293-297,
  `pre_tool_use` lines 669-678)
- Test: `tests/test_guards.py` (next to `test_subagents_need_a_registered_definition_or_consent`)

**Interfaces:**
- Consumes: `session_consent.has(root, action, session, now=None) -> bool` (Task 1).
- Produces:
  - `consented(root: Path, action: str, session_id: str | None = None, role: str = "superagent") -> bool`
  - `check_agent(tool_input: dict, root: Path, session_id: str | None = None, role: str = "superagent") -> Decision | None`
  - `check_paths(tool: str, tool_input: dict, root: Path, cwd: str | None, role: str = "superagent", session_id: str | None = None) -> Decision | None`

- [ ] **Step 1: Write the failing tests** in `tests/test_guards.py` (the file's `call()` helper sends
  `session_id: "s1"` unless `session_id=` is passed as an extra key):

```python
def test_session_consent_lets_a_builtin_subagent_start_in_that_session_only(deployed):
    assert denied(call(deployed, "Agent", {"subagent_type": "Plan"}), "built-in")
    session_consent.add(deployed, "subagent:Plan", "builder check", "Tester", "s1")
    assert call(deployed, "Agent", {"subagent_type": "Plan"}) is None
    assert denied(call(deployed, "Agent", {"subagent_type": "Plan"}, session_id="s2"), "built-in")
    assert denied(call(deployed, "Agent", {"subagent_type": "Plan"}, session_id=None), "built-in")
    assert denied(call(deployed, "Agent", {"subagent_type": "Explore"}), "built-in")  # other action

def test_session_consent_does_not_reach_subagents_or_panes(deployed):
    session_consent.add(deployed, "subagent:Plan", "builder check", "Tester", "s1")
    assert denied(call(deployed, "Agent", {"subagent_type": "Plan"}, agent_type="general-purpose"), "built-in")
    assert denied(call(deployed, "Agent", {"subagent_type": "Plan"}, env={"QA_ROLE": "exec-ios"}), "built-in")

def test_expired_session_consent_is_refused(deployed):
    past = datetime.now(timezone.utc) - timedelta(hours=13)
    session_consent.add(deployed, "subagent:Plan", "builder check", "Tester", "s1", now=past)
    assert denied(call(deployed, "Agent", {"subagent_type": "Plan"}), "built-in")

def test_session_consent_for_an_agent_definition_write(deployed):
    target = str(deployed / ".claude/agents/project-x.md")
    session_consent.add(deployed, "agent-definition:project-x", "new role", "Tester", "s1")
    assert call(deployed, "Write", {"file_path": target, "content": "x"}) is None
    assert denied(call(deployed, "Write", {"file_path": target, "content": "x"}, session_id="s2"), "agent-definition:project-x")

def test_denials_name_both_consent_commands(deployed):
    for decision in (call(deployed, "Agent", {"subagent_type": "Plan"}),
                     call(deployed, "Write", {"file_path": str(deployed / ".claude/agents/project-z.md"), "content": "x"})):
        assert denied(decision, "state consent") and denied(decision, "qa.py consent add")
```

  Note: `call(..., env=...)` already exists as a parameter of the helper; `agent_type=` goes into the payload as an
  extra key and makes `role_of` return a subagent role.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python3 -m pytest tests/test_guards.py -q -k "session_consent or both_consent"`
Expected: FAIL (the Plan call is still denied after `session_consent.add`).

- [ ] **Step 3: Implement** the three signatures above. `consented` returns true for a run consent (unchanged) or
  `role == "superagent" and session_consent.has(root, action, session_id)`. `pre_tool_use` passes
  `payload.get("session_id")` and `role` to `check_agent` and `session_id` to `check_paths`; `check_paths` passes
  them to `consented` in the `.claude/agents/` branch. Both deny messages name both ways, exact copy:
  `... after consent record it with qa.py state consent <run> --action subagent:{kind} inside a run, or qa.py consent add --action subagent:{kind} --scope "<goal>" --by <tester> without one (rule 43, gate 24).`
  and the same shape with `agent-definition:{name}` for the agents directory.

- [ ] **Step 4: Run the guard tests to verify they pass**

Run: `python3 -m pytest tests/test_guards.py tests/test_step3_guards.py -q`
Expected: all PASS (the existing run-consent tests unchanged).

- [ ] **Step 5: Commit**

```bash
git add scripts/guards.py tests/test_guards.py
git commit -m "feat(core): guard accepts session consents for the superagent (rule 43, gate 24)"
```

### Task 3: The consent file is guarded state and `consent add` a tester decision

**Files:**
- Modify: `scripts/guards.py` (`PROJECT_STATE` line 24, `STATE_NAME` line 206, `STATE_MENTION` line 208,
  `TESTER_CONFIRMS` line 59, the state-file deny message in `check_paths` lines 290-292)
- Test: `tests/test_guards.py`

**Interfaces:**
- Consumes: `session_consent.CONSENT_FILE` (Task 1) for the path in messages.
- Produces: nothing new for other tasks.

- [ ] **Step 1: Write the failing test**

```python
def test_consent_file_is_state_and_consent_add_is_a_tester_decision(deployed):
    path = str(deployed / "ledger/consents.jsonl")
    assert denied(call(deployed, "Write", {"file_path": path, "content": "{}"}), "state file")
    assert denied(call(deployed, "Edit", {"file_path": path, "old_string": "a", "new_string": "b"}), "state file")
    assert denied(call(deployed, "Bash", {"command": "echo '{}' >> ledger/consents.jsonl"}))
    command = 'python3 qa.py consent add --action subagent:Plan --scope "builder check" --by Tester'
    assert call(deployed, "Bash", {"command": command}) is None
    assert denied(call(deployed, "Bash", {"command": command}, env={"QA_ROLE": "exec-ios"}))
    assert denied(call(deployed, "Bash", {"command": command}, agent_type="planner"))
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python3 -m pytest tests/test_guards.py -q -k consent_file_is_state`
Expected: FAIL (the Write to `ledger/consents.jsonl` is allowed today).

- [ ] **Step 3: Implement**: add `re.compile(r"^ledger/consents\.jsonl$")` to `PROJECT_STATE`, the alternatives
  `(^|/)ledger/consents\.jsonl$` to `STATE_NAME` and `ledger/consents\.jsonl` to `STATE_MENTION`, `consent add` to
  `TESTER_CONFIRMS` (so `^python3 qa\.py (... |consent add|...)\b`), and extend the state-file message to:
  `... change it only with python3 qa.py state, app knowledge with python3 qa.py knowledge, session consents with python3 qa.py consent add (rule 61). ...`

- [ ] **Step 4: Run the guard tests to verify they pass**

Run: `python3 -m pytest tests/test_guards.py tests/test_step3_guards.py -q`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add scripts/guards.py tests/test_guards.py
git commit -m "feat(core): consent file is guarded state, consent add a tester decision (rules 15, 61)"
```

### Task 4: Rules, docs and the version

**Files:**
- Modify: `config/qa-workflow-rules.md` (rule 43 row), `config/gates.json` (gate 24 `condition`), `CLAUDE.md` (hard
  rule 15), `README.md` (paragraph that introduces `state consent`, around line 513), `docs/harness/decision-log.md`
  (`## Decisions` table), `CHANGELOG.md`, `VERSION`
- Test: the whole suite (architecture and content tests read these files)

**Interfaces:**
- Consumes: the command shape from Task 1 and the guard behaviour from Tasks 2 and 3.
- Produces: nothing for other tasks.

- [ ] **Step 1: Edit the texts**, exact copy:
  - Rule 43 rule text, appended: `Without a run, the consent is recorded for the current Claude session with
    qa.py consent add (12 hours by default, at most 24) and counts only for the superagent in that session.`;
    enforcement column gains `qa.py consent`.
  - Gate 24 `condition`: `Tester consent in run.json, or a session consent in ledger/consents.jsonl for this Claude
    session, for goal, model, tools and files.`
  - `CLAUDE.md` hard rule 15: the list of decision commands gains `` `consent add` `` after `` `state consent` ``.
  - `README.md`: after the sentence that introduces `python3 qa.py state consent <run>`, add: `Without a run (harness
    work, a design review), consent to a subagent outside the role table or to a new agent definition is recorded for
    the current Claude session: python3 qa.py consent add --action subagent:<type> --scope "<goal>" --by <you>
    (12 hours by default, at most 24; python3 qa.py consent list shows the active ones).`
  - `docs/harness/decision-log.md`, new row in `## Decisions`: `| 2026-12-07 | Consent to a subagent or an agent
    definition can be recorded without a run, bound to the current Claude session and the superagent (qa.py consent
    add, 12 h, at most 24 h); run consents unchanged | Request from a deployment (harness change requests,
    2026-12-07) | Michał | 2027-03-07 | Rule 43, gate 24 | — |`
  - `VERSION`: `0.7.1`. `CHANGELOG.md`: a `## 0.7.1 (<date>, session-scoped consent)` section above 0.7.0 with one
    bullet per task, in the file's existing style.

- [ ] **Step 2: Run the whole suite**

Run: `python3 -m pytest -q`
Expected: all PASS. A failing architecture or content test means a text above disagrees with another file it is
checked against: fix the text, not the test.

- [ ] **Step 3: Commit**

```bash
git add config/qa-workflow-rules.md config/gates.json CLAUDE.md README.md docs/harness/decision-log.md CHANGELOG.md VERSION
git commit -m "docs(core): rule 43 and gate 24 allow a session consent without a run; 0.7.1"
```

## Delivery (after review; the tester decides each step)

1. Template: push the branch and open a pull request; the tester merges it.
2. Deployment: `python3 qa.py upgrade` needs a clean working tree, so the tester commits or stashes the open
   changes first; then `python3 qa.py doctor`.
3. Deployment: mark the request in `docs/harness-change-requests.md` as done; then, after the tester's consent,
   `python3 qa.py consent add --action subagent:Plan --scope "builder check of the exploration design" --by <tester>`
   and the builder check of `docs/superpowers/specs/2026-12-07-exploration-mode-design.md`.
