"""Exploration P2: charter batches and orders on phones (design 7.3)."""
from pathlib import Path

import pytest

from conftest import charter_plan_payload, propose_plan
from exec_fakes import FakeIPhone
from scripts import devices, exec_queue, explore_intake, run_folder, state
from scripts.common import HarnessError


def _charter(**fields) -> dict:
    charter = {"id": "CH-1", "goal": "Find where the basket total goes wrong", "area": "basket", "time_box_minutes": 30,
               "executor": "agent", "hypotheses": [{"text": "Removing an item updates the total", "source": "heuristic: CRUD"}]}
    charter.update(fields)
    return charter


@pytest.fixture
def chartered_with(deployed):
    def make(*charters: dict) -> Path:
        run = run_folder.create_run(deployed, mode="explore", platforms=["ios"])
        explore_intake.scope(run, "B", "Tester", root=deployed)
        propose_plan(run, charter_plan_payload([_charter(**fields) for fields in charters or ({},)]), deployed)
        state.accept_plan(run, "Tester", deployed)
        devices.reserve(run, "ios", None, deployed, FakeIPhone())
        return run
    return make


@pytest.fixture
def chartered(chartered_with) -> Path:
    return chartered_with()


def test_a_charter_queues_on_a_phone(chartered, deployed):
    batch = exec_queue.queue_charter(chartered, "CH-1", "ios", deployed)
    assert (batch["executor"], batch["kind"], batch["cases"]) == ("exec-ios", "charter", [])
    with pytest.raises(HarnessError, match="not a platform of this run"):
        exec_queue.queue_charter(chartered, "CH-1", "android", deployed)


def test_the_mobile_charter_order_carries_box_limits_forbidden_actions_and_cleanup(chartered, deployed):
    batch = exec_queue.queue_charter(chartered, "CH-1", "ios", deployed)
    order = exec_queue.write_order(chartered, batch["id"], deployed)
    assert order["kind"] == "charter" and order["charter"]["time_box_minutes"] == 30 and order["cleanup"] is True
    assert order["cases"] == []
    assert order["limits"]["minutes"] == 36.0 and order["limits"]["tool_calls"] == 30 + 3 * 30
    assert "completing a payment" in order["forbidden_actions"]
    text = (chartered / f"orders/{Path(order['result_path']).stem}.md").read_text()
    assert "exploratory session (skill section Charter)" in text and "--charter CH-1" in text
    assert "Forbidden actions" in text and "not_checked" in text and "attempts" in text


def test_allowed_actions_must_come_from_the_forbidden_list(chartered_with, deployed):
    run = chartered_with({"allowed_actions": ["completing a payment"]},
                         {"id": "CH-2", "allowed_actions": ["flying a drone"]})
    order = exec_queue.write_order(run, exec_queue.queue_charter(run, "CH-1", "ios", deployed)["id"], deployed)
    assert "completing a payment" not in order["forbidden_actions"] and "deleting an account" in order["forbidden_actions"]
    with pytest.raises(HarnessError, match="flying a drone"):
        exec_queue.write_order(run, exec_queue.queue_charter(run, "CH-2", "ios", deployed)["id"], deployed)


def test_a_charter_with_accounts_names_and_locks_them(chartered_with, deployed):
    run = chartered_with({"accounts": ["customer A"]})
    order = exec_queue.write_order(run, exec_queue.queue_charter(run, "CH-1", "ios", deployed)["id"], deployed)
    assert order["accounts"] == ["customer A"]
    locks = state.load(run, "run.json", deployed).get("locks") or []
    assert any(lock.get("resource") == "account:customer A" for lock in locks)
