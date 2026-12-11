import json
import subprocess
import sys

import pytest

from datetime import datetime, timedelta, timezone

from conftest import REPO
from scripts import guards, session_consent, state


def call(root, tool, tool_input, env=None, **extra):
    payload = {"tool_name": tool, "tool_input": tool_input, "cwd": str(root), "session_id": "s1", **extra}
    return guards.pre_tool_use(payload, root, env or {})


def denied(decision, text=""):
    return decision is not None and decision.kind == "deny" and text in decision.reason


# --- forks and subagents (rules 43 and 54, gate 24) ---

@pytest.mark.parametrize("agent_input", [{}, {"subagent_type": "fork"}, {"subagent_type": ""}])
def test_forks_and_untyped_agent_calls_are_denied(deployed, agent_input):
    assert denied(call(deployed, "Agent", agent_input), "rule 54")
    assert denied(call(deployed, "Task", agent_input), "rule 54")


def test_subagents_need_a_registered_definition_or_consent(deployed, run_dir):
    assert denied(call(deployed, "Agent", {"subagent_type": "general-purpose"}), "built-in")
    assert denied(call(deployed, "Agent", {"subagent_type": "ux-a11y-reviewer"}), "rule 43")  # no role, no definition
    assert call(deployed, "Agent", {"subagent_type": "figma-compare"}) is None  # defined in build step 7
    assert call(deployed, "Agent", {"subagent_type": "automation-reviewer"}) is None  # defined in build step 6
    assert call(deployed, "Agent", {"subagent_type": "planner"}) is None  # defined in build step 2
    agents = deployed / ".claude/agents"
    (agents / "verifier.md").write_text("---\nname: verifier\n---\n")
    assert call(deployed, "Agent", {"subagent_type": "verifier"}) is None
    (agents / "project-helper.md").write_text("---\nname: project-helper\n---\n")
    assert denied(call(deployed, "Agent", {"subagent_type": "project-helper"}), "agents-registry")
    registry = deployed / "docs/agents-registry.md"
    registry.write_text(registry.read_text() + "| `project-helper` | goal | sonnet | Read | a | b | 2026-11-26 | 2027-02-26 |\n")
    assert call(deployed, "Agent", {"subagent_type": "project-helper"}) is None
    state.add_consent(run_dir, "subagent:Explore", "one-off search", "Tester", root=deployed)
    assert call(deployed, "Agent", {"subagent_type": "Explore"}) is None


def test_writes_in_agents_dir_need_consent(deployed, run_dir):
    target = str(deployed / ".claude/agents/project-x.md")
    assert denied(call(deployed, "Write", {"file_path": target, "content": "x"}), "agent-definition:project-x")
    state.add_consent(run_dir, "agent-definition:project-x", "new role", "Tester", root=deployed)
    assert call(deployed, "Write", {"file_path": target, "content": "x"}) is None
    assert denied(call(deployed, "Bash", {"command": "echo x > .claude/agents/project-y.md"}), "rule 43")


def test_session_consent_lets_a_builtin_subagent_start_in_that_session_only(deployed):
    assert denied(call(deployed, "Agent", {"subagent_type": "Plan"}), "built-in")
    session_consent.add(deployed, "subagent:Plan", "builder check", "Tester", "s1")
    assert call(deployed, "Agent", {"subagent_type": "Plan"}) is None
    assert denied(call(deployed, "Agent", {"subagent_type": "Plan"}, session_id="s2"), "built-in")
    assert denied(call(deployed, "Agent", {"subagent_type": "Plan"}, session_id=None), "built-in")
    assert denied(call(deployed, "Agent", {"subagent_type": "Explore"}), "built-in")  # another action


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
    assert denied(call(deployed, "Write", {"file_path": target, "content": "x"}, session_id="s2"),
                  "agent-definition:project-x")


def test_denials_name_both_consent_commands(deployed):
    for decision in (call(deployed, "Agent", {"subagent_type": "Plan"}),
                     call(deployed, "Write", {"file_path": str(deployed / ".claude/agents/project-z.md"), "content": "x"})):
        assert denied(decision, "state consent") and denied(decision, "qa.py consent add")


def test_explore_run_folders_are_run_folders(deployed):
    state_file = str(deployed / "runs/explore/20261207T120000Z-ab12/run.json")
    shot = str(deployed / "runs/explore/20261207T120000Z-ab12/screenshots/F-1-x.png")
    assert denied(call(deployed, "Write", {"file_path": state_file, "content": "{}"}), "state file")
    assert denied(call(deployed, "Read", {"file_path": shot}), "never views screenshots")


