"""Architecture tests (brief section 15): deterministic checks of the harness structure, no model."""
import json
import re

import pytest

from conftest import REPO
from scripts import readme_requirements, tool_versions
from scripts.common import read_json
from scripts.jsonschema_lite import check_schema, validate

ROLES = read_json(REPO / "config/roles.json")
SECTIONS = ROLES["prompt_template_sections"]
STATUSES = read_json(REPO / "config/statuses.json")
MODULES = read_json(REPO / "config/modules.json")["modules"]


def frontmatter(text: str) -> dict:
    match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not match:
        return {}
    data = {}
    for line in match.group(1).splitlines():
        if re.match(r"^[A-Za-z][\w-]*:", line):
            key, _, value = line.partition(":")
            data[key.strip()] = value.strip()
    return data


def missing_sections(text: str) -> list[str]:
    headings = {h.strip().lower() for h in re.findall(r"^#{2,3}\s+(.+)$", text, re.M)}
    return [s for s in SECTIONS if s.lower() not in headings]


def definition_errors(text: str, name: str) -> list[str]:
    """Checks for one subagent definition in .claude/agents/."""
    meta, errors = frontmatter(text), []
    allowed = set(ROLES["definition_frontmatter"]["allowed_keys"])
    for key in meta:
        if key in ROLES["definition_frontmatter"]["forbidden_keys"]:
            errors.append(f"forbidden field {key}")
        elif key not in allowed:
            errors.append(f"unknown field {key} (typos fail silently, step 0 A1)")
    for key in ("name", "description", "model", "tools", "permissionMode", "disallowedTools"):
        if key not in meta:
            errors.append(f"missing {key}")
    role = ROLES["roles"].get(name)
    if role and meta.get("model") and meta["model"] != role["model"]:
        errors.append(f"model {meta['model']} differs from the role table ({role['model']})")
    tools = meta.get("tools", "")
    for pattern in ROLES["forbidden_for_roles"]["tool_patterns"]:
        if any(re.match(pattern, t.strip(), re.I) for t in tools.split(",")):
            errors.append(f"tool matching {pattern} is reserved for the superagent")
    if re.search(r"\bAgent\b", tools):
        errors.append("subagents never start subagents (nesting depth 1)")
    disallowed = meta.get("disallowedTools", "")
    errors += [f"disallowedTools lacks {t}" for t in ROLES["forbidden_for_roles"]["disallowed_tools"] if t not in disallowed]
    if "Bash(" in disallowed:
        errors.append("a Bash(...) pattern in disallowedTools removes the whole Bash tool (S12); use settings deny rules")
    errors += [f"missing section {s}" for s in missing_sections(text)]
    return errors


def test_claude_md_is_short_and_starts_with_the_language_rule():
    text = (REPO / "CLAUDE.md").read_text(encoding="utf-8")
    assert len(text.splitlines()) < 200
    first_rule = re.search(r"^1\.\s+(.+)$", text, re.M).group(1)
    assert "Polish" in first_rule and "English" in text.split("2.", 1)[0]
    assert "@docs/project-profile.md" in text and "compact" in text.lower()


def test_skills_have_no_model_field_known_keys_and_all_sections():
    skills = sorted((REPO / ".claude/skills").glob("*/SKILL.md"))
    assert skills
    allowed = set(ROLES["skill_frontmatter"]["allowed_keys"])
    for path in skills:
        meta = frontmatter(path.read_text(encoding="utf-8"))
        assert "model" not in meta, f"{path} sets model (rule: model fixed per session)"
        assert set(meta) <= allowed, f"{path} unknown keys {set(meta) - allowed}"
        assert meta.get("name") == path.parent.name and meta.get("description")
        assert missing_sections(path.read_text(encoding="utf-8")) == [], path
    assert frontmatter((REPO / ".claude/skills/qa-init/SKILL.md").read_text())["disable-model-invocation"] == "true"


def test_definition_checker_catches_violations():
    good = ("---\nname: planner\ndescription: x\nmodel: opus\ntools: Read, Grep, Glob, Write\npermissionMode: dontAsk\n"
            f"disallowedTools: {', '.join(ROLES['forbidden_for_roles']['disallowed_tools'])}\n---\n"
            + "".join(f"## {s}\n\ntext\n\n" for s in SECTIONS))
    assert definition_errors(good, "planner") == []
    bad = good.replace("model: opus", "model: haiku\nmemory: project\nmodle: x").replace(
        "tools: Read", "tools: mcp__claude_ai_Atlassian_MCP__addCommentToJiraIssue, Agent, Read").replace("## Goal", "## Aim")
    errors = definition_errors(bad, "planner")
    assert any("forbidden field memory" in e for e in errors) and any("unknown field modle" in e for e in errors)
    assert any("differs from the role table" in e for e in errors) and any("reserved for the superagent" in e for e in errors)
    assert any("nesting" in e for e in errors) and "missing section Goal" in errors
    assert "missing permissionMode" in definition_errors(good.replace("permissionMode: dontAsk\n", ""), "planner")
    execute = good.replace("tools: Read", "tools: mcp__claude_ai_Atlassian_MCP__executeWrite, Read")
    assert any("reserved for the superagent" in e for e in definition_errors(execute, "planner"))  # rule 6, 0.7.5
    pattern = good.replace("disallowedTools: Agent", "disallowedTools: Agent, Bash(security:*)")
    assert any("removes the whole Bash tool" in e for e in definition_errors(pattern, "planner"))


