"""0.5.10: the superagent writes to an executor pane through a message file (exec.pane_messages, rule 54)."""
import pytest

from conftest import set_profile
from exec_fakes import FakeHerdr
from scripts import herdr_ctl, state
from scripts.common import HarnessError

GOOD = "# Message to exec-ios\n\n## Reply to\nYour question at step 4 of L-1a2b3c.\n\n## Instruction\nThe block rule is off now. Continue with step 5.\n"


@pytest.fixture
def pane(exec_run, deployed):
    fake = FakeHerdr()
    h = herdr_ctl.Herdr(runner=fake, env={"HERDR_ENV": "1", "HERDR_PANE_ID": "w1:p1"})
    h.socket_path = lambda: None
    herdr_ctl.start(exec_run, "exec-ios", deployed, h)
    return exec_run, fake, h


def _write(run_dir, name, text):
    path = run_dir / "orders" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return f"orders/{name}"


def test_messages_are_off_until_the_project_allows_them(pane, deployed):
    run_dir, fake, h = pane
    rel = _write(run_dir, "exec-ios-msg-1.md", GOOD)
    with pytest.raises(HarnessError, match="pane_messages"):
        herdr_ctl.message(run_dir, "exec-ios", rel, deployed, h, poll=0)
    assert fake.prompts == []


def test_a_waiting_pane_gets_the_path_and_the_send_is_recorded(pane, deployed):
    run_dir, fake, h = pane
    set_profile(deployed, exec={"pane_messages": True})
    rel = _write(run_dir, "exec-ios-msg-1.md", GOOD)
    result = herdr_ctl.message(run_dir, "exec-ios", rel, deployed, h, poll=0)
    assert fake.prompts[-1][1].startswith(f"Read {run_dir / rel}") and result["delivered"] == "started"
    messages = state.load(run_dir, "run.json", deployed)["panes"][0]["messages"]
    assert messages[0]["file"] == rel and messages[0]["status_before"] == "idle" and messages[0]["status_after"] == "working"


def test_a_running_pane_gets_a_queued_correction(pane, deployed):
    run_dir, fake, h = pane
    set_profile(deployed, exec={"pane_messages": True})
    fake.agents["exec-ios"]["status"] = "working"
    rel = _write(run_dir, "exec-ios-msg-2.md", GOOD)
    assert herdr_ctl.message(run_dir, "exec-ios", rel, deployed, h, poll=0)["delivered"] == "queued for the running batch"


def test_a_dialog_is_closed_only_on_request(pane, deployed):
    run_dir, fake, h = pane
    set_profile(deployed, exec={"pane_messages": True})
    fake.agents["exec-ios"]["status"] = "blocked"
    rel = _write(run_dir, "exec-ios-msg-1.md", GOOD)
    with pytest.raises(HarnessError, match="--interrupt"):
        herdr_ctl.message(run_dir, "exec-ios", rel, deployed, h, poll=0)
    result = herdr_ctl.message(run_dir, "exec-ios", rel, deployed, h, interrupt_first=True, poll=0)
    assert result["interrupted"] is True and ["herdr", "agent", "send-keys", "exec-ios", "esc"] in fake.calls


def test_text_left_in_the_input_box_gets_one_enter(pane, deployed):
    run_dir, fake, h = pane
    set_profile(deployed, exec={"pane_messages": True})
    fake.after_prompt = "idle"  # the prompt text stayed in the input box (first project, 2026-12-04)
    rel = _write(run_dir, "exec-ios-msg-1.md", GOOD)
    with pytest.raises(HarnessError, match="did not start"):
        herdr_ctl.message(run_dir, "exec-ios", rel, deployed, h, poll=0)
    assert ["herdr", "agent", "send-keys", "exec-ios", "enter"] in fake.calls
    assert state.load(run_dir, "run.json", deployed)["panes"][0]["messages"][0]["enter_resent"] is True


def test_a_message_is_a_short_order_without_the_conversation_or_secrets(pane, deployed):
    run_dir, fake, h = pane
    set_profile(deployed, exec={"pane_messages": True})
    cases = {
        "exec-ios-msg-1.md": ("## Instruction\nGo on.\n", "sections must be exactly"),
        "exec-ios-msg-2.md": (GOOD + "As we discussed, skip it.\n", "conversation"),
        "exec-ios-msg-3.md": (GOOD + "Use Bearer abcdefghijklmnopqrstuvwxyz123456\n", "token"),
        "exec-ios-msg-4.md": (GOOD + "x" * 4100, "characters"),
        "exec-android-msg-1.md": (GOOD, "named for exec-android"),
    }
    for name, (text, problem) in cases.items():
        rel = _write(run_dir, name, text)
        assert any(problem in p for p in herdr_ctl.check_message(run_dir, rel, "exec-ios", deployed)), name
    with pytest.raises(HarnessError, match="orders/<role>-msg-<n>.md"):
        herdr_ctl.message(run_dir, "exec-ios", "notes.md", deployed, h, poll=0)
    assert fake.prompts == []


def test_a_case_id_beside_the_word_code_is_no_one_time_code(pane, deployed):
    """First project, 2026-12-05: 'L-123456 ... app code' was refused as a one-time code; six digits next to 'code'
    still are."""
    run_dir = pane[0]
    set_profile(deployed, exec={"pane_messages": True})
    rel = _write(run_dir, "exec-ios-msg-1.md", GOOD + "L-123456 fails in the app code; read its flow again.\n")
    assert herdr_ctl.check_message(run_dir, rel, "exec-ios", deployed) == []
    rel = _write(run_dir, "exec-ios-msg-2.md", GOOD + "Type 482913, the sign-in code from the mailbox.\n")
    assert any("one-time code" in p for p in herdr_ctl.check_message(run_dir, rel, "exec-ios", deployed))
