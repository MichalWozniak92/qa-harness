"""pytest plugin of the API test framework (brief section 9, "API tests"; loaded by api_run.py with -p).

Fixtures:
- `api`: ApiClient from the wrapper's environment (base URL, static headers, borrowed token, consented writes).
- `qa_case`: the case, platform, account and the time of the UI step the state check follows (rule 59).
- `captured`: the app's own requests to the API host since the UI step, from Proxyman, sanitized (secret headers,
  queries and JSON fields redacted): `captured("PATCH", "/v1/me/notifications")` returns a list of
  {method, path, status, started, request, response} with parsed JSON bodies, oldest first.
- `save_payload`: writes a sanitized JSON body to `payloads/real/<case>-<name>.json` in the run folder as evidence.

The model writes the test (its assertion comes from the case's expected result and state check, rule 63); the runner
gives the observation. Tests never read the token or the keychain.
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

from scripts.api_client import ApiClient, redact

DEFAULT_REDACT = ["password", "token", "secret", "authorization", "cookie", "apikey", "api_key"]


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


def _parse(part: dict | None):
    """A HAR body as JSON when it is JSON, else as text (base64 bodies decoded, collect_artifacts.body_text)."""
    from scripts.collect_artifacts import body_text
    text = body_text(part or {})
    try:
        return json.loads(text) if text else None
    except ValueError:
        return text


def flows_since(since: str | None, host: str, mcp_factory=None) -> list[dict]:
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


@pytest.fixture
def captured():
    host = urlsplit(os.environ.get("QA_API_BASE_URL", "")).hostname or ""
    since = os.environ.get("QA_UI_STEP_AT")

    def select(method: str | None = None, path: str | None = None) -> list[dict]:
        return [f for f in flows_since(since, host) if (method is None or f["method"] == method.upper())
                and (path is None or f["path"] == path)]
    return select


@pytest.fixture
def save_payload(qa_case):
    def save(name: str, data) -> Path:
        run_dir = Path(qa_case["run_dir"] or ".")
        target = run_dir / "payloads" / "real" / f"{qa_case['case'] or 'api'}-{name}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(redact(data, _redact_keys()), indent=2), encoding="utf-8")
        return target
    return save