def test_agent_definitions_match_the_role_table_and_registry():
    registry = REPO / "docs/agents-registry.md"
    registered = set(re.findall(r"^\|\s*`?([a-z0-9-]+)`?\s*\|", registry.read_text(), re.M)) if registry.is_file() else set()
    for path in sorted((REPO / ".claude/agents").glob("*.md")) if (REPO / ".claude/agents").is_dir() else []:
        name = path.stem
        role = ROLES["roles"].get(name)
        # Pane roles have a definition too: herdr starts them with `claude --agent <role>` (build step 3); the guard
        # refuses them as background subagents because their kind is not "subagent".
        assert (role and role["kind"] in {"subagent", "pane"}) or (name.startswith("project-") and name in registered), name
        assert definition_errors(path.read_text(encoding="utf-8"), name) == [], name
        if role and role["kind"] == "pane":
            from scripts import guards
            assert guards.check_agent({"subagent_type": name}, REPO) is not None, name


def test_role_table_is_consistent():
    models = {"opus", "sonnet", "haiku", None}
    kinds = {"main", "subagent", "pane", "script-pane", "print", "procedure"}
    for name, role in ROLES["roles"].items():
        assert role["kind"] in kinds and role["model"] in models and 1 <= role["build_step"] <= 9, name
        assert role.get("retest_model") in (None, "haiku"), name
    assert [n for n, r in ROLES["roles"].items() if r.get("publishes")] == ["superagent"]
    assert ROLES["roles"]["superagent"]["model"] == "opus"
    panes = {p for m in MODULES.values() for p in m["panes"]}
    assert panes <= set(ROLES["roles"])


