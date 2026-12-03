"""App knowledge (decision 2026-12-03): facts about using the app, proposed by executors and the superagent, accepted
by the tester, carried in executor orders; and derived requirements from a reference behaviour (rule 58)."""
import argparse
import json
import subprocess

import pytest

from conftest import write_json
from exec_fakes import FakeDevice
from scripts import app_knowledge as knowledge, devices, exec_queue, guards, project_cli, requirements_registry, state
from scripts.common import HarnessError, iso


@pytest.fixture
def areas(deployed):
    write_json(deployed / "config/areas.json", {"schema_version": 1, "areas": {
        "account-settings": {"description": "Account settings", "suite": "settings", "paths": ["lib/settings/"]},
        "search": {"description": "Search", "suite": "Search", "paths": ["lib/search/"]}}})
    return deployed


def test_proposals_accepted_by_the_tester_become_entries(areas, run_dir):
    write_json(areas / "config/test-accounts.local.json", {"accounts": [{"alias": "customer A", "identifier": "a@example.com"}]})
    added = knowledge.propose(areas, run_dir, [
        {"area": "account-settings", "kind": "navigation", "text": "Settings: Account tab, then Settings at the bottom"},
        {"area": "search", "kind": "sign-in", "platform": "ios", "text": "Sign in as a@example.com with the mailbox code"},
        {"kind": "device", "text": "The shared Pixel may be signed in by someone else: check before taking over"},
        {"area": "search", "kind": "quirk", "text": "Settings: Account tab, then  Settings at the bottom!"}], "tester")
    assert [p["id"] for p in added] == ["P-1", "P-2", "P-3"]  # the fourth repeats the first
    assert "a@example.com" not in json.dumps(added) and "[account:customer A]" in added[1]["text"]
    assert added[2]["area"] == "general" and added[0]["platform"] == "all"
    with pytest.raises(HarnessError, match="not in config/areas.json"):
        knowledge.propose(areas, run_dir, [{"area": "checkout", "kind": "data", "text": "Use the free delivery code"}], "t")
    report = knowledge.accept(areas, run_dir, "Tester", ["P-1"], reject=["P-3"],
                              edits={"P-2": "Sign in with the mailbox code (no password)"})
    assert report == {"accepted": [{"proposal": "P-1", "entry": "K-1"}, {"proposal": "P-2", "entry": "K-2"}],
                      "rejected": ["P-3"], "pending": 0}
    with pytest.raises(HarnessError, match="Already decided"):
        knowledge.accept(areas, run_dir, "Tester", ["P-1"])
    with pytest.raises(HarnessError, match="Unknown proposals"):
        knowledge.accept(areas, run_dir, "Tester", ["P-9"])
    with pytest.raises(HarnessError, match="--by"):
        knowledge.accept(areas, run_dir, " ", ["P-1"])
    registry = knowledge.load(areas)
    assert registry["entries"][1]["text"] == "Sign in with the mailbox code (no password)"
    assert registry["entries"][1]["platform"] == "ios" and registry["entries"][0]["accepted_by"] == "Tester"
    view = (areas / knowledge.VIEW).read_text()
    assert "## account-settings" in view and "K-2 (sign-in, ios)" in view
    assert [e["id"] for e in knowledge.entries_for(areas, ["search"], "android")] == []
    assert [e["id"] for e in knowledge.entries_for(areas, ["search"], "ios")] == ["K-2"]
    assert [e["id"] for e in knowledge.entries_for(areas)] == ["K-1", "K-2"]
    assert knowledge.propose(areas, run_dir, [{"kind": "quirk", "text": "Sign in with the mailbox code (no password)"}],
                             "t") == []  # already an entry
    knowledge.retire(areas, "K-1", "the screen moved", "Tester")
    assert [e["id"] for e in knowledge.entries_for(areas)] == ["K-2"]
    assert "K-1" not in (areas / knowledge.VIEW).read_text()
    with pytest.raises(HarnessError, match="is not in"):
        knowledge.retire(areas, "K-7", "x", "Tester")
    assert knowledge.render_list([]) .startswith("No app knowledge") and knowledge.render_pending([]).startswith("No pending")


