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


def template_ref(root: Path) -> str | None:
    """In a deployment: the incoming template commit while qa.py upgrade runs the tests on its uncommitted merge, else the
    template commit of the last qa.py upgrade (second parent of its merge), else the template remote."""
    git = lambda *a: subprocess.run(["git", *a], cwd=root, capture_output=True, text=True).stdout.strip()
    incoming = git("rev-parse", "--verify", "-q", "MERGE_HEAD")
    if incoming:
        return incoming
    parents = git("log", "--merges", "--grep=upgrade harness core", "-1", "--format=%P").split()
    if len(parents) == 2:
        return parents[1]
    return git("rev-parse", "--verify", "-q", "template/main") or None


def core_files(root: Path) -> list[Path]:
    """Core files to scan. In the template: all of them. In a deployment: only core files that differ from the template
    version they came from, because an unchanged file is the template's own and is checked in the template repository;
    project edits of core files (skill fixes made in a project) are where project terms leak."""
    sections = core_paths.load(root)
    listed = subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True).stdout.splitlines()
    files = [root / p for p in listed if core_paths.classify(sections, p) == "core" and (root / p).is_file()]
    ref = template_ref(root) if (root / "config/project.json").is_file() else None
    if ref is None:
        return files
    changed = []
    for path in files:
        rel = path.relative_to(root).as_posix()
        original = subprocess.run(["git", "show", f"{ref}:{rel}"], cwd=root, capture_output=True)
        if original.returncode != 0 or original.stdout != path.read_bytes():
            changed.append(path)
    return changed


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
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text("## Glossary\n- **Cakeometer**: internal term\n")
    (deployed / "config/contamination-terms.local.txt").write_text("# client org\nclientorg-xyz\n")
    terms = project_terms(deployed)
    assert {"Fixture Shop", "QAT", "fixture.atlassian.net", "com.fixture.shop.staging", "loyalty-wallet", "Cakeometer", "clientorg-xyz"} <= terms
    leaked = deployed / "scripts/leaky.py"
    leaked.write_text("# fix for Fixture Shop checkout, see QAT-12 and clientorg-xyz\n")
    found = contamination([leaked, deployed / "scripts/common.py"], terms, deployed)
    assert sorted(f.split(": ")[1] for f in found) == ["Fixture Shop", "QAT", "clientorg-xyz"]


def test_deployment_scans_only_core_files_changed_from_the_template(tmp_path):
    from conftest import copy_core, answers, write_answers
    from scripts import init_project
    git = ["git", "-c", "user.email=qa@example.invalid", "-c", "user.name=qa", "-c", "commit.gpgsign=false"]
    template = copy_core(tmp_path / "template")
    subprocess.run([*git, "init", "-q", "-b", "main", str(template)], check=True)
    subprocess.run([*git, "-C", str(template), "add", "-A"], check=True)
    subprocess.run([*git, "-C", str(template), "commit", "-qm", "template"], check=True)
    deployment = tmp_path / "app" / "qa"
    subprocess.run([*git, "clone", "-q", "-o", "template", str(template), str(deployment)], check=True)
    init_project.apply(write_answers(tmp_path, answers()), deployment)
    (deployment / "scripts/common.py").write_text((deployment / "scripts/common.py").read_text() + "# Fixture Shop tweak\n")
    subprocess.run([*git, "-C", str(deployment), "add", "-A"], check=True)
    subprocess.run([*git, "-C", str(deployment), "commit", "-qm", "project"], check=True)
    assert template_ref(deployment)
    scanned = [p.relative_to(deployment).as_posix() for p in core_files(deployment)]
    assert scanned == ["scripts/common.py"]
    assert contamination(core_files(deployment), project_terms(deployment), deployment) == ["scripts/common.py: Fixture Shop"]
    # During qa.py upgrade the merge is not committed yet: template changes since the last upgrade are the template's own
    # (step 2: README lines with generic area words failed the upgrade), so the reference is the incoming commit.
    def template_update(number: int, commit_merge: bool):
        sanitize = template / "scripts/sanitize.py"
        sanitize.write_text(sanitize.read_text() + f"# Template line {number}.\n")
        subprocess.run([*git, "-C", str(template), "commit", "-qam", f"template update {number}"], check=True)
        subprocess.run([*git, "-C", str(deployment), "fetch", "-q", "template"], check=True)
        merge = ["-m", "chore: upgrade harness core 0.1.0 -> 0.1.1"] if commit_merge else ["--no-commit"]
        subprocess.run([*git, "-C", str(deployment), "merge", "-q", "--no-ff", *merge, "template/main"], check=True)

    template_update(1, commit_merge=True)   # an earlier qa.py upgrade
    template_update(2, commit_merge=False)  # the upgrade in progress
    assert template_ref(deployment) == subprocess.run(["git", "-C", str(deployment), "rev-parse", "MERGE_HEAD"],
                                                      capture_output=True, text=True).stdout.strip()
    assert [p.relative_to(deployment).as_posix() for p in core_files(deployment)] == ["scripts/common.py"]