def test_settings_disable_auto_memory_forks_and_keep_roles_away_from_secrets():
    project = read_json(REPO / ".claude/settings.json")
    pane = read_json(REPO / "config/claude/pane-settings.json")
    for settings in (project, pane):
        assert settings["autoMemoryEnabled"] is False
        assert settings["sandbox"]["enabled"] is True and settings["sandbox"]["allowUnsandboxedCommands"] is False
    assert project["env"]["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1" and project["env"]["CLAUDE_CODE_FORK_SUBAGENT"] == "0"
    assert project["env"]["CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH"] == "1"
    # Decision 2026-12-01: Claude Code never updates itself in a harness session; the tester updates it between tasks,
    # then the pin and the step 0 review follow (config/tool-versions.json, self_updating).
    assert project["env"]["DISABLE_AUTOUPDATER"] == "1"
    # Decision 2026-11-29: prompt suggestions stay on (the tester finds them useful); no env variable overrides the
    # setting, since CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION takes precedence over promptSuggestionEnabled.
    assert project["promptSuggestionEnabled"] is True and "CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION" not in project["env"]
    assert project["permissions"]["defaultMode"] == "auto"  # decision 2026-11-26, build step 1
    # Decision 2026-12-03: harness commands never stop for a permission click, tester decisions included (the
    # superagent asks first and the guard keeps them away from roles and panes); git push still asks.
    assert "Bash(python3 qa.py:*)" in project["permissions"]["allow"]
    assert not [r for r in project["permissions"]["ask"] if "qa.py" in r] and "Bash(git push:*)" in project["permissions"]["ask"]
    deny = project["permissions"]["deny"]
    for rule in ("Agent(fork)", "Bash(security find-generic-password:*)", "Read(./.local/**)", "Read(**/source/raw/**)",
                 "Read(./.env.local)", "Edit(./.claude/hooks/**)", "Edit(./scripts/secrets_exec.py)"):
        assert rule in deny, rule
    assert "./.local" in project["sandbox"]["filesystem"]["denyRead"]
    # Entries use Bash rule syntax: without a wildcard only the bare command matches (step 2, S4b), so every entry
    # ends with " *" to cover the subcommands and arguments.
    assert set(project["sandbox"]["excludedCommands"]) == {"python3 qa.py *", "python3 scripts/secrets_exec.py *", "agent-device *"}
    # Claude Code 2.1.332 warns that Write(...) rules never match (Edit rules cover every file-writing tool, step 3).
    assert not [r for r in project["permissions"]["deny"] + project["permissions"]["allow"] if r.startswith("Write(")]
    for wrapper in ("./scripts/secrets_exec.py", "./scripts/keychain.py", "./.claude/hooks"):
        assert wrapper in project["sandbox"]["filesystem"]["denyWrite"]
    # A sandbox object passed with --settings replaces the project's (build step 3 rehearsal): the pane file repeats it.
    assert pane["sandbox"] == project["sandbox"]
    for tool in ROLES["forbidden_for_roles"]["disallowed_tools"]:
        assert tool.replace("Bash(security:*)", "Bash(security:*)") in pane["permissions"]["deny"] or tool == "Agent"
    assert "Agent" in pane["permissions"]["deny"]
    hooks = project["hooks"]
    assert hooks["PreToolUse"][0]["matcher"] == "*" and "python3 -I" in hooks["PreToolUse"][0]["hooks"][0]["command"]
    assert {"PreToolUse", "PostToolUse", "SessionStart"} <= set(hooks)


def test_only_keychain_py_reads_the_keychain():
    needle = re.compile("[\"']find-generic" + "-password[\"']")
    readers = sorted(p.relative_to(REPO).as_posix() for p in REPO.glob("scripts/**/*.py") if needle.search(p.read_text()))
    assert readers == ["scripts/keychain.py"]
    text = (REPO / "scripts/keychain.py").read_text()
    assert text.count("assert_namespace(data, service)") == 3  # every entry point checks the namespace


def test_gates_have_scripts_and_tests_when_automatic_and_reached():
    gates = read_json(REPO / "config/gates.json")
    assert validate(gates, read_json(REPO / "config/gates.schema.json")) == []
    assert [g["number"] for g in gates["gates"]] == list(range(1, 32))
    reached = gates["implemented_through_step"]
    for gate in gates["gates"]:
        assert set(gate["modules"]) <= set(MODULES), gate["number"]
        if gate["automation"] != "no" and gate["build_step"] <= reached:
            assert (REPO / gate["script"]).is_file() and (REPO / gate["test"]).is_file(), gate["number"]
    assert {g["number"] for g in gates["gates"] if g["build_step"] <= reached} == set(range(1, 32)) - {6}  # 6: step 8


def test_every_rule_names_its_enforcement_and_has_an_owner():
    text = (REPO / "config/qa-workflow-rules.md").read_text(encoding="utf-8")
    rows = [line for line in text.splitlines() if re.match(r"^\| \d+ \|", line)]
    assert [int(r.split("|")[1]) for r in rows] == list(range(1, 67))
    for row in rows:
        cells = [c.strip() for c in row.strip().strip("|").split(" | ")]
        assert len(cells) == 5 and all(cells), row
    for field in ("Source:", "Owner:", "Since:", "Review by:"):
        assert field in text


def test_schemas_use_the_supported_subset_and_one_status_dictionary():
    statuses = sorted(STATUSES["statuses"])
    for path in sorted((REPO / "config").glob("*.schema.json")):
        schema = read_json(path)
        check_schema(schema)
        text = json.dumps(schema)
        for found in re.findall(r'"enum": \[("(?:PASS|FAIL|BLOCKED|INCONCLUSIVE|NOT_RUN|NOT_APPLICABLE)"[^\]]*)\]', text):
            assert set(json.loads(f"[{found}]")) <= set(statuses), path.name
        if "status" in schema.get("$defs", {}):
            assert sorted(schema["$defs"]["status"]["enum"]) == statuses, path.name
        for found in re.findall(r'"executed_by": \{"enum": \[([^\]]*)\]\}', text):
            assert json.loads(f"[{found}]") == STATUSES["executed_by"], path.name
    exec_schema = read_json(REPO / "config/exec-result.schema.json")
    subtypes = json.dumps(exec_schema)
    for name in ("INCONCLUSIVE", "NOT_RUN"):
        for subtype in STATUSES["statuses"][name]["subtypes"]:
            assert subtype in subtypes
    assert sorted(read_json(REPO / "config/project.schema.json")["$defs"]["module"]["enum"]) == sorted(MODULES)


def test_readme_doctor_and_tool_versions_list_the_same_tools():
    data = tool_versions.load(REPO)
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    table = readme.split(readme_requirements.START, 1)[1].split(readme_requirements.END, 1)[0]
    listed = [row.split("|")[1].strip() for row in table.strip().splitlines()[2:]]
    assert listed == list(data["tools"])
    checked = [r["tool"] for r in tool_versions.compare_installed(data, list(MODULES), REPO, lambda c, r, pattern=None: None)]
    assert checked == list(data["tools"])
    assert readme_requirements.main(["--check"], root=REPO) == 0
    for name, tool in data["tools"].items():
        assert set(tool["required_by"]) <= set(MODULES), name


@pytest.mark.parametrize("section", ["What it is", "Architecture", "Requirements", "Installation"])
def test_readme_has_the_step_1_sections(section):
    assert re.search(rf"^## {section}$", (REPO / "README.md").read_text(), re.M)
    assert "```mermaid" in (REPO / "README.md").read_text()
