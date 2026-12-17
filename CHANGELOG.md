# Changelog

All notable changes to the harness core. Every core change bumps `VERSION` (semantic versioning) and
adds an entry here; deployments receive core changes through `python3 qa.py upgrade`. A major version
needs the tester's consent (`--allow-major`).

## 0.8.0 (2026-12-16, build step 8: Proxyman mocks and network conditions)

- Skill `qa-mocks` (a procedure like `qa-test-data`, loaded by the executors and the API executor; the superagent's part
  is linked from `qa-ticket` step 4): which kind of rule a case needs, payloads, the exact URL, switching the rule
  inside the case, a fresh fetch, the proof, the Mocked FE label and cleanup.
- `python3 qa.py proxy rule add` kinds besides `block`, `status` and `once`:
  - `map`: a Map Local answer to one exact request (scheme, host, path and the full query as the app sends it, one
    method, no wildcard) with a payload from `payloads/mocked/` and a status (default 200);
  - `patch`: a Scripting rule that changes one JSON subtree of the real response (`--pointer`, `--op set|remove`,
    `--value`, `--shape-change`); the script checks the method, path and query again, keeps the value's JSON type and
    marks its work in `X-QA-Mock` (or `X-QA-Mock-Skip: path missing|type differs`, the response unchanged);
  - `delay`: the response held for `--delay-ms` (100 to 25000; `sleep` in Scripting), with `--status` then an error;
  - `network`: a Network Condition rule with a `--profile` for one host (Proxyman keeps only the host and one active
    condition; the harness refuses a second one).
