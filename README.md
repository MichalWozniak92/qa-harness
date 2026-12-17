# QA harness

A QA harness for Claude Code: one superagent that talks to the tester and delegates narrow work to
role subagents and herdr panes, with switchable modules per project. This repository is the
**template**; each project gets a clone in a folder of the application repository (for example `qa/`).

> Status: build step 7 (0.7.0): the minimal harness of steps 0-5 (the whole task loop: discovery, plan, execution in
> herdr panes with automation first on an iPhone with its simulator and an Android phone in parallel, state checks
> through the API, a sceptical Verifier behind a script evidence check, the report, the change list for testomat.io,
> retest mode, the daily summary) plus the automation module: candidates by the rule of three and the regression
> criteria, the automation agent on its own simulator or emulator, gate 17 with the mutation probe and the reviewer,
> flaky tests with quarantine, change impact, regression runs with the release readiness report and the local suites
> `pr`, `nightly`, `rc`, the web module (the `exec-web` pane with Playwright's test agents, tests written from the
> cases, gate 17 for Playwright) and the comparison with Figma frames from a manual export (scripted diff, the
> `figma-compare` subagent, `design-review.md`, gate 22) and Proxyman mocks and network conditions on the phones
> (skill `qa-mocks`: exact Map Local answers from payloads, one JSON subtree changed in the real response, HTTP errors,
> delays and slow networks, proven by a rule proof and removed at cleanup). Step 9 (the rest) follows.

## What it is

The harness supports the whole QA process of a project: discovery, requirements review, test design,
execution on real devices, automation, defect drafts, reports and regression. It is built on a few
principles:

- **Automation before the agent.** Before a case runs, the executor checks the automation index: a full
  automated flow runs from the CLI, a partial flow runs and the agent continues, and only the rest is
  executed by the agent. The model never repeats manually what automation already passed on the same build.
- **Files are the contract.** Roles exchange work only through files of fixed schemas in a private run
  folder. State files change only through `python3 qa.py state`, which validates and merges proposals.
- **The tester decides.** The harness never decides about a release, never sends defects to Jira (the
  tester copies and reproduces them), and never writes to Jira, testomat.io or any other system without
  consent for the exact action. Jira comments start as drafts only.
- **Deterministic first.** Scripts handle everything with a fixed answer (syncs, counts, matching,
  validation); the model handles interpretation. Raw API data never reaches the model.
- **One project at a time.** Credentials live in a per-project keychain namespace, auto memory is off,
  and `doctor` warns about global Claude content that would act in every project.

## Architecture

```mermaid
flowchart TB
  T["Tester<br/>decides and accepts"] <-->|Polish conversation| SA["Superagent · Opus<br/>conversation, consent, state, publication"]
  SA -->|after consent| EXT["Jira, testomat.io"]
  SA -->|orders as files| PREP
  SA -->|orders as files| PANES
  SA -->|orders as files| BG
  subgraph PREP["Preparation, background subagents"]
    REQ["Requirements · Opus"]
    STA["Static analysis · Opus"]
    PLAN["Planner · Opus"]
    CONS["Consultant · Opus"]
    PROV["Provenance · script, Opus when ambiguous"]
  end
  subgraph PANES["herdr panes · Sonnet (Haiku in retest)"]
    IOS["exec-ios · physical iPhone, simulator"]
    AND["exec-android · phone, Maestro, emulator"]
    WEB["exec-web · Playwright test agents, MCP"]
    AUTO["exec-auto · automation on simulator"]
    MAN["exec-manual · tester's cases"]
  end
  subgraph BG["Background, in parallel"]
    API["API executor · Sonnet"]
    VER["Verifier · Sonnet"]
    REV["Automation reviewer · Sonnet"]
    FIG["Figma comparison · Sonnet"]
    REP["Reporter, Log triage · Haiku"]
  end
  PREP <--> RUN[("Run folder (0700): orders, results, proposals, evidence, run.json")]
  PANES <--> RUN
  BG <--> RUN
  PANES -->|automation first| DEV["Phone: Maestro flow, then agent-device"]
  RUN -->|qa.py state merges| RUN
  JIRA["Jira REST API"] -->|raw JSON, no model| SYNC["jira_sync.py<br/>field filter, ADF to Markdown"]
  SYNC --> DB[(".local/db/qa.sqlite")]
  SA -->|qa.py stats, counting queries| DB
```

- **Superagent** (the interactive Claude Code session, Opus) is the only role that talks to the tester,
  keeps the conversation history, asks for consent, checks the run budget and publishes. Its procedure is
  the `/qa-ticket` skill; `CLAUDE.md` holds only hard rules.
- **Roles** are listed in `config/roles.json` with their model and kind: background subagents
  (`.claude/agents/`, created in the build step that builds each procedure), herdr panes (device and
  browser executors, full sessions with their own context, cleared before every batch) and `claude -p`
  jobs without tools (enrichment, judge, daily summary). A role outside the table needs the tester's consent.
  Without a run (harness work, a design review), consent to a subagent outside the role table or to a new agent
  definition is recorded for the current Claude session: `python3 qa.py consent add --action subagent:<type>
  --scope "<goal>" --by <you>` (12 hours by default, at most 24; `python3 qa.py consent list` shows the active ones).
- **Models:** Opus for conversation, requirements, planning and hard analysis; Sonnet for executors,
  verification and automation; Haiku for reports, log triage, retests, enrichment and the daily summary.
  The model is fixed at session start; skills never switch it.
- **Run folder:** `runs/task-<KEY>/<run_id>/` holds `run.json` (mode, steps with status and owner,
  consents, budget, locks, external writes with idempotency keys), `plan.json`, `run-results.json`,
  `created-records.jsonl`, `risk-acceptance.json`, `usage.json`, and folders for orders, results,
  proposals, requests, sources, evidence and handoff. Only `qa.py state` writes the state files.
- **Modules** (`config/modules.json`): core, discovery, test-data and postman are always on; automation
  is on by default; mobile-ios, mobile-android, web, api, design and ux-a11y follow the interview; proxy
  and log-triage follow the platforms; miro and lucid follow the links you give. A disabled module loads no
  subagent, skill, MCP server or pane, and `doctor` does not check it.
- **Task flow:** scope, preparation, plan (accepted by the tester), execution (automation first), verification
  and report, maintenance, closure. The steps are recorded in `run.json`.
- **Execution** (task step 4): the superagent plans batches of at most 10 cases per platform in shared groups, so iOS
  and Android run the same case IDs at the same time and the next group starts together; writes one order per batch
  (only the facts of the batch, its limits, test accounts and the `carry_over` of earlier batches), starts one executor
  pane per platform in herdr, clears it before every batch, prompts it with the order file and waits in a script
  (`qa.py herdr wait-any`), never reading the pane between events. The executor checks the automation index first:
  a `full` case runs as a Maestro flow from the CLI, a `partial` case runs its Maestro prefix and the agent continues,
  the rest is executed by the agent through agent-device. On iOS, Maestro runs only on the simulator with the harness's
  own build of the commit under test (`qa.py build-sim`); the iOS executor finishes `partial` cases there and runs the
  rest on the iPhone. Device conditions (airplane mode, dark mode, text size, rotation, language) are set and restored
  by `qa.py device condition`. The API executor (background subagent) writes pytest tests for state checks of
  `ui+state` cases, API setup and account restore; the front executors run them right after the UI step
  (`qa.py api check`), so the observation comes from the runner (rule 59). Test accounts are per platform, and a case
  that needs one account on two devices runs as a sequence under an account lock. Cases assigned to the tester run in
  the `exec-manual` pane, a script without a model, after the last agent batch. Results merge through `qa.py state`;
  `qa.py exec drive` runs the dispatch loop as a script and returns to the superagent only at a decision point, and
  `platform-comparison.tsv` lines the platforms up before a comment.
- **Automation** (module `automation`, build step 6): a case becomes an automation candidate by the rule of three (3
  verified PASS on 3 builds with the same steps), by the regression criteria (tag `regression`) or as the check of a
  fixed defect, and only when its feature is stable (ticket Done, requirements accepted, no view file of its area changed
  since its last execution) and it is not excluded (exploratory, screen reader, push on a physical iPhone, 3DS, camera,
  biometrics, NFC, one-off migration, retired). The drive stops once per new candidate; after the tester accepts, the
  automation agent (`exec-auto` pane, Sonnet) writes Maestro flows on its own simulator or emulator with the harness
  build of the commit under test, in parallel with the executors, and validates each flow three times. Gate 17 then
  needs the lint, the mutation probe (the flow must fail in its assertion with a Proxyman rule that breaks the data),
  the assertion guard, the automation reviewer's verdict (Sonnet, fresh context) and, for a fixed defect, a FAIL on the
  build before the fix and a PASS after it; the tester reviews every line before the commit. Every automation run writes
  a runner row to the ledger: a PASS only on the immediate re-run is flaky, 3 flaky runs in the last 10 put the flow in
  quarantine (its result is not evidence, the agent runs the case), 3 green runs bring it back.
- **Web** (module `web`, build step 7): Playwright 1.65.2 and the TypeScript lint are pinned in `package.json` at the
  harness root and installed by `python3 qa.py web setup` (no admin rights). The `exec-web` pane (Sonnet) runs
  Playwright's test agents as its own procedure (skill `qa-exec-web`) through the `playwright-test` MCP server: a case
  with a project test runs it (`suite`); a case of a stable feature (accepted requirements) gets a test written by the
  generator from the case, with the case's expected values as assertions (`generate`); a case whose requirements are
  not accepted is explored and leaves a run-only test as evidence (`explore`). The spec the generator reads is rendered
  from `plan.json` (the planner's work is the Planner's). Every test runs through `python3 qa.py web test` (JUnit,
  screenshots, accessibility snapshot, trace, a collector summary with console errors and failed requests). When the
  app differs from the case, the assertion stays and the case is a FAIL candidate; the light healer may change
  locators, matchers and waits but never an expected value (rule 63 as refined on 2026-12-05; the guard compares the
  matchers' literals), and `test.fixme`/`skip` are never accepted. Tests of `generate` cases reach
  `automation/playwright/` only through the change list, gate 17 (ESLint, tsc, own checks, three green runs, a
  mutation probe through a Playwright route, assertion values from the case, the reviewer) and `qa.py web promote`.
  An exploratory session of a plan charter runs on web as its own batch (`qa.py exec charter <run> --charter CH-<n>`,
  `--minutes <n>` for a second session you extend): its limits follow the charter's time box (20% over it, 30 tool
  calls plus 4 per minute, `exec.charter_tool_calls_per_minute`); the pane decides every hypothesis with wrapper
  evidence and turns each finding into a run-only reproducing test (`// qa-charter:`, which may get stricter but never
  changes an expected value); the merge writes `exploration.md`, proposes the session's web facts as app knowledge and
  the report shows the sessions with their evidence in the attachment manifest. The pane may use only the generator's
  and the healer's MCP tools and `browser_find` (no page code, screenshots outside the wrapper, cookies, storage,
  request bodies, coordinates or routes); a browser action fails after 15 s (`QA_WEB_ACTION_TIMEOUT_MS`) and a silent
  MCP call after 5 minutes. `qa.py web release` also removes the MCP server's page snapshots (`.playwright-mcp/`).
  A navigation guard in the fixtures blocks hosts outside the environment (rule 8); a sign-in is done by you in a
  Chromium window with a persistent profile in `.local/` (`qa.py web login`), and the wrapper passes the stored session
  to Playwright (rule 9).