def test_consent_file_is_state_and_consent_add_is_a_tester_decision(deployed):
    path = str(deployed / "ledger/consents.jsonl")
    assert denied(call(deployed, "Write", {"file_path": path, "content": "{}"}), "state file")
    assert denied(call(deployed, "Edit", {"file_path": path, "old_string": "a", "new_string": "b"}), "state file")
    assert denied(call(deployed, "Bash", {"command": "echo '{}' >> ledger/consents.jsonl"}))
    command = 'python3 qa.py consent add --action subagent:Plan --scope "builder check" --by Tester'
    assert call(deployed, "Bash", {"command": command}) is None
    assert denied(call(deployed, "Bash", {"command": command}, env={"QA_ROLE": "exec-ios"}))
    assert denied(call(deployed, "Bash", {"command": command}, agent_type="planner"))


# --- sensitive paths and state files ---

@pytest.mark.parametrize("tool,key,path", [
    ("Read", "file_path", ".local/db/qa.sqlite"),
    ("Read", "file_path", ".env.local"),
    ("Grep", "path", ".local"),
    ("Read", "file_path", "runs/task-QAT-1/r1/source/raw/issue.json"),
    ("Glob", "pattern", "runs/**/source/raw/*.json"),
    ("Edit", "file_path", ".local/chromium/Cookies"),
])
def test_sensitive_paths_are_denied(deployed, tool, key, path):
    assert denied(call(deployed, tool, {key: path}))


def test_reading_ticket_md_and_relative_paths_outside_root_are_allowed(deployed):
    assert call(deployed, "Read", {"file_path": "runs/task-QAT-1/r1/source/ticket.md"}) is None
    assert call(deployed, "Read", {"file_path": "/etc/hosts"}) is None


@pytest.mark.parametrize("path", ["runs/task-QAT-1/r1/run.json", "runs/task-QAT-1/r1/plan.json",
                                  "runs/task-QAT-1/r1/run-results.json", "runs/task-QAT-1/r1/created-records.jsonl",
                                  "runs/task-QAT-1/r1/risk-acceptance.json", "requirements/QAT-1.json", "ledger/executions.jsonl"])
def test_state_files_cannot_be_edited_directly(deployed, path):
    assert denied(call(deployed, "Write", {"file_path": path, "content": "{}"}), "rule 61")
    assert denied(call(deployed, "Edit", {"file_path": str(deployed / path), "old_string": "a", "new_string": "b"}), "rule 61")


def test_proposals_results_and_orders_can_be_written(deployed):
    for path in ("runs/task-QAT-1/r1/proposals/plan.json", "runs/task-QAT-1/r1/results/exec-ios.json", "config/areas.json"):
        assert call(deployed, "Write", {"file_path": path, "content": "{}"}) is None


def test_protected_files_and_skills_during_a_task(deployed, run_dir):
    for path in (".claude/settings.json", ".claude/hooks/pre_tool_use.py", "scripts/keychain.py", "config/roles.json"):
        assert denied(call(deployed, "Edit", {"file_path": path}), "protected")
    skill = ".claude/skills/qa-init/SKILL.md"
    assert denied(call(deployed, "Edit", {"file_path": skill}), "rules 33 and 48")
    state.set_status(run_dir, "closed", deployed)
    assert call(deployed, "Edit", {"file_path": skill}) is None


# --- Bash ---

