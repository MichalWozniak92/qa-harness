# API tests in the harness

Adapted from the original `docs/api.md` (knowledge and sanitization; its declarative `api_check.py` is replaced by the
pytest framework, brief section 9) and the build step 4 decisions.

## What API evidence proves
API evidence proves what the service returned for one request at run time. It does not prove how the app renders it:
pair it with UI evidence when the requirement is user-visible. A `Mocked FE` result never closes an API requirement.

## The environment the wrapper gives a test
`python3 qa.py api ...` sets, per run: the base URL of the run's environment (`api.base_urls`), static non-secret
headers (`api.headers`, `api.platform_headers`), a session token borrowed from the app's own traffic for the account of
the platform (decision 2026-12-01: the newest valid bearer of that account or platform in Proxyman; the refresh token
is never used), and the write methods the tester consented to in this run (`api-write:<METHOD>` consents). The client
refuses other writes and production hosts. Every write is logged to `api-writes.jsonl` and recorded as an external
write (rule 60).

The token's request carries the platform headers and the account's `token_match` headers from the registry (one set
for every platform, or one per platform); where they disagree the platform wins, as the account is signed in on that
platform now. An account's `token_subject` (a `sub-xxxxxx` reference from `python3 qa.py api tokens`) picks its own
token among several. A check BLOCKED with "cannot tell which session token" goes into the result as it is: the tester
adds `token_subject` to the registry, which executors never read.

## Patterns
```python
# test_l_8e2872_state.py: state check after the UI step (rule 59)
def test_order_updates_saved_off(api, save_payload):
    response = api.get("/v1/me/notifications")
    assert response.status == 200
    body = response.json()
    save_payload("state", body)
    assert body["orderUpdates"] is False      # names from the OpenAPI document or the collection
    assert body["promotions"] is True
    assert body["reminders"] is True


# the app's own request after the UI step (state check wording "the PATCH ... is answered 2xx")
def test_patch_answered(captured):
    patches = captured("PATCH", "/v1/me/notifications")
    assert patches, "the app sent no PATCH after the UI step"
    assert 200 <= patches[-1]["status"] < 300


# test_l_8e2872_setup.py: shortest way to the start state (rule 49), state saved first (rule 14)
def test_start_state(api, save_payload):
    before = api.get("/v1/me/notifications")
    save_payload("before-setup", before.json())
    answer = api.patch("/v1/me/notifications", {"orderUpdates": True, "promotions": True, "reminders": True})
    assert 200 <= answer.status < 300
    assert api.get("/v1/me/notifications").json() == {"orderUpdates": True, "promotions": True, "reminders": True}
```
The field names above are an illustration; take the real ones from the OpenAPI document or the collection.

## Sanitization
`save_payload` redacts the profile's `redact_keys` everywhere. Keep only the fields an assertion needs in a payload you
cite as evidence. No identifiers of real people, no tokens or cookies, no headers in payloads.

## Safety
GET by default. Write methods only on the test environment, only on test accounts, only with the consent in run.json
for that method and path, and only with a restore. Never production (rule 8).
