"""0.5.10: an account's `token_match` no longer ties it to one platform. One filter (api_token.token_filter) for the
borrowed token, `qa.py api tokens` and the flow headers of a check: the platform headers first, the account's headers
added where they do not contradict them, `token_match` flat or keyed by platform, `token_subject` for the account's own
token. Proxyman is the FakeMCP stand-in; no real identifier or token appears here."""
import json
import time

import pytest

from api_fakes import API_PROFILE, FakePytest, entry, har, jwt, prepare_test
from conftest import write_json
from exec_fakes import FakeMCP
from scripts import api_run, api_token, state
from scripts.common import HarnessError

DATA = {"api": API_PROFILE, "default_environment": "staging"}
ANDROID_FLAT = {"alias": "customer A", "token_match": {"X-Tenant-Channel": "app-android"}}
KEYED = {"alias": "customer A", "token_match": {"android": {"X-Tenant-Channel": "app-android", "X-App-Flavor": "qa"},
                                                "ios": {"X-Tenant-Channel": "app-ios"}}}


def ref(token: str) -> str:
    return api_token.subject_ref(api_token.jwt_claims(token))


def test_the_platform_header_wins_over_a_contradicting_flat_token_match():
    found = api_token.token_filter(DATA, "ios", ANDROID_FLAT)
    assert found == {"headers": {"x-tenant-channel": "app-ios"}, "subject": None,
                     "dropped": {"x-tenant-channel": "app-android"}}
    extra = dict(ANDROID_FLAT, token_match={"X-Tenant-Channel": "app-ios", "X-App-Flavor": "qa"})
    assert api_token.token_filter(DATA, "ios", extra) == {
        "headers": {"x-tenant-channel": "app-ios", "x-app-flavor": "qa"}, "subject": None, "dropped": {}}
    assert api_token.token_filter(DATA, "android", ANDROID_FLAT)["dropped"] == {}
    assert api_token.token_filter(DATA, "ios", None) == {"headers": {"x-tenant-channel": "app-ios"}, "subject": None,
                                                        "dropped": {}}


def test_a_token_match_keyed_by_platform_uses_the_entry_of_the_request_platform():
    assert api_token.token_filter(DATA, "android", KEYED)["headers"] == {"x-tenant-channel": "app-android", "x-app-flavor": "qa"}
    assert api_token.token_filter(DATA, "ios", KEYED)["headers"] == {"x-tenant-channel": "app-ios"}
    assert api_token.token_filter(DATA, "web", KEYED) == {"headers": {}, "subject": None, "dropped": {}}
    assert api_token.by_platform(KEYED) and not api_token.by_platform(ANDROID_FLAT) and not api_token.by_platform(None)
    with pytest.raises(HarnessError, match="one header set per platform"):
        api_token.token_filter(DATA, "ios", {"alias": "x", "token_match": {"ios": {"X-Tenant-Channel": "app-ios"}, "X-A": "1"}})


def test_without_a_platform_only_the_account_headers_filter_as_before():
    assert api_token.token_filter(DATA, None, ANDROID_FLAT)["headers"] == {"x-tenant-channel": "app-android"}
    assert api_token.token_filter(DATA, None, {"alias": "customer B"})["headers"] == {}
    assert api_token.token_filter(DATA, None, KEYED)["headers"] == {}
    assert api_token.token_filter(DATA, None, dict(ANDROID_FLAT, token_subject="sub-abc123"))["subject"] == "sub-abc123"


def test_an_android_account_signed_in_on_the_iphone_gets_its_token():
    now = time.time()
    own = jwt(now + 600, "account-a")
    mcp = FakeMCP(har=har(entry(token=own, channel="app-ios", started="2026-12-01T10:02:00Z"),
                          entry(token=jwt(now + 900, "account-b"), channel="app-android", started="2026-12-01T10:03:00Z")))
    borrowed = api_token.borrow(DATA, "staging", "ios", ANDROID_FLAT, mcp, now)
    assert borrowed["token"] == own and borrowed["subject"] == ref(own)
    rows = api_token.describe(DATA, "staging", "ios", ANDROID_FLAT, mcp, now)
    assert [r["matches"] for r in rows] == [False, True] and all("token" not in r for r in rows)