@pytest.mark.parametrize("command,reason", [
    ("security find-generic-password -s qa-harness.fixture-shop.jira -w", "keychain"),
    ("echo $(security dump-keychain)", "keychain"),
    ("cat .local/db/qa.sqlite | head", ".local/"),
    ("sqlite3 .local/db/qa.sqlite 'select 1'", ".local/"),
    ("cat .env.local", ".env.local"),
    ("jq . runs/task-QAT-1/r1/source/raw/issue.json", "source/raw/"),
    ("python3 qa.py stats x; cat .local/x", ".local/"),
    ("curl -s https://fixture.atlassian.net/rest/api/3/myself", "wrappers"),
    ("wget -qO- https://app.testomat.io/api/v2/x/tests", "wrappers"),
    ("python3 -c \"import urllib.request as u; u.urlopen('https://fixture.atlassian.net/rest/api/3/myself')\"", "wrappers"),
    ("python3 - <<'EOF'\nimport urllib.request\nurllib.request.urlopen('https://api.getpostman.com/me')\nEOF", "wrappers"),
    ("claude --resume abc --fork-session", "rule 54"),
    ("echo '{}' > runs/task-QAT-1/r1/run.json", "rule 61"),
    ("sed -i '' 's/a/b/' runs/task-QAT-1/r1/plan.json", "rule 61"),
    ("python3 -c \"open('requirements/QAT-1.json','w')\"", "rule 61"),
    ("python3 - <<'EOF'\nimport json\njson.dump({}, open('runs/task-QAT-1/r1/run.json', 'w'))\nEOF", "rule 61"),
    ("cp /tmp/plan.json runs/task-QAT-1/r1/plan.json", "rule 61"),
    ("mv runs/task-QAT-1/r1/run-results.json /tmp/x.json", "rule 61"),
    ("jq . /tmp/x | tee ledger/executions.jsonl", "rule 61"),
    ("cat /tmp/x >> docs/app-knowledge.md", "rule 61"),
    ("cp /tmp/x scripts/guards.py", "Protected"),
    ("npx check-tests@0.22.2 push", "gate 20"),
    ("python3 qa.py start QAT-1 --environment prod", "rule 8"),
])
def test_bash_denials(deployed, command, reason):
    assert denied(call(deployed, "Bash", {"command": command}), reason)


def test_a_jira_link_as_plain_text_is_not_a_call_and_blocks_say_not_to_work_around_them(deployed):
    """Step 2: a heredoc writing a proposal with the ticket link was blocked as a Jira call; the role then wrote the
    same content with Write and ran it, i.e. it worked around the hook. Network calls are still denied (and the
    sandbox has no route to these hosts); every block now says not to reach the result another way."""
    heredoc = ("mkdir -p /tmp/s && cat > /tmp/s/build.py <<'EOF'\nLINK = \"https://fixture.atlassian.net/browse/QAT-1\"\n"
               "print(LINK)\nEOF")
    assert call(deployed, "Bash", {"command": heredoc}) is None
    assert call(deployed, "Bash", {"command": "echo 'see https://fixture.atlassian.net/browse/QAT-1' > /tmp/note.md"}) is None
    blocked = call(deployed, "Bash", {"command": "curl -s https://fixture.atlassian.net/rest/api/3/myself"})
    assert denied(blocked, "Do not reach the same result another way")


MARKDOWN_HEREDOC = """python3 {flags}- <<'EOF'
from pathlib import Path
pages = {{"Checkout": "https://example.atlassian.net/wiki/spaces/QA/pages/1", "Search": "https://example.atlassian.net/browse/QA-7"}}
for title, link in pages.items():
    Path(f"/tmp/digests/{{title}}.md").write_text(
        f"# {{title}}\\n\\nSource: {{link}}\\n\\nJira tickets, feature requests, the system and WebSocket notes: see Jira.\\n")
EOF"""


@pytest.mark.parametrize("flags", ["", "-I "])
def test_a_local_heredoc_that_mentions_jira_is_not_a_call(deployed, flags):
    """0.7.6, the first discovery in a deployment: a `python3 -I - <<'EOF'` heredoc that only wrote Markdown digests with
    their Jira and Confluence links was refused as a Jira call, because code read from stdin counted as a call by itself.
    Only a network client, interpreter code that uses a network API or a service's CLI counts now."""
    assert call(deployed, "Bash", {"command": MARKDOWN_HEREDOC.format(flags=flags)}) is None
    for allowed in ("cat > /tmp/notes.md <<'EOF'\nTry curl https://example.atlassian.net/rest/api/3/myself in Jira\nEOF",
                    "git commit -m 'docs: link the Jira board https://example.atlassian.net/browse/QA-7'",
                    "npm view @testomatio/reporter version",  # the npm registry, not testomat.io
                    "cat <<< 'see https://app.testomat.io/projects/x'"):
        assert call(deployed, "Bash", {"command": allowed}) is None, allowed


