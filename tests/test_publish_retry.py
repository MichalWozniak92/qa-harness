"""0.5.10: one retry of the publication push after a network or TLS error, and a clear failure record."""
import subprocess

import pytest

from scripts import maintenance, state, testomat, testomat_publish
from scripts.common import HarnessError, read_json
from test_step5_flow import FakeCheckTests

TLS = "Error: write EPROTO 8: error:1e000065:SSL routines:OPENSSL_internal:BAD_RECORD_MAC: bad record mac"


class Flaky(FakeCheckTests):
    """The first `failures` pushes fail with the given error, the next ones work."""

    def __init__(self, failures=1, error=TLS):
        super().__init__()
        self.failures, self.error = failures, error

    def __call__(self, argv, **kwargs):
        if argv[3] == "push" and self.failures:
            self.failures -= 1
            self.calls.append("push")
            return subprocess.CompletedProcess(argv, 1, "", self.error)
        return super().__call__(argv, **kwargs)


@pytest.fixture
def accepted(exec_run, deployed, monkeypatch):
    monkeypatch.setattr(testomat, "credentials", lambda data, runner=None, target="project": ("proj", "tstmt_x"))
    maintenance.changes(exec_run, deployed)
    state.add_consent(exec_run, "testomatio-publish", "L-aaaa01", "Tester", None, deployed)
    return exec_run


def _write(run_dir, deployed):
    return next(w for w in state.load(run_dir, "run.json", deployed)["external_writes"] if w["system"] == "testomatio")


def test_a_tls_error_is_retried_once_after_a_pause(accepted, deployed):
    pauses, fake = [], Flaky()
    outcome = testomat_publish.publish(accepted, deployed, runner=fake, sleep=pauses.append)
    assert outcome["verified"] and outcome["push_attempts"] == 2 and pauses == [20]
    write = _write(accepted, deployed)
    assert write["status"] == "verified" and "push retried after" in write["result"] and "bad record mac" in write["result"]
    assert read_json(accepted / "testomat-published.json")["push_attempts"][0]["error"].endswith("bad record mac")


def test_a_push_that_fails_twice_leaves_a_clear_record(accepted, deployed):
    with pytest.raises(HarnessError, match="push failed"):
        testomat_publish.publish(accepted, deployed, runner=Flaky(failures=2), sleep=lambda s: None)
    write = _write(accepted, deployed)
    assert write["status"] == "failed" and "push failed 2 time(s)" in write["result"] and "attempt 2 at" in write["result"]
    assert "IDs written back: none" in write["result"] and "publish again" in write["result"]
    assert not (deployed / "testcases/id-map.json").exists()


def test_other_errors_are_not_retried(accepted, deployed):
    pauses = []
    with pytest.raises(HarnessError):
        testomat_publish.publish(accepted, deployed, runner=Flaky(error="Error: 401 Unauthorized"), sleep=pauses.append)
    assert pauses == [] and "push failed 1 time(s)" in _write(accepted, deployed)["result"]


def test_two_tests_of_one_title_are_listed(accepted, deployed):
    fake = FakeCheckTests()
    testomat_publish.publish(accepted, deployed, runner=fake, sleep=lambda s: None)
    name, text = next(iter(fake.pushed.items()))
    import re
    fake.pushed["copy-" + name] = re.sub(r"id: @T[0-9a-f]{8}", "id: @Tfffffff1", text, count=1)  # left by a failed earlier push
    state.add_consent(accepted, "testomatio-publish", "L-aaaa01", "Tester", None, deployed)
    outcome = testomat_publish.publish(accepted, deployed, runner=fake, sleep=lambda s: None)
    assert list(outcome["possible_duplicates"]) == ["L-aaaa01"] and "possible duplicates" in _write(accepted, deployed)["result"]
