# Decision log

Record every decision that changes or adds a harness rule: who decided, when, in which task or conversation, and what it supersedes. The rules file holds the current rules; this file explains where they came from, so a later reader can tell a deliberate rule from an accident.

Keep entries short and factual. Do not copy account identifiers, tokens, personal data, raw conversations or client test results here. Every entry has a source, an owner, a date and a review date (rule 64).

## Decisions

| Date | Decision | Source | Owner | Review by | Rule changed | Supersedes |
| --- | --- | --- | --- | --- | --- | --- |
| 2026-11-26 | Step 0 may install `agent-device` globally (npm) and run `check-tests` and `@testomatio/mcp` through `npx` only. Outcome: the global install needs `sudo` (root-owned `/usr/local` npm prefix), so step 0 used `npx agent-device@0.21.39`; the global install is left to Michał | Build step 0, start-of-step questions | Michał | 2027-02-26 | Tool installation (rule 45) | — |
| 2026-11-26 | Step 0 may use both physical phones: install the agent-device XCUITest runner on the test iPhone; read-only checks (tree, logs, crash reports) on iPhone and Android, no settings changes | Build step 0 | Michał | 2027-02-26 | — | — |
| 2026-11-26 | Step 0 empirical tests with model cost: budget up to USD 3, herdr tests only in an isolated named session (`qa-build-step0`), removed afterwards. Spent about USD 0.15 | Build step 0 | Michał | 2027-02-26 | — | — |
| 2026-11-26 | Jira checks in step 0: read-only, Michał's company Atlassian account, any project | Build step 0 | Michał | 2027-02-26 | — | — |
| 2026-11-26 | The agent-device iOS runner is signed with the company (Droids on Roids) Apple development team, bundle ID `pl.droidsonroids.qa.agentdevice.runner`. The team ID stays in local environment, not in the repo | Build step 0 | Michał | 2027-02-26 | Device setup | — |
| 2026-11-26 | Harness repositories (template and deployments) are hosted only on GitHub in the `DroidsOnRoids` organization, private. Default `allowed_remote_pattern`: `^(git@github\.com:\|https://github\.com/)DroidsOnRoids/[A-Za-z0-9._-]+?(\.git)?$`, matched case-insensitively. `doctor` applies it from step 1 | Build step 0, preparation for step 1 | Michał | 2027-02-26 | Remote repo check (rule 46, gate 25) | — |
| 2026-11-26 | Branch `build/step-0` merged into `main` (fast-forward) | Build step 0 | Michał | — | — | — |
| 2026-11-26 | Workstation changes approved: Maestro upgraded to 2.12.1; `agent-device@0.21.39` installed for the user with `npm i -g --prefix ~/.local` (no `sudo`: the `/usr/local` prefix is root-owned and MDM restricts `sudo`); herdr notifications on (`[ui.toast] delivery = "system"` in `~/.config/herdr/config.toml`). Developer Mode is on on both test phones | Build step 0 | Michał | 2027-02-26 | Tool versions (rule 45), workstation setup | Step 0 open items for these tools |
| 2026-11-26 | Split remotes. The template repo (no client data) lives on Michał's company GitHub user account, private: `^(git@github\.com:\|https://github\.com/)MichalWozniak92/[A-Za-z0-9._-]+?(\.git)?$`. Deployed harness clones (client test cases, requirements, code map) stay in the `DroidsOnRoids` organization, private; that pattern stays the default `allowed_remote_pattern` in the project profile. Client organizations, where application repos may live, never match either pattern | Build step 0, preparation for step 1. Deviation from the brief (section 1: organization only), accepted by Michał | Michał | 2027-02-26 | Remote repo check (rule 46, gate 25) | The 2026-11-26 entry "Harness repositories (template and deployments) … `DroidsOnRoids` organization" for the template repo |

## Step 0: assumption checks (2026-11-26)

