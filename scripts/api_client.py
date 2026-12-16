"""api_client.py: the HTTP client of the API test framework, standard library only (decision 2026-12-01).

Used inside the pytest process that api_run.py starts. Configuration arrives in environment variables set by the
wrapper, never in the test code: `QA_API_BASE_URL`, `QA_API_HEADERS` (static, non-secret headers as JSON),
`QA_API_TOKEN` (borrowed session token, masked in output), `QA_API_WRITES` (JSON list of "METHOD /path-prefix" the
tester consented to in run.json), `QA_RUN_DIR`, `QA_CASE`, `QA_PLATFORM`, `QA_ACCOUNT`, `QA_UI_STEP_AT`, and for an
API sign-in of an account with a stored password `QA_ACCOUNT_IDENTIFIER` and `QA_ACCOUNT_PASSWORD` (0.7.6, masked).

Safety (brief section 9, rule 8): GET by default; a write method only when its method and path prefix are in
QA_API_WRITES; never a host that matches a production marker (the built-in ones and, since 0.7.6, the profile's from
`QA_API_PRODUCTION_MARKERS`, where "=example.com" names one exact host); every write is appended to `api-writes.jsonl` in the run
folder with the response status, so api_run.py records it as an external write (rule 60). Response bodies saved as
evidence are sanitized first (allowlist of keys is the test's job, redact_keys always apply).
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from scripts.common import direct_opener

PRODUCTION = ("prod", "production", "live")
DEFAULT_REDACT = ["password", "token", "secret", "authorization", "cookie", "apikey", "api_key"]
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


class ApiRefused(Exception):
    """A request the harness does not allow (write without consent, production host)."""


@dataclass
class Response:
    status: int
    headers: dict
    text: str
    elapsed_ms: int

    def json(self):
        return json.loads(self.text) if self.text else None


def _allowed_write(method: str, path: str, writes: list[str]) -> bool:
    for item in writes:
        m, _, prefix = item.partition(" ")
        if m.upper() == method and path.split("?")[0].startswith(prefix.strip() or "/"):
            return True
    return False


class ApiClient:
    def __init__(self, base_url: str, headers: dict | None = None, token: str | None = None, writes: list[str] | None = None,
                 run_dir: Path | None = None, case: str | None = None, timeout: float = 30, opener=None,
                 production_markers=PRODUCTION):
        from scripts.profile import is_production_host
        host = urlsplit(base_url).hostname or ""
        # the built-in markers always apply, the profile's (QA_API_PRODUCTION_MARKERS, an "=host" form included) on top
        if not host or is_production_host(host, [*PRODUCTION, *production_markers]):
            raise ApiRefused(f"{host or base_url!r} is not an allowed test host (rule 8)")
        self.base_url, self.headers, self.token = base_url.rstrip("/"), dict(headers or {}), token
        self.writes, self.run_dir, self.case, self.timeout = list(writes or []), run_dir, case, timeout
        self.opener = opener or direct_opener().open  # never through the system proxy Proxyman sets

    @classmethod
    def from_env(cls, env=None, opener=None) -> "ApiClient":
        env = env if env is not None else os.environ
        base = env.get("QA_API_BASE_URL")
        if not base:
            raise ApiRefused("QA_API_BASE_URL is not set: run the test through python3 qa.py api run")
        return cls(base, json.loads(env.get("QA_API_HEADERS") or "{}"), env.get("QA_API_TOKEN") or None,
                   json.loads(env.get("QA_API_WRITES") or "[]"), Path(env["QA_RUN_DIR"]) if env.get("QA_RUN_DIR") else None,
                   env.get("QA_CASE"), opener=opener,
                   production_markers=json.loads(env.get("QA_API_PRODUCTION_MARKERS") or "[]"))

    def request(self, method: str, path: str, query: dict | None = None, body=None, headers: dict | None = None) -> Response:
        method = method.upper()
        if not path.startswith("/"):
            raise ApiRefused("paths start with / (the base URL comes from the profile)")
        if method in WRITE_METHODS and not _allowed_write(method, path, self.writes):
            raise ApiRefused(f"{method} {path} needs the tester's consent for this run (run.json consents, api_write)")
        url = self.base_url + path + (("?" + urlencode(query)) if query else "")
        data = None if body is None else json.dumps(body).encode()
        merged = {"Accept": "application/json", **self.headers, **(headers or {})}
        if data is not None:
            merged.setdefault("Content-Type", "application/json")
        if self.token:
            merged["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(url, data=data, method=method, headers=merged)
        started = time.time()
        try:
            with self.opener(request, timeout=self.timeout) as answer:
                status, text, got = answer.status, answer.read().decode("utf-8", "replace"), dict(answer.headers)
        except urllib.error.HTTPError as err:
            with err:  # an HTTPError holds the response body open until closed
                status, text, got = err.code, err.read().decode("utf-8", "replace"), dict(err.headers or {})
        response = Response(status, got, text, int((time.time() - started) * 1000))
        if method in WRITE_METHODS:
            self._log_write(method, path, status, body)
        return response

    def _log_write(self, method: str, path: str, status: int, body=None) -> None:
        if self.run_dir is None:
            return
        line = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "case": self.case, "method": method,
                "path": path.split("?")[0], "status": status, "fields": written_fields(body)}
        with (Path(self.run_dir) / "api-writes.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line) + "\n")

    def get(self, path: str, **kwargs) -> Response:
        return self.request("GET", path, **kwargs)

    def patch(self, path: str, body=None, **kwargs) -> Response:
        return self.request("PATCH", path, body=body, **kwargs)

    def post(self, path: str, body=None, **kwargs) -> Response:
        return self.request("POST", path, body=body, **kwargs)

    def put(self, path: str, body=None, **kwargs) -> Response:
        return self.request("PUT", path, body=body, **kwargs)

    def delete(self, path: str, **kwargs) -> Response:
        return self.request("DELETE", path, **kwargs)


def written_fields(body) -> dict:
    """Top-level scalar fields of a write body: the project's state fields (`QA_API_STATE_FIELDS`) when it lists them,
    else every scalar field; never a redacted key or a key named like a password; identifiers, stored passwords (also
    the sign-in account's from `QA_ACCOUNT_PASSWORD`, 0.7.6) and codes masked (decision 2026-12-02)."""
    if not isinstance(body, dict):
        return {}
    wanted = json.loads(os.environ.get("QA_API_STATE_FIELDS") or "[]")
    keys = json.loads(os.environ.get("QA_API_REDACT_KEYS") or "[]") or ["password", "token", "secret", "authorization"]
    pattern = re.compile("|".join(re.escape(k) for k in [*keys, "password", "passwd"]), re.I)
    fields = {k: v for k, v in body.items() if isinstance(v, (bool, int, float, str, type(None))) and not pattern.search(k)
              and (not wanted or k in wanted)}
    from scripts import account_mask
    alias = os.environ.get("QA_ACCOUNT") or "account"
    own = [{"alias": alias, "identifier": os.environ[k], **({"kind": "password"} if k.endswith("PASSWORD") else {})}
           for k in ("QA_ACCOUNT_IDENTIFIER", "QA_ACCOUNT_PASSWORD") if len(os.environ.get(k) or "") >= 3]
    return account_mask.mask_json(fields, own + account_mask.load())[0]


def redact(value, keys: list[str]):
    """Replace values of sensitive keys anywhere in a JSON document (redact_keys from the profile)."""
    pattern = re.compile("|".join(re.escape(k) for k in keys), re.I) if keys else None
    if isinstance(value, dict):
        return {k: ("[REDACTED]" if pattern and pattern.search(k) else redact(v, keys)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, keys) for v in value]
    return value
