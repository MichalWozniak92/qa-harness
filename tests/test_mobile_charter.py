"""Exploration P2: charter batches and orders on phones (design 7.3)."""
from pathlib import Path

import pytest

from scripts import exec_queue, state
from scripts.common import HarnessError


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


def test_exec_charter_command_takes_a_phone():
    import argparse
    from scripts import exec_cli
    parser = argparse.ArgumentParser()
    exec_cli.register(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["exec", "charter", "run", "--charter", "CH-1", "--platform", "ios"])
    assert args.platform == "ios"
    assert parser.parse_args(["exec", "charter", "run", "--charter", "CH-1"]).platform == "web"