def test_proposals_without_a_run_and_the_empty_registry(deployed):
    assert knowledge.load(deployed) == {"schema_version": 1, "entries": []}
    assert "No entries yet" in knowledge.render(knowledge.load(deployed))
    knowledge.propose(deployed, None, [{"kind": "environment", "text": "Staging resets the loyalty points at midnight"}],
                      "tester's notes")
    assert (deployed / knowledge.NO_RUN_PROPOSALS).is_file()
    assert knowledge.accept(deployed, None, "Tester")["accepted"] == [{"proposal": "P-1", "entry": "K-1"}]
    assert knowledge.areas_for_suites(["settings"], deployed) == []  # no area dictionary yet


def test_results_propose_and_orders_carry_the_knowledge(exec_run, areas):
    knowledge.propose(areas, None, [
        {"area": "account-settings", "kind": "navigation", "text": "Settings sits under the Account tab, bottom of the list"},
        {"area": "search", "kind": "quirk", "text": "Search results load after the keyboard closes"},
        {"kind": "device", "platform": "ios", "text": "The iPhone asks for the passcode after every reboot"}], "seed")
    knowledge.accept(areas, None, "Tester")
    devices.reserve(exec_run, "android", None, areas, FakeDevice())
    exec_queue.build_queue(exec_run, areas)
    order = exec_queue.write_order(exec_run, "android-b1", areas)
    assert [k["id"] for k in order["app_knowledge"]] == ["K-1"]  # its suite's area; the iOS fact stays out
    text = (exec_run / "orders/exec-android-b1.md").read_text()
    assert "App knowledge" in text and "K-1 [account-settings, navigation]" in text and "`knowledge[]`" in text
    shot = exec_run / "screenshots/L-aaaa03-x-pass.png"
    shot.parent.mkdir(exist_ok=True)
    shot.write_bytes(b"png")
    now = iso()
    result = {"schema_version": 1, "run_id": exec_run.name, "batch": 1, "executor": "exec-android", "platform": "android",
              "device": {"name": "Pixel 7", "os_version": "17", "build": "1.0.1 (22)"},
              "cases": [{"id": "L-aaaa03", "status": "PASS", "executed_by": "agent",
                         "evidence": ["screenshots/L-aaaa03-x-pass.png"],
                         "attempts": [{"start": now, "end": now, "status": "PASS"}]}],
              "returned": [], "carry_over": [], "usage": {"minutes": 3},
              "knowledge": [{"case": "L-aaaa03", "kind": "behaviour", "text": "Promotions saves only after the toggle animation ends"},
                            {"kind": "device", "area": "nowhere", "text": "The Pixel dims the screen after 30 seconds"}]}
    write_json(exec_run / "results/exec-android-b1.json", result)
    merged = state.merge_result(exec_run, exec_run / "results/exec-android-b1.json", areas)
    assert merged["knowledge_proposed"] == ["P-1", "P-2"]
    proposals = knowledge.pending(areas, exec_run)
    assert [p["area"] for p in proposals] == ["account-settings", "general"]
    assert proposals[0]["platform"] == "android" and proposals[0]["source"] == f"run {exec_run.name} exec-android b1"


def test_the_guard_keeps_knowledge_files_to_qa_py(areas, run_dir):
    for path in (areas / "docs/app-knowledge.json", areas / "docs/app-knowledge.md", run_dir / "knowledge-proposals.json"):
        decision = guards.pre_tool_use({"tool_name": "Write", "tool_input": {"file_path": str(path), "content": "{}"},
                                        "session_id": "s"}, areas, {})
        assert decision.kind == "deny" and "qa.py knowledge" in decision.reason
    decision = guards.pre_tool_use({"tool_name": "Bash", "tool_input": {"command": "echo {} > docs/app-knowledge.json"},
                                    "session_id": "s"}, areas, {})
    assert decision.kind == "deny" and "qa.py knowledge" in decision.reason


