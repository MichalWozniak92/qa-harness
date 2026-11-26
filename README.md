# QA harness

A QA harness for Claude Code: one superagent that talks to the tester and delegates narrow work to
role subagents and herdr panes, with switchable modules per project. This repository is the
**template**; each project gets a clone in a folder of the application repository (for example `qa/`).

> Status: template version 0.1.0, build step 1 (skeleton). Discovery, the task loop, executors,
> verification and reports arrive in build steps 2-9. Sections "Deploying to a project", "Working with
> the harness", "Configuration", "Data flow", "Maintenance", "Troubleshooting" and "Security and data"
> are added by the steps that build them.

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
    WEB["exec-web · Playwright Test Agents"]
    AUTO["exec-auto · automation on simulator"]
    MAN["exec-manual · tester's cases"]
  end
  subgraph BG["Background, in parallel"]
    API["API executor · Sonnet"]
    VER["Verifier · Sonnet"]
    REV["Automation reviewer · Sonnet"]
    REP["Reporter, Log triage · Haiku"]
  end
  PREP <--> RUN[("Run folder (0700): orders, results, proposals, evidence, run.json")]
  PANES <--> RUN
  BG <--> RUN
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
- **Gates** (`config/gates.json`, 31 gates) stop the flow until a condition holds; automatic gates have a
  script and a test. **Rules** (`config/qa-workflow-rules.md`, 66 rules) name their enforcement mechanism.
- **Guards:** hooks in `.claude/hooks/` (logic in `scripts/guards.py`) refuse forks, unregistered subagents,
  writes in `.claude/agents/` without consent, reads of `.local/`, `.env.local` and `source/raw/`, direct
  edits of state files, keychain reads from the shell, Jira and testomat.io writes outside the rules, and,
  in panes, tool-call loops and context or tool-call limits. A post-write hook validates JSON files against
  their schemas at once.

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
| claude-code | 2.1.332 | core | `claude --version` |
| herdr | 0.9.5 | core | brew install herdr && herdr integration install claude |
| agent-device | 0.21.39 | mobile-ios, mobile-android | npm i -g --prefix "$HOME/.local" agent-device@0.21.39 (user prefix, no sudo; the /usr/local npm prefix is root-owned and sudo is restricted by MDM) |
| maestro | 2.12.1 | mobile-ios, mobile-android, automation | MAESTRO_VERSION=2.12.1 bash <(curl -fsSL https://get.maestro.mobile.dev) |
| xcode | 27.2 (27B52) | mobile-ios | `xcodebuild -version` |
| xcode-command-line-tools | 27.2.0.0.1792721180 | mobile-ios | `pkgutil --pkg-info=com.apple.pkg.CLTools_Executables` |
| macos | 27.0.1 | core | `sw_vers -productVersion` |
| libimobiledevice | 1.4.0 | mobile-ios | `idevicesyslog --version` |
| android-platform-tools | 36.0.0 | mobile-android | `adb version` |
| android-emulator | 37.2.12.0 | mobile-android, automation | `$ANDROID_HOME/emulator/emulator -version` |
| java | 26.0.2 | mobile-ios, mobile-android | `java -version` |
| node | 24.13.0 | core | `node --version` |
| python | 3.14.0 | core | `python3 --version` |
| ffmpeg | 9.0.1 | core | `ffmpeg -version` |
| gh | 2.92.0 | core | `gh --version` |
| jq | 1.7.1 | core | `jq --version` |
| proxyman | 26.6.1 | proxy | `defaults read /Applications/Proxyman.app/Contents/Info.plist CFBundleShortVersionString` |
| check-tests | 0.22.2 | core | `npx check-tests@0.22.2 --version` |
| testomatio-reporter | 2.24.0 | automation | `npm view @testomatio/reporter@2.24.0 version` |
| testomatio-mcp | 3.2.0 | core | `npm view @testomatio/mcp@3.2.0 version` |
| playwright | 1.65.1 | web | `npx playwright --version` |
| miro-mcp | remote | miro | remote MCP https://mcp.miro.com/ |
| lucid-mcp | remote | lucid | remote MCP https://mcp.lucid.app/mcp/readonly |
| pytest | 9.2.0 | core | `.venv/bin/python -m pytest --version` |
| pytest-cov | 7.1.0 | core | `.venv/bin/python -m pip show pytest-cov` |
| coverage | 7.17.3 | core | `.venv/bin/python -m coverage --version` |
<!-- requirements:end -->

`doctor` checks the same list for the enabled modules; a test keeps README, `doctor` and
`config/tool-versions.json` in sync.

### Phone settings

- Developer Mode on both phones; on the Mac, Developer Tools security enabled (`DevToolsSecurity -status`).
- The Proxyman certificate on the QA phones only, with the team's consent in each project.
- Android debug builds trust user certificates (network security config of the app).

## Installation

1. Install the tools from the table above in the pinned versions (Homebrew, npm with the user prefix
   `~/.local`, Xcode from the App Store). Do not upgrade them outside `qa.py update` (rule 45).
2. Clone the template and create the test environment:
   ```sh
   git clone <template remote> qa-harness && cd qa-harness
   python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
   git config core.hooksPath .githooks
   .venv/bin/python -m pytest
   ```
3. herdr and its Claude Code integration: `brew install herdr && herdr integration install claude`, then set
   `[ui.toast] delivery = "system"` in `~/.config/herdr/config.toml` so herdr can notify you.
4. Developer Tools security for XCUITest runners on the physical iPhone: check with
   `/usr/sbin/DevToolsSecurity -status`; if disabled, an admin user runs `/usr/sbin/DevToolsSecurity -enable`
   (without `sudo`).
5. Credentials go to the login keychain, one entry per project and service, named
   `qa-harness.<project_slug>.<service>` with the service login in the account field. Copy the token to the
   clipboard and run, for example:
   ```sh
   security add-generic-password -U -s qa-harness.<project_slug>.jira -a "<atlassian e-mail>" -w "$(pbpaste)"
   ```
   Never use the interactive `-w` prompt (it truncated a 192-character token). Entries saved in Keychain
   Access need a one-time "Always Allow" for `security`. Never paste tokens into the chat.
6. Start Claude Code once in the harness folder and accept the workspace trust dialog: until then the
   project's allow rules are ignored.
7. Run `python3 qa.py doctor`. In the template it reports "template mode"; in a deployment it checks the
   profile, tool versions, the remote, project isolation (auto memory, global Claude content, keychain
   namespace) and the enabled modules.

Develop the harness itself from a working folder outside the repository (the build uses
`qa-harness-build/` with the repository added as a directory): the repository's own settings protect
hooks, settings and wrappers from edits by the session that runs inside it.