def test_two_subjects_after_a_dropped_header_need_the_token_subject():
    now = time.time()
    own, other = jwt(now + 600, "account-a"), jwt(now + 900, "account-b")
    mcp = FakeMCP(har=har(entry(token=own, channel="app-ios", started="2026-12-01T10:02:00Z"),
                          entry(token=other, channel="app-ios", started="2026-12-01T10:04:00Z")))
    with pytest.raises(api_token.TokenUnavailable, match="cannot tell which session token") as raised:
        api_token.borrow(DATA, "staging", "ios", ANDROID_FLAT, mcp, now)
    assert "token_subject" in str(raised.value) and "python3 qa.py api tokens" in str(raised.value)
    assert ref(own) in str(raised.value) and own not in str(raised.value) and other not in str(raised.value)
    named = dict(ANDROID_FLAT, token_subject=ref(own))
    assert api_token.borrow(DATA, "staging", "ios", named, mcp, now)["token"] == own  # older, but the account's own
    rows = api_token.describe(DATA, "staging", "ios", named, mcp, now)
    assert [(r["subject"], r["matches"]) for r in rows] == [(ref(other), False), (ref(own), True)]
    unknown = dict(ANDROID_FLAT, token_subject="sub-000000")
    with pytest.raises(api_token.TokenUnavailable, match=r"token_subject sub-000000\) .*0 matching"):
        api_token.borrow(DATA, "staging", "ios", unknown, mcp, now)


def test_without_a_dropped_header_the_newest_token_still_wins():
    now = time.time()
    older, newer = jwt(now + 600, "account-a"), jwt(now + 900, "account-b")
    mcp = FakeMCP(har=har(entry(token=older, channel="app-ios", started="2026-12-01T10:02:00Z"),
                          entry(token=newer, channel="app-ios", started="2026-12-01T10:04:00Z")))
    ios_account = {"alias": "customer B", "token_match": {"X-Tenant-Channel": "app-ios"}}
    assert api_token.borrow(DATA, "staging", "ios", ios_account, mcp, now)["token"] == newer
    assert api_token.borrow(DATA, "staging", "ios", KEYED, mcp, now)["token"] == newer
    with pytest.raises(api_token.TokenUnavailable, match="give the platform"):
        api_token.borrow(DATA, "staging", None, KEYED, mcp, now)


def test_check_flow_headers_use_the_same_filter(deployed, api_run_dir):
    run = api_run_dir
    state.assign_account(run, "android", "customer B", deployed)  # registry: customer B matches the iOS channel
    prepare_test(run, "test_l_aaaa02_state.py")
    token = jwt(time.time() + 600, "account-b")
    mcp = FakeMCP(har=har(entry(token=token, channel="app-android")))
    fake = FakePytest()
    result = api_run.check(run, "L-aaaa02", "android", root=deployed, runner=fake, mcp_factory=mcp)
    assert result["status"] == "PASS" and json.loads(fake.env["QA_FLOW_HEADERS"]) == {"x-tenant-channel": "app-android"}
    write_json(deployed / "config/test-accounts.local.json", {"accounts": [
        {"alias": "customer B", "identifier": "b@example.com", "role": "customer", "token_match": KEYED["token_match"]}]})
    fake = FakePytest()
    flavored = entry(token=token, channel="app-android")
    flavored["request"]["headers"].append({"name": "X-App-Flavor", "value": "qa"})
    result = api_run.check(run, "L-aaaa02", "android", root=deployed, runner=fake, mcp_factory=FakeMCP(har=har(flavored)))
    assert result["status"] == "PASS"
    assert json.loads(fake.env["QA_FLOW_HEADERS"]) == {"x-tenant-channel": "app-android", "x-app-flavor": "qa"}
    assert fake.env["QA_TOKEN_SUBJECT"] == ref(token)


def test_an_ambiguous_token_blocks_the_check_with_the_registry_fix(deployed, api_run_dir):
    run = api_run_dir
    state.assign_account(run, "android", "customer B", deployed)
    prepare_test(run, "test_l_aaaa02_state.py")
    now = time.time()
    mcp = FakeMCP(har=har(entry(token=jwt(now + 600, "account-a"), channel="app-android", started="2026-12-01T10:01:00Z"),
                          entry(token=jwt(now + 600, "account-b"), channel="app-android", started="2026-12-01T10:02:00Z")))
    result = api_run.check(run, "L-aaaa02", "android", root=deployed, runner=FakePytest(), mcp_factory=mcp)
    assert result["status"] == "BLOCKED" and "token_subject" in result["unblock"]
    assert "config/test-accounts.local.json" in api_run.render(result)