@pytest.mark.parametrize("command", [
    "curl -s https://example.atlassian.net/rest/api/3/myself",
    "python3 -I - <<'EOF'\nimport urllib.request\nurllib.request.urlopen('https://example.atlassian.net/rest/api/3/myself')\nEOF",
    "python3 - <<'EOF'\nimport subprocess\nsubprocess.run(['curl', 'https://app.testomat.io/api/v2/x'])\nEOF",
    "node -e \"fetch('https://api.getpostman.com/me')\"",
    "cat <<'EOF' | python3 -\nimport requests\nrequests.get('https://example.atlassian.net/rest/api/3/search')\nEOF",
    "cat > /tmp/x.py <<'EOF'\nimport urllib.request as u\nu.urlopen('https://api.getpostman.com/me')\nEOF\npython3 /tmp/x.py",
    "bash <<'EOF'\ncurl -s https://example.atlassian.net/rest/api/3/myself\nEOF",
    "jira issue list --project QA",
    "acli jira workitem view QA-7",
    "npx -y @testomatio/reporter run 'pytest'",
    "postman collection run 123-abc",
    "X=1 newman run collection.json",
])
def test_calls_that_can_reach_jira_testomat_or_postman_stay_denied(deployed, command):
    assert denied(call(deployed, "Bash", {"command": command}), "only through harness wrappers")


@pytest.mark.parametrize("command", [
    "python3 qa.py stats open_bugs_by_priority",
    "python3 qa.py state merge runs/task-QAT-1/r1 results/exec-ios.json",
    "python3 scripts/secrets_exec.py e2e",
    "cat runs/task-QAT-1/r1/run.json",
    # Build step 7 demo: reads of state files were refused as writes (any `>`, `python3 -c` or `open(` counted).
    "R=runs/task-QAT-1/r1 && cat $R/run-results.json && ls -la $R 2>&1",
    "python3 -c \"import json; p=json.load(open('runs/task-QAT-1/r1/plan.json')); print(len(p['cases']))\" 2>/dev/null",
    "jq -S '.requirements' requirements/QAT-1.json > /tmp/reg.json && cmp /tmp/reg.json /tmp/prop.json",
    "mkdir -p /tmp/s && cat > /tmp/s/check.py <<'EOF'\nimport json\nd = json.load(open('requirements/QAT-1.json'))\n"
    "open('/tmp/s/out.json', 'w').write(json.dumps(d))\nEOF",
    "cp runs/task-QAT-1/r1/plan.json /tmp/plan-copy.json",
    "git status",
    "python3 qa.py start QAT-1 --environment staging",
])
def test_bash_allowed(deployed, command):
    assert call(deployed, "Bash", {"command": command}) is None


def test_testomat_push_from_superagent_needs_consent(deployed, run_dir):
    assert denied(call(deployed, "Bash", {"command": "check-tests push --dir testcases"}))
    state.add_consent(run_dir, "testomatio-publish", "accepted change list", "Tester", root=deployed)
    assert call(deployed, "Bash", {"command": "check-tests push --dir testcases"}) is None
    assert denied(call(deployed, "Bash", {"command": "check-tests push --dir testcases"}, agent_id="a1", agent_type="reporter"))
    assert denied(call(deployed, "Bash", {"command": "check-tests push"}, env={"QA_ROLE": "exec-ios"}))


# --- MCP ---

def test_jira_and_testomat_writes(deployed):
    jira_write = "mcp__claude_ai_Atlassian_MCP__addCommentToJiraIssue"
    assert denied(call(deployed, jira_write, {}), "draft")
    assert denied(call(deployed, jira_write, {}, agent_id="a", agent_type="reporter"), "Only the superagent")
    project = json.loads((deployed / "config/project.json").read_text())
    project["tracker"]["jira_comment_publish"] = "after_consent"
    (deployed / "config/project.json").write_text(json.dumps(project))
    decision = call(deployed, jira_write, {})
    assert decision.kind == "ask" and decision.output()["hookSpecificOutput"]["permissionDecision"] == "ask"
    assert denied(call(deployed, "mcp__testomatio__create_test", {}), "change list")
    assert call(deployed, "mcp__testomatio__get_tests", {}) is None
    assert call(deployed, "mcp__claude_ai_Atlassian_MCP__getJiraIssue", {"issueIdOrKey": "QAT-1"}) is None


def test_atlassian_search_needs_fields_and_limit(deployed):
    tool = "mcp__claude_ai_Atlassian_MCP__searchJiraIssuesUsingJql"
    assert denied(call(deployed, tool, {"jql": "project = QAT"}), "rule 52")
    assert denied(call(deployed, tool, {"jql": "x", "fields": ["summary"], "maxResults": 500}))
    assert call(deployed, tool, {"jql": "x", "fields": ["summary"], "maxResults": 20}) is None
    # the cross-product search can return Jira issues, so it keeps the limit (0.7.5)
    assert denied(call(deployed, "mcp__claude_ai_Atlassian_MCP__search", {"query": "checkout"}), "rule 52")


