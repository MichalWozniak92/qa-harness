"""Shared fixtures: an isolated copy of the harness core in a temporary folder."""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

FIXTURES = REPO / "tests" / "fixtures"
GIT_ENV = ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "GIT_PREFIX", "GIT_OBJECT_DIRECTORY",
           "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR")


@pytest.fixture(autouse=True)
def _isolated_git(monkeypatch):
    """Tests run git in temporary repositories; inside a git hook these variables would aim them at the real index."""
    for name in GIT_ENV:
        monkeypatch.delenv(name, raising=False)
CORE_COPY = ["config", ".claude", "migrations", "VERSION", "qa.py", "scripts", "prompts", "templates"]


def copy_core(target: Path) -> Path:
    target.mkdir(parents=True, exist_ok=True)
    for name in CORE_COPY:
        source = REPO / name
        if not source.exists():
            continue
        if source.is_dir():
            shutil.copytree(source, target / name, ignore=shutil.ignore_patterns("__pycache__", "*.local.*", "project.json", "areas.json", "project-context"))
        else:
            shutil.copy2(source, target / name)
    return target


@pytest.fixture
def template(tmp_path) -> Path:
    """A harness root in template mode (no config/project.json)."""
    return copy_core(tmp_path / "qa")


def answers(**overrides) -> dict:
    data = json.loads((FIXTURES / "interview-mobile.json").read_text(encoding="utf-8"))
    data.update(overrides)
    return data


def write_answers(folder: Path, data: dict) -> Path:
    path = folder / "answers.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.fixture
def deployed(template, tmp_path) -> Path:
    """A harness root after qa.py init with the mobile-only interview (no web, no api)."""
    from scripts import init_project

    init_project.apply(write_answers(tmp_path, answers()), template)
    return template


@pytest.fixture
def run_dir(deployed) -> Path:
    from scripts import run_folder

    return run_folder.create_run(deployed, "QAT-123")


def sample_plan_payload(case_id: str = "L-1a2b3c", platforms=("ios", "android")) -> dict:
    return {
        "level": "lite",
        "time_box_minutes": 60,
        "estimate_minutes": 30,
        "estimate_basis": "2 cases x 15 min",
        "risks": [{"id": "RISK-1", "description": "Wrong total", "source": "QAT-123 AC1", "weight": "high"}],
        "cases": [{
            "id": case_id, "title": "Checkout shows the total", "suite": "checkout", "priority": "P0",
            "technique": "equivalence partitioning", "basis": "QAT-123-AC1", "classification": "requirement",
            "platforms": list(platforms), "executor": "agent", "assertion_scope": "ui", "automation": "none",
            "origin": "new", "steps": ["Open the cart", "Tap Checkout"], "expected": "Total is 10.00 EUR",
        }],
        "cut_cases": [],
    }


def write_json(path: Path, data) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path