def test_cli(areas, run_dir, monkeypatch, capsys):
    monkeypatch.setattr(project_cli, "ROOT", areas)
    ns = argparse.Namespace
    project_cli.cmd_knowledge(ns(op="propose", run=str(run_dir), area="search", kind="navigation", platform="all",
                                 text="Search opens from the magnifier on Home", source="tester"))
    assert "P-1 [search, navigation]" in capsys.readouterr().out
    project_cli.cmd_knowledge(ns(op="propose", run=str(run_dir), area="search", kind="navigation", platform="all",
                                 text="Search opens from the magnifier on Home", source="tester"))
    assert "nothing added" in capsys.readouterr().out
    seed = areas.parent / "seed.json"
    seed.write_text(json.dumps({"proposals": [{"area": "search", "kind": "data", "text": "The term cake returns results"}]}))
    project_cli.cmd_knowledge(ns(op="propose-file", file=str(seed), run=str(run_dir), source="notes"))
    assert "1 proposals added" in capsys.readouterr().out
    seed.write_text(json.dumps({"x": 1}))
    with pytest.raises(HarnessError, match="list of"):
        project_cli.cmd_knowledge(ns(op="propose-file", file=str(seed), run=str(run_dir), source="notes"))
    project_cli.cmd_knowledge(ns(op="pending", run=str(run_dir)))
    assert "P-2" in capsys.readouterr().out
    with pytest.raises(HarnessError, match="Name the proposals"):
        project_cli.cmd_knowledge(ns(op="accept", run=str(run_dir), by="T", all=False, id=None, reject=None, edit=None))
    project_cli.cmd_knowledge(ns(op="accept", run=str(run_dir), by="T", all=True, id=None, reject=None,
                                 edit=["P-2=The term cake returns at least one result"]))
    assert json.loads(capsys.readouterr().out)["accepted"][1] == {"proposal": "P-2", "entry": "K-2"}
    project_cli.cmd_knowledge(ns(op="list", area=["search"], platform=None, json=True))
    assert [e["id"] for e in json.loads(capsys.readouterr().out)] == ["K-1", "K-2"]
    project_cli.cmd_knowledge(ns(op="list", area=None, platform="ios", json=False))
    assert "K-2 [search, data]: The term cake returns at least one result" in capsys.readouterr().out
    project_cli.cmd_knowledge(ns(op="retire", entry="K-1", reason="moved", by="T"))
    assert "K-1 retired" in capsys.readouterr().out


# --- rule 58: reference behaviour -------------------------------------------------------------------------------

def _registry(extra=None):
    accepted = {"id": "QAT-9-AC4", "version": 1, "status": "accepted", "updated_at": "2026-12-03",
                "text": "Given both screens When the customer uses the button Then it behaves as on the PLP",
                "source": {"quote": "The button behaves as on the PLP", "location": "source/ticket.md, AC"},
                "approved_by": {"person": "PM", "link": "QAT-9"}}
    derived = {"id": "QAT-9-AC5", "version": 1, "status": "accepted", "updated_at": "2026-12-03",
               "text": "Given the sheet on Search When the count loads Then the button is disabled without a number",
               "source": {"quote": "The button behaves as on the PLP", "location": "source/ticket.md, AC"},
               "approved_by": {"person": "PM", "link": "QAT-9"},
               "reference": {"requirement": "QAT-9-AC4", "code": ["lib/sheet.dart:2@{sha} (Sheet.loading)"]}}
    derived.update(extra or {})
    return {"schema_version": 1, "source_key": "QAT-9", "source_type": "ticket", "requirements": [accepted, derived]}