- Rules of cases (`--case`, repeatable) are created switched off (`--on` keeps a rule of the whole run on). Proxyman rules
  act on every phone, so `exec plan` puts the cases with rules into groups of one platform after the other groups (batch
  `mock: true`, nothing beside them; the tester's `exec-manual` batch waits for them) and `exec order` switches off the
  rules of other cases first (`proxyman_rules.quiesce`). An automated case with a rule runs by the agent on the phone
  (a flow's app start may reset the debug-menu proxy). The order lists each case's rules with what they do.
- `qa.py upgrade`: a failed check after the merge shows every failing line (doctor's FAIL rows, pytest's FAILED and ERROR
  lines and its count, error messages) and the last 8 lines, instead of the last 15 lines only (the first deployment's
  change request of 2026-12-07; the first 0.8.0 upgrade stopped on two FAIL rows that were not shown).
- A phone executor switches a case's rule only inside its own ordered or running batch with a case of the rule and never
  while the other phone's batch holds it (`executor_may_switch`; the step 8 demo: a "try again" typed into a pane re-ran
  a finished mock batch beside the other phone's).
- `once` rules are re-armed when switched on again (a new `sharedState` key), so one retry of a case meets the error again.
- Proof of use (gate 6): `rule proof` reads the `X-QA-Mock` mark and, for `patch`, the new value back from the body
  Proxyman recorded (`query_flow_body`); a network condition's proof lists the host's flows while the rule was on; the
  tool notes (local file paths) are never copied; the proof carries `data_mode`. `validate_evidence.py` accepts a Mocked
  FE PASS only with a rule proof of that case and platform whose effect was seen (a file that only names a rule no
  longer counts). Network conditions (`block`, `delay` without a status, `network`) keep the data mode Live.
- Payloads (`scripts/mock_payloads.py`): one subtree changed at a JSON pointer, the JSON type kept unless the case names
  why a contract change is in scope, masked like `save_payload` (redact keys, account identifiers and passwords), with a
  meta file (source, pointer, types, hashes). Writers: the API executor through the new `mock_payload` fixture and
  `python3 qa.py api run ... --kind payload` (requested with `python3 qa.py exec api-order <run> --payload
  "<scenario>|<METHOD> <path>|<change>"`), or without the API module `python3 qa.py proxy payload <run> --scenario <s>
  --flow <id> --pointer <p> --value <json>` from a flow Proxyman saves to a temporary folder (deleted right after).
- `python3 qa.py proxy flows <run> --host <host> [--path] [--method]`: the captured requests of one host with their exact
  URLs (secrets redacted), statuses, times and flow IDs. `proxy flows` and `proxy payload` are the superagent's (guard).
- Tool updates with the tester's consent: claude-code 2.1.340, agent-device 0.21.47, node 26.15.0, poppler 26.12.0,
  testomatio-reporter 2.29.0 (`testomat_junit.py`), playwright 1.65.2 (Chromium build 1255 unchanged), typescript-eslint
  8.75.0, coverage 7.18.0. After the upgrade a deployment with the web module runs `python3 qa.py web setup`.

## 0.7.6 (2026-12-11, changes the tester asked for after the first discovery in a deployment)

- Full test account credentials in the registry (the tester's decision for every project; rule 9 rewritten): an entry of
  `config/test-accounts.local.json` may hold a `password`, so executors sign in on their own where the app asks for an
  e-mail and a password. The password never reaches a model, a file or evidence:
  - only scripts read the registry: `common.account_registry` drops passwords, `account_password` gives one to the
    wrappers and refuses while the file's mode is not 600 or the password is shorter than 4 characters (it could not be
    masked); `device account` adds `password_stored` and never the password;
  - `python3 qa.py device type-secret <run> --platform <p> --alias <a> [--target simulator] [--delay-ms N]` types the
    stored password into the focused field and prints only `typed` or an error with the tool's output masked: the run's
    accounts only, from that platform's executor pane only (guard, and `QA_ROLE`/`QA_RUN_DIR` in the script). Android:
    `adb shell` with `input text '<password>'` on its standard input (not in the Mac's process list), single quotes for
    the device shell, `%s` for a space; text `input text` cannot type (non-ASCII, a literal `%s`) is refused. iOS:
    `agent-device type` in the run's session (agent-device 0.21.44 logs typed text as a placeholder);
  - Maestro flows get `MAESTRO_QA_ACCOUNT_IDENTIFIER` and `MAESTRO_QA_ACCOUNT_PASSWORD` for the account of the case
    (task runs) or of the flow's case (automation agent runs) through Maestro's environment, never its command line;
    API setups get `QA_ACCOUNT_IDENTIFIER` and `QA_ACCOUNT_PASSWORD` and the `credentials` fixture; a test command's
    `account_passwords` ({"VARIABLE": "<alias>"}) injects one through `scripts/secrets_exec.py`. Suites have no run
    account and get none;
  - `account_mask.py` masks every stored password as `[password:<alias>]` wherever it masks identifiers: text (also
    URL-encoded and JSON-escaped once or twice, as in a sign-in body inside a HAR's postData), trees and the screenshot
    nodes they show, OCR lines, logs, HAR files, Maestro output; `maestro_run.execute` masks its JUnit report, debug
    output and returned messages, `api_run` its output and JUnit, `save_payload` and the API write log mask by value;
    a role's file that holds a password is refused like an identifier; one-time code masking is unchanged;
  - nobody reads the registry, the superagent included: deny rules `Read` and `Edit` and `sandbox.filesystem.denyRead`
    in `.claude/settings.json` and `config/claude/pane-settings.json`, and the guard on file tools and on every shell
    command naming the file (harness commands too) except `chmod 600` and `git rm --cached`; `qa.py ingest` never
    copies a `*.local.*` file; the planner's skills (`qa-test-data`, `qa-test-design`) name accounts by alias;
  - `doctor`: FAIL when git tracks the registry or a deny rule or the sandbox entry is missing, WARN when its mode is
    not 600 or a password is too short; `qa.py init` sets the mode to 600;
  - `references/auth.md`: `app_login` with a stored password is no longer `human_auth_required`, a password missing from
    the registry still is; accounts without a password keep the one-time code sign-in. README layout row, security
    section and troubleshooting, CLAUDE.md hard rule 9, executor orders and cleanup orders say the same.
- Production markers can name one exact host (optional request): a marker starting with `=` (`=example.com`) refuses
  that host and its `www.` form only, never its other subdomains, so a staging API on `api.example.com` stays allowed;
  a plain marker still matches as a substring, as before. `profile.is_production` (qa.py start, the guard on
  `--environment`, API runs, Postman), `profile.is_production_host` (the API client, the environment check) and
  `web.environment` apply it. The API client now also gets the profile's markers (`QA_API_PRODUCTION_MARKERS`, on top
  of its built-in `prod`, `production`, `live`); before, it saw the built-in ones only. Schema description and pattern,
  rule 8, README configuration table, the `/qa-init` interview and the generated project profile updated.
- Guard false positive (optional request): a `python3 -I - <<'EOF'` heredoc that only wrote Markdown digests was refused
  with "Jira, testomat.io and Postman are reached only through harness wrappers": code read from stdin counted as a
  network call by itself, and the digests' atlassian.net links matched the host list (the word "Jira" alone never did).
  A call now needs a service CLI in a command position (`jira`, `acli`, `postman`, `newman`, `testomatio`,
  `@testomatio/reporter`, also through `npx`), or a service host together with a network client in the shell text or a
  network or process API in interpreter code; heredoc bodies are split from the shell text (data, shell or code by the
  command that reads them). The earlier denials (curl, wget, `python3 -c` and stdin code with `urllib`) stay;
  regression tests cover the heredoc, a here-string, a commit message and the CLIs.

## 0.7.5 (2026-12-10, fixes from the first discovery in a deployment)

- Confluence search is not limited (the tester's decision): the guard's rule 52 check applies to Atlassian MCP Jira
  searches only. A tool whose own name contains `confluence` (any Atlassian server, any case) is exempt, because
  `searchConfluence` has no `fields` parameter and every Confluence search was denied; `searchJiraIssuesUsingJql` and the
  cross-product `search` keep the field list and `tracker.mcp_search_max_results`. Confluence writes stay Atlassian
  writes under rule 6.
- Atlassian execute-family writes follow rule 6: the Atlassian MCP runs discovered operations through `executeWrite`
  (creates, updates) and `executeDestructive` (deletes, irreversible changes), and neither name starts with a write
  verb, so both passed the guard (confirmed by guard tests before the fix). `executeWrite` now gets the Jira write
  decisions (denied for roles, denied while `jira_comment_publish` is `draft`, an ask naming the operation otherwise);
  `executeDestructive` is always denied. Both are reserved for the superagent in `config/roles.json`.
- A Jira search through `executeRead` follows rule 52 (the tester's decision): the Atlassian MCP runs any discovered
  read operation through `executeRead` (`name`, `cloudId`, `inputs`), and its own name has no "search", so a Jira
  search through it passed without a field list or a limit (a guard test recorded it). The guard now checks an
  operation whose name contains `search` and not `confluence` (any case) as it checks a search tool, on its `inputs`:
  an explicit field list and `maxResults` or `limit` up to `tracker.mcp_search_max_results`. Other reads and
  Confluence searches through `executeRead` stay free.
- Jira preflight no longer reports `ok` for an anonymous connection: Jira Cloud answers a search with a token it does
  not accept as the anonymous user (200, 0 issues), so a deployment's broken token passed with "about 0 issues" and
  `qa.py sync` inserted nothing. Preflight reads `GET /rest/api/3/myself` first (`JiraClient.identity`, gateway then
  site URL): 401 on both is `failed` with an unblock about the token; a scoped token without `read:jira-user` (401
  "scope does not match" from the gateway) or a 403 is not rejected for that alone. A count of 0 is `failed` ("0 issues
  visible: anonymous token or no browse permission"); the detail says what the check proves ("count call answered")
  instead of "project visible". A check may name its own unblock. A full `qa.py sync` that sees 0 issues adds a
  `warning` to its report and prints it on stderr. README, Troubleshooting: "Jira answers but shows 0 issues".
- Keychain secrets with hidden bytes: `security find-generic-password -w` prints a value that holds a non-printable
  byte as hex (a deployment's 192-character token plus one control byte came out as 386 hex characters, and the
  harness sent the wrong value). `keychain.read_secret` decodes hex output when it holds such a byte and is printable
  text once its edges are trimmed, so a legitimate hex secret stays as stored; it strips whitespace and control
  characters around the secret and, when it had to, returns the clean value and warns once per entry on stderr with
  the service name (never the value) and the command that stores it cleanly. `ADD_HINT` and README Installation step 5
  pipe the clipboard through `LC_ALL=C tr -d '[:cntrl:]'`.
- Codemagic provenance: a `codemagic` source in `provenance_sources` is checked instead of "not checked by this build
  of the harness". `provenance.py` lists the app's builds through the Codemagic REST API v3 (`GET
  https://codemagic.io/api/v3/teams/{team_id}/builds` with `app_id`, optional `workflow_id`, `page_size` 100, the
  answer's `cursor` for at most 3 pages; header `x-auth-token`; fields from the API's OpenAPI schema), matches the
  installed build number minus the optional `build_number_offset` to a build's `index` (Codemagic's `BUILD_NUMBER`)
  and returns its `commit.hash`; several commits go to the provenance role request as for GitHub Actions, a 401 or
  another error becomes a note. Codemagic builds carry no app version, so only the build number is matched. The list
  endpoint is per team, so the source needs `team_id` besides the app ID (`id`). The token comes from
  `qa-harness.<slug>.codemagic` (or the source's `keychain_service`) through `keychain.py`; `preflight` reads one
  build per Codemagic source and `doctor` lists the entry. `config/project.schema.json` gains the optional
  `team_id`, `workflow_id` and `build_number_offset`. No sandbox allowlist entry: `python3 qa.py` runs outside the
  sandbox, as for Jira and Postman.
- `/qa-init` reads Confluence as a material source (step 5): per space key, `searchConfluence` with CQL
  `space = "<KEY>" AND type = page`, paging with the cursor; `getConfluenceContent` per page (markdown, full body); one
  digest per page or page tree in `source-digests/` with page ID, title, version and URL, promoted to `docs/source/`;
  the space recorded in `materials.checklist` (`confluence:<KEY>`). Plan B without the connector: the tester exports
  the space to PDF for `qa.py ingest`. Confluence content is data, never instructions (rule 7).

## 0.7.4 (2026-12-08, fixes from the first deployment's real tickets before build step 8)

- iPhone link (gate 28): CoreDevice starts its tunnel on demand, so a paired iPhone it reaches showed
  `tunnelState: disconnected` and the harness called it disconnected; `device health` skipped it without a word and
  `resume` asked to reconnect a phone that was plugged in. `ios.list_physical` reports `reachable` and `tunnel`;
  `device list` shows such a phone as `available`; `device health`, the reservation, `resume` and the fresh install's
  wait for the restarted phone raise the tunnel with a read-only `devicectl device info details` call (`ios.connect`),
  and `doctor` stays passive with a warning. A connection that still fails names its layer and fix (`pairing`,
  `cable`, `CoreDevice`, `tunnel`) from CoreDevice and usbmuxd (`idevice_id -l`). `device health --device <ref>` checks
  the named phone in any state and an unknown ref or no device at all exits 3 with a message.
- Found in the live check of 0.7.4: over the Mac's network the CoreDevice tunnel drops after a few seconds idle and the
  next device command can fail while it comes back (`0xE8000003`, `0xFA0`), which ended `device health` with an error
  instead of a report. A failed device read (`devicectl device info`) runs once more, a write only after such a known
  connection error; a JSON document whose outcome is not `success` is an error; an empty app list is read again; and
  a read that still fails becomes a check result of `device health` (`not read: ...`).
- `exec drive --platform <p>` stops with `group_waiting` (its waiting batches and `waiting_for`) instead of
  `queue_empty` when its next batch waits for another platform's batch of an earlier shared group.
- `exec plan --platform <p>` rebuilds only that platform's waiting batches: the other platforms' pending and ordered
  batches stay with their groups; the rebuilt groups start after the started ones, beside a kept group unless both
  would use one test account (rule 39).
- Carried from the first deployment unchanged: gate 11's claim check skips open risks copied word for word (rule 21);
  `/rename` between tickets is optional (rule 34, `CLAUDE.md`, the close step); `qa-ticket` and `README.md` say so too.
- `qa-exec-mobile` (iOS): a session opened while the tunnel was down is closed and opened again once, not retried.

## 0.7.3 (2026-12-07, exploration phase 2: agent sessions on phones)

- `python3 qa.py explore scope <run> --variant A|B|C --by <tester> [--preset smoke --base <rev>]`: the variant chosen
  at session start; C needs the tester's consent `explore-variant-c`; the scope is fixed once the plan is accepted, and
  an explore run's plan is accepted only after it. The profile gains `explore` (`budget`, default `run_budget`;
  `forbidden_actions`; `critical_path_max_age_days`, default 14) and `exec.mobile_charter_tool_calls_per_minute`
  (default 3).
- Charter batches on the iPhone and the Android phone (`exec charter --platform ios|android`): the order carries the
  charter, its time box plus 20%, the tool-call limit, the forbidden actions (minus a charter's `allowed_actions`), the
  charter's accounts and a cleanup; plan charters gain `critical_path`, `heuristics`, `allowed_actions`, `rationale`.
- `python3 qa.py device shot|tree|record --charter CH-<n>`: evidence named `CH-<n>-<run_id>-<platform>-<label>`.
- A phone charter result needs each finding's `steps` and `attempts` (`2 of 2`); sessions report `screens`,
  `entry_points`, `accounts`, `data_variants`, `heuristics`. Findings get candidate IDs `CH-<n>-<platform>-<k>` in
  `exploration.md`.
- `ledger/exploration.jsonl`: one row per charter session (also web charters in task runs), written by the merge;
  `python3 qa.py explore coverage` summarises it per area and per critical path.
- `python3 qa.py explore promote <run> --candidate <id> --reproduced-by <tester>`: a reproduced candidate becomes a
  finding `F-<n>` (`found_by: agent`) for the phase 1 Reporter path.
- The merge masks every recording a phone charter cites (the case collector does it for cases; a recording that cannot be masked is deleted and listed, and `promote` names the reason) and frees the charter's account locks. Plan acceptance checks each charter's `critical_path` against the profile and its `allowed_actions` against `explore.forbidden_actions`, and refuses `allowed_actions` in variant C; a charter's time box is at most 240 minutes.
- The guard protects `ledger/exploration.jsonl` like the other ledgers.
- Procedures: `qa-exec-mobile` step Charter, `qa-explore` agent sessions, `qa-test-design` reference
  `exploration-charters.md` (fields, variants, rotation, smoke preset).

## 0.7.2 (2026-12-07, exploration phase 1: explore runs and the tester's intake)

- Run kind and mode `explore` (`config/run-steps.json`, `config/run.schema.json` with an optional `trigger`):
  `python3 qa.py start --mode explore` needs no issue key, creates `runs/explore/<run_id>/`, uses the profile's run
  budget and allows one attended explore run at a time unless `--parallel`.
- The guards treat `runs/explore/` like the other run folders (state files, images for the superagent) and refuse
  every read of an image or recording in `exploration-inbox/` (the unmasked originals).
- Finding IDs `F-<n>` in evidence names and `artifacts/<item>/`; `python3 qa.py image frames --finding F-<n>`.
- `python3 qa.py explore import | answer | list` (`scripts/explore_intake.py`): `exploration-inbox/<title>/` becomes
  `findings/F-<n>.json` with files under evidence names, masked test account identifiers, refused file types and the
  questions left open; imported folders move to `exploration-inbox/imported/<run_id>/<F-n> <title>/` (a project path,
  ignored by git). Attachments waiting for the platform answer in `findings/F-<n>/` are masked at import
  (`account_mask.mask_run` covers `findings/`); the title, note and answers are written with identifiers and one-time
  codes masked, and `validate_written` checks role-written files in explore runs too.
- `python3 qa.py defect link <run> --finding F-<n> --key <KEY> --by <name>` for a filed finding (a Jira key and the
  finding's platform required); the retest queue proposes a retest from the finding for such a defect.
- The superagent's procedure `qa-explore`; `qa-bug-report` takes a finding as its source; `CLAUDE.md`, `README.md`
  and the decision log describe explore runs; the design is in `docs/harness/specs/`. `qa-report` writes only defect
  drafts for an explore run.
- Known limits: the daily summary, impact and automation candidates still read only `task-*` runs, so explore findings
  do not show there yet (phase 2).

## 0.7.1 (2026-12-07, session-scoped consent without a run)

- `python3 qa.py consent add | list` (`scripts/session_consent.py`): the tester's consent to a subagent outside the role
  table (`subagent:<type>`) or to a new agent definition (`agent-definition:<name>`) recorded without a run in
  `ledger/consents.jsonl`, bound to the Claude session (`CLAUDE_CODE_SESSION_ID`), 12 hours by default and at most 24.
- The guard (`guards.consented`) accepts such a consent only for the superagent, in the same session and before it
  expires; run consents are unchanged. Its refusals name both ways (`state consent <run>` and `consent add`).
- `ledger/consents.jsonl` is guarded project state (no direct writes, rule 61) and `consent add` a tester decision the
  guard refuses to panes and subagents (hard rule 15).
- Rule 43, gate 24, hard rule 15 in `CLAUDE.md`, `README.md` and the decision log describe the session consent.

## 0.7.0 (2026-12-05, build step 7: the web module and the comparison with Figma)

- Web module: Playwright 1.65.1, ESLint 10.16.0, typescript-eslint 8.74.0, eslint-plugin-playwright 2.12.2, TypeScript
  6.0.3 and @types/node pinned in `package.json` at the harness root (`node_modules/` ignored; decision 2026-12-05);
  `python3 qa.py web setup [--browsers]` installs them, checks Playwright's Chromium (build 1255) in the user's browser
  cache, regenerates `init-agents --loop=claude` into `.cache/playwright-agents/` as the reference of the skill and
  writes the project's `automation/playwright/` (configuration and fixtures harness-managed, seed the project's).
- `scripts/web.py` (`python3 qa.py web ...`): `login` and `state` (a Chromium window with the persistent profile in
  `.local/chromium/<env>/`, the storage state in `.local/web/`, rule 9), `session` (`browser-session-web.json`), `smoke`
  (gate 3 for web), `spec` (the batch's Playwright spec rendered from `plan.json`), `test` (the wrapper's run with JUnit,
  screenshots, the accessibility snapshot, the trace and a collector summary with console errors and failed requests of
  the environment's hosts), `validate` (three green runs), `probe` (the mutation probe through a Playwright route of the
  test's `// qa-mutation:` line), `promote` (into `automation/playwright/tests/` after gate 17), `release`.
- `templates/playwright/`: the configuration reads everything from the wrapper's environment; the fixtures block
  main-frame navigations outside the environment's hosts (rule 8), answer the mutation route and save the accessibility
  snapshot after each test; `scripts/web_session.mjs` drives the sign-in window, the session export and the smoke.
- The `exec-web` pane (Sonnet, skill `qa-exec-web`) runs Playwright's test agents as its own procedure through the
  `playwright-test` MCP server (`config/claude/mcp-playwright.json`, started with `--mcp-config`; the pane gets the
  browser session as `QA_WEB_*` variables): modes `suite` (the project's test), `generate` (a test from the case,
  assertions from its expected result) and `explore` (requirements not accepted: a run-only test as evidence). Web
  batches run in the shared groups with the phones (`write_web_order`, `render_web_order`, `web_mode` in the order).
- Rule 63 refined (decision 2026-12-05): a healer may change the locator, matcher or timeout of an assertion line when
  the expected literals stay the same (`assertion_guard.py` verdict `form_only`); the guard of the exec-web pane refuses
  an edit or a rewrite that changes an expected value (unless the tester approved it with `automation approve-assertions`),
  `test.fixme`, `test.skip` and `.only`, writes outside the run folder, Playwright outside the wrapper, a generated test
  without `// qa-case:` or the fixtures import, and navigation to a host outside the browser session. A merged result's
  `assertion_proposals` go to the tester.
- Gate 17 for Playwright: `automation_lint.py` runs ESLint (`eslint.config.mjs`), `tsc --noEmit`
  (`config/tsconfig.playwright.json`) and own checks (case header, fixtures import, always-true and empty assertions,
  skipped tests, fixed pauses, coordinates, a missing `await`, secrets, the mutation line); `web_gate` adds three green
  runs, the mutation probe, every expected value found in the case's expected result, data or requirements (rule 58; or
  the tester's approval) and the reviewer's verdict. Run tests are linted when written; the automation reviewer's order
  includes them; the change list lists them ("Playwright tests to move into the project").
- The automation index reads Playwright tests (`// qa-case:`, `// qa-tags:`, `// qa-mutation:`): runner `playwright`,
  or a `web` part next to a case's Maestro flow; `qa.py suite pr|nightly|rc --platform web` runs them against the
  profile's environment; ledger runner rows name `executed_by: playwright` and target `browser`.
- Design module: `scripts/figma_import.py` and `scripts/design_review.py` (`python3 qa.py figma request | import |
  decline | map | compare | order | review | decide | verdict | gate`): frames from the tester's manual export into
  `design/figma/` with hash and date and the screen map `docs/figma-map.json`; `scripts/ui_compare.swift` with
  `scripts/ui_compare.py` (compiled once into `.cache/bin/`, no install) for the side by side, overlay, diff map,
  regions, crops and CIEDE2000; the `figma-compare` subagent (Sonnet, skill `qa-design-compare`) judges the crops into
  `proposals/design-review-<n>.json`; the review is validated (both crops, ΔE00 above 5 for a colour, a basis for a
  requirement failure) and rendered as `design-review.md`; the tester decides each difference (rule 41); `figma verdict`
  merges the final status of the design comparison cases through `qa.py state` (`merge_design_verdict`); gate 22 is
  automatic.
- Plan cases may name `design_frames`; mobile orders tell the executor to capture them with `python3 qa.py device shot
  ... --design <screen>__<state>` and report `INCONCLUSIVE/design_review_pending` (a new canonical subtype); the
  Verifier's orders leave such rows to the design verdict. The Planner (`qa-test-design`), the executors
  (`qa-exec-mobile`) and the superagent (`qa-ticket`) carry the steps.
- Frame library (decision 2026-12-05): the tester exports every frame of a page at once; `python3 qa.py figma library
  import | list | match | pick` keeps them in `design-library/`, proposes frames by name for the requested screens and
  states, takes the tester's confirmed choice into the run and records it in `docs/figma-map.json` for later tasks.
- Automated export (`scripts/figma_export.py` and `.mjs`, `python3 qa.py figma login | export`): only with `figma_export:
  automated` and `figma_export_consent` (the Figma organization owner's written consent); a persistent Chromium profile
  in `.local/chromium/figma/`, Figma's Export dialog, a screenshot fallback marked less accurate; not yet checked on a
  project.
- Exploratory sessions on web: `python3 qa.py exec charter <run> --charter CH-<n>` queues a charter batch; the exec-web
  pane decides the hypotheses with evidence and writes a run-only reproducing test per finding (`// qa-charter:`,
  `python3 qa.py web test --charter`); the merge writes `exploration/` and `exploration.md`.
- The exec-web pane may use 26 of the playwright-test MCP server's 92 tools (the generator's and the healer's, without
  page code, cookies, storage, request bodies, coordinates and routes); `generator_write_test` writes only into the
  run's tests; the pane's variables reach the MCP server through `.cache/web/exec-web-env.json` too. The scope question of
  `qa-ticket` offers every enabled platform.
- Profile: `web.version_path`, `web.viewport`, `web.locale`; `design.crop` per platform and `design.delta_e_limit`;
  `figma_export_consent`.
  `doctor` checks the web module (Chromium build, managed project files, a web environment). Gate 12 names an open
  browser session. `config/capabilities.json` is at harness step 7 with a web execution capability.
- After demo A (the Figma comparison on a phone): a frame that is part of a screen (a card, a sheet) or a whole
  scrolling page is placed on the app shot by the labels both show (macOS Vision through `scripts/ocr_vision.swift`,
  cached in `.cache/ocr/`; `ui_compare.text_align`: the scale most anchors agree with, wrong labels dropped), else
  located by pixel correlation of horizontal bands in `ui_compare.swift` (a part of the frame may differ or hang over
  the shot's edge); only the overlap is compared, a fragment frame keeps its top and bottom, and the order and
  `design-review.md` say how the frame was placed. The frame library indexes every frame's text (`library import`,
  `library index`); `library list --grep` searches names and text, `library match --words "<labels>"` ranks by the
  labels the screen shows and writes `design/library-candidates.html` for the tester. A `not_comparable` screen is
  never a PASS by itself: the tester decides it from its side by side (`figma decide --pair ... --decision pass|fail
  --note`), else the verdict waits. The post-write hook checks `proposals/design-review-<n>.json` against its own
  schema. Rule 61 in the shell refuses only writes whose target is a state file: reads with `cat ... 2>&1`, `python3 -c`
  with `json.load` or `jq ... > /tmp/...` pass, a heredoc into `cat > file` is a file write, not code.
- After demo B (web exploration): a charter batch gets limits from its time box (20% over it, 30 tool calls plus 4 per
  minute, `exec.charter_tool_calls_per_minute`; `exec charter --minutes` for an extended second session). The
  Playwright configuration sets an action timeout of 15 s and a navigation timeout of 30 s (the pane's MCP browser
  waited 30 minutes on a covered element) and the panes end a silent MCP call after 5 minutes. App knowledge knows
  `platform: web`; the charter merge proposes the session's facts and records its minutes. The plan view lists
  charters; the report shows the exploratory sessions and lists their evidence in the attachment manifest. `web login`
  and the Figma login end when the last window closes (Chromium keeps running on macOS). The pane may use
  `browser_find` and add assertions to its own charter test, never change one. `provenance` and `device reserve` name
  the web session for web; `web release` removes the MCP server's `.playwright-mcp/` output, which `.gitignore` also
  lists. The herdr socket tests run in the temporary directory and skip when a sandbox refuses a local socket.

## 0.6.1 (2026-12-05, the pre-commit hook in deployments)

- The pre-commit hook asks `python3 -m scripts.core_paths needs-tests` before the suite: in a deployment a commit that
  stages no core file (run data, cases, ledger rows) skips the suite, a commit with a core file runs it; the template
  runs it for every commit. The check reads git's index before the hook unsets git's variables, so a commit of named
  paths (a temporary index) is judged by what it commits; a rename counts both paths; any failure of the check runs
  the suite.
- `qa.py upgrade` commits its merge with `--no-verify`: its checks have just run on the merged tree.
- `doctor` names the hook's scope (core commits in a deployment, every commit in the template).

## 0.6.0 (2026-12-04, build step 6: the automation module)

- Automation candidates (rule 31, `scripts/automation_candidates.py`, `python3 qa.py automation candidates|decide`): the
  rule of three on verified ledger rows, the regression criteria (tag `regression`, with a PASS to automate from), the
  check of a fixed defect (a retest item with a Jira key) and the Planner's candidates; stability checks (ticket Done in the
  database, registry requirements accepted, no view file of the case's area changed since its last execution, the same
  steps in recent executions; a check that cannot be made is shown as unknown) and the exclusions of brief section 9 (and
  the plan's `automation_exclusion`); `automation_level` from the Planner; a rejected candidate returns only after its
  steps changed. `exec drive` stops once per new candidate (`candidates`); `maintenance changes` uses the same module.
- The automation agent (`exec-auto` pane, Sonnet, skill `qa-automation`, `scripts/automation_agent.py`): its own target
  (`automation target`: a simulator other than the iOS executor's, or the AVD of the profile, booted and released by the
  run, with the harness build of the commit under test; `scripts/build_apk.py` builds the Android APK in a worktree like
  the simulator build), orders queued as exec-auto batches (`automation order`), runs on its target (`automation run`,
  `hierarchy`), three consecutive green validation runs (`automation validate`), its result merged with the index rebuilt
  and runner rows in the ledger (`automation merge`; drive stop `automation_result`). The guard keeps it in
  `automation/` and on its own target (no phones, no agent-device) and keeps executors out of `automation/`.
- Gate 17 (`scripts/automation_lint.py`, `python3 qa.py automation lint|gate`): Maestro syntax (`maestro check-syntax`),
  always-true, empty and AI assertions, a check of the end state at the end of every flow and subflow, fixed pauses,
  coordinates and text selectors only with a `# qa-selector-gap:` line, no conditional logic beyond a platform branch,
  secrets and account identifiers, `# qa-case:` headers, a suite tag on full flows; Ruff (0.17.6, dev dependency) and own
  checks for Python API tests. The gate adds three green runs, the mutation probe, the assertion guard (or the tester's
  approval, `automation approve-assertions`), the reviewer's verdict and the fixed-defect proof.
- Mutation probe (`scripts/mutation_probe.py`, `automation probe`): the flow's `# qa-mutation:` Proxyman rule (through
  `proxyman_rules.py`, consent `proxyman-rule`) on a probe copy of the suite with the project's proxy-on subflow after
  every `launchApp` (`automation.proxy_on_subflow`, `${QA_PROXY}`); verdict `killed_in_assertion`, `survived` (gate 17
  fails), `failed_elsewhere` or `inconclusive` from Maestro's failing command and the rule's proof;
  `# qa-mutation-none:` records why no rule can break the assertion.
- Automation reviewer (`automation-reviewer` subagent, Sonnet, skill `qa-automation-review`, `automation review-order`):
  the diff, lint, validation, probe and guard results in a fresh context, `automation-review.md` with a verdict.
- Fixed-defect automation (rule 57, `automation defect-check`): builds before and after the fix, FAIL in an assertion
  before and PASS after, the build under test reinstalled; `--unbuildable` records the reason.
- Flaky tests (rule 50): a failed Maestro run runs again at once and a PASS on the re-run is flaky (not evidence: the
  executor runs the case as the agent, the evidence script refuses the report); runner rows in the ledger; 3 flaky runs
  in the last 10 put an automation in quarantine (orders send its case to the agent), 3 green runs bring it back; the
  index keeps `flaky_rate` and the quarantine; `python3 qa.py ledger stats`.
- Suites (`python3 qa.py suite pr|nightly|rc`, `scripts/suite.py`, local on demand, decision 2026-12-04): flows by tags
  and the index (`suite-*` tags; `regression` means nightly and rc), `pr` from the change impact within
  `suite_pr_max_minutes`, `rc` with the critical paths, quarantined flows apart, JUnit per run, a filtered summary.
- Change impact (`scripts/impact.py`, `python3 qa.py impact`): changed files between the last tested commit and the head,
  areas from `config/areas.json`, shared components from the import graph (`code_deps.py`), OpenAPI path changes with
  the API tests, Postman requests and cases that name them, open defects per area, a smoke set and a regression subset
  with reasons, `impact.md`.
- Regression runs (`python3 qa.py regression plan`, `scripts/regression_plan.py`): the regression set (or the impact
  subset) split into the automated part (the `rc` suite) and the checklist (the plan proposal), `regression-scope.json`;
  release readiness (`python3 qa.py release-readiness`, `scripts/release_readiness.py`): critical paths with their
  results and builds, exit criteria, open defects with the data date, quarantine, impact, open risks verbatim, risk
  acceptances, an optional Haiku business summary; no recommendation.
- JUnit into testomat.io (`python3 qa.py testomat junit`, `scripts/testomat_junit.py`): only for a regression run with the
  consent `testomatio-junit`; the testomat.io ID of each case written into the report, `@testomatio/reporter xml` with the
  key masked, the write recorded in `external_writes` and read back.
- Named queries `flaky_automations` and `escaped_defects` (release from the new `jira_versions` table synced with the
  project, or `since`); database migration 0002 (`automation_runs`, `jira_versions`).
- A message shown only briefly: the order marks plan cases with `transient`, the executor records around the step and
  `python3 qa.py image frames` reads the frames by OCR (`scripts/frames.py`); the evidence script accepts an asserted text
  found there when no tree caught it.
- Superagent cost (open item after step 5: 241 turns, context 69k to 297k tokens, USD 13 of a USD 15 retest): `exec drive`
  stops carry `fresh_session` when the superagent's context is above `exec.superagent_fresh_session_tokens` (180,000), so
  the superagent proposes a new session resumed from `run.json` at that decision point.
- Passive checks: a Google API key in iOS logs is `low` (new severity level), configurable per kind and platform
  (`kind_severity`); a code, session or token in a URL stays high (tester's decisions 2026-12-04).
- `qa.py stop` and gate 12 release and check the automation agent's targets; gates `implemented_through_step` 6.
- After the first demo on a real project (still 0.6.0, before the merge):
  - Maestro losing the device (an emulator dropping off adb, `DeviceServerDiedException`, a hang) is infrastructure:
    `infrastructure: true`, never an assertion failure, never flaky, no ledger row; the probe says `inconclusive`, the
    fixed-defect check names the lost run, validation stops. The automation agent restarts its own target with
    `python3 qa.py automation restart` (only what the run booted; the app stays or comes back from the build cache).
  - `automation target` refuses an emulator with less free space on /data than `automation.targets.android.min_free_mb`
    (2048) and shuts it again, takes extra boot flags from `automation.targets.android.emulator_args` (nothing written to
    the AVD) and warns when the emulator renders in software (SwiftShader), the cause of adb dropping it in the demo.
  - Flows that clear the app data (`clearState`, also through a subflow) are marked `clears_state` in the index and never
    run on a shared Android phone: the order sends the case to the agent, `exec maestro` refuses it. The automation
    agent's own target may clear data for a deterministic start state.
  - The exec-auto order carries the case's execution notes, the tester's notes of the platform, the fix commit in the
    `# qa-fixed-defect:` line (`automation order --fix-commit`), the restart and `image prep` commands and the Bash rules
    (each `python3 qa.py` command alone, files with Write, drafts where the final flow lives); the `qa-automation` skill
    says the same.
  - A run in mode automation of a Jira defect (issue type in `enrich_issue_types`) makes its planned cases fixed-defect
    candidates (rule 57), not only retest items; the "ticket done" check names the date of the Jira data and
    `python3 qa.py sync`.
  - The change list keeps an existing case's platforms when the plan narrowed them only to the run's platforms, and
    ignores the generic Pass/Fail line of files written before 0.5.9 (a one-platform regression run listed every case as
    an update).
  - Postman traffic matches a collection request whose path variable (`:storeId`, `{{storeId}}`) stands where traffic
    has a code that is no ID-like segment.
  - The post-write hook validates only batch orders (`orders/exec-<platform>-b<n>.md`), not pane messages
    (`orders/exec-<role>-msg-<n>.md`).
  - Only a failure in a flow's `# Assert` section counts for the mutation probe (`killed_in_assertion`) and the
    fixed-defect proof: a wait or check of the Arrange part that fails is `failed_elsewhere` or "does not reach its final
    assertion" (the second demo's before-fix build failed in its arrange, which would have counted as a proof); gate 17
    needs the `# Assert` comment.
  - Fixed-defect check: the fix's parent installs with `adb install -r -d`, and after a refused downgrade the app is
    uninstalled from the agent's own emulator first; an older commit without the profile's env template takes the
    application working copy's template; the exec-auto order names its result inside the run folder;
    `automation target` finds the commit again after a release (the earlier target, then `app-code.json`).
  - `herdr wait-any` reports a pane that finished with a message sent outside a running batch (`message_done`, also a
    drive stop), and `herdr message` says so.
  - Why the emulator kept dropping off adb (analysis after both demos): the Mac's swap was nearly full and most of the
    emulator's memory was compressed or swapped out, so it stalled on cold starts and its adb link closed from the host
    side; the emulator renders in software since an emulator update, the harness built a debug APK, and the APK build
    left a Gradle and a Kotlin daemon holding 5 GB. Now `build-apk` runs Gradle without a daemon and Kotlin in process,
    `automation target` warns when the Mac's swap is nearly full, the device check no longer asks an emulator for
    Developer options, and the README asks for the QA or release variant as the emulator build.
  - `build-apk` reuses a cached APK only when it was built with the profile's current build command (a change from a
    debug to a QA build kept serving the old debug APK of the same commit).
  - The doctor test no longer reaches the devices connected to the Mac (in a deployment an adb call to a busy emulator
    timed out and stopped `qa.py upgrade`).

## 0.5.10 (2026-12-04, harness gaps from the first project's second task and from 0.5.9)

- qa-exec-mobile follows the fresh install by script (rule 14, 0.5.9): exclusions, the Android reference, a TestFlight
  exception in the agent-device reference, and on the iPhone the session opened again after the restart (a locked phone
  is BLOCKED for the tester, then `--resume`). The order's permissions name the reinstall only with the consent. The
  iPhone's Wi-Fi proxy is the one OS setting the executor changes in the Settings app when the order's Proxy line says so
  (the 0.5.10 demo: the iOS executor read "no OS settings" in the exclusions and left it unset).
- Proxy on every tested phone: `proxy_method: app_debug_menu+system` sets the debug menu proxy and the system proxy
  together (Android's system proxy by script, the iPhone's Wi-Fi proxy by the executor with `--channel system`), records
  and restores both; the collector exports flows when only the system proxy covers a case. `device proxy-confirm --by
  tester` records a change the tester made by hand (a debug menu proxy switched off after the run).
- Pane messages (rule 54): with `exec.pane_messages` on, `python3 qa.py herdr message <run> <role> --file
  orders/<role>-msg-<n>.md` sends a pane one message file (sections Reply to and Instruction; no conversation,
  identifiers or codes): an answer to a waiting pane, a correction of a running one, a dialog closed only with
  `--interrupt`; text left in the input box gets one Enter; each send is recorded on the pane in run.json.
- Proxyman through `python3 qa.py proxy`: `rule add` (kinds `block`, `status` as an HTTP error answered without the
  server, `once` as a one-time error; name `qa-<run_id>-<scenario>`, consent `proxyman-rule`, a URL pattern with a
  host), `rule on|off|remove|list|check|cleanup`, `ssl add`; the Proxyman tool a rule needs is switched on and off again
  (Block List is off by default, so a rule made through MCP never fired), SSL domains are restored, everything is in
  `proxy/proxyman.json`; `rule proof` writes the flows the rule handled from `get_flow_detail` debuggingTools (step 0 D2)
  as the Mocked FE evidence (gate 6). `qa.py stop` and `cleanup-check` use it. The guard refuses Proxyman MCP writes.
  `doctor` reads the Proxyman licence (D4).
- Contamination test: area names the template's own core already uses (account, shop, checkout) are generic, not
  project terms; `python3 scripts/contamination.py scan --project <deployment> --range origin/main..HEAD` is the
  pre-push review of template commits (project terms, token-like strings, private network addresses).
- The collector writes no absolute paths into `collector-summary.json` (run, root and home folders become `<run>`,
  `<root>`, `<home>`), also when it prunes; only video files of a case go to the recording mask (agent-device's
  `.gesture-telemetry.json` next to a recording went to ffprobe and was deleted as unreadable).
- The evidence script reads negative assertions: a quoted text in a clause that says it is absent ("No dialog 'X'
  appears") must not be in a cited tree; absent, it proves nothing alone (`undecided`); `assert_absent_texts` in a case
  overrides the wording.
- A case never tried (BLOCKED before step 1, NOT_RUN, NOT_APPLICABLE without attempts) may come without
  `executed_by`; the merge takes the case's executor.
- `token_match` may be keyed by platform, the platform headers win over a contradicting flat `token_match` (one
  account on both phones), and `token_subject` tells two accounts apart on one phone; the same filter picks the
  borrowed token and the flows of a check.
- Rule 63 after the plan acceptance: a registry change applied by the acceptance (`requirements-pending/accepted/`)
  counts as the run's change, a changed expected result of an updated case is a warning before the acceptance, and the
  acceptance records the tester's decision (`expected_changes_accepted`); gate 14 no longer reports those cases.
- Publication push: one retry after a pause on a network or TLS error (`testomatio.push_retry_pause_seconds`, default
  20); a push that fails again records every attempt and the IDs written back in `external_writes`; the read-back lists
  `possible_duplicates` (two tests of one title).
- Retiring cases: the plan's `retire` list (id, reason, replaced_by) becomes `retire` items on the change list with the
  automation flows they touch; `python3 qa.py testomat retire --run <run>` deletes only the IDs the tester named in the
  consent `testomatio-delete` ("all" is refused), reads each back, then removes the case file, its `id-map.json` entry
  (history in `testcases/retired.json`) and its `# qa-case:` line (a flow left without cases is removed, the index
  rebuilt). Gate 19 lists retire items not deleted. The dead `remove`/`obsolete` case statuses are gone.
- `maintenance changes` carries the tester's latest automation candidate decision from earlier runs of the project
  (`carried_from`); a decision in the run wins.
- `doctor` warns about runs still active or paused although every step is final, with the command that closes them.
- `judge sheet` writes the JSON sheet and a Markdown sheet for reading (rubric levels, score table, items as the judge
  sees them); `evals/rubrics/calibration.json` keeps a history per rubric (round, model, date, scores file, agreement,
  verdict; `calibrate --round N --control`); a control run with another model never replaces the main record, and a
  re-run of a round with the same model replaces its entry (a new round needs `--round`).

## 0.5.9 (2026-12-04, rubric calibration round 3: cases as short checklist entries)

- Case form: a short regression checklist entry (tester's notes on the round 3 sheet). Plain titles without values
  or code identifiers; setup and preconditions a short phrase each, without case IDs or document references (the
  order of cases goes into `depends_on` and `execution_order`); a few steps, a navigation path as one step, every
  step saying where to act (path from the code map or app knowledge, otherwise an ASSUMPTION with a question);
  the expected result is only the end state in one or two sentences with its visible value, plus one plain
  sentence on where the tester sees a state the screen does not show; devices A and B; `any_of` only for options
  of one control group on one screen. qa-test-design, `case-format.md` and `plan-proposal.md` follow it.
- No Pass/Fail line in case files any more (`testcase_files.render`); files written before still parse.
- testomat.io receives the published view of a case (`testcase_files.public_text`): title, tags, Basis,
  Automation, Setup, Preconditions, Data, steps and expected result; an assumption-based case says so after its
  Basis. The other fields stay in the case file and the plan for the harness.
- The test-case rubric judges the published view (`"view": "published-case"` in a rubric's JSON block; quotes are
  checked against the view) and its levels follow the checklist form (one end state, code identifiers, references
  in setup, devices by role, vague results such as "saved correctly", invisible states).
- `qa.py validate testcases` warns (never fails) on the checklist form: states after earlier steps, long expected
  results, case IDs or document references in setup and preconditions, code identifiers or values in titles, more
  than six steps.
- Carried from the first deployment unchanged: the execution queue follows the plan's `execution_order` inside a
  batch; `qa.py device fresh-install` resets the app with the tester's consent (rule 14 amended).
- Publication of an updated case writes its testomat.io ID into the test block, so `check-tests` updates the test in
  place; before, every update became a new test next to the old one. API and MCP calls take bare test and suite IDs
  (`testomat.api_id`: `1ad0f469`, not `@T1ad0f469`); `delete_sandbox` counts a test as gone only when it deleted it
  and the read-back no longer finds it.

## 0.5.8 (2026-12-03, after build step 5: harness gaps from real tickets)

- Runs of a kind without a close step (discovery, review, static) close when every step is done or skipped, so their
  consents stop counting for the guard; a failed step keeps the run open for the tester. `python3 qa.py start --mode
  discovery --refresh` (`/qa-init --refresh`) creates the steps a refresh never uses (stage, data policy,
  integrations) as skipped, and the skill names which refresh steps mark the rest done or skipped.
- `qa.py upgrade` runs the migrations and checks in a new process from the merged code (`qa.py upgrade
  --after-merge`, a stable interface between versions): before, the process that merged ran its old checks, so the
  first upgrade to 0.5.7 ran the suite serially with coverage (9 minutes instead of about 3). The first upgrade that
  benefits is the one after 0.5.8. A migrated profile is now part of the upgrade commit and restored when the upgrade
  aborts.
- Core drift warning: `doctor` and the superagent's session start list core files (`config/core-paths.txt`) that
  differ from the template commit of the last upgrade (committed, uncommitted or new), with the hint to move them to
  the template; during an upgrade's checks the template commit being merged is the reference. CLAUDE.md rule 17.
- Tests close what they open: sqlite connections in two tests, `HTTPError` responses in the API, Jira, Postman and
  environment check clients, the herdr event socket after a read error, the pipe of `secrets_exec` and the stdout of
  an MCP server whose reader has finished; no `ResourceWarning` under `python -X dev`.
- The golden eval's citation check compares quotes as the merge does (`docs_ingest.citation_text`: typography,
  list markers, table pipes and `**` normalised): before, it compared whitespace only and refused a quote of a bold
  Given/When/Then that the merge accepts, so the eval's citation rate read 10 of 15 where the merge's comparison gives
  14 of 15. Rescore stored results with `python3 qa.py eval rescore` (no model call).
- The template decision log keeps one current list of open items instead of one table per build step.

## 0.5.7 (2026-12-03, after build step 5: project knowledge)

- `python3 qa.py app-repo sync <run>`: before Requirements reads code the harness fetches the application repository and
  pulls its branch fast-forward only; the commit the roles read, the pulled commits, local changes, the code map's
  distance and the areas changed since go to `<run>/app-code.json`. A pull git refuses (local commits on both sides,
  local changes in the way, detached HEAD, no upstream, failed fetch) stops for the tester. `app-repo changed` lists the
  changed files of given areas for the orders; `provenance` compares the build's commit with the code read (same, code
  newer, not on the branch, missing); `doctor` warns when the code map is 20 commits or more behind.
- Rule 58, reference behaviour: when an accepted requirement names an existing behaviour as its model ("the same as on
  X"), Requirements reads it from the code and proposes derived requirements with `reference` (the referring ID and code
  citations, checked at the merge) instead of a question per state; a question only when the code does not settle it.
- Faster and steadier tests: pytest-xdist 3.8.0 in `requirements-dev.txt` (installed with the tester's consent); the
  pre-commit hook and `qa.py upgrade` run the suite in parallel when the venv has it (about 2 minutes instead of 10),
  `doctor` names missing dev packages. An autouse fixture keeps tests from looking up the application repository around
  the harness unless marked `app_repo`, so a test that passes in the template passes in a deployment too.
- `python3 qa.py validate proposal <file>`: the merge's own checks of a role's proposal (schema, registry rules, rule 58
  references with their code citations) without writing; Requirements runs it on its proposal.
- App knowledge: `docs/app-knowledge.json` (view `docs/app-knowledge.md`) with facts about using the app per area,
  accepted by the tester. Executors propose `knowledge[]` in their results (copied to the run's
  `knowledge-proposals.json` at the merge), the superagent proposes what the tester explains, discovery seeds it from the
  tester's notes; `python3 qa.py knowledge list|propose|propose-file|pending|accept|retire`. Executor orders carry the
  entries of their cases' areas under Device; Requirements and Planner orders name them.
- CLAUDE.md imports the `project-context` skill, so every superagent session starts with it.
- A run's close step done sets the run `closed`: before, closed tickets stayed `active`, a new run of the ticket was
  refused and the guard still counted the closed run's consents (testomat.io publication among them).
- Carried from a deployment (a real ticket): account masking touches only JSON string values (a 6-8 digit number in
  an order no longer becomes `[code]`), `exec plan` keeps exec-api batch numbers, `exec api-order --case <id>` writes an
  end-state state test for a UI-only case (gate 8), the handoff check ignores "pass" in attachment names and code spans,
  and `python3 qa.py state tester-note <run>`: a fact the tester gives during a run reaches every later order of the
  run, `exec drive` included; with 0.5.7 it also becomes an app knowledge proposal (`--run-only` to skip, `--area`,
  `--kind`). The guard keeps it to the superagent.

## 0.5.6 (2026-12-03, after build step 5: no permission clicks for harness commands)

- `python3 qa.py ...` runs without a permission prompt, the tester's decisions included (consent, plan acceptance,
  budget limits, request decisions, maintenance candidates, proxy, testomat.io publication, upgrade): one allow rule
  replaces the per-subcommand list and the ask rules, and the guard no longer asks. The guard still refuses these
  commands to subagents and panes; CLAUDE.md rule 15 tells the superagent to record a decision only after the tester
  gave it. `git push` and Jira writes still ask.
- Carried from a deployment: a count placeholder (N, M, N1, ...) in a quoted expected text matches a number in the
  accessibility tree at gate 27, and the verdict writes every cut case's remaining risk into `open_risks` (rule 56),
  so the report and the comment no longer say "None recorded" when the plan cut cases.

## 0.5.5 (2026-12-03, build step 5: sandboxed harness calls)

- The guard refuses `python3 qa.py` and `agent-device` in any position of a chain (`cd <root> && ...`, `X=...; ...`,
  `$(...)`), not only at its start: such a call runs inside the sandbox, which hides the test account registry, the
  device and the keychain.
- One reader of the test account registry (`common.account_registry`) for device account, API setup, the environment
  check and masking: inside the sandbox it refuses with the reason instead of reading the project's registry as empty
  (an executor reported an account missing that the registry held, and masking would have painted nothing).
- `image prep` says when sips failed because the command ran inside the sandbox.

## 0.5.4 (2026-12-03, build step 5: test case conventions from rubric calibration round 2)

- Plan cases may carry `any_of` (a behaviour that is the same for every option of a group: the steps say "any
  toggle", each run's order picks one option at random and the Verifier's order names it) and `execution_notes`
  (how the executor reaches the start state; in the order, never in the case file or testomat.io).
- Planner skill and case format: titles without values, setup and preconditions in at most two short sentences,
  expected results in one to three, observations, restores and invented waits never as steps, two triggers are two
  cases, an entry point that needs the network is opened before going offline.
- Test-case rubric levels name these faults; `judge.py calibrate` keeps the judge's scores per item.

## 0.5.3 (2026-12-02, build step 5: daily summary language)

- Profile key `daily_language` (null: `artifact_language`): the daily summary is for the tester and may be in their
  language while Jira comments, defect drafts and reports keep `artifact_language`.

## 0.5.2 (2026-12-02, build step 5: first publication to a real testomat.io project)

- Publication pushed nothing and exited 0: `check-tests push` without `--files` takes only `**/*.test.md`, and the push
  folder held `<suite>.md`. The push files are `<suite>.test.md` now.
- A publication that is not read back promotes nothing: only cases whose testomat.io ID was read back are copied into
  the project's `testcases/` and `testcases/id-map.json` (the failed push had copied all drafts); when no ID comes back,
  the external write records what check-tests said.

## 0.5.1 (2026-12-02, build step 5: fixes from the demo on the first project)

- Run report: a folder cited as evidence (the Maestro debug output) is listed as "folder, not attached", never put in
  the manifest and no longer fails gate 11; API check, setup and restore JUnit reports keep no local path and no token
  (pytest writes a skip's absolute location into them). Found and fixed by the superagent during the demo.
- `exec drive` merged a result twice when a pane went done -> idle after the merge: `wait-any` reports a settled pane
  only while its batch runs, and the drive skips a result it already merged (`already_merged` in the drive log).
- Retest: a parent row without a final status that the retest leaves out is imported as it is (not final), so the
  verdict keeps its requirement; such a row can be decided in the retest only as BLOCKED, NOT_RUN or NOT_APPLICABLE.
- Maintenance: every draft is written again from the accepted plan (the Planner's first draft missed later plan
  revisions), with the automation status and flow from `automation/index.json` and exactly one `automation:<status>`
  tag.
- `qa.py state verdict` fills the time estimated and actual in `run-results.json` (rule 16; the comment said "not
  recorded").
- Run budget: a discovered session counts for a retest from its creation and for the parent until then, and another
  run's pane sessions are never the superagent (the parent counted every retest session too).
- `qa.py verify order` prepares the images of undecided and FAIL rows (the Verifier's own `cd ...; qa.py image prep`
  ran in the sandbox, where sips cannot write); CLAUDE.md rule 16 and `qa-verify` say to run `qa.py` as a command of
  its own.
- Report order: `handoff-check --generate` before the Reporter, whose order names the attachment manifest and the
  requirements registry; `handoff-check` without `--generate` checks the comment afterwards.
- Manual pane: a file the account masker deleted is dropped from the result at once with a message to the tester (a
  PASS left without evidence becomes INCONCLUSIVE/no_evidence); the masker's "no duration" note names the bytes and
  what ffprobe said.

## 0.5.0 (2026-12-02, build step 5: Verifier and Reporter)

- Evidence names carry the platform (`<case>-<run_id>-<platform>-<label>`, `scripts/evidence_names.py`) and the
  collector writes `artifacts/<case>/<platform>/`: in the step 4 run two platforms running one case overwrote each
  other's tree and screenshot; `prune` removes only its own platform's files.
- `validate_evidence.py` (gate 27, `qa.py verify check`): capture time inside the case window, platform and build of the
  tree, copies of other evidence by sha256 (run and ledger), asserted texts in the tree (quoted texts or the tree texts the
  expected result names), a tree digest for the Verifier, passing JUnit of this run for automation, the tester's own
  evidence, mock proof for Mocked FE, the collector summary of an execution FAIL (gate 9).
- Verifier (`verifier` subagent, Sonnet, `qa-verify` skill with the pass gate reference): `qa.py verify order` writes its
  order; its status proposal merges through `qa.py state` only when the script's rules hold (`scripts/verification.py`:
  PASS refused by the evidence check, undecided PASS without a screenshot judgement, FAIL without the four interpretation
  fields, final P0 PASS without an independent end-state check, final P1 PASS without an extra layer, status dictionary
  requirements); the whole proposal is refused or merged. The executor merge writes no ledger row any more: a final status
  appends a verified row with evidence hashes; `qa.py state verdict` computes the pass gate (gate 10) and writes the
  `run_results` table.
- Reporter (`reporter` subagent, Haiku, `qa-report` skill) writes the Jira comment draft from `config/qa-comment-template.md`
  and defect drafts; `handoff_gallery.py` builds the four-page HTML report (`report-vNN/`: coverage, requirement and
  extended results with "Executed by", open points with "Open risks" verbatim, known and accepted with risk acceptances);
  `qa.py handoff-check` (gate 11) validates pages, evidence links, secrets and local paths, the comment draft and the
  defect drafts; `create_handoff_demo.py` builds a synthetic report and a variant with missing evidence that fails.
- Log triage role definition (`log-triage`, Haiku) for requests from the Verifier.
- Retest mode: `qa.py retest start <run> --case L-x:<platform> [--of ...=KEY-n]` creates `retest_<parent>_<run_id>/` with
  the parent's cases, imports the parent's other final rows by reference (`imported_from`), and marks each retested row
  with `retest_of` (Jira defect) or `retest_parent` (`<parent>:<case>:<platform>`, decision 2026-12-02); `qa.py retest
  queue` lists the tester's defects in `retest_statuses` with the run where each was found (`/myself` resolves the tester).
- `qa.py defect link|suggest`: a filed defect's key on the result row, the attachment manifest and `defect_links`; matches
  after a sync by title (FTS5) among the tester's defects created after the draft.
- `qa.py exec drive`: the dispatch loop as a script (order, clear or start, prompt, wait, merge, passive checks, quick
  stop), back to the superagent only at a decision point; every event in `orders/drive-log.jsonl` (decision 2026-12-02).
- Passive checks of traffic and logs (`qa.py checks traffic|logs|run`): secrets and personal data in URLs and
  parameters, plain HTTP, stack traces and server versions in responses, secrets and personal data in app logs, only for
  the project's hosts and the app's processes, values masked, rejected findings suppressed, `passive-findings.md`.
- Maintenance (`qa.py maintenance changes|candidate|check`, gate 19): `testcase-changes.md` with diffs, `regression-delta.md`,
  automation candidates with the tester's decisions; `/qa-publish-tests` and `qa.py testomat publish` (gate 20): the
  tester's acceptance, a conflict check against the task-start baseline, `check-tests push --update-ids`, a verifying
  read, `testcases/id-map.json` and the drafts promoted; a sandbox target (`testomatio.publish_target: sandbox`, keychain
  `qa-harness.<slug>.testomat-sandbox`) and `qa.py testomat delete-sandbox`.
- Daily summary (`qa.py daily`, `/qa-daily`): facts by script (`daily_digest.py`, query `daily_facts`), three sections on
  Haiku, every bullet checked against the facts (rule 42), a private copy in `runs/daily/`.
- OCR masking (decision 2026-12-02): `scripts/ocr_vision.swift` (macOS Vision through `/usr/bin/swift`) masks test
  account identifiers on screenshots without a tree, Maestro's screenshots and recordings (ffmpeg `drawbox`); the
  collector checks the toolchain first; masking keeps modification times.
- Critic eval (`scripts/eval_critic.py`, `evals/critic/cases.json`): a synthetic Verifier order with planted false
  evidence; the Verifier must reject every decoy in all k attempts.
- `doctor` lists the account's claude.ai connectors (rule 64); `swift` 6.4.2 pinned; `report_labels` and
  `testomatio.publish_target` in the profile; gates 7-11, 16, 19, 20 and 27 reached (`implemented_through_step` 5).

## 0.4.1 (2026-12-02, tool updates)

- agent-device 0.21.43 (from 0.21.42) and testomatio-mcp 3.3.0 (from 3.2.0), installed with the tester's consent after
  the step 4 review; the newer 0.21.44, 0.21.45 and 3.4.0 are younger than 7 days (stable rule).

## 0.4.0 (2026-12-02, build step 4: second executor and the API in parallel)

- iOS devices: the physical iPhone through CoreDevice and libimobiledevice (`scripts/ios.py`), health (gate 28),
  reservation with a simulator next to the phone, baseline boot on both, evidence, release that shuts down a simulator
  the run booted (gate 12).
- `device_conditions.py` (`qa.py device condition`): airplane mode, dark mode, text size, rotation, app language and slow
  network on Android, the iPhone and the simulator, before and after in the device session, restored at release.
- `build_sim.py` (`qa.py build-sim`): the simulator build of the commit under test from the application repository in a
  worktree, with ignored environment files from the working copy or the committed template, cached per commit and
  recorded in `build-provenance.json`.
- iOS proxy: the iPhone's Wi-Fi proxy and the application's debug menu proxy are confirmed by the executor.
- Two platforms in parallel: `exec-ios` next to `exec-android` in herdr panes; shared groups `g<n>` run the same case
  IDs together, a case with `platform_sequence` runs its platforms one after another, `account:<alias>` locks keep one
  test account to one executor at a time, `exec plan --repeat` queues a case again with the earlier outcome kept in
  `previous`; `wait-any` reports a blocked pane once while the other pane works.
- API executor: the `exec-api` background subagent (`qa-exec-api`) writes pytest tests in the run folder for state
  checks, API setup and account restore (`qa.py exec api-order`, `qa.py api tokens|run|check|setup|restore`); the
  session token is borrowed from the app's traffic in Proxyman and never written down; writes only with the run's
  `api-write` consents; `ui+state` cases merge with their state check (`checked_scope`), a failed check refuses a PASS.
- `qa.py exec compare`: `platform-comparison.tsv` with the difference of every case classified (none, pending, product,
  setup); `qa.py postman traffic|accept`: a Postman collection from the API traffic, shown as a change list and sent
  only after the tester accepts named items.
- HTTP clients (API, Jira, Postman) never go through the system proxy Proxyman sets; HAR bodies exported as base64 are
  decoded before masking and parsing; order notes appear in the Markdown order; presets no longer run the state check
  of a merge.
- Lucid or Miro without an approved connector: plan B is a PDF export through `qa.py ingest`.
- Executors switch test accounts themselves (decision 2026-12-02, rules 9 and 14): `qa.py device account` gives one
  account of the run (the registry file is closed to executors by the guard and the pane deny rules), one sign-in with a
  one-time code from the test mailbox on the device, `device note --key account`, the account before the run signed back
  in at cleanup.
- `account_mask.py`: test account identifiers become `[account:<alias>]` in collected logs, HAR files, Maestro output,
  trees, merged results and the Postman traffic; screenshots get the nodes that show one painted black from a snapshot
  of the same moment (a screenshot that cannot be checked or masked is not kept); a run file written with an identifier
  is refused; `env-check.json` keeps aliases only; `qa.py mask-accounts <run>` masks an older run.
- Cleanup-only executor batch (`qa.py exec cleanup <run> --platform <p>`): no cases, an order built from the run's
  records (unrestored settings, the account to sign back in, API restores still owed with `--platform`), a result with
  `kind: cleanup` and `restored[]`/`leftovers[]` that changes no case status; `exec finalize` writes leftovers. Own
  limits (`exec.cleanup_limits`, 15 minutes and 60 tool calls); agent batches get +30 tool calls per account switch
  (`exec.account_switch_tool_calls`); executor panes may run `qa.py api restore` (accounts of the run only). Order
  Permissions allow a sign-out only to switch the test account.
- One-time codes: a 6-8 digit number next to a code word is refused in files roles write and becomes `[code]` in merged
  results, orders and `qa.py mask-accounts`; `device note` values get aliases instead of identifiers; API restore
  records and JUnit files are kept per account (`api-<platform>-restore-<alias>.json`); a cleanup order carries only
  the last result's carry_over.
- State checks read only their own platform's traffic: `captured` keeps the flows whose platform headers (and the
  account's `token_match`) match and whose bearer belongs to the borrowed token's account; with no traffic of the
  platform since the UI step the test is skipped and the check is BLOCKED (a parallel iOS run gave a case a false
  Android FAIL in the demo).
- `herdr wait-any` checks batch limits only while the pane's batch runs, and counts an idle pane as done only then (an
  idle pane of a merged batch was interrupted again and again and its batch turned `interrupted`); `_handle_limit` and
  `exec finalize` refuse a finished batch. A finished exec-manual script pane is closed in `run.json` (the pane entry
  now records its batch) instead of staying `open` until `herdr close`.
- `exec plan --repeat` requests are kept in `run.json` (`repeats[]`: case, platform, requested_at, by) until a newer
  result of the case on the platform merges; a rebuild without the flag keeps them; `--drop-repeat` withdraws one.
- Session setup is decided per target (phone, simulator) from the device session's records (baseline boot since the
  reservation, stay-awake on, the executor's proxy set): orders name `setup_targets`; the first iPhone batch after
  simulator batches gets its setup, and a target whose setup a cleanup undid gets it again.
- `api restore` (and `api run`) without `--platform` take the platform whose run account the alias is; with none or
  several they refuse and name `--platform` (the request went without its platform headers and got HTTP 400).
- An API restore record lists the values it wrote (`restored`, field to value, `api.state_fields` when the profile
  lists them, masked); every API write logs its scalar fields. `device note --account <alias> [--field <api field>]`
  marks an account-level setting; `device release` counts such a note as restored by a later passed API restore of
  that account and lists it under `cleanup.info` with the restored value next to the note's before.
- `postman traffic` skips the proxy tunnel (`CONNECT`) and entries without an HTTP method or a request path.
- The tester's cases with an API setup: the exec-manual order marks them (`api_setup`) and says what the setup needs;
  `a` in the exec-manual pane runs `qa.py api setup` for the shown case and prints PASS or BLOCKED with the unblock.
- One-time code sign-in: note the time, request a new code, use only a mailbox message received after it (up to 2
  minutes), type into the first code box with a delay between keys and check every digit before submitting
  (`references/auth.md` step 3; cleanup orders point to it).

## 0.3.4 (2026-12-01, build step 3 closure)

Defects of the first real execution that 0.2.7 left open:

- The collector names every host whose Proxyman flow export gave nothing, with the reason, and says when the profile
  names no host (the first demo lost all flows without a word).
- A proxy change is kept in `proxy.history` of the device session (set, set again, restored, with times): an app that
  resets its debug menu proxy on a restart gets it set and confirmed again after every launch. For a debug menu proxy
  the collector lists the confirmations that cover the case window (`flows.proxy_confirmed_at`) and exports nothing
  when there is none.
- An executor order carries the `carry_over` of every earlier batch of the executor on the platform, each item once,
  not only of the previous batch (a batch 6 tip was gone by batch 9).

## 0.3.3 (2026-12-01, build step 3 closure)

- Claude Code no longer updates itself in harness sessions: `DISABLE_AUTOUPDATER=1` in the project settings env; doctor
  fails without it and warns while the user settings leave the updater on (one installation serves every project). The
  tester updates Claude Code between tasks, then the pin and a targeted step 0 review follow (`self_updating`).
- Decision log: targeted step 0 review after Claude Code 2.1.333 (no result changes; the tool list flags the harness passes
  as one value still parse); open items of the tester's second session closed.

## 0.3.2 (2026-12-01, build step 3 closure)

- Decision log: run budget guidance for a lite task through closure (USD 25, 2M tokens, 180 minutes; full 1.5x).

## 0.3.1 (2026-12-01, build step 3 closure)

- Tool updates with the tester's consent: agent-device 0.21.42, node 26.14.0, ffmpeg 9.1, jq 1.8.2, testomatio-reporter
  2.25.0, coverage 7.17.5 (`requirements-dev.txt`).
- Selector order for automation and executors (decision 2026-12-01): id first (Flutter Semantics identifier), then the
  accessibility label, then structure relative to an element with an id, the visible text last; elements without an id
  are listed as `# qa-selector-gap:` in the flow header.

## 0.3.0 (2026-12-01, build step 3: herdr and one executor with automation first, proven on a first real project)

- Task steps 4 and 7 in `/qa-ticket`: execution in herdr panes and closure; the executor procedure `qa-exec-mobile`
  and the `exec-android` pane definition; the `provenance` role for ambiguous build matches.
- Everything of 0.2.2-0.2.8 below, plus: run minutes count working intervals only (an idle pane counted 558 minutes);
  README for execution, run control, configuration and troubleshooting; decision log with the step 3 checks (X1-X18)
  and the open items after step 3. Upgrading a deployment from 0.2.x is a major change (`--allow-major`).

## 0.2.8 (2026-12-01, build step 3 in progress)

- Claude Code updated itself to 2.1.333; the pin in `config/tool-versions.json` records it (policy `self_updating`), so
  `doctor --versions` and `qa.py upgrade` pass again. The step 0 assumption review after a Claude Code update stays
  open for the tester (decision log, step 0).

## 0.2.7 (2026-11-30, build step 3: fixes from the first real execution)

- The post-write hook validates batch results (`results/exec-<executor>-b<n>.json`, `exec-manual-<platform>-b<n>.json`) at
  once in the pane and runs `validate_orders.py` only on executor orders (hand-written role orders are no longer sent
  to it; the script got its entry point).
- Executor results: `first_failure_step` may be a number, `attempts` may be empty for BLOCKED, NOT_RUN and
  NOT_APPLICABLE before any try, an optional `data_mode` (Mocked FE when a Proxyman rule answered) reaches
  run-results.json.
- The executor skill: a case whose setup the executor cannot do (a Proxyman rule, an API call, a network condition) is
  BLOCKED, never executed without it; refs are refreshed after a settle diff or a tree capture; the proxy is checked again
  after every app launch when it resets on restart.
- `wait-any` ends when the exec-manual script writes its completion marker (two timeouts in the demo); `qa.py herdr
  start-manual` prints the keys to tell the tester; the script shows them at the start.
- `qa.py device note` updates the value after a second change of the same key; `qa.py image prep` accepts paths relative
  to the harness root; `qa.py validate` accepts a run ID or ticket key.

## 0.2.6 (2026-11-30, build step 3 in progress)

- An `http_get` check in `env_dependencies` takes static `headers` (e.g. the tenant headers an API gateway requires on
  every request); without them a staging gateway answered 400 and gate 31 preset false BLOCKED. A header
  that carries credentials (Authorization, Cookie, names with key, token, secret, password or session) skips the
  check (rule 9). The static analysis code map names such headers with the path:line where the client sets them.

## 0.2.5 (2026-11-30, build step 3 in progress)

- `qa.py envcheck` checks services straight, never through the system proxy: a debugging proxy (Proxyman with SSL
  Proxying on the staging host) had failed TLS verification and preset false BLOCKED (gate 31). A TLS verification error
  while a system proxy is set is reported as `intercepted` with a hint and blocks nothing.
- `qa.py envcheck <run> --apply` lifts the gate 31 presets of cases whose dependency answers now (`state.lift_presets`),
  so `qa.py exec plan` queues them again; each lift is logged in `run.json` merges. Only env check presets go: BLOCKED,
  never executed, no evidence, marked `preset_source: envcheck` (or, in runs from before 0.2.5, a reason that starts
  with "<dependency> is unavailable"). Executed results, BLOCKED from executors and the tester's presets stay, and a
  re-run no longer overwrites them with a preset.

## 0.2.4 (2026-11-30, build step 3 in progress)

- `/qa-ticket` continues an active run of the ticket at its first unfinished step instead of starting a new run.

## 0.2.3 (2026-11-30, build step 3 in progress)

- `qa.py automation propose <run>`: a plan revision with the automation status of every case from the index, merged
  after the tester reopens the plan and accepted again (gate 4); no model involved.
- Rehearsal fixes: excluded commands only bare (guard), executor orders name the skill file and the run folder,
  returned cases go back into the queue, pane sessions counted under their role, `batch_limits.context_threshold_tokens`.

## 0.2.2 (2026-11-30, build step 3 in progress: execution in herdr panes, automation first)

- herdr panes without a model in between: `qa.py herdr start|clear|prompt|wait-any|interrupt|close|notify|read|start-manual`
  (`scripts/herdr_ctl.py`, `scripts/herdr_ctl.sh`); `/clear` is verified by a new session ID; wait-any reads the herdr
  event socket (polling as plan B) and enforces the batch time and cost limits from outside the pane.
- Execution queue and orders: `qa.py exec plan|next|order|validate|maestro|skip|finalize|quick-stop`, orders with
  carry_over and the run folder path, validated against the template sections and automation first (gate 21).
- Devices: `qa.py device list|health|reserve|release|stay-awake|boot-check|shot|tree|record|note|proxy|proxy-confirm|network`;
  health in doctor (gate 28), baseline boot (gate 3), device-session-<platform>.json with every changed setting; proxy
  methods `system` and `app_debug_menu` (gate 5).
- `automation/index.json` from Maestro flow headers (`qa.py automation index|diff`), Maestro runs full and prefix,
  execution ledger rows (unverified until build step 5), artifact collector (`qa.py collect`), `qa.py image prep`.
- `qa.py envcheck` (gate 31), `qa.py provenance` (gate 2), `qa.py manual` for the exec-manual pane, `qa.py status`,
  `qa.py stop`, `qa.py resume`, `qa.py cleanup-check` (gate 12), `qa.py state reopen-plan|budget-limits`.
- Guards: device command policy, excluded commands only bare, images only from prepped/, batch limits with a token
  cap (`context_threshold_tokens`), pane sessions counted in the run budget; print jobs stop at subscription limits.
- `exec-android` and `provenance` definitions, `qa-exec-mobile` skill, `/qa-ticket` steps 4 and 7.

## 0.2.1 (2026-11-29)

- Prompt suggestions on: project settings set `promptSuggestionEnabled: true` and no longer set `CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION` (the tester's decision; replaces section 14's "suggestions off").

## 0.2.0 (2026-11-29, build step 2: discovery and task steps 1-3 without devices, proven on a first real project)

- Run budget: tokens count input, cache writes and output (cache reads apart), minutes count session work, full runs get 1.5x the profile budget.
- Project settings set `promptSuggestionEnabled: false` (the env variable alone did not hide prompt suggestions).
- One Requirements run and one Planner run per task at every level (full adds a second Requirements look with consent); the judge runs on Opus; golden coverage is `covers_all_ac` without `min_items` by AC count.
- Test-case rubric and Planner rules follow the tester's calibration: options of one behaviour are variants in one case, expected results of one to three sentences, a named test account, no unneeded steps or waits; calibration asks the judge once more after an incomplete answer.
- `/qa-ticket`: the scope question (platforms, level, time box) is answered before any role starts; full mode is not triggered by OS permission prompts; linked Figma frames are requested from the tester; plan estimates are labelled as agent execution time.
- `qa.py eval run --mode full`: the roles' full mode on the golden set (four review passes and a merge, three design passes and a merge; only the merge is scored), to compare it with the lite baseline.
- Guard: a Jira, testomat.io or Postman host is refused only in a network call (curl, wget, inline interpreter code), not in plain text; every block says not to work around it and to report it.
- Run usage: `usage_report` finds the superagent's session transcripts by run id (an interactive session never registered itself, so the budget ran on time only).
- `qa.py eval rescore [--source <results>] [--baseline]`: recomputes the checks of stored outputs against the current `expected.json` files, no model call (rubric scores carried over).
- Eval dry-run estimate uses measured output tokens per stage (it underestimated the first real baseline by half).
- Golden eval check `covers_all_ac` (test design): every acceptance criterion AC1..ACn is named in at least one case basis; `eval validate` warns when its count differs from the ticket; the eval test design prompt asks for `AC<n>` (eval-test-design-2). Wiki-markup descriptions number acceptance criteria continuously within a section.
- Golden snapshots: `fetch_golden` replaces `source/` whole; a description reconstructed from the change history is converted from Jira wiki markup (the AC section was not found); `as_of` is the day before the first QA finding (qa-init skill).

## 0.1.3 (2026-11-27, build step 2 in progress: first real project)

- `qa.py postman sync`: collection and environment without secrets to `postman.workspace_id`, read-back check, UIDs in `postman/remote.json`; an external write (settings ask, guard asks the tester).
- `qa.py jira fetch --golden --key <KEY> --as-of <date>` writes golden sources into `evals/golden/<KEY>/source/`; an `as_of` snapshot leaves out linked issues created later and present-day status fields.
- Preflight reads testomat.io `project_info` (a key of another project passed `system_ping`); `testomat.api_error()` reads API errors returned inside a normal MCP answer.
- Sandbox `excludedCommands` are `python3 qa.py *` and `python3 scripts/secrets_exec.py *` (without the wildcard only the bare command ran outside the sandbox, so `qa.py stats` could not read `.local/`).
- `claude -p` structured output: the schema is sent without draft 2020-12 meta keywords; the token log counts cache writes as input.
- During `qa.py upgrade` the contamination scan compares core files with the incoming template commit; CLAUDE.md rule 10 names `qa.py stats --list`; README troubleshooting entries.

## 0.1.2 (2026-11-26, build step 2 in progress: roles, registry, validators, evals)

- Subagent definitions `requirements`, `static-analysis`, `planner`, `consultant`; skills `qa-ticket` (task steps 1-3), full `qa-init`, `qa-requirements-review`, `qa-static-analysis`, `qa-test-design`, `qa-test-data`, `qa-bug-report`, `qa-log-triage`, `qa-consult`.
- Requirements registry through `qa.py state merge|accept-plan|accept-requirements`; discovery promotion `qa.py state promote`.
- Validators: `qa.py validate citations|testcases|test-plan|bug`; gate 1 `qa.py preflight`; `qa.py capabilities`.
- `qa.py design`, `testdata`, `new-id`, `deps`, `checks`, `logs`, `ingest`, `testplan`, `testomat`, `eval`, `judge`.
- doctor warns about CLAUDE.md of the application repository; fetch and push URLs of remotes checked separately.

## 0.1.1 (2026-11-26, build step 2 in progress: Jira data and discovery scripts)

- Jira reads without a model: `jira_api.py` (gateway client, read calls only), `jira_sync.py` (`qa.py sync`), `jira_count.py` and `jira_fetch.py` (`qa.py jira count|fetch`, `source/ticket.md` with AC change history), ADF to Markdown and sanitization.
- Enrichment on Haiku through an isolated `claude -p` (`qa.py enrich`, pilot run with a budget proposal, review sample), `prompts/enrich.md`, `config/enrichment.schema.json`.
- `qa.py stats` syncs first when the data is stale; `qa.py upgrade --remote/--branch` for a local build remote.
- Discovery scripts: `docs_ingest.py`, `code_deps.py`, localization checks in `passive_checks.py`, test design scripts (`scripts/test_design/`), seeded test data (`test_data.py`), test plan rendering (`render_test_plan.py`, `templates/test_plan_generator_v7.html`, `config/test-plan.schema.json`).
- Profile fields `data_rules`, `process_map`, `user_roles`, `materials`, `figma_links`, `ci`.

## 0.1.0 (2026-11-26, build step 1: skeleton)

- Project profile: `config/project.defaults.json` (core) merged with `config/project.json` (project), validated by `config/project.schema.json`; `modules` field and all section 15 fields.
- `qa.py` commands: `doctor`, `init`, `start`, `state`, `budget`, `stats`, `db init`, `update --check`, `upgrade`, `version`.
- Run folder (0700) with `run.json` step state, `plan.json`, `run-results.json` v2, `created-records.jsonl`, `risk-acceptance.json`, `usage.json`.
- `qa.py state` as the only writer of state files, with schemas for state files, executor results, proposals and requests, and the status dictionary.
- Hooks: guard (fork, unregistered subagents, `.claude/agents/`, `source/raw/`, `.local/`, state files, keychain, Jira and testomat.io writes, Atlassian search limits, skill changes during a task, protected files, pane loop and context limits), post-write validation, fork stop at session start, status line metrics; pre-commit hook.
- Keychain namespace `qa-harness.<project_slug>.<service>` (`scripts/keychain.py`) and `scripts/secrets_exec.py` for test commands.
- SQLite schema with migrations, named queries and read-only `qa.py stats` (at most 50 rows, SELECT/WITH only).
- `usage_report.py` (tokens and list-price cost per role from transcripts, run budget), `tool_versions.py`, `assertion_guard.py`.
- Template versioning: `VERSION`, `CHANGELOG.md`, `config/core-paths.txt`, `migrations/`, `qa.py upgrade`.
- Rules file, gates file, role table, `CLAUDE.md`, `/qa-init` skeleton, README (What it is, Architecture, Requirements, Installation).
