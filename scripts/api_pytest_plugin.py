"""pytest plugin of the API test framework (brief section 9, "API tests"; loaded by api_run.py with -p).

Fixtures:
- `api`: ApiClient from the wrapper's environment (base URL, static headers, borrowed token, consented writes).
- `qa_case`: the case, platform, account and the time of the UI step the state check follows (rule 59).
- `captured`: the app's own requests to the API host since the UI step, from Proxyman, sanitized (secret headers,
  queries and JSON fields redacted): `captured("PATCH", "/v1/me/notifications")` returns a list of
  {method, path, status, started, request, response} with parsed JSON bodies, oldest first. Only the check's platform
  (api_token.token_filter: its `api.platform_headers`, plus the account's `token_match` where it does not contradict
  them) and, when a flow's bearer is readable, the account of the borrowed token: two platforms running the same case
  in parallel never see each other's traffic. With no traffic of the platform at all since the UI step the test is
  skipped, and api_run.py reports the check as BLOCKED.
- `save_payload`: writes a sanitized JSON body to `payloads/real/<case>-<name>.json` in the run folder as evidence
  (redact_keys, then every test account identifier and password masked by value).
- `mock_payload` (build step 8): `mock_payload("<scenario>", base=<real response>, pointer="/data/items", value=[])`
  writes `payloads/mocked/<scenario>.json` with exactly one JSON subtree changed and the same masking as save_payload,
  plus a meta file (source, pointer, types, hashes) for the report; `op="remove"` and a change of the value's JSON type
  need `shape_change="<why the invalid shape is in scope>"`; `body=` writes a body built from the schema alone.
- `credentials`: the identifier and stored password of the case's account for an API sign-in setup (0.7.6), from
  `QA_ACCOUNT_IDENTIFIER` and `QA_ACCOUNT_PASSWORD`; the test is skipped when the account has no stored password.

The model writes the test (its assertion comes from the case's expected result and state check, rule 63); the runner
gives the observation. Tests never read the token, the keychain or the account registry, and never write a password
into the test file.
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from scripts.api_client import DEFAULT_REDACT, ApiClient, redact


def _redact_keys() -> list[str]:
    return json.loads(os.environ.get("QA_API_REDACT_KEYS") or "null") or DEFAULT_REDACT


@pytest.fixture
def api() -> ApiClient:
    return ApiClient.from_env()


@pytest.fixture
def qa_case() -> dict:
    return {"case": os.environ.get("QA_CASE"), "platform": os.environ.get("QA_PLATFORM"),
            "account": os.environ.get("QA_ACCOUNT"), "ui_step_at": os.environ.get("QA_UI_STEP_AT"),
            "run_dir": os.environ.get("QA_RUN_DIR")}


@pytest.fixture
def credentials() -> dict:
    """The identifier and stored password of the case's account for an API sign-in (0.7.6), from the wrapper's
    environment: put them only into a request body, never into an assertion message, a print or save_payload."""
    password = os.environ.get("QA_ACCOUNT_PASSWORD")
    if not password:
        pytest.skip(f"account {os.environ.get('QA_ACCOUNT') or '(none)'} has no stored password: the API sign-in waits "
                    "for the tester (rule 9)")
    return {"identifier": os.environ.get("QA_ACCOUNT_IDENTIFIER"), "password": password}


def _secret_values() -> list[dict]:
    """The registry's identifiers and passwords plus the account values of this process, for masking (0.7.6)."""
    from scripts import account_mask
    alias = os.environ.get("QA_ACCOUNT") or "account"
    values = [{"alias": alias, "identifier": os.environ[k], **({"kind": "password"} if k.endswith("PASSWORD") else {})}
              for k in ("QA_ACCOUNT_IDENTIFIER", "QA_ACCOUNT_PASSWORD") if len(os.environ.get(k) or "") >= 3]
    return values + account_mask.load()


def _parse(part: dict | None):
    """A HAR body as JSON when it is JSON, else as text (base64 bodies decoded, collect_artifacts.body_text)."""
    from scripts.collect_artifacts import body_text
    text = body_text(part or {})
    try:
        return json.loads(text) if text else None
    except ValueError:
        return text


