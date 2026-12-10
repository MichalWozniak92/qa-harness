"""Jira Cloud REST client for harness scripts (no model, read only).

Step 0 (E5) showed that a scoped API token works only through the Atlassian API gateway
`https://api.atlassian.com/ex/jira/<cloudId>/...`; the cloud ID comes from `https://<site>/_edge/tenant_info`.
Credentials come from the keychain entry `qa-harness.<project_slug>.jira` (account = Atlassian e-mail).
This module never writes to Jira: it only sends GET requests and the read-only POST search endpoints.
"""
from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Iterator

from scripts import keychain
from scripts.common import HarnessError, direct_opener

GATEWAY = "https://api.atlassian.com/ex/jira/{cloud_id}"
READ_POSTS = {"/rest/api/3/search/jql", "/rest/api/3/search/approximate-count", "/rest/api/3/changelog/bulkfetch"}
USER_AGENT = "qa-harness/jira-read"
# Identity (0.7.5). Jira Cloud answers a search without valid credentials as the anonymous user: 200 with the issues
# anonymous may browse, usually none. A deployment's token with a hidden trailing byte got 200 and 0 issues from the
# count and the search, and only GET /myself showed it: 401 "Client must be authenticated to access this resource."
# The API gateway refuses a scoped token that lacks an endpoint's scope with 401 "Unauthorized; scope does not match":
# that token is known to the gateway, so a missing read:jira-user is not the anonymous case.
MYSELF = "/rest/api/3/myself"
SCOPE_MISSING = "scope does not match"


class Response:
    def __init__(self, status: int, body: bytes, headers: dict):
        self.status, self.body, self.headers = status, body, headers

    def json(self):
        return json.loads(self.body.decode("utf-8")) if self.body else None


def urllib_transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> Response:
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with direct_opener().open(request, timeout=timeout) as handle:
            return Response(handle.status, handle.read(), dict(handle.headers))
    except urllib.error.HTTPError as exc:
        with exc:  # an HTTPError holds the response body open until closed
            return Response(exc.code, exc.read() or b"", dict(exc.headers or {}))
    except urllib.error.URLError as exc:
        raise HarnessError(f"Jira is not reachable: {exc.reason}") from None


