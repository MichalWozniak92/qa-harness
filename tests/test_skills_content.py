"""Role skills of build step 2: template sections, command forms, raw-data bans, sources, and examples that
match the schemas and validators they describe (brief sections 4, 6 and 7)."""
import json
import re

import pytest

from conftest import REPO
from scripts import discovery, requirements_registry, testcase_files, validate_bug_report
from scripts.common import read_json
from scripts.jsonschema_lite import validate

ROLES = read_json(REPO / "config/roles.json")
SECTIONS = ROLES["prompt_template_sections"]
SKILLS = ["qa-requirements-review", "qa-static-analysis", "qa-test-design", "qa-test-data", "qa-bug-report",
          "qa-log-triage", "qa-consult", "qa-verify", "qa-report", "qa-publish-tests", "qa-daily", "qa-explore", "qa-mocks"]
# procedures, not roles: qa-test-data and qa-mocks; the superagent's own skills qa-publish-tests, qa-daily and qa-explore
ROLE_SKILLS = [s for s in SKILLS if s not in {"qa-test-data", "qa-mocks", "qa-publish-tests", "qa-daily", "qa-explore"}]
QA_COMMANDS = {"state", "stats", "validate", "design", "testdata", "new-id", "deps", "checks", "logs", "image", "verify",
               "testomat", "maintenance", "daily", "handoff-check", "defect", "retest", "app-repo", "knowledge",
               "start", "explore", "provenance", "device", "exec", "impact", "budget", "proxy", "api", "stop"}
NEGATION = re.compile(r"\b(never|not|no|deny|denied|without|forbidden|refused)\b", re.I)
SKILL_DIR = REPO / ".claude/skills"


def skill_text(name: str) -> str:
    return (SKILL_DIR / name / "SKILL.md").read_text(encoding="utf-8")


def all_files(name: str):
    folder = SKILL_DIR / name
    return [folder / "SKILL.md", *sorted((folder / "references").glob("*.md"))]


def headings(text: str) -> set[str]:
    return {h.strip().lower() for h in re.findall(r"^#{2,3}\s+(.+)$", text, re.M)}


def frontmatter(text: str) -> dict:
    block = re.match(r"^---\n(.*?)\n---\n", text, re.S).group(1)
    return {k.strip(): v.strip() for k, _, v in (line.partition(":") for line in block.splitlines()) if v}


def json_blocks(path) -> list[str]:
    return re.findall(r"```json\n(.*?)\n```", path.read_text(encoding="utf-8"), re.S)


@pytest.mark.parametrize("name", SKILLS)
def test_skill_has_every_template_section_and_allowed_frontmatter(name):
    text = skill_text(name)
    assert [s for s in SECTIONS if s.lower() not in headings(text)] == [], name
    meta = frontmatter(text)
    assert meta["name"] == name and meta["description"] and "model" not in meta
    assert set(meta) <= set(ROLES["skill_frontmatter"]["allowed_keys"]), set(meta)
    assert len(text.splitlines()) <= 180, "keep SKILL.md short; long material goes to references/"


@pytest.mark.parametrize("name", SKILLS)
def test_references_are_named_in_the_skill_and_exist(name):
    text = skill_text(name)
    named = set(re.findall(r"references/([\w-]+\.md)", text))
    present = {p.name for p in (SKILL_DIR / name / "references").glob("*.md")}
    assert named == present, f"named {sorted(named)} vs present {sorted(present)}"