- **Design comparison** (module `design`, build step 7, rule 41): you export the frames the superagent lists from
  Figma as PNG into `design-inbox/` (no Dev seat: no MCP or REST calls); `qa.py figma import` moves them into the run
  with hash and date and grows `docs/figma-map.json`. Instead of one export per frame you can export every frame of a
  page at once (select all, "Export N layers": a ZIP named like the layers) into `design-inbox/`; `qa.py figma library
  import` keeps them in `design-library/` with each frame's text (read by macOS Vision; layer names are often generic
  like "Cart-6"), `qa.py figma library match <run> --words "<labels>"` proposes library frames for the screens and
  states in scope by names, text and the labels the screen shows and writes `design/library-candidates.html` for you to
  look at, and after your confirmation `qa.py figma library pick` takes them; the mapping stays in
  `docs/figma-map.json`, so a later task reuses it. With `figma_export: automated` and the Figma organization owner's
  written consent in `figma_export_consent`, `qa.py figma login` (you sign in in a Chromium window) and `qa.py figma
  export <run>` export the requested frames through Figma's own Export dialog (a frame the dialog cannot export is
  captured as a less accurate screenshot). The Planner adds a comparison case per screen and state
  (`design_frames`); the executor captures the same state (`device shot --design`); `scripts/ui_compare.swift` (macOS
  ImageIO and CoreGraphics, no install) cuts the status bar and home indicator, scales both to one width and writes a
  side by side, an overlay, a diff map (pixelmatch's anti-aliasing rule) and the regions with the largest difference,
  each with crops from both images and CIEDE2000 colours. A frame that is only part of the screen (a card, a sheet) is
  placed on the shot by the labels both show, else by pixel correlation, and only the overlap is compared. The
  `figma-compare` subagent (Sonnet, background, images never in the superagent's context) judges only the crops with
  the design checklist; `qa.py figma review` checks its proposal and renders `design-review.md`; you confirm or reject
  each difference before any defect draft, and decide a screen it could not compare from its side by side (`--pair`);
  `qa.py figma verdict` gives the design cases their status and `qa.py figma gate` is gate 22.
- **Regression and suites:** a regression run splits the project's regression set (optionally the subset of the change
  impact between builds) into the automated part, run as the `rc` suite from the command line, and a checklist for the
  agent or the tester; `release_readiness.py` closes it with facts per critical path, exit criteria, open defects,
  quarantine and open risks. The suites `pr`, `nightly` and `rc` run locally on demand.
- **Verification and report:** `validate_evidence.py` checks every PASS without a model (gate 27: capture time inside
  the case window, platform and build of the tree, copies of other evidence by hash, the asserted text in the tree, a
  passing JUnit of this run for automation); the Verifier (Sonnet, background) judges only what the script could not
  settle, sceptical by default, and its proposal merges only when the script's rules hold (gates 7-10). A final status
  writes a verified row of `ledger/executions.jsonl` and the `run_results` table; `qa.py state verdict` computes the
  pass gate. The Reporter (Haiku) writes the Jira comment draft and defect drafts; `handoff_gallery.py` builds the
  four-page HTML report and `qa.py handoff-check` validates it (gate 11).
- **Gates** (`config/gates.json`, 31 gates) stop the flow until a condition holds; automatic gates have a
  script and a test. **Rules** (`config/qa-workflow-rules.md`, 66 rules) name their enforcement mechanism.
- **Guards:** hooks in `.claude/hooks/` (logic in `scripts/guards.py`) refuse forks, unregistered subagents,
  writes in `.claude/agents/` without consent, reads of `.local/`, `.env.local` and `source/raw/`, direct
  edits of state files, keychain reads from the shell, Jira and testomat.io writes outside the rules (the Atlassian
  MCP's `executeWrite` included; `executeDestructive` always), Atlassian
  MCP Jira searches without a field list and a result limit (rule 52, a search operation through `executeRead`
  included; Confluence search is not limited), and,
  in panes, tool-call loops and context or tool-call limits. A post-write hook validates JSON files against
  their schemas at once.
- **Permissions:** `python3 qa.py ...` runs without a permission click, the tester's decisions included (consent,
  plan acceptance, budget limits, request decisions, publication, upgrade): the superagent asks the question first
  and records the answer with `--by`, and the guard refuses those commands to subagents and panes. Only `git push`
  and Jira writes still ask.

## Repository layout

| Path | What it is |
| --- | --- |
| `qa.py` | The only command line of the harness (`python3 qa.py <command>`); it is also the only writer of state files. |
| `CLAUDE.md` | Hard rules every session reads (under 200 lines). |
| `.claude/settings.json`, `.claude/hooks/` | Permissions (allow, ask, deny), sandbox, hooks; protected, changed only through template pull requests. |
| `.claude/agents/` | Role definitions: background subagents (`requirements`, `static-analysis`, `planner`, `consultant`, `provenance`, `exec-api`, `verifier`, `reporter`, `log-triage`, `automation-reviewer`, `figma-compare`) and pane roles (`exec-android`, `exec-ios`, `exec-auto`, `exec-web`); project additions are `project-*.md`. |
| `.claude/skills/` | Procedures: `qa-init` (discovery), `qa-ticket` (task loop), `qa-publish-tests` (change list to testomat.io), `qa-daily`, role skills `qa-*` (`qa-verify`, `qa-report`, `qa-automation` for the automation agent, `qa-automation-review` for its reviewer, `qa-exec-web` for the web executor and `qa-design-compare` for the Figma comparison among them), procedures `qa-test-data` and `qa-mocks` (Proxyman mocks and network conditions); `project-context` is generated per project. |
| `config/` | Core configuration: profile defaults and schemas, modules, roles, gates, rules, statuses, tool versions, database schema and named queries, capabilities catalogue. `config/project.json` and `config/areas.json` are the project's. |
| `scripts/` | Deterministic scripts (standard library only): Jira sync and fetch, enrichment, validators, test design, test data, ingest, renderer, evals. |
| `package.json`, `package-lock.json`, `eslint.config.mjs` | Pinned Node tools of the web module (Playwright, ESLint, typescript-eslint, eslint-plugin-playwright, TypeScript) and the ESLint config of gate 17; `node_modules/` is ignored. |
| `templates/playwright/` | The Playwright configuration and fixtures (navigation guard, mutation route, accessibility snapshot; harness-managed copies in the project) and the seed `qa.py web setup` writes into `automation/playwright/`. |
| `design-inbox/` (ignored) | Where you put the PNG frames exported from Figma, named `<screen>__<state>__<platform>.png`, or a ZIP of a whole page's frames for the library. |
| `design-library/` (ignored) | The frame library from bulk exports: the PNG files and `index.json` (Figma layer names, hashes, sizes, each frame's text). |
| `prompts/`, `templates/`, `evals/rubrics/`, `evals/critic/` | Model prompts for print jobs, the business test plan template, judge rubrics, the critic eval's synthetic Verifier order with planted false evidence. |
| `docs/harness/decision-log.md` | Template decisions and build checks; `docs/decision-log.md` holds the project's own decisions. |
| `docs/` (project) | Profile, process map, data rules, roles matrix, code map, capabilities, `source/` (ingested materials), `test-plan/`, `app-knowledge.json` and its view `app-knowledge.md` (facts about using the app you accepted, per area; only `qa.py knowledge` writes them). |
| `requirements/` (project) | Requirements registry, the test oracle, one JSON per ticket or document. |
| `testcases/` (project) | Cases in check-tests Markdown, one file per case named by its local ID `L-<hex>`, written as short checklist entries. testomat.io receives their published view (title, Basis, Automation, Setup, Preconditions, Data, steps, expected result); the other fields (technique, coverage item, state check, executor and the rest) stay with the harness. |
| `evals/golden/` (project) | Golden tickets: sources from before the first QA finding and `expected.json` (drafted by the harness, corrected by the tester). |
| `runs/` (ignored) | Private run folders (0700): orders, results, proposals, sources, evidence, state. |
| `.local/` (ignored) | Client data and credentials: the SQLite database, review sheets, browser profile. Roles cannot read it. |
| `.cache/` (ignored) | Builds, worktrees, hook state; roles may read it. |
| `automation/` (project) | `maestro/` suite (flows declare covered cases in `# qa-case:` header comments, elements without an id in `# qa-selector-gap:`) and `index.json`, built by `qa.py automation index`. Selector order: id (Flutter Semantics identifier), accessibility label, structure relative to an element with an id, visible text last. |
| `ledger/` (project) | `executions.jsonl`: one verified row per final execution (appended by `qa.py state`) and one runner row per automation run (task, suite, validation; the flaky rate and the quarantine come from them). |
| `runs/suites/<suite>-<platform>-<stamp>/` (ignored) | One suite run: a JUnit report per flow run, `summary.json`, `summary.md`. |
| `runs/task-<KEY>/<run_id>/` automation | `automation-candidates.json`, `automation-target-<platform>.json`, `automation-runs/`, `automation-validation/`, `automation-probes/`, `automation-review.md`, `automation-gate-<case>.json`, `fixed-defect-<case>.json`, `impact.md`, `regression-scope.json`, `release-readiness.md` and `.html`. |
| `config/claude/pane-settings.json` | Settings added to every executor pane (`--settings`): allow and deny rules, the full sandbox block. |
| `config/test-accounts.local.json` (project, ignored, mode 600) | Your test accounts: alias, identifier, role and, optionally, the `password` (0.7.6; gate 31 account checks). No session reads the file (deny rules, sandbox, guard); scripts give an executor one entry without the password (`qa.py device account`), type the password into the focused field (`qa.py device type-secret`) and inject it into Maestro flows and API setups as an environment variable. Example entry: `{"alias": "buyer A", "identifier": "qa+a@example.com", "password": "...", "role": "customer"}` in `{"accounts": [...]}`. `token_match` headers (flat, or one set per platform) tell which traffic carries the account's session token, and an optional `token_subject` (the `sub-xxxxxx` reference `qa.py api tokens` prints) tells two accounts apart on one phone; the platform headers win over a contradicting `token_match`, so one account works on both phones. |
| `.cache/builds/<commit>/`, `.cache/worktrees/<commit>/` | iOS simulator builds and Android emulator APKs of a commit and the application worktrees they come from (`qa.py build-sim`, `qa.py build-apk`). |
| `automation/playwright/` (project) | `playwright.config.ts` and `tests/fixtures.ts` (from the template), `tests/seed.spec.ts` (the project's), the suite's tests (`// qa-case:` headers, `// qa-tags:`, `// qa-mutation:`), `specs/`. |
| `runs/task-<KEY>/<run_id>/` web and design | `browser-session-web.json`, `web-smoke/`, `automation/playwright/{specs,tests}/` (the run's generated tests), `design/figma/` (imported frames, `frames.json`, `requests.json`), `design/app/`, `design/compare/<pair>/` (side by side, overlay, diff map, `prepped/` crops, `regions.json`), `design/review.json`, `design-review.md`. |
| `runs/task-<KEY>/<run_id>/` mocks | `proxy/proxyman.json` (the run's Proxyman rules, tools and SSL domains with their state before), `proxy/<case>-<platform>-<scenario>-rule-proof.json` (gate 6), `payloads/mocked/<scenario>.json` and its `.meta.json` (step 8). |
| `automation/api/` (project) | API tests in pytest, moved there from a run folder only through the change list; the harness plugin gives the fixtures `api`, `captured`, `save_payload`, `mock_payload` (a mocked body with one JSON subtree changed, step 8), `credentials`, `qa_case`. |
| `.cache/panes/`, `.cache/context/` | Current batch limits per pane for the guard hooks; status line metrics per session. |
| `tests/` | Deterministic harness tests (no model, devices or network) with a coverage gate of 80%. |
| `runs/task-<KEY>/<run_id>/` evidence | `screenshots/`, `a11y/`, `recordings/` named `<case>-<run_id>-<platform>-<label>`, `artifacts/<case>/<platform>/`, `evidence-check.json`, `report-vNN/`, `tracker-handoff/`, `defect-handoff/`, `testcase-changes.md`, `regression-delta.md`. |

## Requirements

### Hardware

- A Mac with Apple silicon, macOS as pinned below.
- A physical iPhone and a physical Android phone used only for QA, with data cables.

### Accounts and licences

- Claude Code on the company subscription.
- Proxyman with a licence that unlocks MCP (the free edition limits MCP calls).
- testomat.io (project API key, prefix `tstmt_`), Postman (API key), Jira Cloud (scoped API token),
  Figma (file access; frames are exported manually), Miro and Lucid with MCP enabled by their admins (OAuth).

### Software

<!-- requirements:start (generated by scripts/readme_requirements.py from config/tool-versions.json) -->
| Tool | Pinned | Needed for | How to install or check |
| --- | --- | --- | --- |
| claude-code | 2.1.340 | core | `claude --version` |
| herdr | 0.9.5 | core | brew install herdr && herdr integration install claude |
| agent-device | 0.21.47 | mobile-ios, mobile-android | npm i -g --prefix "$HOME/.local" agent-device@0.21.47 (user prefix, no sudo; the /usr/local npm prefix is root-owned and sudo is restricted by MDM) |
| maestro | 2.13.0 | mobile-ios, mobile-android, automation | MAESTRO_VERSION=2.13.0 bash <(curl -fsSL https://get.maestro.mobile.dev) |
| xcode | 27.3 (27C47) | mobile-ios | `xcodebuild -version` |
| xcode-command-line-tools | 27.2.0.0.1792721180 | mobile-ios | `pkgutil --pkg-info=com.apple.pkg.CLTools_Executables` |
| macos | 27.0.1 | core | `sw_vers -productVersion` |
| libimobiledevice | 1.4.0 | mobile-ios | `idevicesyslog --version` |
| android-platform-tools | 36.0.0 | mobile-android | `adb version` |
| android-emulator | 37.2.12.0 | mobile-android, automation | `$ANDROID_HOME/emulator/emulator -version` |
| java | 26.0.2 | mobile-ios, mobile-android | `java -version` |
| node | 26.15.0 | core | brew install node |
| python | 3.14.0 | core | `python3 --version` |
| ffmpeg | 9.1 | core | `ffmpeg -version` |
| swift | 6.4.4 | core | `swift --version` |
| poppler | 26.12.0 | discovery | brew install poppler |
| ruby-system | 2.6.10 | postman | `/usr/bin/ruby -v` |
| gh | 2.106.0 | core | `gh --version` |
| jq | 1.8.2 | core | brew install jq |
| proxyman | 26.6.1 | proxy | `defaults read /Applications/Proxyman.app/Contents/Info.plist CFBundleShortVersionString` |
| check-tests | 0.22.2 | core | `npx check-tests@0.22.2 --version` |
| testomatio-reporter | 2.29.0 | automation | `npm view @testomatio/reporter@2.29.0 version` |
| testomatio-mcp | 3.4.0 | core | `npm view @testomatio/mcp@3.4.0 version` |
| playwright | 1.65.2 | web | python3 qa.py web setup (npm ci from package.json) |
| playwright-chromium | 1255 | web | python3 qa.py web setup --browsers (downloads into the user's browser cache, no admin rights) |
| eslint | 10.16.0 | web | python3 qa.py web setup (npm ci from package.json) |
| typescript-eslint | 8.75.0 | web | python3 qa.py web setup (npm ci from package.json) |
| eslint-plugin-playwright | 2.12.2 | web | python3 qa.py web setup (npm ci from package.json) |
| typescript | 6.0.3 | web | python3 qa.py web setup (npm ci from package.json) |
| types-node | 26.6.11 | web | python3 qa.py web setup (npm ci from package.json) |
| miro-mcp | remote | miro | remote MCP https://mcp.miro.com/ |
| lucid-mcp | remote | lucid | remote MCP https://mcp.lucid.app/mcp/readonly |
| pytest | 9.2.0 | core | `.venv/bin/python -m pytest --version` |
| pytest-cov | 7.1.0 | core | `.venv/bin/python -m pip show pytest-cov` |
| pytest-xdist | 3.8.0 | core | `.venv/bin/python -m pip show pytest-xdist` |
| ruff | 0.17.6 | automation | `.venv/bin/ruff --version` |
| coverage | 7.18.0 | core | `.venv/bin/python -m coverage --version` |
<!-- requirements:end -->

`doctor` checks the same list for the enabled modules; a test keeps README, `doctor` and
`config/tool-versions.json` in sync.

Claude Code does not update itself in harness sessions (`DISABLE_AUTOUPDATER` in the project settings). One installation
serves every project, so set the same variable in the `env` of `~/.claude/settings.json` too (doctor warns until then).
Update it between tasks with `claude update`; then the pin in `config/tool-versions.json` and a targeted step 0 review in
the decision log follow.

### Phone settings

- Developer Mode on both phones; on the Mac, Developer Tools security enabled (`DevToolsSecurity -status`).
- The Proxyman certificate on the QA phones only, with the team's consent in each project.
- Android debug builds trust user certificates (network security config of the app), or the QA build has its own
  proxy switch in a debug menu (profile `platforms.android.proxy_method: app_debug_menu`).
- Keep the phone unlocked while a run is active, or use no PIN lock on a phone used only for QA: a PIN-locked phone stops
  the reservation (gate 28) and an executor stops at the lock screen. On the iPhone set Auto-Lock to Never for the
  session (iOS has no scriptable stay-awake).
- iPhone: paired and trusted with the Mac, connected by cable, Developer Mode on, the AgentDeviceRunner signed with your
  team (`AGENT_DEVICE_IOS_TEAM_ID`, `AGENT_DEVICE_IOS_BUNDLE_ID`, step 0 C2). `python3 qa.py device health` checks it.
- Test accounts: one per phone when both platforms change the same kind of account data. Executors switch accounts
  themselves (decision 2026-12-02): one sign-in with the identifier from `python3 qa.py device account` and either the
  password you stored in `config/test-accounts.local.json` (typed by `python3 qa.py device type-secret`, 0.7.6) or a
  one-time code requested at that moment and read from a newer message of the test mailbox app on the same device, the
  account before the run signed back in at cleanup. Keep that mailbox app signed in on each test device for accounts
  without a stored password; a password the registry does not hold, or any other MFA, stays yours (rule 9). The
  simulator needs its own sign-in once after the harness installs its build: on Xcode 27 the simulator window is in `Xcode.app/Contents/Applications/DeviceHub.app` (there is no
  Simulator.app).

## Installation

1. Install the tools from the table above in the pinned versions (Homebrew, npm with the user prefix
   `~/.local`, Xcode from the App Store). Do not upgrade them outside `qa.py update` (rule 45).
2. Clone the template and create the test environment:
   ```sh
   git clone <template remote> qa-harness && cd qa-harness
   python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
   git config core.hooksPath .githooks
   .venv/bin/python -m pytest -n auto
   ```
   `-n auto` runs the suite in parallel with pytest-xdist (about 2 minutes instead of 10); the pre-commit hook and
   `qa.py upgrade` do it themselves when the venv has it. Tests never look up the application repository around the
   harness unless marked `app_repo`, so they behave the same in the template and in a deployment.
3. herdr and its Claude Code integration: `brew install herdr && herdr integration install claude`, then set
   `[ui.toast] delivery = "system"` in `~/.config/herdr/config.toml` so herdr can notify you.
4. Developer Tools security for XCUITest runners on the physical iPhone: check with
   `/usr/sbin/DevToolsSecurity -status`; if disabled, an admin user runs `/usr/sbin/DevToolsSecurity -enable`
   (without `sudo`).
5. Credentials go to the login keychain, one entry per project and service, named
   `qa-harness.<project_slug>.<service>` with the service login in the account field. Copy the token to the
   clipboard and run, for example:
   ```sh
   security add-generic-password -U -s qa-harness.<project_slug>.jira -a "<atlassian e-mail>" \
     -w "$(pbpaste | LC_ALL=C tr -d '[:cntrl:]')"
   ```
   `tr` drops control characters the clipboard may carry (a trailing newline, CR or NUL). Never use the interactive
   `-w` prompt (it truncated a 192-character token). Entries saved in Keychain Access need a one-time "Always Allow"
   for `security`. Never paste tokens into the chat. A stored value with whitespace or control characters around the
   secret still works: the harness removes them and warns once per entry with the command that stores it cleanly.
6. Start Claude Code once in the harness folder and accept the workspace trust dialog: until then the
   project's allow rules are ignored.
7. Module `web`: `python3 qa.py web setup` (npm ci from `package.json`, the Playwright test agents' reference in
   `.cache/`, `automation/playwright/` in the project); `--browsers` also downloads Playwright's Chromium into
   `~/Library/Caches/ms-playwright` when `doctor` says it is missing (user level, about 250 MB). A web environment behind a
   sign-in: `python3 qa.py web login [--env <name>]` opens Chromium with the persistent profile in `.local/chromium/`;
   sign in yourself and close the window (closing the last window is enough; Chromium may keep running on macOS).
8. Run `python3 qa.py doctor`. In the template it reports "template mode"; in a deployment it checks the
   profile, tool versions, the remote, project isolation (auto memory, global Claude content, keychain
   namespace) and the enabled modules.

Develop the harness itself from a working folder outside the repository (the build uses
`qa-harness-build/` with the repository added as a directory): the repository's own settings protect
hooks, settings and wrappers from edits by the session that runs inside it.

## Deploying to a project

1. In the application repository: `git clone -o template <template URL> qa` (the template is the remote
   `template`; a private deployment repository in the company organization becomes `origin` later). Never point
   `origin` at the template: a push would send client data there. Optionally disable pushes to the template:
   `git -C qa remote set-url --push template DISABLED-no-push`.
2. `cd qa && python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt && git config core.hooksPath .githooks`.
   In a deployment the pre-commit hook runs the fast suite only when a commit stages core files (paths of
   `config/core-paths.txt`), so run data, cases and ledger rows commit at once while a core fix made here is tested;
   `qa.py upgrade` commits without the hook because it has just run its own checks.
3. Start Claude Code in `qa/` once and accept the workspace trust dialog (until then project allow rules and
   additional directories are ignored, also in `claude -p`).
4. Run `/qa-init`. The first round confirms the client's AI and data policy; nothing from the application or the
   materials is read before that (rule 25). Prepare: Jira site and project key, where acceptance criteria live,
   links to Figma, Miro and Lucid, client materials (specs, statement of work, designs, API docs), test account
   identifiers (no passwords), devices, the run budget, who resolves requirement, design and implementation
   questions, and 5-10 closed tickets with known defects for the golden set (the superagent finds candidates,
   fetches their sources from before the first QA finding with `python3 qa.py jira fetch --golden` and drafts
   `expected.json` for you to correct).
5. Add the keychain entries `doctor` lists (`qa-harness.<project_slug>.jira|testomat|postman`).
6. `qa.py init` writes `config/project.json`, `.mcp.json` (servers of enabled modules only), `docs/` files and the
   `.git/info/exclude` line of the application repository; nothing reaches the client repository.

Discovery results: profile, process map, data rules, roles matrix, code map, `config/areas.json`, capabilities,
`project-context`, the Jira database with enriched defects, the business test plan (HTML and PDF), decision-log
entries. Core updates later come from the template with `python3 qa.py upgrade` (tests and `doctor` run before the
merge is committed; any failure aborts it). A discovery run closes when every step is done or skipped; `/qa-init
--refresh` starts its run with `python3 qa.py start --mode discovery --refresh`, which skips the steps a refresh never
uses (stage, data policy, integrations).

## Working with the harness

Start herdr (`herdr`), then Claude Code in `qa/` inside its pane (the superagent). Talk in Polish; every file is
English. Executor panes open to the right of the superagent; keep the herdr window visible during execution.

**Discovery (`/qa-init`).** Rounds of at most four questions with options. Useful commands the superagent runs:
`python3 qa.py ingest --input <materials>` (Markdown with page markers in `docs/source/`), `python3 qa.py preflight`
(one read per integration), `python3 qa.py sync` (Jira into the database, no model), `python3 qa.py enrich --backfill`
(pilot of two batches, then a budget proposal), `python3 qa.py enrich --sample 10` (a review sheet for you in
`.local/review/`), `python3 qa.py state promote <run> <artifact> --by <you>` (code map, areas, project context,
critical paths, test plan), `python3 qa.py testplan render --plan docs/test-plan/test-plan.json --out docs/test-plan`,
`python3 qa.py capabilities`, `python3 qa.py postman build --openapi <spec> --base-url <test environment>` and, after
your consent, `python3 qa.py postman sync` (collection and environment without secrets to `postman.workspace_id`,
checked by a read; the UIDs stay in `postman/remote.json`, so the next sync replaces instead of copying).

**Project knowledge.** Every superagent session loads the profile and the `project-context` skill (CLAUDE.md imports
both). Roles read the code at the commit in `<run>/app-code.json`; `python3 qa.py doctor` warns when `docs/code-map.md`
is 20 commits or more behind the checked-out code (`/qa-init --refresh` maps it again), and the Requirements order names
the files of the ticket's areas changed since the map (`python3 qa.py app-repo changed <run> --area <a>`). When a
requirement names an existing behaviour as its model ("the same as on the PLP"), Requirements reads that behaviour from
the code and proposes derived requirements with a `reference` (rule 58) instead of asking about each state. App
knowledge (`docs/app-knowledge.json`) grows from executors' `knowledge[]` in their results and from what you explain
during a task (`python3 qa.py state tester-note <run> --text ... --by <you>`: the fact reaches every later order of the
run at once and is proposed as knowledge; `python3 qa.py knowledge propose` for a fact no order needs); at closure you accept or reject the
proposals (`python3 qa.py knowledge pending --run <run>`, `python3 qa.py knowledge accept --run <run> --by <you> --all`
or `--id P-<n>`, `--reject`, `--edit P-<n>=<text>`). Executor orders list the entries of their cases' areas under
Device; `python3 qa.py knowledge list --area <a>` shows them, `python3 qa.py knowledge retire K-<n>` drops one.

**A ticket (`/qa-ticket <KEY>`).** An active run of the ticket is continued at its first unfinished step.
1. Scope: the superagent proposes platforms, the plan level and a time box in agent execution minutes and waits
   for your answer before any role starts. Full is for payments, data migrations, personal data processing and
   user roles or access rights (not for OS permission prompts); it only adds a second Requirements look, with
   your consent.
2. Preparation: preflight and sync, `python3 qa.py jira fetch <run>` (`source/ticket.md` with all comments and the
   AC change history), `python3 qa.py app-repo sync <run>` (fetch and a fast-forward pull of the application's branch,
   so the roles read its latest code; the commit, the pulled commits and the areas changed since the code map land in
   `<run>/app-code.json`; a pull git refuses stops for you), the Figma frames of the screens in scope (the superagent lists
   them with `python3 qa.py figma request <run> --frame <screen>__<state>__<platform>=<link>`, you export them as PNG into
   `design-inbox/`, `python3 qa.py figma import <run>` takes them; a screenshot named `...__screenshot.png` when export is
   blocked), one Requirements run
   (review table with citations, questions per addressee, registry proposal), existing cases
   (`python3 qa.py testomat pull --run <run>`), defect history and duplicates.
3. Plan: one Planner run inside the time box proposes cases (technique, registry basis, coverage item, automation
   status, executor; options of one behaviour as variants in one case; estimates in agent minutes);
   `python3 qa.py validate testcases <run>` must pass; you accept the plan and its requirement IDs
   (`python3 qa.py state accept-plan <run> --by <you>`, which also writes `requirements/<KEY>.json` and records your
   decision on the expected results of updated cases that change without a registry change: the superagent shows
   them with the plan, rule 63). Cases the task makes obsolete are in the plan's `retire` list with their reason.
4. Execution (herdr only; the superagent refuses it outside herdr). The superagent:
   - checks `python3 qa.py herdr check`, rebuilds the automation index (`python3 qa.py automation index`) and asks you
     to reopen and accept the plan again when a case's automation status changed (`automation diff`, `reopen-plan`,
     `automation propose`, `accept-plan`);
   - reserves each phone with its health check (`python3 qa.py device reserve <run> --platform android`, and for iOS
     `--platform ios --simulator`, gate 28), records the installed build and commit (`python3 qa.py provenance`, you
     state the commit when there is no CI), builds and installs the iOS simulator app of that commit in the background
     (`python3 qa.py build-sim <run> --install`, minutes the first time, reused per commit), assigns the test account of
     each platform (`python3 qa.py state account <run> --platform ios --alias "<alias>"`), checks the environment and
     accounts (`python3 qa.py envcheck <run> --apply`, gate 31) and, with your consent, routes every phone through
     Proxyman (`python3 qa.py device proxy set`; with `proxy_method: app_debug_menu+system` the debug menu proxy and the
     system proxy together, both recorded and restored; a change you make by hand is recorded with `python3 qa.py device
     proxy-confirm <run> --platform <p> [--channel system] [--restored] --by tester`);
   - with your consent `proxyman-rule`, prepares the mocks and network conditions the cases need (skill `qa-mocks`,
     section "Mocks and network conditions" below): payloads first, then `python3 qa.py proxy rule add <run> --scenario
     <name> --kind map|patch|status|once|block|delay|network --url <url> --case L-x` (created off), switches on the
     Proxyman tool a rule needs and records everything in `proxy/proxyman.json`; executors switch a rule on inside its
     case with `proxy rule on|off` and prove its use with `proxy rule proof`; cleanup deletes the rules and restores
     tools and SSL domains. Proxyman MCP stays read-only for the superagent;
   - with module `api`, asks you once for the API writes the run may make (method, path, environment, accounts; recorded
     as `api-write:<METHOD>` consents), writes the API order (`python3 qa.py exec api-order <run>`) and starts the API
     executor in the background; its state checks run later inside the batches (`python3 qa.py api check`) with a
     session token borrowed from the app's own traffic (keep the app open with the proxy on);
   - marks cases that this run cannot execute (`python3 qa.py exec skip ... --reason`), builds the queue
     (`python3 qa.py exec plan <run>`, `--repeat L-x:<platform>` to run a case again, kept until its newer result
     merges; `--drop-repeat` withdraws it) and runs it with `python3 qa.py exec drive <run>` in the background: the
     script orders each group, clears or starts the panes, prompts them, waits, merges the results, runs the passive
     checks of traffic and logs (`passive-findings.md`) and the quick stop (gate 18), and comes back only at a decision
     point (a pane waiting for you, a critical failure, the budget, a request, the end of the queue); with
     `exec.pane_messages` on in the profile the superagent can answer a waiting pane or correct a running one through a
     message file (`python3 qa.py herdr message <run> <role> --file orders/<role>-msg-<n>.md`; rule 54); every event is in
     `orders/drive-log.jsonl`;
   - when a pane shows a question (login, MFA, permission, a locked iPhone), herdr notifies you and the superagent tells
     you which pane needs you; answer in that pane while the other executor keeps working;
   - with two platforms, writes `platform-comparison.tsv` (`python3 qa.py exec compare <run>`) and classifies every
     difference as `product` or `setup`; with traffic captured, lists the requests the Postman collection lacks
     (`python3 qa.py postman traffic <run>`, `postman-changes.md`); you accept items by name before anything is sent.
   - with module `web`, opens the run's browser session (`python3 qa.py web session <run>`, the profile's environment,
     never production) and the smoke (`python3 qa.py web smoke <run>`, gate 3 for web); web batches run in the `exec-web`
     pane with the same case IDs as the phones; a merged web result's `assertion_proposals` come to you as separate
     items (only you change an expected value: `python3 qa.py automation approve-assertions <run> --case <id> --by
     <you>`);
   - with module `design`, after the batches that captured the design cases: `python3 qa.py figma compare <run>`,
     `python3 qa.py figma order <run>` and the `figma-compare` subagent, `python3 qa.py figma review <run>
     proposals/design-review-<n>.json`; you look at `design-review.md` and decide each difference (`python3 qa.py
     figma decide <run> --diff D-1 --decision confirmed|rejected --by <you>`; a screen marked `not_comparable` with
     `--pair <pair> --decision pass|fail --note "<what you compared>"` from its side by side); `python3 qa.py figma
     verdict <run> --by <you>` and `python3 qa.py figma gate <run>` (gate 22) come before the verdict.
   Your cases come last in the `exec-manual` pane: for each case prepare the preconditions, do the steps on the phone,
   then answer after `>`: `c` screenshot, `r` start or stop a recording, `o` a note, `a` the case's API setup (when
   the order marks one: turn the app's debug proxy on and open a screen that calls the API first), then `p` PASS, `f` FAIL (asks
   what you saw), `b` BLOCKED (asks why and what unblocks it), `s` skip, `q` stop. A PASS without a screenshot or
   recording becomes INCONCLUSIVE.
7. Closure: the last agent batch restores what the executor changed (debug menu, account settings, account switches,
   conditions, stay-awake). When its cleanup did not finish, `python3 qa.py exec cleanup <run> --platform <p>` queues a
   cleanup-only batch (no cases) whose order lists what the run's records still show as open; the executor runs it like
   any batch. `python3 qa.py api restore <run> --account "<alias>" --platform <p>` puts back account data the API setup
   changed;
   `python3 qa.py device release` (also restores conditions and shuts down a simulator the run booted),
   `python3 qa.py herdr close`, `python3 qa.py cleanup-check <run>` (gate 12; anything left is listed for you). Then
   `/clear` before the next ticket (`/rename` before it is optional: it only names the session for `/resume`).
5. Verification and report: `python3 qa.py verify order <run>` runs the evidence check, prepares the images of the
   rows the script could not decide and of FAIL rows, and writes the Verifier's order;
   the Verifier's proposal merges with `python3 qa.py state merge` (a PASS the script refuses never merges; a P0 PASS
   needs an independent end-state check, gate 8); `python3 qa.py state verdict <run>` computes the run's verdict and
   the time estimated and actual; before each defect draft you see up to 5 possible duplicates from the database;
   `python3 qa.py handoff-check <run> --generate` writes `report-vNN/` (coverage, requirement and extended results with
   "Executed by", open points with "Open risks" verbatim, known and accepted with risk acceptances) and its attachment
   manifest; then the Reporter writes `tracker-handoff/comment.md` (attachments from that manifest only) and
   `defect-handoff/bug-draft-<case>.md`, and `python3 qa.py handoff-check <run>` checks them (gate 11). You reproduce
   each defect, file it yourself and give the key:
   `python3 qa.py defect link <run> --case <id> --platform <p> --key <KEY-n> --by <you>` (or pick a match from
   `python3 qa.py defect suggest <run>` after a sync).
6. Maintenance: `python3 qa.py maintenance changes <run>` writes `testcase-changes.md` (new, updated and retired
   cases; each draft is written again from the accepted plan, with the automation status and flow from
   `automation/index.json`), `regression-delta.md` and the automation candidates (a candidate you decided in an earlier
   run keeps that decision, marked with its run); you decide each open candidate
   (`python3 qa.py maintenance candidate <run> <case> accepted|rejected|deferred --by <you>`) and accept the change list
   (`python3 qa.py state consent <run> --action testomatio-publish --scope all|L-x,...`); `/qa-publish-tests` pulls the
   target again, holds back cases changed upstream since the task started, pushes the published view of the rest with check-tests, reads
   them back and writes the IDs to `testcases/id-map.json` (gate 20); `python3 qa.py maintenance check <run>` (gate 19).
   With `testomatio.publish_target: sandbox` the publication goes to a test project (keychain entry
   `qa-harness.<project_slug>.testomat-sandbox`) and `python3 qa.py testomat delete-sandbox --run <run>` removes it.
   Retired cases are deleted only when you name their IDs (`python3 qa.py state consent <run> --action
   testomatio-delete --scope "L-x, L-y"`), by `python3 qa.py testomat retire --run <run>` with a read-back; then they
   leave `testcases/`, `id-map.json` (history in `testcases/retired.json`) and their automation flow (a flow left
   without cases is removed). Playwright tests the run generated are listed under "Playwright tests to move into the
   project": `python3 qa.py web validate|probe <run> --case <id>`, the automation reviewer, `python3 qa.py automation gate`
   (gate 17), and after your acceptance `python3 qa.py web promote <run> --case <id> --by <you>`; `explore` tests stay in
   the run.

**Retest.** `python3 qa.py retest start <run> --case L-x:<platform> [--of L-x:<platform>=KEY-n] --reason "<why>"`
creates `task-<KEY>/retest_<parent run>_<run id>/` with the parent's cases (you accept the reduced plan), imports the
parent's other final results by reference and runs the executors on Haiku; each retested row carries `retest_of` (the
Jira defect) or `retest_parent` (a result without a defect). A parent row without a final status that you leave out
comes along as it is, so the verdict still names its requirement; retest it later or decide it in the retest as
BLOCKED, NOT_RUN or NOT_APPLICABLE. `python3 qa.py retest queue` lists your defects in
`retest_statuses` with the run and evidence where each was found (`defect_links`).

**Daily summary.** `/qa-daily` runs `python3 qa.py daily`: facts since the previous working day collected by a script
(runs, statuses, "Executed by", defect drafts, accepted changes, blockers, open steps, the retest queue), three short
sections Yesterday, Today, Blockers written by Haiku, every bullet checked against the facts (rule 42), and a copy in
`runs/daily/YYYY-MM-DD.md`.

**Run control from any terminal.** `python3 qa.py status <KEY>` (table per platform: PASS, FAIL, BLOCKED with reasons,
remaining cases, time against the estimate). `python3 qa.py stop <KEY> --by <you>` is the kill switch: it asks the
executor to restore what it changed, closes the panes, restores what scripts set, deletes the run's `qa-` Proxyman rules
and lists anything left. `python3 qa.py resume <KEY>` checks the real state after an interruption (devices, panes,
partial results, created records, external writes) and lists what to clean first and what to repeat.

**Modes available now.** `review` (`python3 qa.py start <KEY> --mode review`, Requirements only, accept entries with
`python3 qa.py state accept-requirements <run> --by <you>`), `static` (`--mode static`, the static analysis role on
documents, code or a diff), `stats` (below), `eval` (`python3 qa.py eval run [--ticket KEY] [--k 3]`, golden
tickets with pass@k and pass^k against the baseline, `--mode full` for an experiment with focused passes and a
merge; `python3 qa.py eval compare --current <result>` blocks a skill
change when regression pass^k drops; `python3 qa.py eval rescore [--baseline]` scores the stored outputs again after
you change an `expected.json`, with no model call), rubric judge (`python3 qa.py judge sheet|calibrate|score`; the
sheet comes as JSON for the scores and Markdown for reading, `calibrate --round N [--control]` keeps a history per round
and model in `evals/rubrics/calibration.json`, and a control run with another model never replaces the main record),
`retest` (above), `daily` (above), `status`, `regression`, `automation` and `qa.py suite` (above). The critic eval checks that the Verifier rejects planted false evidence
(an old screenshot, a loader, another build, a success message without an effect, another platform's tree):
`python3 scripts/eval_critic.py run --k 3` (pass^k must stay 1; run it before any change of the Verifier's skill or
model).

**Automation** (module `automation`). During execution the drive stops once for new automation candidates: you
accept all, choose or defer them (`python3 qa.py automation decide <run> --case L-x --decision accepted --by <you>`;
`python3 qa.py automation candidates <run>` lists them with the reasons, the stability checks and the cases left out with
why). For accepted ones the superagent reserves the automation agent's own device (`python3 qa.py automation target <run>
--platform ios|android`: a simulator other than the iOS executor's, or the AVD named in the profile, with the harness
build of the commit under test), writes the order (`python3 qa.py automation order`) and starts the `exec-auto` pane; the
agent writes the flows, lints them (`python3 qa.py automation lint`) and validates each three times (`python3 qa.py
automation validate`), while the executors keep the phones. Its target is its own: a flow may clear the app data for a
clean start, and such a flow never runs on a shared phone (the index marks it `clears_state`). When Maestro loses the
target (`infrastructure: true`), the agent restarts it once (`python3 qa.py automation restart`); a lost run is no result
and never counts as flaky. Then the superagent merges its result (`automation merge`),
runs the mutation probe (`python3 qa.py automation probe <run> --case L-x --platform <p>`: the flow's `# qa-mutation:`
rule in Proxyman must make it fail in its assertion; with your consent `proxyman-rule`), for a fixed defect the
before-and-after check (`python3 qa.py automation defect-check <run> --case L-x --platform <p> --fix-commit <sha>`, rule
57), the reviewer (`automation review-order`, the `automation-reviewer` subagent) and gate 17 (`python3 qa.py automation
gate <run> --case L-x`). You review the diff (`automation-diff.patch`) line by line; an assertion changed without a
requirement change waits for your separate decision (`automation approve-assertions`). After your acceptance the flow is
committed in the deployment, the index lists it as `full` and the change list publishes the case as automated.
`python3 qa.py ledger stats [--case L-x]` shows executions, executors, builds, flaky runs and the quarantine; `python3
qa.py stats flaky_automations` counts flaky and failed runs per case.

**Suites.** `python3 qa.py suite pr|nightly|rc --platform ios|android --device <udid|serial>` (or `--run <run>` for that
run's automation target) runs locally, on demand: `pr` the flows tagged `suite-pr` and the automated cases of the areas a
change touches (`--base`/`--head`, within `suite_pr_max_minutes`), `nightly` the automated regression outside the
quarantine, `rc` nightly plus the critical paths' automation. Quarantined flows run after the suite and only feed the
flaky statistics. `--dry-run` lists the flows. Output: `runs/suites/<suite>-<platform>-<stamp>/` with JUnit per flow and
`summary.md`.

**Regression.** `python3 qa.py start <KEY> --mode regression` (the release ticket), `python3 qa.py impact <run> [--base
<rev>]` (changed areas, shared components, API contracts, the open defects of each area, a smoke set and a regression
subset with reasons; you decide what runs), `python3 qa.py regression plan <run> [--impact] [--only L-x ...] [--include
L-x ...]` (the
plan proposal holds the checklist: regression cases without full automation or in quarantine; `regression-scope.json`
holds the automated part), plan acceptance, the checklist through the executors and your `exec-manual` pane, the
automated part with `python3 qa.py suite rc --platform <p> --run <run>`, its JUnit into testomat.io as the run's
results with your consent (`python3 qa.py testomat junit --run <run> --suite <suite folder>`, read back), and
`python3 qa.py release-readiness <run> [--summary]` (critical paths, exit criteria, open defects with the data date,
quarantine, impact, open risks verbatim, risk acceptances; never a recommendation). After a release, `python3 qa.py stats
escaped_defects --param release=<Jira version>` (or `since=YYYY-MM-DD`) lists defects reported after it per area with
that area's coverage before the release. Mode `automation` (`--mode automation`) works through the project's accepted
candidates without a ticket (`python3 qa.py automation candidates <run> --project`).

**Numbers.** Ask the superagent "how many open bugs by priority and area"; it runs
`python3 qa.py stats bugs_by_area` (a count or at most 50 rows, with the data date and scope; stale data is synced
first). Other named queries: `python3 qa.py stats --list`. Counts outside the sync window:
`python3 qa.py jira count "<JQL>"` (approximate).

**Places where the harness waits for you:** data policy and every interview round, keychain entries, workspace
trust, promotions with `--by`, the enrichment budget and the 10-record sample, plan and requirement acceptance (also
again after an automation status change), the stated build commit, signing in the test accounts on each device, the
API write consent, the device proxy consent, a budget overrun
(`qa.py state budget-limits`), a failed critical case (gate 18), questions in a pane (login, MFA, unlock), your
`exec-manual` cases, leftovers after cleanup,
rubric calibration scores, golden-ticket `expected.json`, a P0 PASS without an independent check, the verdict, each
defect (you reproduce and file it, then give the key), possible duplicates, automation candidates (at the end of a
batch), the mutation probe's Proxyman rule, every generated automation line and assertion changes without a requirement
change, the JUnit import of a regression run, the Figma export and every design difference (rule 41), a web sign-in in
the Chromium window, an expected value a web executor proposes to change, a fresh superagent session when the drive says the context is large, the test case change
list and conflicts held back at publication, the Regression plan check in testomat.io, every write to Jira, testomat.io
or Postman.

### Mocks and network conditions (build step 8)

A case that needs a response the environment does not give (an HTTP error, an empty list, a boundary value, a loading
state, a slow or broken network) runs with a Proxyman rule the run creates and deletes. Proxyman rules act on the
traffic of every phone behind the Mac, so:

- each rule belongs to its cases (`--case`) and is created switched off; the executor switches it on right before the
  step that loads the response and off when the case ends;
- the queue runs the cases with rules in groups of one platform (iPhone, then Android) after the other groups, with
  nothing beside them, and before every order the harness switches off the rules of other cases;
- your batch in the `exec-manual` pane starts after the mock groups.

| Kind | What the app gets | Data mode |
| --- | --- | --- |
| `map` | the payload `payloads/mocked/<scenario>.json` for one exact request (method, URL with the full query), without the server | Mocked FE |
| `patch` | the real response with one JSON subtree changed (`--pointer /data/items --op set --value '[]'`), the type kept | Mocked FE |
| `status`, `once` | an HTTP error for every matching request, or only for the first (a retry then succeeds) | Mocked FE |
| `delay` | the response held for `--delay-ms` (a loading state), with `--status` then an error | Live (Mocked FE with a status) |
| `block` | a dropped connection to the matching requests | Live |
| `network` | every request to one host throttled with a `--profile` (`3g`, `very_bad_network`, `100_percent_loss` ...) | Live |

Payloads come from real responses: with module `api` the superagent asks the API executor (`python3 qa.py exec
api-order <run> --payload "<scenario>|GET /v1/path?query|<the change>"`, the `mock_payload` fixture), without it from a
flow captured in Proxyman (`python3 qa.py proxy flows <run> --host <host>` lists the flows with their exact URLs,
`python3 qa.py proxy payload <run> --scenario <s> --flow <id> --pointer <pointer> --value '<json>' --by superagent`
derives the payload). One subtree changes, the JSON type stays (a contract change needs `--shape-change "<why>"`),
account identifiers and secret keys are masked, and a meta file next to the payload records the change for the report.
A PASS of a Mocked FE case needs the rule proof of that case and platform with its effect seen
(`proxy/<case>-<platform>-<scenario>-rule-proof.json`, gate 6) and the effect in the UI evidence; the report's "Mocked FE
and limitations" says what the backend did not prove (rule 4). The web part of a mocked case is skipped in this version.

### Explore runs (exploration phases 1 and 2)

An exploration that belongs to no ticket runs as an explore run: `python3 qa.py start --mode explore` creates
`runs/explore/<run_id>/` (no issue key, one attended explore run at a time) and the superagent follows `/qa-explore`.
You explore on your own and leave one folder per finding in `exploration-inbox/` (ignored by git), named with the
finding's title, with screenshots (`.png`, `.jpg`), recordings (`.mp4`, `.mov`), logs and an optional `note.txt`
whose lines `platform:`, `build:`, `frequency:`, `steps:` and `expected:` answer those questions. `python3 qa.py
explore import <run>` copies the files under evidence names with finding IDs `F-<n>`, masks test account identifiers,
writes `findings/F-<n>.json` with the questions left open and moves the folder to `exploration-inbox/imported/<run_id>/<F-n> <title>/`;
`python3 qa.py explore answer <run> --finding F-<n> --field <field> --text "<answer>"` records your answers and
`python3 qa.py explore list <run>` shows them. The Reporter writes `defect-handoff/bug-draft-F-<n>.md`; after you file
it, `python3 qa.py defect link <run> --finding F-<n> --key <KEY> --by <you>`.

The agent explores too (phase 2): at the start you choose the variant with `python3 qa.py explore scope <run>
--variant A|B|C --by <you>` (A: you describe the charter, B: the Planner proposes charters from the exploration log and
you accept them, C: the agent chooses, after your consent `state consent <run> --action explore-variant-c --scope "..." --by <you>`), optionally
`--preset smoke --base <rev>` for a smoke after a change (`python3 qa.py impact`). Each charter runs on the iPhone or the
Android phone as its own batch (`python3 qa.py exec charter <run> --charter CH-<n> --platform <p>`, then `exec drive`)
within its time box plus 20% and a tool-call limit (`exec.mobile_charter_tool_calls_per_minute`, default 3); the
executor stops before the profile's forbidden actions (`explore.forbidden_actions`: a payment, deleting an account,
changing an account's email or sign-in, a support chat message, consent for a real person) and restores what it changed.
Every finding on a phone carries its exact steps and attempts (`2 of 2`) and appears as a candidate `CH-<n>-<p>-<k>` in
`exploration.md`; after you reproduce one, `python3 qa.py explore promote <run> --candidate <id> --reproduced-by <you>`
makes it a finding `F-<n>` and the same Reporter path follows. Every charter session adds a row to
`ledger/exploration.jsonl`; `python3 qa.py explore coverage` shows the areas least recently explored and the age of each
critical path, which the Planner uses to rotate. The explore budget is `explore.budget` (default `run_budget`). Nightly
runs come in phase 3 (`docs/harness/specs/2026-12-07-exploration-mode-design.md`).

## Configuration

`config/project.json` holds only the values that differ from `config/project.defaults.json` (schema:
`config/project.schema.json`). The main fields:

| Field | Meaning |
| --- | --- |
| `modules` | Enabled modules (`/qa-init --change` switches them between tasks). |
| `project_slug` | Keychain namespace `qa-harness.<slug>.<service>`. |
| `project_stage`, `ai_policy`, `data_rules` | Stage; what may reach Claude and how text is sanitized (rule 25). |
| `environments`, `default_environment`, `production_markers` | Test environments; production is always refused. A plain marker matches environment names and hosts as a substring (`example.com` also refuses `api.example.com`); `=example.com` names one exact production host, that host and `www.example.com` only, so a staging API on `api.example.com` stays allowed (0.7.6). |
| `tracker` | Jira site, cloud ID, project key, JQL scope, `jira_comment_publish` (`draft` until you switch to `after_consent`). |
| `ac_location` | Where acceptance criteria live: a description section or a custom field. |
| `jira_sync_window_months`, `db_max_staleness_hours`, `stats_max_rows` | Sync window (24), staleness before a counting query syncs first (4 h), row cap (50). |
| `enrich_issue_types`, `enrich_batch_size`, `enrich_backfill_limit`, `enrich_budget_usd` | Enrichment scope and budget (the budget comes from the pilot measurement). |
| `critical_paths`, `env_dependencies`, `test_commands`, `user_roles`, `process_map` | From discovery and the interview. |
| `exec` | `max_cases_per_batch` (10), `agent_failure_retries` (1), `wait_poll_seconds`, pane start, `/clear` and cleanup timeouts, `superagent_fresh_session_tokens` (180,000: above it the drive's stops advise a new superagent session resumed from `run.json`). |
| `automation` | `targets.ios.simulator` and `targets.android.avd` (the automation agent's own devices; `targets.android.emulator_args` adds boot flags for the run's boot, e.g. `-gpu host -memory 4096`, and `targets.android.min_free_mb` the free space on /data the install needs, 2048), `proxy_on_subflow` (a subflow under `automation/maestro/` that turns the app's proxy on with `${QA_PROXY}`; the mutation probe inserts it after every `launchApp`), `proxy_host` per platform (127.0.0.1 for the simulator, 10.0.2.2 for the emulator), `validation_runs` (3), `quarantine` (window 10, 3 flaky in, 3 green out), `pr_flow_minutes`, `order_limits`. |
| `platforms.android.emulator_build` | The APK build for the emulator: `prepare` commands, `build_command`, `apk_glob`, `env_files` (`qa.py build-apk`). Build the variant testers get (a QA or release build with the app's test tooling switched on), not a debug build: a debug build of a cross-platform framework compiles at run time and makes every cold start heavy on the emulator. Gradle runs without a daemon. |
| `platforms.<p>.proxy_method`, `platforms.<p>.debug` | `system` (device proxy; on the iPhone the executor sets the Wi-Fi proxy in Settings) or `app_debug_menu` (the app's own proxy switch; `debug.open` and `debug.proxy_setting` tell the executor how). |
| `platforms.ios.simulator_build`, `platforms.ios.simulator` | The simulator build: `workspace` or `project`, `scheme`, `configuration`, or a `build_command` with its `app_glob` (e.g. a Flutter `build ios --simulator`), `prepare` commands, ignored `env_files` with their committed template; the simulator name and OS version to reserve. |
| `api` | Module api: `base_urls` per environment, `allowed_hosts`, `allowed_write_methods`, `headers` and `platform_headers` (static, non-secret; the platform headers also pick the borrowed token), `token.source` (`proxyman_bearer`), `openapi`, `redact_keys`, `state_fields` (API fields holding account state: writes record their values and an API restore record lists what it restored). |
| `device_health` | Gate 28 thresholds: battery (30%), free space, OS versions, developer mode, unlocked screen. |
| `env_dependencies[].areas`, `.check.headers` | Cases a failing service blocks (all when empty); static, non-secret headers of an `http_get` check. |
| `provenance_sources` | CI or distribution sources for the installed build's commit: GitHub Actions through `gh` (`id` `owner/repo[:workflow]`), Codemagic through its REST API (`id` the app ID, `team_id`, optional `workflow_id` and `build_number_offset` when `codemagic.yaml` builds with `--build-number=$(($BUILD_NUMBER + N))`; token in `qa-harness.<slug>.codemagic` or the source's `keychain_service`); without them you state it. |
| `artifact_keep_on_pass` | `critical` (default), `none` or `all`: which artifacts stay after a validated PASS. |
| `run_budget`, `scenario_limit`, `batch_limits`, `context_threshold_pct`, `context_threshold_tokens` | Task limits (rules 44, 56, 65); a pane batch ends at 60% of the window or 150,000 tokens, whichever comes first. `run_budget` is the lite budget (a full run gets 1.5x): tokens count input, cache writes and output (cache reads only through the list-price cost), minutes count the time the run's sessions worked. |
| `figma_export`, `figma_export_consent`, `figma_links`, `miro_links`, `lucid_links` | Design and board sources (`figma_export: manual` by default; `automated` needs `figma_export_consent` with `by`, `date` and `reference` of the Figma organization owner's written consent). |
| `web` | Module web: `base_urls` per environment, `allowed_hosts` (other hosts the app may open; anything else is blocked by the navigation guard), `browsers` (`chromium`), `viewport` (`1440x900`), `locale` (`en-GB`), `version_path` (a version endpoint the browser session records as the deployed version). |
| `design` | Module design: `crop` per platform (`top_pct`, `bottom_pct` of each image's height; defaults iOS 0.059/0.04, Android 0.035/0.035, web 0/0) and `delta_e_limit` (CIEDE2000 above which a colour difference counts, 5). |
| `retention_days`, `allowed_remote_pattern`, `artifact_language`, `daily_language`, `eval_k` | Retention, remote check, artifact language (Jira comments, defect drafts, reports), the daily summary's language (null: the artifact language), eval repetitions. |

## Data flow

```mermaid
flowchart LR
  JIRA["Jira REST API"] -->|search/jql, field list, no model| SYNC["jira_sync.py<br/>ADF to Markdown, sanitize"]
  SYNC --> DB[(".local/db/qa.sqlite<br/>jira_issues, jira_links")]
  DB -->|title, description, environment, components| ENR["enrich.py<br/>claude -p Haiku, no tools"]
  ENR -->|summary, steps, area, symptom| DB
  SA["Superagent"] -->|qa.py stats: count or <= 50 rows| DB
  JIRA -->|one ticket, all comments, changelog| FETCH["jira_fetch.py"]
  FETCH -->|raw JSON, audit only| RAW["source/raw/ (denied to roles)"]
  FETCH -->|filtered| TMD["source/ticket.md"] --> REQ["Requirements role"]
  MAT["Client materials"] -->|docs_ingest.py, page markers| SRC["docs/source/"] --> REQ
```

- Raw API data never reaches a model: scripts fetch, filter and store; the model gets selected fields or a query
  result (rules 51-53). The sync costs zero tokens; enrichment sends one issue's title, sanitized description,
  environment and components, and re-runs only when the content hash changes.
- Tables: `jira_issues`, `jira_links`, `enrichment` (with the FTS index `issues_fts`), `testcases`, `executions`,
  `automation_runs` (runner rows of the ledger), `jira_versions` (release dates for `escaped_defects`), `run_results`,
  `defect_links`, `sync_state`. The database is rebuilt from Jira with `python3 qa.py sync --full`.
- Conversation memory exists only in the superagent; roles get an order file and inputs (rule 54).
- Execution data: `automation/index.json` (automation status per case), `device-session-<platform>.json` (reserved device,
  build, every changed setting before and after), `results/exec-*.json` (executor results, merged into
  `run-results.json`), `ledger/executions.jsonl` (indexed into the `executions` table by `qa.py ledger sync`) and
  `artifacts/<case>/<platform>/collector-summary.json` (logs, crash frames and Proxyman flows of the case window stay on disk; roles
  read only the summary, and images reach a model only through `qa.py image prep`).

## Maintenance

- **Template updates:** `python3 qa.py upgrade` merges the core paths of `config/core-paths.txt` from the template,
  runs the tests (in parallel with pytest-xdist) and `doctor`, and commits only when both pass; project files are never
  touched. The migrations and checks run in a new process from the merged code (since 0.5.8), so a change to them
  applies in the same upgrade. A new pin in `requirements-dev.txt` makes `doctor` fail until you run
  `.venv/bin/pip install -r requirements-dev.txt` in the deployment.
- **Core fixes made in a deployment:** the session start and `python3 qa.py doctor` warn when core files differ from
  the template commit of the last upgrade (committed, uncommitted or new) and list them. Move the change to the
  template (`git format-patch` in the deployment, `git am` in the template, a template release), then upgrade; a core
  change kept only in the deployment conflicts with the next upgrade.
- **Tools:** `python3 qa.py update --check` lists newer stable releases of the pinned tools (7-day rule); you decide,
  the build agent or you install, the pin and the tests follow. Claude Code never updates itself in a harness session.
- **Skill, prompt or role-model changes:** only with golden-ticket results (`python3 qa.py eval run`, `eval compare`
  against the baseline, gate 26) and, for the Verifier, the critic eval (`python3 scripts/eval_critic.py run --k 3`).
- **Rubrics:** a rubric counts only after calibration on your scores (`python3 qa.py judge sheet|calibrate`).
- **Pushing the template:** before a push, `python3 scripts/contamination.py scan --project <a deployment> --range
  origin/main..HEAD` lists project terms, token-like strings and private network addresses in the added lines and
  messages of the commits; area names the template itself already uses (account, search) are not project terms.
- Retention (`qa.py retention`), the weekly trace review and `/qa-init --close` arrive in build step 9.

## Troubleshooting

- **Jira answers 401.** The token in `qa-harness.<slug>.jira` must be a scoped API token for the project's site;
  scripts use the API gateway (`api.atlassian.com/ex/jira/<cloudId>`). Check the entry's age with
  `security find-generic-password -s qa-harness.<slug>.jira | grep mdat` after re-adding it.
- **Jira answers but shows 0 issues.** `python3 qa.py preflight --only jira` fails with "treats the token as
  anonymous" or "0 issues visible", or a full `python3 qa.py sync` warns that it saw 0 issues. Jira Cloud answers a
  search with credentials it does not accept as the anonymous user (200 and no issues, never 401), so preflight first
  reads `GET /rest/api/3/myself` through the same gateway and site URL logic: 401 on both means anonymous. Usual causes:
  a token saved with a hidden character (before 0.7.5 the harness sent it along; now it removes it and warns), a
  truncated or revoked token, or a token of another site; re-add it (step 5 of Installation). Scopes of a scoped token: `read:jira-work` (classic) for searches and counts, plus `read:jira-user`
  for the `/myself` check; without it the gateway answers 401 "scope does not match", which preflight does not count
  as anonymous (it reports "identity not checked"). When `/myself` accepts the token and the count is still 0, the
  account lacks Browse projects on the project, or `tracker.project_key` and `tracker.jql_scope` select nothing.
- **testomat.io: "Token project does not match requested project" (HTTP 403).** The entry
  `qa-harness.<slug>.testomat` holds the API key of another project; copy the key of the project named in the
  entry's account field and re-add it. A plain `system_ping` passes with any valid key, so preflight also reads
  `project_info`.
- **Allow rules ignored, "workspace has not been trusted".** Start Claude Code in `qa/` once and accept trust.
- **The automation agent's emulator does not boot.** `python3 qa.py automation target` starts the AVD of
  `automation.targets.android.avd` and waits up to 4 minutes for `sys.boot_completed`; its log is `.cache/emulator.log`.
  Check the name with `emulator -list-avds`; a cold boot without a snapshot is slower. Less free space on /data than
  `automation.targets.android.min_free_mb`: wipe the emulator's data or enlarge its data partition in Android Studio's
  Device Manager.
- **Maestro loses the emulator (`infrastructure: true`, "device offline", `DeviceServerDiedException`).** No result of
  the flow: no ledger row, not flaky. The automation agent runs `python3 qa.py automation restart <run> --platform
  android` once; a second loss makes its cases blocked. When `automation target` warns that the emulator renders in
  software (SwiftShader), every frame costs CPU and adb drops the emulator: try `"emulator_args": ["-gpu", "host",
  "-memory", "4096"]` under `automation.targets.android` (the AVD itself is not changed).
- **Mutation probe `failed_elsewhere` or a fixed-defect proof "does not reach its final assertion".** The flow failed
  before its `# Assert` comment (a wait or check of the way there): the rule or the old build broke navigation, not the
  final assertion. Put `# Assert` right before the assertions taken from the expected result; gate 17 needs it.
- **`automation target` warns that the Mac's swap is nearly full.** The emulator's memory is then compressed or swapped
  out; it stalls on cold starts, adb drops it and its network times out (the first demos: swap 23.6 of 24.5 GB, the
  emulator at 7.5 GB with 6.8 GB compressed). Close memory-heavy apps and idle build daemons (`./gradlew --stop`) first.
- **A case with a flow runs as the agent on the Android phone.** Its flow clears the app data (`clearState`, the index
  says `clears_state`): such flows run on simulators and emulators only, so a shared phone keeps its account and settings.
- **Mutation probe `inconclusive`.** No request hit the rule: the proxy-on subflow did not turn the app's proxy on
  (check `automation.proxy_on_subflow` and `automation.proxy_host`: 127.0.0.1 on the simulator, 10.0.2.2 on the emulator)
  or the `# qa-mutation:` URL pattern does not match the request. `failed_elsewhere`: the flow stopped before its
  assertion (the rule broke navigation); choose data the assertion reads, or `# qa-mutation-none:` with the reason.
- **A flow passes only on the re-run.** That result is flaky and never evidence; after 3 flaky runs in the last 10 the
  flow is in quarantine (`python3 qa.py ledger stats --case L-x`) and the agent runs the case until 3 green runs bring it
  back. Fix the wait or the selector, never the assertion.
- **`qa.py app-repo sync` stops with "pull --ff-only refused".** The application's branch has local commits or local
  changes in the way of the incoming ones. Bring it up to date yourself (commit, stash or rebase), then the superagent
  syncs again; it never merges or discards your work. "detached HEAD" or "no upstream": check out the branch under test
  with an upstream (`git switch develop`).
- **`qa.py stats` says the database does not exist although `.local/db/qa.sqlite` is there.** The command ran
  inside the sandbox, which cannot read `.local/`. Call it exactly as `python3 qa.py ...` (no `cd`, redirect to a
  file or `$(...)` in the same call); `sandbox.excludedCommands` covers `python3 qa.py *` only.
- **Stale or broken database.** `python3 qa.py sync --full` rebuilds it from Jira.
- **Enrichment rejected records.** The report lists them (area outside `config/areas.json`, summary over 25 words,
  steps without a description); they return in the next run.
- **`exec drive` stopped.** Its JSON line names the reason (`blocked`, `quick_stop`, `budget`, `requests`,
  `merge_refused`, `no_result`, `manual_batch`, `queue_empty`, `group_waiting`); `orders/drive-log.jsonl` has every
  event. The superagent acts on it and starts the drive again; nothing is lost between drives. `group_waiting` comes
  only from a drive with `--platform`: its next batches wait for another platform's batch of an earlier shared group
  (`waiting_for`); a drive without `--platform` runs both. `exec plan --platform <p>` rebuilds only that platform's
  waiting batches and keeps the others'.
- **A Verifier proposal is refused.** The refusal names the rule (evidence check, P0 independent check, failure
  interpretation); nothing merged. A PASS the evidence check refuses becomes INCONCLUSIVE/no_evidence or a retest.
- **`handoff-check` fails.** It lists every problem: missing evidence, a secret or local path in delivered data, the
  "Open risks" section changed, a stale report (regenerate with `--generate`), a defect draft that fails the validator.
- **An executor says a test account is missing although `config/test-accounts.local.json` has it.** The call ran
  inside the sandbox (`cd ... && python3 qa.py ...`, a variable or a pipe around it), which hides the registry; the
  guard refuses these forms and the scripts say so. Run `python3 qa.py ...` alone, after `cd <project root>` as a
  command of its own.
- **`device type-secret` refuses to type.** "mode 644" (or another mode): the registry is readable by other users;
  `chmod 600 config/test-accounts.local.json` (`qa.py init` and `doctor` say so too). "no password": the entry has no
  `password`, so that sign-in waits for you. "runs only in the ... executor's pane": the superagent and the roles never
  type passwords. "characters adb input text cannot type" or "'%s'": Android types printable ASCII only and reads `%s`
  as a space; sign that account in yourself or give it a password without them.
- **`doctor` FAILs "account registry in git".** The registry was committed (it is ignored by `.gitignore`, so it was
  added with force): `git rm --cached config/test-accounts.local.json`, commit, and change every password that reached
  a remote.
- **The Verifier saw no images.** Its `qa.py image prep` ran inside the sandbox (a `cd` or a pipe in front of the
  command), where `sips` cannot write its temp file: `qa.py verify order` prepares the images the Verifier needs;
  any other image is prepared by `python3 qa.py image prep <run> <file>` as a command of its own.
- **A recording was not kept.** The account masker deletes a file it cannot check (an empty or unfinished recording:
  the collector note names the bytes and what ffprobe said); the manual pane says so at once and the case becomes
  INCONCLUSIVE/no_evidence when nothing else proves it: repeat the case while the phone is still set up.
- **OCR masking unavailable.** `swift` (Xcode toolchain) or `ffmpeg`/`ffprobe` cannot run: screenshots without a tree
  and recordings stay unchecked and are listed in the collector notes; fix the toolchain and run
  `python3 qa.py mask-accounts <run>`.
- **`doctor` says the web Chromium is missing.** A Playwright update needs its own browser build: `python3 qa.py web
  setup --browsers` downloads it into your user cache (no admin rights); older builds stay unused.
- **The exec-web pane has no `playwright-test` tools.** Node modules are missing (`python3 qa.py web setup`) or the
  project's `automation/playwright/playwright.config.ts` is absent; `doctor` names both.
- **A web test fails with `qa-blocked-navigation`.** The page went to a host outside the environment: add a legitimate
  host (identity provider, payment page) to `web.allowed_hosts`; production hosts never belong there.
- **`figma export` saved screenshots instead of exports.** Figma's interface changed or the file's owner disabled
  export for viewers: the selectors live in one place (`SELECTORS` in `scripts/figma_export.mjs`); the screenshots are
  marked less accurate and the comparison still runs.
- **`figma import` skipped a file.** The name must be `<screen>__<state>__<platform>.png` in lowercase words joined by
  hyphens; the reason is printed and the file stays in `design-inbox/`.
- **A pane is `blocked`.** It waits for you (login, MFA, permission, workspace trust at the first start, a locked
  iPhone): answer in that pane; the superagent does not prompt a blocked pane, and the other executor keeps working.
- **Executor says adb or agent-device cannot connect.** The command ran inside the sandbox: `python3 qa.py ...` and
  `agent-device ...` must run bare, without pipes or redirects (the guard refuses decorated forms).
- **Phone not visible or `unauthorized`.** Reconnect the cable, unlock the phone and confirm the USB debugging prompt;
  `python3 qa.py device health` prints the fix (gate 28).
- **No traffic in Proxyman.** Some apps ignore the system proxy: use `proxy_method: app_debug_menu`, or
  `app_debug_menu+system` when native SDKs (analytics, consent, messaging) must be captured too; if the app resets
  that switch on restart, the executor turns it on again after every launch (a Maestro flow launches the app).
- **A Proxyman rule does not fire.** Its tool is off in Proxyman (Block List is off by default): `python3 qa.py proxy
  rule add` switches it on and cleanup switches it off; a rule made in the Proxyman window is not recorded. A `map` or
  `patch` rule matches only the exact URL (the query string in the app's order): copy it from `python3 qa.py proxy
  flows`. The proof's `skipped` mark names why a `patch` left the response as it was (`path missing`, `type differs`).
  A case's rule is off until the executor switches it on in the case. An executor's `rule on|off` is refused outside
  its own batch with the case or while the other phone's batch holds the rule: to run a finished batch again, ask the
  superagent for a repeat instead of typing "try again" in the pane.
- **A mocked screen still shows live data.** The app shows what it cached: leave and reopen the screen, pull to refresh
  or restart the app (with the proxy set again); coming back to the foreground fetches nothing new.
- **"The network condition ... is active".** Proxyman keeps one network condition at a time and throttles the whole
  host: switch the other one off (yours in the Proxyman window, or the run's with `python3 qa.py proxy rule off`).
- **`envcheck` shows `intercepted`.** A debugging proxy on the Mac intercepts the service host: turn off its SSL
  Proxying for that host and run `qa.py envcheck <run> --apply` again (it lifts its own BLOCKED presets).
- **A batch result is refused at merge.** The message names the field; an agent FAIL needs its one retry. The
  superagent asks you before touching an executor's file.
- **Run stopped or the session broke.** `python3 qa.py resume <KEY>` first; `python3 qa.py stop <KEY>` from a second
  terminal when the superagent does not answer. Proxyman rules named `qa-<run_id>-...` left after an interrupted run are
  deleted by `stop` (with the Proxyman tools and SSL domains the run switched on) or listed by `python3 qa.py
  cleanup-check <KEY>`. `python3 qa.py doctor` warns about runs still active although every step is final, with the
  command that closes them.
- **Publication push failed.** A network or TLS error is retried once after a pause; a second failure is recorded in
  `run.json` `external_writes` with each attempt and the IDs written back. Check `possible_duplicates` before you
  publish again.
- **`qa.py upgrade` aborted.** The tests or `doctor` failed after the merge (the message names the merged code's
  check and shows every failing line: doctor's FAIL rows, pytest's FAILED and ERROR lines, then the last lines of the
  output); nothing was committed and a migrated profile is restored. A FAIL of `version <tool>` means the deployment's
  tool differs from the new pin: install the pinned version (or record an update of the Mac in the template) first. A merge conflict means a core file was changed in
  the deployment: move that change to the template first. Fix the template and upgrade again.
- **iOS simulator build failed.** `qa.py build-sim` names the failing command and the log in
  `.cache/builds/<commit>/<scheme>/build.log`. Common causes: no network for dependencies (pub, CocoaPods CDN: the
  command runs outside the sandbox only when called bare), an ignored environment file without a template
  (`simulator_build.env_files`), a commit missing from the local repository (fetch it). Until a build is installed, iOS
  automation is context only and the agent runs those cases on the iPhone (rule 12).
- **iPhone not usable (gate 28).** `python3 qa.py device health [--device <ref>]` prints the fix: the layer that keeps
  the harness from the phone (`pairing`: trust this Mac; `cable`: neither usbmuxd nor CoreDevice reaches it;
  `CoreDevice`: usbmuxd sees it on USB but CoreDevice does not; `tunnel`: CoreDevice reaches it but its tunnel does not
  come up), Developer Mode off on the phone, `DevToolsSecurity -status` disabled on the Mac, passcode lock (Auto-Lock
  Never), or no AgentDeviceRunner yet (the first `agent-device open` builds it; keep the phone unlocked). CoreDevice
  starts its tunnel on demand: `device list` shows a paired iPhone it reaches as `available`, and `device health`, the
  reservation and `resume` raise the tunnel with a read-only `devicectl device info details` call (`doctor` does not).
- **A state check is BLOCKED with "no valid session token".** The token is borrowed from the app's traffic: open the
  app on the device of that account with the proxy on, open a screen that calls the API, and run the check again
  (`python3 qa.py api tokens <run> --platform <p>` shows what Proxyman has, without token values). A BLOCKED check
  leaves a PASS covering the UI only.
- **A device condition stays changed.** `python3 qa.py device release` restores scripted conditions; an iPhone airplane
  mode set by the executor in Control Center needs the executor (or you) to switch it off and confirm with
  `python3 qa.py device condition <run> --platform ios airplane off --confirm --restore`.
- **`account:<alias> is locked by exec-<p>`.** Two platforms would use one test account at once; the queue normally
  avoids it. Wait for the other platform's batch to merge, or assign a different account to the platform.
- **"Screenshot not kept: the screen could not be checked for test account identifiers".** The project has test
  accounts and the screenshot needs a snapshot of the same moment to mask them: open the agent-device session of that
  device (`agent-device open ... --session <name>`) and take it again.
- **BLOCKED "sign in <alias> on <device>".** The executor's one sign-in failed (wrong account in the mailbox app, a
  stored password the app refused or `type-secret` could not type, a password the registry does not hold, or another
  MFA). Sign in yourself and resume; `python3 qa.py device release` lists an account that was not switched back.

## Security and data

- Credentials only in the login keychain (per project namespace), `.env.local` or, for test accounts, the account
  registry (below); scripts inject them into child processes and mask them in output. Never paste tokens or passwords
  into the chat.
- The client's AI policy is confirmed before anything is read; documents and tickets are sanitized per
  `docs/data-rules.md` (secrets always, personal data per the interview).
- Device identifiers stay in the private run folder; output shows `dev-<hash>` references.
- Test accounts live in `config/test-accounts.local.json`: alias, identifier, role and, when you want executors to sign
  in on their own, the `password` (0.7.6). The file is git-ignored and must stay mode 600 (`qa.py init` sets it,
  `doctor` warns otherwise and fails when git tracks the file). No session reads it, the superagent included: deny rules
  (`Read` and `Edit`), the sandbox's `denyRead` and the guard (file tools, `cat`, `head`, `sed`, `python` on it) close
  it, and `doctor` checks that the rules are there; only harness scripts read it. Executors get one entry without the
  password through `python3 qa.py device account`; `python3 qa.py device type-secret` types the password into the
  focused field from the executor's pane only and prints only `typed` (Android: `adb shell input text` with the line on
  standard input; iOS: `agent-device type`, which logs typed text as a placeholder); Maestro flows and API setups get
  it as an environment variable (`MAESTRO_QA_ACCOUNT_PASSWORD`, `QA_ACCOUNT_PASSWORD`), never in a flow, order, result
  or payload file. Identifiers are masked as `[account:<alias>]` and passwords as `[password:<alias>]` in screenshots
  (from a tree of the same moment, else by OCR), trees, logs, HAR files (sign-in bodies, also URL-encoded or
  JSON-escaped) and Maestro output; results holding either are refused, and `python3 qa.py mask-accounts <run>` masks
  an older run. One-time codes (6-8 digits next to a code word) are refused in files roles write and replaced by
  `[code]` in merged results and orders; accounts without a stored password keep the one-time code sign-in.
- `.local/` (database, review sheets) and `source/raw/` are denied to every role. The database keeps only the sync
  window and is deleted by `/qa-init --close` together with client materials and the registry.
- The harness repository of a project lives only in the company organization (`allowed_remote_pattern`); the
  template never receives client data (core contamination test).