class JiraClient:
    def __init__(self, site: str, email: str, token: str, cloud_id: str | None = None,
                 transport: Callable = urllib_transport, sleep: Callable = time.sleep, timeout: float = 30):
        self.site = site.strip().removeprefix("https://").rstrip("/")
        self._auth = "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()
        self.transport, self.sleep, self.timeout = transport, sleep, timeout
        self.cloud_id = cloud_id or self.discover_cloud_id()
        self.bytes_received = 0
        self.requests = 0
        self.use_site = False  # plan B (step 0, E5): a classic API token works only on the site URL

    def discover_cloud_id(self) -> str:
        response = self.transport("GET", f"https://{self.site}/_edge/tenant_info", {"Accept": "application/json",
                                  "User-Agent": USER_AGENT}, None, self.timeout)
        data = response.json() if response.status == 200 else None
        if not data or not data.get("cloudId"):
            raise HarnessError(f"Cannot read the cloud ID of {self.site} (HTTP {response.status})")
        return data["cloudId"]

    @property
    def base(self) -> str:
        return f"https://{self.site}" if self.use_site else GATEWAY.format(cloud_id=self.cloud_id)

    def _send(self, method: str, path: str, params: dict | None = None, body: dict | None = None) -> Response:
        """One read on the current base URL, retried on 429 and 5xx."""
        if method not in {"GET", "POST"} or (method == "POST" and path not in READ_POSTS):
            raise HarnessError(f"{method} {path} is not a read call; harness scripts never write to Jira (rule 6)")
        url = self.base + path + ("?" + urllib.parse.urlencode(params, doseq=True) if params else "")
        headers = {"Authorization": self._auth, "Accept": "application/json", "User-Agent": USER_AGENT}
        payload = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            payload = json.dumps(body).encode()
        for attempt in range(4):
            response = self.transport(method, url, headers, payload, self.timeout)
            self.requests += 1
            self.bytes_received += len(response.body)
            if response.status == 429 or response.status >= 500:
                if attempt == 3:
                    break
                wait = float(response.headers.get("Retry-After") or 2 ** attempt)
                self.sleep(min(wait, 30))
                continue
            break
        return response

    def call(self, method: str, path: str, params: dict | None = None, body: dict | None = None, raw: bool = False):
        response = self._send(method, path, params, body)
        if response.status == 401 and not self.use_site:
            self.use_site = True  # a scoped token needs the gateway, a classic token the site URL
            try:
                return self.call(method, path, params, body, raw)
            except HarnessError:
                self.use_site = False
                raise
        if response.status == 401:
            raise HarnessError("Jira answered 401 on the API gateway and on the site URL: the keychain entry holds no valid "
                               "API token for this site (a scoped token needs Jira read scopes for the site)")
        if response.status >= 400:
            detail = ""
            try:
                data = response.json() or {}
                detail = "; ".join(data.get("errorMessages", []) + [f"{k}: {v}" for k, v in (data.get("errors") or {}).items()])
            except (ValueError, AttributeError):
                pass
            raise HarnessError(f"Jira {method} {path} failed with HTTP {response.status}{': ' + detail if detail else ''}")
        return response if raw else response.json()

    def identity(self) -> str:
        """Whom Jira takes the token for: GET /myself on the API gateway, then on the site URL (as `call` does).
        'user': an account answered. 'scope_missing': the gateway refused a scoped token for a missing scope (401
        "scope does not match") or Jira answered 403; the token is known, only read:jira-user is missing. 'anonymous':
        401 with any other answer on both URLs, so searches see what anonymous sees. No account data is kept."""
        answers = [self._send("GET", MYSELF)]
        if answers[0].status == 401 and not self.use_site:
            self.use_site = True
            answers.append(self._send("GET", MYSELF))
            if answers[-1].status != 200:
                self.use_site = False
        last = answers[-1]
        if last.status == 200:
            return "user"
        if any(a.status == 403 or (a.status == 401 and SCOPE_MISSING in a.body.decode("utf-8", "replace").lower())
               for a in answers):
            return "scope_missing"
        if last.status == 401:
            return "anonymous"
        raise HarnessError(f"Jira GET {MYSELF} failed with HTTP {last.status}")

    # --- endpoints ---------------------------------------------------------------------------------

    def search(self, jql: str, fields: list[str], page_size: int = 100) -> Iterator[dict]:
        """POST /search/jql with an explicit field list (default answers carry only id); pages by nextPageToken."""
        token = None
        while True:
            body = {"jql": jql, "fields": fields, "maxResults": page_size}
            if token:
                body["nextPageToken"] = token
            data = self.call("POST", "/rest/api/3/search/jql", body=body)
            for issue in data.get("issues", []):
                yield issue
            token = data.get("nextPageToken")
            if data.get("isLast", not token) or not token:
                return

    def approximate_count(self, jql: str) -> int:
        return int(self.call("POST", "/rest/api/3/search/approximate-count", body={"jql": jql})["count"])

    def issue(self, key: str, fields: list[str]) -> dict:
        return self.call("GET", f"/rest/api/3/issue/{urllib.parse.quote(key)}", params={"fields": ",".join(fields)})

    def comments(self, key: str, page_size: int = 100) -> list[dict]:
        found, start = [], 0
        while True:
            data = self.call("GET", f"/rest/api/3/issue/{urllib.parse.quote(key)}/comment",
                             params={"startAt": start, "maxResults": page_size, "orderBy": "created"})
            batch = data.get("comments", [])
            found += batch
            start += len(batch)
            if not batch or start >= int(data.get("total", start)):
                return found

    def changelog(self, keys: list[str], field_ids: list[str]) -> list[dict]:
        """POST /changelog/bulkfetch filtered to the given fields (step 0, E7)."""
        token, found = None, []
        while True:
            body = {"issueIdsOrKeys": keys, "fieldIds": field_ids, "maxResults": 1000}
            if token:
                body["nextPageToken"] = token
            data = self.call("POST", "/rest/api/3/changelog/bulkfetch", body=body)
            found += data.get("issueChangeLogs", [])
            token = data.get("nextPageToken")
            if not token:
                return found

    def fields(self) -> list[dict]:
        return self.call("GET", "/rest/api/3/field")

    def attachment(self, attachment_id: str) -> bytes:
        return self.call("GET", f"/rest/api/3/attachment/content/{urllib.parse.quote(str(attachment_id))}", raw=True).body


def field_id(fields: list[dict], name: str | None = None, schema_custom: str | None = None) -> str | None:
    for item in fields:
        custom = (item.get("schema") or {}).get("custom")
        if (schema_custom and custom == schema_custom) or (name and item.get("name", "").lower() == name.lower()):
            return item["id"]
    return None


def from_profile(data: dict, runner=None, transport: Callable = urllib_transport) -> JiraClient:
    """Client for the project's Jira with the keychain entry qa-harness.<slug>.jira."""
    tracker = data.get("tracker", {})
    if not tracker.get("site"):
        raise HarnessError("tracker.site is empty in the profile; set it in /qa-init")
    kwargs = {"runner": runner} if runner else {}
    email = keychain.read_account(data, "jira", **kwargs)
    token = keychain.read_secret(data, "jira", **kwargs)
    return JiraClient(tracker["site"], email, token, cloud_id=tracker.get("cloud_id") or None, transport=transport)
