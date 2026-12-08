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


@pytest.fixture(autouse=True)
def _no_application_repository(request, monkeypatch):
    """Tests behave the same in the template and in a deployment, where the harness sits inside a real application
    repository: code citations are not looked up there unless a test marks itself `app_repo` (0.5.7: two tests passed in
    the template and failed at a deployment's upgrade, about 45 minutes of reruns)."""
    if request.node.get_closest_marker("app_repo"):
        return
    from scripts import validate_citations
    monkeypatch.setattr(validate_citations, "default_app_repo", lambda root: None)
CORE_COPY = ["config", ".claude", "migrations", "VERSION", "qa.py", "scripts", "prompts", "templates", "package.json",
             "eslint.config.mjs"]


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


def _png() -> bytes:
    """A valid 1x1 PNG, enough for files that are copied but never decoded in the test."""
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00\xff\xff\xff")) + chunk(b"IEND", b""))


PNG = _png()


def inbox(root: Path, title: str, files: dict[str, bytes], note: str | None = None) -> Path:
    """One finding folder in exploration-inbox/ as the tester leaves it (exploration P1)."""
    folder = root / "exploration-inbox" / title
    folder.mkdir(parents=True)
    for name, data in files.items():
        (folder / name).write_bytes(data)
    if note is not None:
        (folder / "note.txt").write_text(note, encoding="utf-8")
    return folder


def no_mask(run_dir: Path, root: Path) -> dict:
    return {"deleted": []}


@pytest.fixture
def explore_run(deployed) -> Path:
    from scripts import run_folder

    return run_folder.create_run(deployed, mode="explore")


@pytest.fixture
def explore_run_with_finding(explore_run, deployed) -> Path:
    from scripts import explore_intake

    inbox(deployed, "Basket total", {"cart.png": PNG}, note="platform: ios")
    explore_intake.import_inbox(explore_run, deployed, mask=no_mask)
    return explore_run


def charter_plan_payload(charters: list[dict] | None = None) -> dict:
    """A plan of an explore run: charters only, no cases (exploration P2)."""
    charters = charters or [{"id": "CH-1", "goal": "Find where the basket total goes wrong", "area": "basket",
                             "time_box_minutes": 30, "executor": "agent",
                             "hypotheses": [{"text": "Removing an item updates the total", "source": "heuristic: CRUD"}]}]
    return {"level": "lite", "time_box_minutes": sum(c["time_box_minutes"] for c in charters), "risks": [],
            "cases": [], "cut_cases": [], "charters": charters}


def propose_plan(run: Path, payload: dict, root: Path) -> dict:
    """Write a Planner proposal and merge it (the plan is then proposed, not accepted)."""
    from scripts import state
    from scripts.common import iso
    write_json(run / "proposals/plan-1.json", {"schema_version": 1, "kind": "plan", "role": "planner", "created_at": iso(),
                                               "payload": payload, "summary": "plan"})
    return state.merge_proposal(run, run / "proposals/plan-1.json", root)


def phone_charter(**fields) -> dict:
    charter = {"id": "CH-1", "goal": "Find where the basket total goes wrong", "area": "basket", "time_box_minutes": 30,
               "executor": "agent", "hypotheses": [{"text": "Removing an item updates the total", "source": "heuristic: CRUD"}]}
    charter.update(fields)
    return charter


@pytest.fixture
def chartered_with(deployed):
    """An explore run on ios with variant B, an accepted charter-only plan and the iPhone reserved (exploration P2)."""
    from exec_fakes import FakeIPhone
    from scripts import devices, explore_intake, run_folder, state

    def make(*charters: dict) -> Path:
        run = run_folder.create_run(deployed, mode="explore", platforms=["ios"])
        explore_intake.scope(run, "B", "Tester", root=deployed)
        propose_plan(run, charter_plan_payload([phone_charter(**fields) for fields in charters or ({},)]), deployed)
        state.accept_plan(run, "Tester", deployed)
        devices.reserve(run, "ios", None, deployed, FakeIPhone())
        return run
    return make