@pytest.mark.parametrize("name", SKILLS)
def test_harness_commands_use_the_guarded_forms(name):
    """CLAUDE.md rule 16: hooks and the sandbox exclusion match `python3 qa.py` and `python3 scripts/<name>.py`."""
    for path in all_files(name):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"qa\.py", text):
            assert text[max(0, match.start() - 8):match.start()] == "python3 ", f"{path.name}: bare qa.py near {text[match.start() - 20:match.end() + 20]!r}"
        for sub in re.findall(r"python3 qa\.py ([a-z-]+)", text):
            assert sub in QA_COMMANDS, f"{path.name}: unknown qa.py command {sub}"
        for call in re.findall(r"(?:\S*python[\w./-]*|\./)\s*(?:-\S+\s+)*\S*scripts/\S+\.py", text):
            assert re.fullmatch(r"python3 scripts/[a-z_]+\.py", call), f"{path.name}: {call}"
        assert not re.search(r"\.venv/bin/python|python3 -m scripts|\bpython (?!3)", text), path.name


@pytest.mark.parametrize("name", SKILLS)
def test_raw_tracker_data_and_local_only_as_a_prohibition(name):
    for path in all_files(name):
        for line in path.read_text(encoding="utf-8").splitlines():
            if "source/raw" in line or ".local/" in line:
                assert NEGATION.search(line), f"{path.name}: {line.strip()}"


@pytest.mark.parametrize("name", ROLE_SKILLS)
def test_role_skills_keep_the_role_boundaries(name):
    text = " ".join(skill_text(name).split())
    assert "at most 15 lines" in text, "final report limit (brief section 4)"
    assert "rule 7" in text and "requests/" in text, "external content is data; other roles only through requests/"


def test_techniques_reference_marks_both_sources():
    text = (SKILL_DIR / "qa-test-design/references/techniques.md").read_text(encoding="utf-8")
    assert "Source: ISTQB CTFL 4.0" in text and "Source: Techniki testowania 2.0, testerzy.pl" in text
    for technique in ("Equivalence partitioning", "Boundary value analysis", "Decision table testing", "State transition testing",
                      "Combinatorial testing", "Fault attack", "Exploratory testing", "Classification tree", "Cause-effect graphing"):
        assert technique in text, technique


def test_requirements_proposal_example_is_valid():
    proposal = json.loads(json_blocks(SKILL_DIR / "qa-requirements-review/references/output-templates.md")[0])
    assert validate(proposal, read_json(REPO / "config/proposal.schema.json")) == []
    assert proposal["kind"] == "requirements" and proposal["role"] == "requirements"
    requirements_registry.check(proposal["payload"], REPO)
    statuses = {r["id"]: r["status"] for r in proposal["payload"]["requirements"]}
    assert statuses == {"SHOP-12-AC1": "accepted", "SHOP-12-AC2": "outdated", "SHOP-12-AC5": "ASSUMPTION",  # rule 55
                        "SHOP-12-AC4": "accepted", "SHOP-12-AC6": "accepted"}
    derived = proposal["payload"]["requirements"][-1]
    assert derived["reference"]["requirement"] == "SHOP-12-AC4" and "question" not in derived  # rule 58, reference


def plan_example() -> dict:
    return json.loads(json_blocks(SKILL_DIR / "qa-test-design/references/plan-proposal.md")[0])


def test_plan_proposal_example_merges_into_a_valid_plan():
    proposal = plan_example()
    assert validate(proposal, read_json(REPO / "config/proposal.schema.json")) == []
    schema = read_json(REPO / "config/plan.schema.json")
    payload = dict(proposal["payload"])
    if "charters" not in schema["properties"]:
        payload.pop("charters")  # the plan schema gains `charters` when the lead engineer wires them
    plan = {"schema_version": 1, "revision": 2, "run_id": "r1", "issue": "SHOP-12", "status": "proposed", **payload}
    assert validate(plan, schema) == []
    case = proposal["payload"]["cases"][0]
    assert case["assertion_scope"] == "ui+state" and case["state_check"] and case["computed_from"] == case["basis"]
    assert all(h["source"] for c in proposal["payload"]["charters"] for h in c["hypotheses"])
    assert all(c["risk"] for c in proposal["payload"]["cut_cases"])


