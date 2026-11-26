"""Core contamination test (brief section 15): core files must not carry project facts.

Terms come from config/project.json (project name, Jira key and site, environment hosts, app IDs),
config/areas.json, the project-context glossary and the ignored config/contamination-terms.local.txt
(facts that must never reach the template, such as a client organization name).
"""
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from conftest import REPO
from scripts import core_paths


def project_terms(root: Path) -> set[str]:
    terms = set()
    project = root / "config/project.json"
    if project.is_file():
        data = json.loads(project.read_text(encoding="utf-8"))
        tracker = data.get("tracker", {})
        terms |= {data.get("project_name", ""), tracker.get("project_key", ""), tracker.get("site", "")}
        for section in ("web", "api"):
            for url in (data.get(section, {}).get("base_urls") or {}).values():
                terms.add(urlsplit(url).hostname or "")
            terms |= set(data.get(section, {}).get("allowed_hosts") or [])
        for platform in (data.get("platforms") or {}).values():
            terms |= set((platform.get("app_ids") or {}).values())
    areas = root / "config/areas.json"
    if areas.is_file():
        data = json.loads(areas.read_text(encoding="utf-8"))
        terms |= set(data.get("areas", data) if isinstance(data, dict) else data)
    glossary = root / ".claude/skills/project-context/SKILL.md"
    if glossary.is_file():
        section = glossary.read_text(encoding="utf-8").split("## Glossary", 1)[-1]
        terms |= set(re.findall(r"^\s*[-*]\s+\*\*([^*]+)\*\*", section, re.M))
    local = root / "config/contamination-terms.local.txt"
    if local.is_file():
        terms |= {line.strip() for line in local.read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith("#")}
    return {t for t in terms if len(t.strip()) >= 3}


def core_files(root: Path) -> list[Path]:
    sections = core_paths.load(root)
    listed = subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True).stdout.splitlines()
    return [root / p for p in listed if core_paths.classify(sections, p) == "core" and (root / p).is_file()]


def contamination(files: list[Path], terms: set[str], root: Path) -> list[str]:
    found = []
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for term in terms:
            flags = 0 if term.isupper() else re.I  # Jira keys are uppercase; names match in any case
            if re.search(rf"(?<![\w.-]){re.escape(term)}(?!\w)", text, flags):
                found.append(f"{path.relative_to(root)}: {term}")
    return found


def test_core_files_carry_no_project_terms():
    assert contamination(core_files(REPO), project_terms(REPO), REPO) == []


def test_scanner_finds_project_terms_in_core_files(deployed):
    (deployed / "config/areas.json").write_text(json.dumps({"areas": {"loyalty-wallet": "Wallet suite"}}))
    skill = deployed / ".claude/skills/project-context/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("## Glossary\n- **Cakeometer**: internal term\n")
    (deployed / "config/contamination-terms.local.txt").write_text("# client org\nclientorg-xyz\n")
    terms = project_terms(deployed)
    assert {"Fixture Shop", "QAT", "fixture.atlassian.net", "com.fixture.shop.staging", "loyalty-wallet", "Cakeometer", "clientorg-xyz"} <= terms
    leaked = deployed / "scripts/leaky.py"
    leaked.write_text("# fix for Fixture Shop checkout, see QAT-12 and clientorg-xyz\n")
    found = contamination([leaked, deployed / "scripts/common.py"], terms, deployed)
    assert sorted(f.split(": ")[1] for f in found) == ["Fixture Shop", "QAT", "clientorg-xyz"]