def test_confluence_search_is_not_limited_but_confluence_writes_stay_rule_6(deployed):
    """searchConfluence takes cloudId, cql, cqlcontext, cursor, expand and limit (1-100), never `fields`: the rule 52
    check denied every Confluence search, so discovery could not read the client's space (0.7.5, the tester's decision)."""
    search = {"cloudId": "c-1", "cql": 'space = "DOC" AND type = page', "limit": 100}
    assert call(deployed, "mcp__claude_ai_Atlassian_MCP__searchConfluence", search) is None
    assert call(deployed, "mcp__claude_ai_Atlassian_MCP__searchConfluence", {"cql": "type = page", "cursor": "n"}) is None
    assert call(deployed, "mcp__atlassian__confluence_search", {"query": "x"}) is None  # any Atlassian server, any case
    assert call(deployed, "mcp__claude_ai_Atlassian_MCP__searchConfluence", search, agent_id="a", agent_type="requirements") is None
    for write in ("createConfluenceContent", "updateConfluenceContent"):
        tool = f"mcp__claude_ai_Atlassian_MCP__{write}"
        assert denied(call(deployed, tool, {"cloudId": "c-1"}), "draft")
        assert denied(call(deployed, tool, {"cloudId": "c-1"}, agent_id="a", agent_type="reporter"), "Only the superagent")


EXECUTE_WRITE = {"name": "addCommentToJiraIssue", "cloudId": "c-1", "inputs": {"issueIdOrKey": "QAT-1", "body": "x"}}
EXECUTE_DESTRUCTIVE = {"name": "deleteJiraIssue", "cloudId": "c-1", "inputs": {"issueIdOrKey": "QAT-1"}}


def _publish(root, mode):
    project = json.loads((root / "config/project.json").read_text())
    project["tracker"]["jira_comment_publish"] = mode
    (root / "config/project.json").write_text(json.dumps(project))


@pytest.mark.parametrize("server", ["claude_ai_Atlassian_MCP", "atlassian"])
def test_atlassian_execute_write_follows_the_jira_write_rule(deployed, server):
    """The Atlassian MCP runs discovered operations through executeWrite (creates, updates) and executeDestructive
    (deletes, irreversible changes); neither name starts with a write verb, so both passed the rule 6 check (0.7.5)."""
    write = f"mcp__{server}__executeWrite"
    assert denied(call(deployed, write, EXECUTE_WRITE, agent_id="a", agent_type="reporter"), "Only the superagent")
    assert denied(call(deployed, write, EXECUTE_WRITE, env={"QA_ROLE": "exec-ios"}), "Only the superagent")
    assert denied(call(deployed, write, EXECUTE_WRITE), "draft")
    _publish(deployed, "after_consent")
    decision = call(deployed, write, EXECUTE_WRITE)
    assert decision.kind == "ask" and "addCommentToJiraIssue" in decision.reason
    assert denied(call(deployed, f"mcp__{server}__EXECUTEWRITE", EXECUTE_WRITE, agent_id="a", agent_type="planner"))


@pytest.mark.parametrize("mode", ["draft", "after_consent"])
def test_atlassian_execute_destructive_is_always_denied(deployed, mode):
    _publish(deployed, mode)
    tool = "mcp__claude_ai_Atlassian_MCP__executeDestructive"
    assert denied(call(deployed, tool, EXECUTE_DESTRUCTIVE), "never deletes")
    assert denied(call(deployed, tool, EXECUTE_DESTRUCTIVE, agent_id="a", agent_type="reporter"), "never deletes")
    assert denied(call(deployed, "mcp__atlassian__executedestructive", {"name": "deletePage"}), "never deletes")


def _read(name, inputs):
    return {"name": name, "cloudId": "c-1", "inputs": inputs}