@pytest.fixture
def chartered(chartered_with) -> Path:
    return chartered_with()


@pytest.fixture
def ordered_charter(chartered, deployed) -> Path:
    """`chartered` with CH-1 queued and its order written, and two evidence files of the session on disk."""
    from scripts import exec_queue
    batch = exec_queue.queue_charter(chartered, "CH-1", "ios", deployed)
    exec_queue.write_order(chartered, batch["id"], deployed)
    for rel in phone_evidence(chartered):
        (chartered / rel).parent.mkdir(parents=True, exist_ok=True)
        (chartered / rel).write_bytes(PNG)
    return chartered


def phone_evidence(run: Path) -> list[str]:
    return [f"screenshots/CH-1-{run.name}-ios-basket.png", f"recordings/CH-1-{run.name}-ios-recording.mp4",
            f"screenshots/CH-1-{run.name}-ios-total.png"]


def phone_finding(steps=("Open the basket", "Swipe an item away"), attempts="2 of 2", evidence=None, **fields) -> dict:
    finding = {"title": "Total ignores the removed item", "observed": "The total stays at 30.00 after the swipe",
               "expected_source": "heuristic: CRUD", "severity": "medium", "evidence": list(evidence or [])}
    if steps is not None:
        finding["steps"] = list(steps)
    if attempts is not None:
        finding["attempts"] = attempts
    finding.update(fields)
    return finding


def phone_charter_result(run: Path, findings: list[dict], **session) -> dict:
    """The result of the ios charter batch of `ordered_charter` (batch 1)."""
    shot, video, _ = phone_evidence(run)
    base = {"id": "CH-1", "minutes": 20, "screens": ["Basket"], "entry_points": ["Basket tab"], "accounts": [],
            "data_variants": ["two items"], "heuristics": ["CRUD"],
            "hypotheses": [{"text": "Removing an item updates the total", "result": "confirmed", "evidence": [shot]}],
            "findings": [dict(f, evidence=f["evidence"] or [shot, video]) for f in findings]}
    base.update(session)
    return {"schema_version": 1, "run_id": run.name, "batch": 1, "executor": "exec-ios", "platform": "ios",
            "kind": "charter", "device": {"name": "iPhone", "os_version": "18.2", "build": "1.0.2 (23)"}, "cases": [],
            "returned": [], "carry_over": [], "usage": {}, "charters": [base]}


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


# --- build step 3: execution fixtures --------------------------------------------------------------

EXEC_CASES = [
    ("L-aaaa01", "Settings shows the three toggles", "agent", "full", 1, "P1"),
    ("L-aaaa02", "Turning Order updates off saves it", "agent", "partial", 1, "P0"),
    ("L-aaaa03", "Turning Promotions off saves it", "agent", "none", 2, "P1"),
    ("L-aaaa04", "Screen reader reads each toggle", "tester", "none", 3, "P1"),
]


def set_profile(root: Path, **changes) -> dict:
    path = Path(root) / "config/project.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(data.get(key), dict):
            data[key].update(value)
        else:
            data[key] = value
    path.write_text(json.dumps(data), encoding="utf-8")
    return data


def exec_plan_payload() -> dict:
    cases = []
    for case_id, title, executor, automation, batch, priority in EXEC_CASES:
        case = {"id": case_id, "title": title, "suite": "settings", "priority": priority, "technique": "state transition",
                "basis": "QAT-123-AC1", "classification": "requirement", "platforms": ["ios", "android"], "executor": executor,
                "assertion_scope": "ui", "automation": automation, "origin": "new", "batch": batch, "estimate_minutes": 4,
                "preconditions": "Signed in as qa.member@example.com", "steps": ["Open Account", "Open Settings", "Check the toggles"],
                "expected": "Order updates, Promotions and Reminders are shown"}
        if automation == "partial":
            case.update(automation_ref="automation/maestro/flows/settings/open_settings.yaml", continuation_step=3)
        if automation == "full":
            case["automation_ref"] = "automation/maestro/flows/settings/toggles.yaml"
        cases.append(case)
    return {"level": "lite", "time_box_minutes": 60, "estimate_minutes": 16, "estimate_basis": "4 x 4 min", "risks": [],
            "cases": cases, "cut_cases": []}