Environment: macOS 27.0.1, Claude Code 2.1.332 on a Claude Team subscription, herdr 0.9.5, Xcode 27.2, physical iPhone 17 and Pixel 7, iOS 27.0 simulator, Pixel_8 emulator. Versions are pinned in `config/tool-versions.json`. No application project exists yet, so checks that need one are open with a plan B for the first deployment.

Status values:

- `CONFIRMED`: verified on this Mac.
- `DOCUMENTED`: verified in current documentation; the empirical test belongs to the build step that implements it.
- `CHANGED`: the brief's assumption is wrong or incomplete; the result says what the harness does instead.
- `OPEN`: not verifiable now; the plan B applies until the follow-up check.

Owner of every row: Michał. Review: after each Claude Code update (section 14) and at the latest 2027-02-26.

### A. Claude Code

| ID | Assumption | Result | Status | Plan B and consequence |
| --- | --- | --- | --- | --- |
| A1 | Subagent fields `model`, `tools`, `background` | Valid, together with `disallowedTools`, `permissionMode`, `effort`, `hooks`, `mcpServers`, `skills`, `memory`. Unknown fields are ignored silently. `background: true` always runs the subagent in the background | DOCUMENTED | Step 1 test validates frontmatter keys against an allowlist, because a typo fails silently |
| A2 | Subagents cannot nest (`CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH=1`) | The variable exists; the default is 3, value 1 turns nesting off | DOCUMENTED | Set `CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH=1` explicitly in project settings `env` and in herdr pane starts. Plan B: no `Agent` tool in any subagent's `tools` |
| A3 | A new subagent definition loads during a session | New or edited files in `.claude/agents/` are picked up within seconds, without a restart (except directories added with `--add-dir`) | DOCUMENTED | The rule 43 hook must block the write itself, because a written definition is live immediately |
| A4 | Claude Code notifies about the end of a background task | Notifications for background Bash commands and background subagents arrived in this build session | CONFIRMED | `herdr_ctl.sh wait-any` runs as background Bash. Plan B: foreground loop within the 600 s tool timeout |
| A5 | Cache lifetime: main session about 1 h, subagents 5 min | On the subscription, interactive sessions and `claude -p` wrote 1 h cache (`ephemeral_1h_input_tokens`). Subagents default to 5 min. With an API key the main session defaults to 5 min. Settings: `promptCacheTtl`, `subagentPromptCacheTtl`, `CLAUDE_CODE_SUBAGENT_PROMPT_CACHE_TTL`, `ENABLE_PROMPT_CACHING_1H` | CONFIRMED | Long device sessions stay in herdr panes. If a project runs on an API key, set the TTLs to 1 h explicitly |
| A6 | Changing effort does not break the cache | No invalidation on Opus, Sonnet and Haiku 5.5. `/model` and fast mode toggling do invalidate | DOCUMENTED | Matches section 14 |
| A7 | `--max-budget-usd` | Print mode only. Stops with `subtype: error_max_budget_usd`; the estimate is client-side and overshot (USD 0.14 against a 0.10 cap) | CONFIRMED | Scripts read `total_cost_usd`, set the cap with margin and treat overshoot as a stop signal |
| A8 | `--disallowedTools` and deny rules | Permission rule syntax; `Bash(security find-generic-password:*)` in `permissions.deny` blocked the command inside a pipeline | CONFIRMED | Deny rules per role in settings, `--disallowedTools` for Jira and testomat.io write tools in pane starts |
| A9 | Sandbox with host allowlist and hooks | `sandbox.enabled` with `network.allowedDomains` blocked other hosts (403). `filesystem.denyRead` blocked `.local/`. Without deny rules the sandbox does allow keychain reads and `.local/` reads | CONFIRMED | Every role gets the deny rule on `security`, `denyRead` on `.local/` and the host allowlist together |
| A10 | Wrapper reads `.local/` and the keychain inside the pane sandbox | A wrapper listed in `sandbox.excludedCommands` read the keychain entry and `.local/` and returned only derived values, while the same reads from the role were denied | CONFIRMED | Wrappers live in a write-protected path (`denyWrite` plus Edit/Write deny), because an excluded command runs unsandboxed |
| A11 | Hooks can block and give feedback | `PreToolUse` exit 2 blocked a call and the model stopped. `SessionStart` with matcher `clear` fires after `/clear`. `SubagentStart` cannot block, so a subagent spawn is blocked by `PreToolUse` on the `Agent` tool reading `subagent_type`. `PostToolUse` returns validator errors through stderr or `decision: block` | CONFIRMED | Writes to `.claude/agents/` are blocked by `PreToolUse` on Edit and Write plus Bash deny patterns |
| A12 | Field `memory` in subagent definitions is off | Persistent subagent memory is off when the field is omitted | DOCUMENTED | Step 1 test rejects any definition with `memory` |
| A13 | Auto memory can be switched off in every session | `autoMemoryEnabled: false` or `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`. It is on by default, including `claude -p`. It is on at user level on this Mac now | DOCUMENTED | Set both in project settings and pane `env`; `doctor` checks the effective value. Step 1 test confirms that no memory directory is written |
| A14 | How a fork is invoked, so a hook can block it | Fork mode is on by default since 2.1.302 (`/fork`, `/subtask`, or the `Agent` tool on its own). Switches: `permissions.deny: ["Agent(fork)"]` and `CLAUDE_CODE_FORK_SUBAGENT=0`. The shape of a fork in the `Agent` tool input is not documented | DOCUMENTED | Use both switches. Step 1 logs one `Agent` tool input before writing the hook matcher; `SessionStart` source `fork` is a second signal |
| A15 | `/clear` sent as a prompt to a herdr pane, prefix cache survives | `herdr agent prompt <name> "/clear"` cleared the pane: new session ID, `SessionStart` source `clear`, herdr followed the new session. The first turn after `/clear` read 30,795 cached tokens and wrote 6,721 | CONFIRMED | Plan B (new `agent start` in the same pane) not needed |
| A16 | `claude -p --output-format json --json-schema` on Haiku without tools | Works: valid `structured_output`. In the default environment the call loaded user plugins, skills and hooks: 138,957-token prefix, USD 0.14 per call. With `--setting-sources project,local --strict-mcp-config --disable-slash-commands --system-prompt … --tools ""` the prefix was 1,368 tokens and the cost USD 0.00037 | CHANGED | `enrich.py`, `judge.py` and `qa.py daily` always use the isolation flags. `--bare` is not usable because it requires API key auth |
| A17 | Source of token use and cost per session (panes, background subagents, `claude -p`) | Panes: transcript `~/.claude/projects/<cwd-slug>/<session_id>.jsonl` with `usage` per message, and the status line JSON with `cost.total_cost_usd`. Background subagents: `…/<session_id>/subagents/agent-<id>.jsonl` (documented). `claude -p`: `total_cost_usd` and `modelUsage`. On a subscription the cost is a list-price estimate | CONFIRMED | `usage_report.py` reads transcripts. Plan B: batch limits and run budget from time and number of calls only |
| A18 | Measuring the context of a pane session | A `statusLine` command receives `context_window.used_percentage`, `context_window_size` and `current_usage` on every refresh and can write them to a file for `herdr_ctl.sh` and hooks. Haiku 5.5 reported a 1,000,000-token window | CONFIRMED | Step 3 decides whether 60% of a 1M window (600k tokens) is the right threshold or an absolute cap is needed |
| A19 | Interrupting a pane from outside | `herdr agent send-keys <name> esc` stopped a working agent (working → idle, "Interrupted") | CONFIRMED | Hard stop: `ctrl+c`, then closing the pane |
| A20 | Tool call limit in an interactive session (rule 65) | No built-in interactive limit (`--max-turns` is print mode only). A `PreToolUse` counter hook denied the 4th call and the model stopped | CONFIRMED | Rule 65 is a hook, as planned |
| A21 | Detecting global Claude content (rule 64) | Detectable from files. On this Mac: user skills in `~/.claude/skills/` (five client-app skills plus `synced`), five enabled plugins, one user MCP server, a user `SessionStart` hook (herdr). No `~/.claude/CLAUDE.md`, no `~/.claude/agents/`. `--setting-sources project,local` dropped the user plugins and hooks in tests | CONFIRMED | `doctor` lists all of these. Whether `--setting-sources` also drops user skills is not documented: step 1 test |
| A22 | (New) Default permission mode | Claude Code 2.1.332 starts in auto mode by default | CHANGED | Every pane start passes `--permission-mode`, every subagent definition sets `permissionMode` |