def test_a_reference_names_an_accepted_requirement_and_code_that_resolves(deployed):
    subprocess.run(["git", "init", "-q", str(deployed.parent)], check=True)
    (deployed.parent / "lib").mkdir()
    (deployed.parent / "lib/sheet.dart").write_text("class Sheet {\n  void loading() {}\n}\n")
    subprocess.run(["git", "-C", str(deployed.parent), "add", "lib/sheet.dart"], check=True)
    subprocess.run(["git", "-C", str(deployed.parent), "-c", "user.name=QA", "-c", "user.email=qa@example.com", "commit",
                    "-q", "-m", "sheet"], check=True)
    sha = subprocess.run(["git", "-C", str(deployed.parent), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    document = json.loads(json.dumps(_registry()).replace("{sha}", sha[:10]))
    requirements_registry.check(document, deployed)
    assert "(as QAT-9-AC4: lib/sheet.dart:2@" in requirements_registry.render(document)
    wrong = json.loads(json.dumps(document).replace("Sheet.loading", "Sheet.offline"))
    with pytest.raises(HarnessError, match="symbol 'Sheet.offline' not found"):
        requirements_registry.check(wrong, deployed)
    unaccepted = json.loads(json.dumps(document))
    unaccepted["requirements"][0]["status"], unaccepted["requirements"][0]["approved_by"] = "ASSUMPTION", None
    unaccepted["requirements"][0]["question"] = {"text": "As on the PLP? (yes/no)", "addressee": "PM"}
    with pytest.raises(HarnessError, match="is not an accepted requirement"):
        requirements_registry.check(unaccepted, deployed)
    own = json.loads(json.dumps(document))
    own["requirements"][1]["reference"]["requirement"] = "QAT-9-AC5"
    with pytest.raises(HarnessError, match="its own reference"):
        requirements_registry.check(own, deployed)


def test_a_reference_without_an_application_repository_checks_the_basis_only(deployed):
    document = _registry({"reference": {"requirement": "QAT-9-AC4", "code": ["lib/sheet.dart:2@abcdef1 (Sheet.loading)"]}})
    requirements_registry.check(document, deployed)  # no repository: citations are checked where the code is
    bad = _registry({"reference": {"requirement": "QAT-9-AC4", "code": ["lib/sheet.dart:2"]}})
    with pytest.raises(HarnessError, match="does not match"):
        requirements_registry.check(bad, deployed)


def test_a_tester_note_also_proposes_app_knowledge(exec_run, areas, monkeypatch, capsys):
    import qa
    monkeypatch.setattr(qa, "ROOT", areas)
    assert qa.main(["state", "tester-note", str(exec_run), "--text", "Discount code on staging: SAVE20 (20% off)",
                    "--by", "Tester"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["knowledge_proposed"] == ["P-1"] and printed["tester_notes"][0]["by"] == "Tester"
    proposal = knowledge.pending(areas, exec_run)[0]
    assert proposal["kind"] == "data" and proposal["area"] == "general" and proposal["source"].startswith("tester (Tester)")
    assert qa.main(["state", "tester-note", str(exec_run), "--text", "The iPhone is on the office Wi-Fi today",
                    "--by", "Tester", "--run-only"]) == 0
    assert json.loads(capsys.readouterr().out)["knowledge_proposed"] == []
    assert qa.main(["state", "tester-note", str(exec_run), "--text", "Settings opens from the Account tab",
                    "--by", "Tester", "--area", "account-settings", "--kind", "navigation"]) == 0
    assert knowledge.pending(areas, exec_run)[-1]["area"] == "account-settings"


def test_a_proposal_is_validated_without_a_merge(deployed, run_dir, capsys, monkeypatch):
    from scripts import validate_citations, validate_proposal
    # the citation is fictional: a deployment's own application repository must not be asked for it
    monkeypatch.setattr(validate_citations, "default_app_repo", lambda root: None)
    from scripts.common import iso as now
    path = run_dir / "proposals/requirements-QAT-9.json"
    document = _registry({"reference": {"requirement": "QAT-9-AC4", "code": ["lib/sheet.dart:2@abcdef1 (Sheet.loading)"]}})
    write_json(path, {"schema_version": 1, "kind": "requirements", "role": "requirements", "created_at": now(),
                      "summary": "s", "payload": document})
    assert validate_proposal.main([str(path)]) == 0 and "would merge" in capsys.readouterr().out
    document["requirements"][1]["reference"]["requirement"] = "QAT-9-AC9"
    write_json(path, {"schema_version": 1, "kind": "requirements", "role": "requirements", "created_at": now(),
                      "summary": "s", "payload": document})
    assert validate_proposal.main([str(path)]) == 1 and "not an accepted requirement" in capsys.readouterr().out
    write_json(path, {"kind": "nope"})
    assert validate_proposal.main([str(path)]) == 1
    assert validate_proposal.main([]) == 2 and validate_proposal.main([str(run_dir / "missing.json")]) == 2
    assert not (run_dir / "requirements-pending").exists()  # nothing written