FLOWS = {
    "flows/settings/toggles.yaml": "# qa-case: L-aaaa01\n# qa-automation: full\nappId: ${APP_ID}\n---\n- runFlow: ../../subflows/open_settings.yaml\n- assertVisible: Order updates\n",
    "flows/settings/open_settings.yaml": "# qa-case: L-aaaa02\n# qa-automation: partial\n# qa-continuation-step: 3\n"
                                         "# qa-continuation: Settings shows the Notifications section\nappId: ${APP_ID}\n---\n"
                                         "- runFlow: ../../subflows/open_settings.yaml\n",
    "subflows/open_settings.yaml": "appId: ${APP_ID}\n---\n- tapOn: Account\n- tapOn: Settings\n- assertVisible: Notifications\n",
}


def write_flows(root: Path) -> None:
    for rel, text in FLOWS.items():
        path = Path(root) / "automation/maestro" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


@pytest.fixture
def both_run(deployed):
    """exec_run's accepted plan on the iPhone and the Android phone, queue built: shared groups g1 (plan batch 1) and g2
    (batch 2) on both platforms, then one tester batch per platform."""
    from scripts import automation_index, exec_queue, run_folder, state
    from scripts.common import iso

    write_flows(deployed)
    automation_index.build(deployed)
    run = run_folder.create_run(deployed, "QAT-125", platforms=["ios", "android"])
    write_json(run / "proposals/plan-1.json", {"schema_version": 1, "kind": "plan", "role": "planner", "created_at": iso(),
                                               "payload": exec_plan_payload(), "summary": "plan"})
    state.merge_proposal(run, run / "proposals/plan-1.json", deployed)
    state.accept_plan(run, "Tester", deployed)
    exec_queue.build_queue(run, deployed)
    return run


@pytest.fixture
def api_run_dir(exec_run, deployed):
    """exec_run with the api module on and two test accounts (aliases customer A and B, placeholder identifiers)."""
    from api_fakes import API_PROFILE
    data = json.loads((deployed / "config/project.json").read_text())
    set_profile(deployed, api=API_PROFILE, modules=sorted(set(data["modules"]) | {"api"}))
    write_json(deployed / "config/test-accounts.local.json", {"accounts": [
        {"alias": "customer A", "identifier": "a@example.com", "role": "customer"},
        {"alias": "customer B", "identifier": "b@example.com", "role": "customer", "token_match": {"X-Tenant-Channel": "app-ios"}}]})
    return exec_run


@pytest.fixture
def ordered(exec_run, deployed):
    """exec_run with the Android phone reserved, the queue built and the order of android-b1 written."""
    from exec_fakes import FakeDevice
    from scripts import devices, exec_queue
    devices.reserve(exec_run, "android", None, deployed, FakeDevice())
    exec_queue.build_queue(exec_run, deployed)
    exec_queue.write_order(exec_run, "android-b1", deployed)
    return exec_run


@pytest.fixture
def exec_run(deployed):
    """A run with an accepted four-case plan, a Maestro suite and its index (no device reserved yet)."""
    from scripts import automation_index, run_folder, state
    from scripts.common import iso

    write_flows(deployed)
    automation_index.build(deployed)
    run = run_folder.create_run(deployed, "QAT-123", platforms=["android"])
    write_json(run / "proposals/plan-1.json", {"schema_version": 1, "kind": "plan", "role": "planner", "created_at": iso(),
                                               "payload": exec_plan_payload(), "summary": "plan"})
    state.merge_proposal(run, run / "proposals/plan-1.json", deployed)
    state.accept_plan(run, "Tester", deployed)
    return run