def _keep(entry: dict, wanted: dict, subject: str | None) -> bool:
    """A flow of the check's platform (and account): every wanted header matches; a readable bearer has the subject."""
    from scripts.api_token import jwt_claims, subject_ref
    headers = {h.get("name", "").lower(): h.get("value", "") for h in (entry.get("request") or {}).get("headers") or []}
    if any(headers.get(k) != v for k, v in wanted.items()):
        return False
    auth = headers.get("authorization", "")
    if subject and subject != "sub-unknown" and auth.lower().startswith("bearer "):
        claims = jwt_claims(auth.split(None, 1)[1].strip())
        return not claims.get("sub") or subject_ref(claims) == subject
    return True


def flows_since(since: str | None, host: str, mcp_factory=None, wanted: dict | None = None,
                subject: str | None = None) -> list[dict]:
    from scripts import account_mask
    from scripts.collect_artifacts import sanitize_har
    from scripts.proxy_ctl import _mcp
    start = since or (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    folder = Path(tempfile.mkdtemp(prefix="qa-flows-"))
    try:
        target = folder / "flows.har"
        with (mcp_factory or _mcp)() as client:
            answer = client.call("export_flows", {"format": "har", "path": str(target), "host_filter": host, "since": start})
        if answer.get("is_error") or not target.is_file():
            return []
        raw = json.loads(target.read_text(encoding="utf-8"))  # filtered before sanitizing: the bearer names the account
        log = raw.setdefault("log", {})
        log["entries"] = [e for e in log.get("entries") or [] if _keep(e, {k.lower(): v for k, v in (wanted or {}).items()}, subject)]
        target.write_text(json.dumps(raw), encoding="utf-8")
        sanitize_har(target)
        account_mask.mask_file(target, account_mask.load())  # identifiers never reach a test
        har = json.loads(target.read_text(encoding="utf-8"))
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    flows = []
    for entry in (har.get("log") or {}).get("entries") or []:
        request, response = entry.get("request") or {}, entry.get("response") or {}
        flows.append({"method": request.get("method"), "path": urlsplit(request.get("url", "")).path,
                      "status": response.get("status"), "started": entry.get("startedDateTime"),
                      "request": redact(_parse(request.get("postData")), _redact_keys()),
                      "response": redact(_parse(response.get("content")), _redact_keys())})
    return sorted(flows, key=lambda f: f["started"] or "")


NO_TRAFFIC = "no captured traffic"


@pytest.fixture
def captured():
    host = urlsplit(os.environ.get("QA_API_BASE_URL", "")).hostname or ""
    since = os.environ.get("QA_UI_STEP_AT")
    platform = os.environ.get("QA_PLATFORM") or "this platform"
    wanted = json.loads(os.environ.get("QA_FLOW_HEADERS") or "{}")
    subject = os.environ.get("QA_TOKEN_SUBJECT") or None

    def select(method: str | None = None, path: str | None = None) -> list[dict]:
        flows = flows_since(since, host, wanted=wanted, subject=subject)
        if not flows:  # nothing of this platform at all: no verdict on another platform's data
            pytest.skip(f"{NO_TRAFFIC} of {platform} since {since}: turn the app's debug proxy on, repeat the UI step "
                        "and run the check again")
        return [f for f in flows if (method is None or f["method"] == method.upper()) and (path is None or f["path"] == path)]
    return select


@pytest.fixture
def mock_payload(qa_case):
    def write(scenario: str, base=None, *, pointer: str | None = None, op: str = "set", value=None,
              shape_change: str | None = None, body=None, source: dict | None = None) -> dict:
        from scripts import mock_payloads
        run_dir = Path(qa_case["run_dir"] or ".")
        origin = {"kind": "api", **(source or {})}
        if body is not None:
            return mock_payloads.write(run_dir, scenario, body, origin, None, _redact_keys(), _secret_values(),
                                       writer="api executor (schema)")
        if base is None or pointer is None:
            raise ValueError("mock_payload needs the real response (base=) and the JSON pointer of the one subtree to change "
                             "(pointer=), or a body built from the schema (body=)")
        return mock_payloads.derive(run_dir, scenario, base, op, pointer, value, shape_change, origin, _redact_keys(),
                                    _secret_values(), writer="api executor")
    return write


@pytest.fixture
def save_payload(qa_case):
    def save(name: str, data) -> Path:
        run_dir = Path(qa_case["run_dir"] or ".")
        target = run_dir / "payloads" / "real" / f"{qa_case['case'] or 'api'}-{name}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        # a password under a key redact_keys does not name is masked by its value
        from scripts import account_mask
        clean = account_mask.mask_json(redact(data, _redact_keys()), _secret_values(), codes=False)[0]
        target.write_text(json.dumps(clean, indent=2), encoding="utf-8")
        return target
    return save