@pytest.mark.parametrize("server", ["claude_ai_Atlassian_MCP", "atlassian"])
def test_execute_read_search_follows_the_search_limit(deployed, server):
    """executeRead runs any discovered read operation, a Jira search included, and its own name has no "search", so the
    rule 52 check did not see it (0.7.5, the tester's decision to close it): the operation name and `inputs` are checked
    as a search tool and its arguments are."""
    tool = f"mcp__{server}__executeRead"
    unbounded = _read("searchJiraIssuesUsingJql", {"jql": "project = QAT", "maxResults": 5000})
    assert denied(call(deployed, tool, unbounded), "rule 52")
    assert "searchJiraIssuesUsingJql through executeRead" in call(deployed, tool, unbounded).reason
    assert denied(call(deployed, tool, _read("searchJiraIssuesUsingJql", {"jql": "x", "maxResults": 20})), "rule 52")
    assert denied(call(deployed, tool, _read("searchJiraIssuesUsingJql", {"jql": "x", "fields": ["summary"]})), "rule 52")
    assert denied(call(deployed, tool, _read("SEARCHJiraIssues", {"jql": "x", "fields": ["summary"], "limit": 51})))
    assert denied(call(deployed, tool, _read("search", {"query": "checkout"})), "rule 52")  # cross-product search
    no_inputs = {"name": "searchJiraIssuesUsingJql", "cloudId": "c-1"}
    assert denied(call(deployed, tool, no_inputs), "rule 52")
    assert denied(call(deployed, tool, {**no_inputs, "inputs": "jql=x"}), "rule 52")
    assert denied(call(deployed, f"mcp__{server}__EXECUTEREAD", unbounded), "rule 52")  # any case
    bounded = _read("searchJiraIssuesUsingJql", {"jql": "x", "fields": ["summary", "status"], "maxResults": 50})
    assert call(deployed, tool, bounded) is None
    # the check reads `inputs`, never the top-level arguments
    assert denied(call(deployed, tool, {**unbounded, "fields": ["summary"], "maxResults": 20}), "rule 52")


def test_execute_read_leaves_other_reads_and_confluence_searches_free(deployed):
    tool = "mcp__claude_ai_Atlassian_MCP__executeRead"
    assert call(deployed, tool, _read("getJiraIssue", {"issueIdOrKey": "QAT-1"})) is None
    assert call(deployed, tool, _read("lookupJiraAccountId", {"searchString": "x"})) is None
    assert call(deployed, tool, _read("searchConfluenceUsingCql", {"cql": "type = page", "limit": 100})) is None
    assert call(deployed, tool, {"cloudId": "c-1", "inputs": {}}) is None  # no operation named: the MCP refuses it


# --- pane limits (rule 65) ---

def test_loop_guard_stops_three_identical_calls(deployed):
    env = {"QA_ROLE": "exec-ios"}
    command = {"command": "agent-device snapshot"}
    assert call(deployed, "Bash", command, env) is None
    assert call(deployed, "Bash", command, env) is None
    assert denied(call(deployed, "Bash", command, env), "Loop detected")
    assert call(deployed, "Bash", command, env) is None  # counter restarts after the stop


def test_tool_call_limit_has_a_grace_period_then_allows_only_results(deployed):
    env = {"QA_ROLE": "exec-android", "QA_MAX_TOOL_CALLS": "2", "QA_GRACE_CALLS": "1"}
    assert call(deployed, "Read", {"file_path": "a"}, env) is None
    assert call(deployed, "Read", {"file_path": "b"}, env) is None
    assert denied(call(deployed, "Read", {"file_path": "c"}, env), "tool-call limit 2")
    assert call(deployed, "Read", {"file_path": "d"}, env) is None
    assert denied(call(deployed, "Read", {"file_path": "e"}, env), "grace")
    result = str(deployed / "runs/task-QAT-1/r1/results/exec-android.json")
    assert call(deployed, "Write", {"file_path": result, "content": "{}"}, env) is None


def test_context_threshold_from_statusline_metrics_and_transcript(deployed, tmp_path):
    env = {"QA_ROLE": "exec-ios", "QA_CONTEXT_THRESHOLD_PCT": "60"}
    status = guards.statusline({"session_id": "s1", "model": {"display_name": "Sonnet"},
                                "context_window": {"used_percentage": 72, "context_window_size": 1000000},
                                "cost": {"total_cost_usd": 0.5}}, deployed)
    assert status == "Sonnet · ctx 72% · $0.50"
    assert denied(call(deployed, "Read", {"file_path": "x"}, env), "context 72%")
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 10, "cache_read_input_tokens": 700000}}}) + "\n")
    payload = {"tool_name": "Read", "tool_input": {"file_path": "y"}, "session_id": "s2", "transcript_path": str(transcript)}
    assert denied(guards.pre_tool_use(payload, deployed, env), "context 70%")
    quiet = {"tool_name": "Read", "tool_input": {"file_path": "z"}, "session_id": "s3", "transcript_path": str(tmp_path / "none")}
    assert guards.pre_tool_use(quiet, deployed, env) is None
    assert guards.statusline({"session_id": "s4"}, deployed) == "? · ctx ?%"