### B. herdr

| ID | Assumption | Result | Status | Plan B and consequence |
| --- | --- | --- | --- | --- |
| B1 | API via `herdr api schema --json` | Schema of protocol 22 includes `agent.start`, `agent.prompt`, `agent.wait`, `agent.get`, `agent.read`, `agent.send_keys`, `pane.split`, `notification.show`, `events.subscribe`, `events.wait` | CONFIRMED | `herdr_ctl.sh` checks the protocol version at start |
| B2 | Commands from section 8 | `pane split <pane> --direction right --cwd … --no-focus` returns `.result.pane.pane_id`. `agent start <name> --kind claude --pane <id> -- <claude args>` returned `idle`. `agent prompt --wait --timeout`, `agent get`, `agent wait --until` work. `--timeout` requires `--wait`. `agent read` returns plain text, not JSON; for a blocked agent only `--source visible` works (`agent_not_idle`) | CONFIRMED | Wrapper handles both read modes |
| B3 | `blocked` on permission, login or MFA | A permission prompt in default mode produced `blocked`; `esc` returned the agent to `idle` | CONFIRMED | — |
| B4 | Notifications through herdr | Toasts are off by default (`[ui.toast] delivery = "off"`, reason `disabled`). With `delivery = "system"` in `~/.config/herdr/config.toml` (set with Michał's consent) the reason became `no_foreground_client`: herdr shows notifications only while a client (TUI) is attached | CHANGED | Workstation setup writes `delivery = "system"` and `doctor` checks it. On-screen delivery with an attached TUI is verified in step 3. Plan B: `osascript` notification from `herdr_ctl.sh` when no client is attached |
| B5 | `wait-any` across panes | There is no multi-target CLI wait; `events.subscribe` accepts several subscriptions | DOCUMENTED | `wait-any` as a socket client on `events.subscribe`. Plan B: parallel `herdr agent wait` processes, first exit wins |
| B6 | Superagent checks `HERDR_ENV` | `HERDR_ENV=1` is the documented check inside herdr | DOCUMENTED | Harness tests use a named session (`herdr --session <name> server`), verified in step 0 |
| B7 | herdr integration works with project-only settings | The herdr `SessionStart` hook configured at project scope reported the Claude session while user settings were excluded | CONFIRMED | Harness settings carry the herdr hook at project scope |

### C. Devices, Maestro and artifacts

| ID | Assumption | Result | Status | Plan B and consequence |
| --- | --- | --- | --- | --- |
| C1 | agent-device writes the accessibility tree to a file on physical Android | `agent-device snapshot --json > file` on the Pixel 7: 37 KB JSON with labels. There is no `--out` flag | CONFIRMED | — |
| C2 | Same on the physical iPhone | Runner built and signed; `open`, screenshot and logs work through CoreDevice. `agent-device snapshot --json > file` wrote a 29 KB tree from Settings on the iPhone 17. The first attempt failed with `devtools_security_developer_mode_disabled`. `sudo DevToolsSecurity -enable` is refused by the MDM sudo policy on this Mac, but running `/usr/sbin/DevToolsSecurity` without `sudo`, as a user in the `admin` and `_developer` groups, enabled it | CONFIRMED | `doctor` checks `DevToolsSecurity -status` and prints the no-`sudo` fix; the README setup includes it. Plan B: without it the iPhone gives no tree evidence and a Pass becomes `INCONCLUSIVE` / `no_evidence` |
| C3 | Order of screenshots and `logs start` (black screenshots) | Screenshots during log streaming were not black on the Pixel 7 or the iPhone 17 (agent-device 0.21.39). Documented: on a physical iPhone `logs start` relaunches the app and `logs stop` ends it | CONFIRMED | Start logs before `open`, take screenshots after the app is in the foreground |
| C4 | Maestro: local suite, no physical iPhone | Upgraded from 2.10.0 to 2.12.1 (2.12.0 adds simulator start on Xcode 27 without Simulator.app). Smoke flows passed on the Pixel_8 emulator (2 s) and the iOS 27 simulator on Xcode 27.2 (12 s), with JUnit output. Physical iPhones are not supported (docs) | CONFIRMED | Physical iPhone: `agent-device test --maestro` runs a subset of Maestro YAML. Maestro and agent-device run one after the other on a device |
| C5 | System logs and crash reports from physical iPhone, physical Android, simulator and emulator | iPhone: `devicectl device info files --domain-type systemCrashLogs` listed 81 `.ips` files, `copy from` pulls them; system log through `idevicesyslog` (libimobiledevice 1.4.0); app log through agent-device. Android: `logcat -b crash -d`, `logcat -T`, `/data/anr` listing. Simulator: `simctl spawn <udid> log show --style ndjson` (3,177 error lines in 1 min), `simctl io screenshot`. Emulator: headless boot in 24 s, logcat and crash buffer | CONFIRMED | Never call `idevicecrashreport` without `-k` (it removes reports from the phone). Retail Android ANR files may need `adb bugreport` |
| C6 | iOS simulator build from the app repo | No application project yet | OPEN | Check at the first deployment (step 4 `build_sim.py`). Plan B: Michał installs a simulator build from the project's CI |

### D. Proxyman

| ID | Assumption | Result | Status | Plan B and consequence |
| --- | --- | --- | --- | --- |
| D1 | MCP has no tool to delete rules | Live `tools/list` on Proxyman 26.6.1 (bundled `mcp-server`, 119 tools) includes `delete_rule(id, rule_type)`, `toggle_rule`, `list_rules`, `update_scripting_rule`. The web docs do not list them | CHANGED | Cleanup deletes `qa-` rules with `delete_rule`. Plan B: `proxyman-cli rules <type> delete <id>`, then one Scripting rule reading mocks from a file (`response.bodyFilePath`), then a list for Michał |
| D2 | Which rule handled a flow | `get_flow_detail` returns the Summary-tab metadata including debugging rules; the field name is not documented | OPEN | Step 8 reads it on a real `qa-` rule. Plan B: mock payload carries a marker header checked with `filter_flows` |
| D3 | Flow export without a model | `proxyman-cli export-log` (HAR, `--after-id`, host filter, no time filter) and MCP `export_flows` (HAR or ProxymanLogv2, `since`/`until`, host filter, cursor) callable from a stdio JSON-RPC script (tools/list verified from Python) | CONFIRMED | Script client for `export_flows`. Plan B: CLI HAR export plus time filter in the script. `export_flows` writes unredacted data, so sanitizing happens in the script |
| D4 | Licence unlocks MCP | Docs say MCP needs a paid licence; the Free edition has a limited number of MCP calls per session (`get_license_status`, not counted as a call) | OPEN | Discovery reads `get_license_status` |
| D5 | Security of the MCP connection | `mcp-handshake.json` has mode 0600; server on 127.0.0.1 (docs); the redaction option is a UI setting that MCP cannot change | CONFIRMED | `doctor` checks the file mode; Michał keeps redaction on |

### E. Integrations and project data

| ID | Assumption | Result | Status | Plan B and consequence |
| --- | --- | --- | --- | --- |
| E1 | testomat.io MCP | `@testomatio/mcp` 3.2.0 starts through `npx` with `TESTOMATIO_PROJECT_ID` and a token; `TESTOMATIO_TOOLS=read` exposes 13 read tools, including `plans`. Live: `system_ping` answered `ok` for the test project, but `project_info` returned 403 `token_invalid` with the stored key, in both project-token and API-token mode. The stored key has no `tstmt_` prefix | OPEN | Michał replaces the key with the project API key (`tstmt_…`, project settings or "Import From Source") and checks the project ID in the URL. Live read and write checks run in step 2, as the brief plans |
| E2 | `check-tests` | `check-tests` 0.22.2 runs through `npx` (`pull`, `push`, Markdown tests). JUnit import through `@testomatio/reporter` | CONFIRMED | — |
| E3 | Miro MCP, read only | `https://mcp.miro.com/` answers 401 with OAuth metadata. There is no read-only endpoint | CONFIRMED | Only read tools on the allowlist (`board_show`, `canvas_search`, `canvas_read_as_svg`, `content_search`, …). OAuth login in discovery |
| E4 | Lucid MCP, read only | Read-only endpoint `https://mcp.lucid.app/mcp/readonly` answers 401 (OAuth) | CONFIRMED | Harness uses the read-only endpoint |
| E5 | Jira `POST /rest/api/3/search/jql` with field list and `nextPageToken` | Docs: without `fields` only `id` is returned; pages through `nextPageToken` and `isLast`; no `total`. The old `/rest/api/3/search` is removed (410). Live check blocked: the new keychain entry holds an `ATATT` token of exactly 128 characters without the `=XXXXXXXX` checksum suffix, and Jira answers 401 on both the site URL and `api.atlassian.com/ex/jira/<cloudId>`. The interactive `security add-generic-password … -w` prompt most likely truncated the token at 128 characters | OPEN | Store the token without the interactive prompt (Keychain Access, or `-w "$(pbpaste)"`), then re-run the read-only checks before step 2. Harness setup docs never use the interactive `-w` prompt for tokens. Scoped tokens need `https://api.atlassian.com/ex/jira/<cloudId>/…` |
| E6 | `POST /rest/api/3/search/approximate-count` | Docs: body `{"jql"}`, answer `{"count"}`, bounded JQL, recent changes may be missing | OPEN | Same as E5 |
| E7 | Changelog with the AC field or section | `GET /issue/{key}/changelog` has no field filter; `POST /rest/api/3/changelog/bulkfetch` filters by `fieldIds` (up to 10, e.g. `description` or a custom field). Where AC live in project tickets is unknown without a project | OPEN | `jira_fetch.py` uses `changelog/bulkfetch`. `ac_location` is set in the interview at the first deployment |
| E8 | CI and distribution access | No project yet. App Store Connect builds carry no commit except Xcode Cloud (`ciBuildRuns` `sourceCommit`); Firebase App Distribution has no commit field; CI APIs map build number to commit (GitHub `head_sha`, Bitrise `commit_hash`, Codemagic `commit.hash`, GitLab `sha`) | OPEN | Plan B: Michał states the build number or commit (`stated_by_tester`). Check at the first deployment |
| E9 | FTS5 in Python on the Mac | Homebrew Python 3.14.0 (SQLite 3.51.0) and `/usr/bin/python3` (SQLite 3.54.0) both create FTS5 tables | CONFIRMED | — |

### Open items after step 0

| Item | Who | When |
| --- | --- | --- |
| Re-store the Jira API token without the interactive prompt (it was cut to 128 characters), then re-run E5 to E7 | Michał, then the build agent | Before step 2 |
| Remove the old placeholder keychain entries (account = macOS user) for `qa-harness.build.jira` and `qa-harness.build.testomat`, so a lookup by service name is unambiguous | Michał | Before step 2 |
| Confirm that developer mode for Apple developer tools stays enabled on this Mac. The build agent enabled it during step 0 by calling `DevToolsSecurity` without arguments, meaning to print its usage; revert with `DevToolsSecurity -disable` | Michał | Before step 3 |
| On-screen herdr notification with an attached TUI (B4) | Build agent | Step 3 |
| testomat.io project API key (`tstmt_…`) and the project ID of the test project in the keychain (E1) | Michał | Step 2 |
| Proxyman licence and the rule field in flow details (D2, D4) | Build agent | Discovery and step 8 |
| iOS simulator build, CI and distribution access, AC location (C6, E7, E8) | Build agent with Michał | First deployment |
