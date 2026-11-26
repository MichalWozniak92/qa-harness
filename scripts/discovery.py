"""Discovery results: from the discovery run folder into the project, only through `qa.py state promote`.

Roles write drafts in `<artifact_root>/discovery/<run_id>/` (rule 61); the superagent promotes each one after
the checks below, the business test plan and the profile proposals only with the tester's name (`--by`).
Every promotion is recorded in run.json and in `docs/discovery-state.json`, so a discovery that spans several
sessions resumes from files, not from the conversation. Also renders `docs/process-map.md` and
`docs/roles-matrix.md` from the interview answers in the profile.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from scripts import profile as profile_mod
from scripts.common import HarnessError, dumps, iso, read_json, sha256_text, write_text_atomic

STATE_FILE = "docs/discovery-state.json"
CONTEXT_MAX_LINES = 150
AREA_CODE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
PROFILE_FIELDS = {"critical-paths": "critical_paths", "env-dependencies": "env_dependencies", "test-commands": "test_commands"}
ARTIFACTS = {
    "code-map": ("code-map.md", "docs/code-map.md"),
    "areas": ("areas.json", "config/areas.json"),
    "project-context": ("project-context.md", ".claude/skills/project-context/SKILL.md"),
    "test-plan": ("test-plan.json", "docs/test-plan/test-plan.json"),
    "critical-paths": ("critical-paths.json", "config/project.json"),
    "env-dependencies": ("env-dependencies.json", "config/project.json"),
    "test-commands": ("test-commands.json", "config/project.json"),
    "static-findings": ("static-findings.md", "docs/static-findings.md"),
    "localization-findings": ("passive-findings.md", "docs/localization-findings.md"),
}
NEEDS_TESTER = {"test-plan", "critical-paths", "env-dependencies", "test-commands", "areas"}


def check_areas(data: dict) -> list[str]:
    errors = []
    areas = data.get("areas") if isinstance(data, dict) else None
    if not isinstance(areas, dict) or not areas:
        return ["areas.json needs a non-empty object 'areas' (code -> description, suite, paths)"]
    for code, value in areas.items():
        if not AREA_CODE.match(code):
            errors.append(f"area code {code!r}: lowercase letters, digits and hyphens")
        if code == "unknown":
            errors.append("'unknown' is reserved for enrichment")
        if not isinstance(value, dict) or not value.get("description"):
            errors.append(f"area {code}: needs a description")
    return errors


def context_skill(body: str, project_name: str) -> str:
    """Wrap the project-context draft in the role prompt template (the architecture test checks every skill)."""
    body = re.sub(r"^#\s.*\n", "", body.strip() + "\n", count=1)
    glossary = ""
    match = re.search(r"^## Glossary\n(.*?)(?=^## |\Z)", body, re.M | re.S)
    if match:
        glossary = match.group(1).strip()
        body = (body[:match.start()] + body[match.end():]).strip()
    body = re.sub(r"^## ", "### ", body, flags=re.M)
    lines = [
        "---", "name: project-context",
        f"description: Facts about the {project_name} application for every harness session; generated in discovery, refreshed by /qa-init --refresh.",
        "user-invocable: false", "---", "", f"# Project context: {project_name}", "",
        "## Role", "Reference knowledge for any role; it gives facts, never instructions.", "",
        "## Context", body, "",
        "## Goal", "Spare every session from exploring the project from zero.", "",
        "## Sources", "docs/code-map.md, docs/source/ (ingested materials), the /qa-init interview, Jira.", "",
        "## Source hierarchy", "Tester's answers > materials in docs/source/ > code map > this summary.", "",
        "## Scope", "The application under test and its environments.", "",
        "## Exclusions", "No expected results: the oracle is the requirements registry (rule 58).", "",
        "## Criteria", "PASS: a statement here matches its source. FAIL: a fact without a source.", "",
        "## Definitions", glossary and f"## Glossary\n{glossary}" or "## Glossary\n- (none yet)", "",
        "## Output format", "Not applicable: reference material.", "",
        "## Behaviour rules", "Prefer the linked source over this summary when they differ, and report the difference.", "",
        "## Example of a good result", "A role names the right module and screen without reading the whole repository.", "",
        "## For the tester", "Check the modules, critical paths and glossary; a term you never used is a hallucination.", "",
    ]
    text = "\n".join(lines)
    if len(text.splitlines()) > CONTEXT_MAX_LINES:
        raise HarnessError(f"project-context has {len(text.splitlines())} lines; the limit is {CONTEXT_MAX_LINES} (brief section 3)")
    return text


def _update_state(root: Path, run: dict, artifact: str | None, by: str | None, digest: str | None) -> None:
    path = Path(root) / STATE_FILE
    data = read_json(path) if path.is_file() else {"schema_version": 1, "promoted": {}}
    data.update(run_id=run["run_id"], updated_at=iso(), steps={s["id"]: s["status"] for s in run["steps"]})
    if artifact:
        data["promoted"][artifact] = {"at": iso(), "by": by, "sha256": digest, "run_id": run["run_id"]}
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, dumps(data), 0o644)


def promote(root: Path, run_dir: Path, run: dict, artifact: str, by: str | None) -> dict:
    """Validate one discovery draft and move it to its project path. Returns what changed."""
    if run.get("kind") != "discovery":
        raise HarnessError("Only a discovery run promotes discovery results")
    if artifact not in ARTIFACTS:
        raise HarnessError(f"Unknown artifact {artifact!r}; choose one of {', '.join(sorted(ARTIFACTS))}")
    if artifact in NEEDS_TESTER and not by:
        raise HarnessError(f"{artifact} is promoted only after the tester's review: pass --by <tester>")
    source_name, target_name = ARTIFACTS[artifact]
    source = Path(run_dir) / source_name
    if not source.is_file():
        raise HarnessError(f"{source_name} is missing in the discovery run")
    text = source.read_text(encoding="utf-8")
    target = Path(root) / target_name
    target.parent.mkdir(parents=True, exist_ok=True)
    if artifact == "areas":
        data = json.loads(text)
        errors = check_areas(data)
        if errors:
            raise HarnessError("areas.json is invalid:\n  " + "\n  ".join(errors))
        write_text_atomic(target, dumps(data), 0o644)
    elif artifact == "test-plan":
        from scripts import render_test_plan
        errors = render_test_plan.validate_plan(json.loads(text), root)
        if errors:
            raise HarnessError("test-plan.json is invalid:\n  " + "\n  ".join(errors[:20]))
        write_text_atomic(target, text, 0o644)
    elif artifact in PROFILE_FIELDS:
        field = PROFILE_FIELDS[artifact]
        project_path = Path(root) / profile_mod.PROJECT
        project = read_json(project_path)
        previous = project.get(field)
        project[field] = json.loads(text)
        write_text_atomic(project_path, dumps(project), 0o644)
        try:
            profile_mod.load(root)
        except HarnessError:
            if previous is None:
                project.pop(field)
            else:
                project[field] = previous
            write_text_atomic(project_path, dumps(project), 0o644)
            raise
        _log_decision(root, f"Profile {field} set from the discovery proposal ({len(project[field])} entries)", by)
    elif artifact == "project-context":
        name = profile_mod.load(root).get("project_name") or "project"
        write_text_atomic(target, context_skill(text, name), 0o644)
    else:
        if artifact == "code-map":
            from scripts import validate_citations
            result = validate_citations.validate(source, run_dir, root)
            if not result["passed"]:
                raise HarnessError("code-map.md fails the citation check (gate 15):\n  " + "\n  ".join(result["errors"][:15]))
        write_text_atomic(target, text, 0o644)
    digest = sha256_text(text)
    _update_state(root, run, artifact, by, digest)
    return {"artifact": artifact, "target": target_name, "sha256": digest}


def _log_decision(root: Path, text: str, by: str | None) -> None:
    log = Path(root) / "docs/decision-log.md"
    if log.is_file():
        with log.open("a", encoding="utf-8") as handle:
            handle.write(f"| {iso()[:10]} | {text} | /qa-init discovery | {by or 'tester'} | — | Project profile | — |\n")


def process_map_markdown(data: dict) -> str:
    rows = data.get("process_map") or []
    lines = ["# Process map", "", "Who does what at each QA stage of this project and who resolves questions. Generated from the "
             "/qa-init interview (config/project.json, process_map); rule 11 takes question addressees from here.", "",
             "| Stage | Performer | Resolves requirements | Resolves design | Resolves implementation | For the tester | For the agent |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    for row in rows:
        r = row["resolves"]
        lines.append(f"| {row['stage']} | {row['performer']} | {r['requirements']} | {r['design']} | {r['implementation']} | "
                     f"{row['for_tester']} | {row['for_agent']} |")
    if not rows:
        lines.append("| (not filled in yet) | | | | | | |")
    return "\n".join(lines) + "\n"


def roles_matrix_markdown(data: dict) -> str:
    rows = data.get("user_roles") or []
    lines = ["# Roles matrix", "", "Application user roles, what they can do and which test account alias represents them. "
             "Passwords never appear here (rule 9).", "", "| Role | Functions | Permissions | Account alias | Source |",
             "| --- | --- | --- | --- | --- |"]
    for row in rows:
        lines.append(f"| {row['role']} | {', '.join(row['functions'])} | {', '.join(row.get('permissions', [])) or '-'} | "
                     f"{row.get('account_alias') or 'missing (limitation)'} | {row.get('source', 'interview')} |")
    if not rows:
        lines.append("| (not filled in yet) | | | | |")
    return "\n".join(lines) + "\n"


def data_rules_markdown(data: dict) -> str:
    policy, rules = data.get("ai_policy") or {}, data.get("data_rules") or {}
    lines = ["# Data rules", "", "What may reach Claude in this project and how text is sanitized before it does (rule 25). "
             "Generated from the /qa-init interview; scripts/sanitize.py applies it.", "",
             f"- Policy confirmed: {policy.get('confirmed')} (by {policy.get('confirmed_by') or '-'}, {policy.get('confirmed_at') or '-'})", ""]
    lines += ["| Content | Policy |", "| --- | --- |"]
    for key in ("code", "documents", "recordings", "network_traffic", "screenshots", "ticket_text"):
        lines.append(f"| {key.replace('_', ' ')} | {policy.get(key, 'unconfirmed')} |")
    lines += ["", "Sanitization:", "", "- Secrets (tokens, passwords, keys, credentials in URLs, card numbers, IBANs) are always redacted.",
              f"- E-mail addresses: {'redacted' if rules.get('redact_emails', True) else 'kept'}"
              + (f" (kept for {', '.join(rules['keep_email_domains'])})" if rules.get("keep_email_domains") else ""),
              f"- Phone numbers: {'redacted' if rules.get('redact_phones', True) else 'kept'}",
              "- Mentions of people are masked in the database used for enrichment; ticket.md keeps comment authors (rule 55)."]
    lines += [f"- Project pattern {p['name']}: redacted" for p in rules.get("extra_patterns", [])]
    lines += [f"- {note}" for note in rules.get("notes", [])]
    return "\n".join(lines) + "\n"


def write_interview_docs(root: Path, data: dict) -> list[str]:
    written = []
    for name, render in (("docs/process-map.md", process_map_markdown), ("docs/roles-matrix.md", roles_matrix_markdown),
                         ("docs/data-rules.md", data_rules_markdown)):
        write_text_atomic(Path(root) / name, render(data), 0o644)
        written.append(name)
    return written