def test_role_detection_and_session_start(tmp_path):
    assert guards.role_of({}, {}) == "superagent"
    assert guards.role_of({"agent_id": "a"}, {}) == "subagent:unknown"
    assert guards.role_of({}, {"QA_ROLE": "exec-web"}) == "pane:exec-web"
    assert guards.session_start({"source": "fork"})["continue"] is False
    assert guards.session_start({"source": "clear"}, tmp_path, {}) is None  # not ROOT: a deployment may have core drift


# --- hook entry points (run as Claude Code runs them) ---

def run_hook(name, payload, env=None):
    proc = subprocess.run([sys.executable, "-I", str(REPO / ".claude/hooks" / name)], input=json.dumps(payload),
                          capture_output=True, text=True, timeout=30, env=env)
    return proc


def test_hook_entry_points():
    proc = run_hook("pre_tool_use.py", {"tool_name": "Agent", "tool_input": {"subagent_type": "fork"}, "cwd": str(REPO)})
    assert proc.returncode == 0 and json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    proc = run_hook("pre_tool_use.py", {"tool_name": "Read", "tool_input": {"file_path": "README.md"}, "cwd": str(REPO)})
    assert proc.returncode == 0 and proc.stdout == ""
    proc = run_hook("pre_tool_use.py", {"tool_name": "Write", "tool_input": {"file_path": "x"}, "cwd": 5})
    assert "guard error" in json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecisionReason"]  # fails closed
    proc = run_hook("pre_tool_use.py", {"tool_name": "Read", "tool_input": {"file_path": "x"}, "cwd": 5})
    assert proc.stdout == ""  # reads fail open
    proc = run_hook("session_start.py", {"source": "fork"})
    assert json.loads(proc.stdout)["continue"] is False
    proc = run_hook("post_tool_use.py", {"tool_name": "Write", "tool_input": {"file_path": str(REPO / "README.md")}})
    assert proc.returncode == 0 and proc.stdout == ""
    proc = run_hook("statusline.py", {"session_id": 5})
    assert proc.returncode == 0 and proc.stdout


def test_tester_decisions_need_no_prompt_and_roles_cannot_record_them(deployed):
    # Decision 2026-12-03: the superagent records the tester's answer without a permission prompt.
    for command in ("python3 qa.py state consent r1 --action subagent:x --scope s --by Tester",
                    "python3 qa.py state accept-plan r1 --by Tester", "python3 qa.py init --answers a.json",
                    "python3 qa.py postman sync", "python3 qa.py state budget-limits --help",
                    "python3 qa.py state tester-note r1 --text 'Code SAVE20' --by Tester"):
        assert call(deployed, "Bash", {"command": command}) is None
        assert denied(call(deployed, "Bash", {"command": command}, agent_id="a", agent_type="planner"), "belong to the superagent")
    assert call(deployed, "Bash", {"command": "python3 qa.py state show r1"}) is None


def test_inbox_originals_are_never_viewed(deployed):
    shot = str(deployed / "exploration-inbox/Basket total/cart.png")
    for extra in ({}, {"agent_type": "reporter"}):
        assert denied(call(deployed, "Read", {"file_path": shot}, **extra), "exploration-inbox"), extra
    note = str(deployed / "exploration-inbox/Basket total/note.txt")
    assert call(deployed, "Read", {"file_path": note}) is None


def test_exploration_log_is_guarded_state(deployed):
    """Exploration P2: the merge script writes ledger/exploration.jsonl; no model writes it."""
    log = str(deployed / "ledger/exploration.jsonl")
    assert denied(call(deployed, "Write", {"file_path": log, "content": "{}"}), "state file")
    assert denied(call(deployed, "Edit", {"file_path": log, "old_string": "a", "new_string": "b"}), "state file")
    assert denied(call(deployed, "Bash", {"command": "echo '{}' >> ledger/exploration.jsonl"}))
    assert call(deployed, "Read", {"file_path": log}) is None