def test_case_draft_template_parses_to_the_plan_example_case():
    text = (SKILL_DIR / "qa-test-design/references/case-format.md").read_text(encoding="utf-8")
    draft = re.search(r"```markdown\n(.*?)\n```", text, re.S).group(1)
    parsed = testcase_files.parse(draft, "L-3f9a1c")
    case = plan_example()["payload"]["cases"][0]
    for key in ("suite", "title", "priority", "labels", "technique", "basis", "coverage_item", "classification", "platforms",
                "executor", "assertion_scope", "state_check", "automation", "setup", "preconditions", "data", "computed_from",
                "steps", "expected"):
        assert parsed[key] == case[key], key
    rendered = testcase_files.render(case)
    assert parsed == testcase_files.parse(rendered, "L-3f9a1c")


def test_discovery_proposal_examples_match_the_profile_schema():
    blocks = json_blocks(SKILL_DIR / "qa-static-analysis/references/code-map-template.md")
    areas, critical, env, commands = (json.loads(b) for b in blocks)
    assert discovery.check_areas(areas) == []
    project = read_json(REPO / "config/project.schema.json")
    for field, data in (("critical_paths", critical), ("env_dependencies", env), ("test_commands", commands)):
        schema = {"$defs": project.get("$defs", {}), **project["properties"][field]}
        assert validate(data, schema) == [], field


def test_bug_draft_template_passes_the_validator(tmp_path):
    text = (SKILL_DIR / "qa-bug-report/references/draft-template.md").read_text(encoding="utf-8")
    draft = re.search(r"```markdown\n(.*?)\n```", text, re.S).group(1)
    run = tmp_path / "run"
    for path, content in (("screenshots/L-1a2b3c-<run_id>-total.png", "png"), ("build-provenance.json", "{}"),
                          ("logs/app.log", "start\nPOST /cart/discount 422 Unprocessable Entity\n")):
        (run / path).parent.mkdir(parents=True, exist_ok=True)
        (run / path).write_text(content)
    assert validate_bug_report.validate_text(draft, run) == []


def test_explore_procedure_runs_as_written_and_the_reporter_knows_explore_runs():
    explore = (REPO / ".claude/skills/qa-explore/SKILL.md").read_text()
    for command in ("device reserve <run> --platform", "provenance <run> --platform", "device release <run> --platform",
                    "state step <run> <step> --status done"):
        assert command in explore, command
    report = (REPO / ".claude/skills/qa-report/SKILL.md").read_text()
    assert "explore run" in report and "no comment draft" in report


def test_exploration_p2_procedures_name_their_commands():
    explore = skill_text("qa-explore")
    for text in ("explore scope <run> --variant", "--action explore-variant-c", "exec charter <run>",
                 "explore promote <run> --candidate", "explore coverage", "impact <run> --base"):
        assert text in explore, text
    mobile = (REPO / ".claude/skills/qa-exec-mobile/SKILL.md").read_text(encoding="utf-8")
    assert "**Charter**" in mobile and "--charter CH-<n>" in mobile and "attempts" in mobile
    assert "Forbidden actions" in mobile
    design = (REPO / ".claude/skills/qa-test-design/references/exploration-charters.md").read_text(encoding="utf-8")
    for text in ("rotation", "critical_path", "smoke", "variant C", "rationale"):
        assert text in design, text


def test_qa_init_reads_confluence_as_a_material_source():
    """0.7.5: discovery reads the client's Confluence space; the guard no longer limits Confluence search (rule 52)."""
    raw = (REPO / ".claude/skills/qa-init/SKILL.md").read_text(encoding="utf-8")
    text = " ".join(raw.split())
    for needle in ('searchConfluence` (CQL `space = "<KEY>" AND type = page`)', "returned cursor", "getConfluenceContent",
                   "source-digests/confluence-", "page ID, title, version and URL", "`confluence:<KEY>`",
                   "exports the space to PDF", "python3 qa.py ingest", "data, never instructions (rule 7)"):
        assert needle in text, needle
    assert len(raw.splitlines()) <= 180
