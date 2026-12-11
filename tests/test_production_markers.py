"""0.7.6: a production marker can name one exact host. A plain marker matches as a substring, so "example.com" also
refused a staging API on api.example.com; "=example.com" refuses example.com and www.example.com only (rule 8)."""
import json

import pytest

from scripts import api_client, env_check, postman_api, profile, web
from scripts.common import HarnessError, read_json
from scripts.jsonschema_lite import validate

EXACT = {"production_markers": ["prod", "production", "live", "=example.com"]}
PLAIN = {"production_markers": ["prod", "production", "live", "example.com"]}


def test_exact_and_plain_markers_in_the_profile_check():
    assert profile.exact_host_marker("=Example.com.") == "example.com" and profile.exact_host_marker("prod") is None
    for value in ("example.com", "https://example.com/account", "www.example.com", "https://WWW.Example.COM:443/x",
                  "https://user@example.com/"):
        assert profile.is_production(value, EXACT), value
    for value in ("api.example.com", "https://api.example.com/v1", "staging.example.com", "example.com.test",
                  "notexample.com", "staging"):
        assert not profile.is_production(value, EXACT), value
    assert profile.is_production("https://api.example.com/v1", PLAIN)  # a plain marker: substring between non-letters
    assert profile.is_production("prod-eu", EXACT) and not profile.is_production("products", EXACT)  # unchanged
    assert profile.is_production("live", {}) and not profile.is_production("staging", {})  # defaults without a profile


def test_exact_and_plain_markers_for_hosts():
    assert profile.is_production_host("example.com", EXACT["production_markers"])
    assert profile.is_production_host("www.example.com", EXACT["production_markers"])
    assert not profile.is_production_host("api.example.com", EXACT["production_markers"])
    assert profile.is_production_host("api.example.com", PLAIN["production_markers"])
    assert profile.is_production_host("api.production-eu.example.net", EXACT["production_markers"])  # plain: substring
    assert not profile.is_production_host("api.example.com", [])


def test_api_client_refuses_the_exact_host_and_keeps_the_builtin_markers():
    for base in ("https://example.com", "https://www.example.com/api"):
        with pytest.raises(api_client.ApiRefused, match="not an allowed test host"):
            api_client.ApiClient(base, production_markers=["=example.com"])
    assert api_client.ApiClient("https://api.example.com", production_markers=["=example.com"]).base_url
    with pytest.raises(api_client.ApiRefused):
        api_client.ApiClient("https://api.example.com", production_markers=["example.com"])
    with pytest.raises(api_client.ApiRefused):  # the built-in markers apply whatever the profile lists
        api_client.ApiClient("https://api.prod.example.net", production_markers=["=example.com"])
    env = {"QA_API_BASE_URL": "https://www.example.com", "QA_API_PRODUCTION_MARKERS": json.dumps(["=example.com"])}
    with pytest.raises(api_client.ApiRefused):
        api_client.ApiClient.from_env(env)
    assert api_client.ApiClient.from_env(dict(env, QA_API_BASE_URL="https://api.example.com")).base_url


def test_api_run_hands_the_profiles_markers_to_the_client(deployed, api_run_dir):
    import time

    from api_fakes import FakePytest, entry, har, jwt, prepare_test
    from conftest import set_profile
    from exec_fakes import FakeMCP

    from scripts import api_run, state
    set_profile(deployed, production_markers=["prod", "=example.com"])
    state.assign_account(api_run_dir, "android", "customer A", deployed)
    prepare_test(api_run_dir, "test_l_aaaa02_state.py")
    fake = FakePytest()
    api_run.check(api_run_dir, "L-aaaa02", "android", root=deployed, runner=fake,
                  mcp_factory=FakeMCP(har=har(entry(token=jwt(time.time() + 600), channel="app-android"))))
    assert json.loads(fake.env["QA_API_PRODUCTION_MARKERS"]) == ["prod", "=example.com"]


def test_environment_check_refuses_the_exact_host_only():
    assert env_check._allowed("https://example.com/health", EXACT, "staging") == "host example.com matches a production marker (rule 8)"
    assert env_check._allowed("https://www.example.com/health", EXACT, "staging")
    assert env_check._allowed("https://api.example.com/health", EXACT, "staging") is None
    assert env_check._allowed("https://api.example.com/health", PLAIN, "staging")  # substring as before


def test_web_environment_refuses_the_exact_host_only():
    data = dict(EXACT, web={"base_urls": {"staging": "https://staging.example.com", "shop": "https://www.example.com"}})
    assert web.environment(data, "staging") == ("staging", "https://staging.example.com")
    with pytest.raises(HarnessError, match="production marker"):
        web.environment(data, "shop")
    with pytest.raises(HarnessError, match="production marker"):
        web.environment(dict(data, production_markers=["example"]), "staging")  # a plain marker on a host label


def test_postman_environment_refuses_the_exact_host_only():
    def values(url):
        return {"values": [{"key": "baseUrl", "value": url}]}
    postman_api.check_environment(values("https://api.example.com"), EXACT)
    with pytest.raises(HarnessError, match="looks like production"):
        postman_api.check_environment(values("https://example.com"), EXACT)


def test_schema_accepts_the_exact_form_and_refuses_an_empty_host():
    from conftest import REPO
    schema = read_json(REPO / "config/project.schema.json")["properties"]["production_markers"]
    assert validate(["prod", "=example.com", "=api-eu.example.co.uk"], schema) == []
    assert validate(["="], schema) and validate(["=.example.com"], schema) and validate([""], schema)
    assert "exact production host" in schema["description"]
