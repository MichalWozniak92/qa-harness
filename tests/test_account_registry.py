"""The test account registry is read in one place, which refuses to read the real project's registry as empty inside
the sandbox (step 5 demo: a decorated `qa.py api setup` said an account was missing although the file held it)."""
import json
import shutil
import subprocess
import sys

import pytest

from scripts import account_mask, api_run, common, devices, env_check
from scripts.common import HarnessError


def write_registry(root, accounts):
    path = root / common.ACCOUNT_REGISTRY
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"accounts": accounts}))


def test_registry_entries_or_empty_outside_the_sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "sandboxed", lambda: True)
    assert common.account_registry(tmp_path) == []  # another root (a fixture): no registry means none
    write_registry(tmp_path, [{"alias": "customer A", "identifier": "a@example.com"}, "noise"])
    assert common.account_registry(tmp_path) == [{"alias": "customer A", "identifier": "a@example.com"}]
    assert account_mask.load(tmp_path) == [{"alias": "customer A", "identifier": "a@example.com"}]
    assert env_check.load_accounts(tmp_path)[0]["alias"] == "customer A"


def test_the_projects_registry_is_refused_inside_the_sandbox(monkeypatch):
    if (common.ROOT / common.ACCOUNT_REGISTRY).is_file():
        pytest.skip("this checkout has a real registry")
    monkeypatch.setattr(common, "sandboxed", lambda: True)
    for call in (lambda: common.account_registry(common.ROOT), lambda: account_mask.load(common.ROOT),
                 lambda: api_run.account_for(common.ROOT, {"accounts": {"ios": "customer B"}}, "ios", None)):
        with pytest.raises(HarnessError, match="inside the sandbox"):
            call()
    monkeypatch.setattr(common, "sandboxed", lambda: False)
    assert common.account_registry(common.ROOT) == []
    with pytest.raises(HarnessError, match="is not in"):
        api_run.account_for(common.ROOT, {"accounts": {"ios": "customer B"}}, "ios", None)


def test_device_account_reads_through_the_registry(exec_run, deployed, monkeypatch):
    from scripts import state
    state.assign_account(exec_run, "android", "customer B", deployed)
    with pytest.raises(HarnessError, match="no identifier"):
        devices.account(exec_run, "android", "customer B", deployed)
    write_registry(deployed, [{"alias": "customer B", "identifier": "b@example.com", "role": "customer"}])
    assert devices.account(exec_run, "android", "customer B", deployed)["identifier"] == "b@example.com"


def test_sandbox_detection():
    if common.sandboxed():
        pytest.skip("the suite itself runs inside a sandbox")
    if sys.platform != "darwin" or not shutil.which("sandbox-exec"):
        pytest.skip("macOS sandbox-exec only")
    code = "import sys; sys.path.insert(0, %r); from scripts import common; print(common.sandboxed())" % str(common.ROOT)
    proc = subprocess.run(["sandbox-exec", "-p", "(version 1)(allow default)", sys.executable, "-I", "-c", code],
                          capture_output=True, text=True, timeout=60)
    assert proc.stdout.strip() == "True", proc.stderr
