"""api_token.py: a session token borrowed from the app's own traffic for API state checks and API setup
(decision 2026-12-01; rules 9 and 59).

The application signs in through its identity provider; the harness has no password and never signs in. While a test
device runs the app with the proxy on, its requests to the API host carry `Authorization: Bearer <session token>`.
This module exports the recent flows of the API host from Proxyman into a private temporary folder (the export is
unredacted, step 0 D3), picks the newest bearer whose request headers match the account or platform filter and whose
JWT `exp` leaves enough time, deletes the export and returns the token in memory only. It is handed to the test
process as an environment variable by api_run.py and masked in every output; it never reaches the run folder, the
repository or a model. The refresh token is never used: with refresh-token rotation it would sign the app out.

Selection filter (`token_filter`; api_run.py filters the captured flows of a check with the same headers). With a
platform: the platform headers of `api.platform_headers` (e.g. the app's channel header per platform) plus the account's
`token_match` headers from `config/test-accounts.local.json`, either flat (`{"X-Header": "value"}`) or keyed by platform
(`{"android": {...}, "ios": {...}}`, the entry of the request's platform). Where a `token_match` header contradicts the
platform header, the platform header wins: the account is signed in on that platform now (one account, two phones). An
account's optional `token_subject` (the opaque `sub-xxxxxx` reference that `qa.py api tokens` prints) keeps only that
subject's tokens; without it, when a contradicting header was dropped and the matching tokens carry more than one
subject, no token is borrowed until the registry names the subject. Without a platform: the account's flat
`token_match` headers only.
"""
from __future__ import annotations

import base64
import json
import shutil
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from scripts.common import HarnessError

MIN_VALIDITY_S = 60
LOOKBACK_MIN = 60


class TokenUnavailable(HarnessError):
    """No valid borrowed token: the check is BLOCKED with this message (what unblocks it)."""


def jwt_claims(token: str) -> dict:
    try:
        payload = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        return {}


def subject_ref(claims: dict) -> str:
    """An opaque reference of the token's subject, to tell accounts apart without printing an identifier."""
    import hashlib
    sub = str(claims.get("sub") or "")
    return ("sub-" + hashlib.sha1(sub.encode()).hexdigest()[:6]) if sub else "sub-unknown"


def api_host(data: dict, environment: str | None) -> str:
    base = ((data.get("api") or {}).get("base_urls") or {}).get(environment or data.get("default_environment") or "")
    if not base:
        raise HarnessError(f"api.base_urls has no entry for environment {environment!r} (project profile)")
    return urlsplit(base).hostname or ""


def _lower(headers: dict) -> dict:
    return {str(k).lower(): v for k, v in (headers or {}).items()}


def by_platform(account: dict | None) -> bool:
    """True when the account's `token_match` is keyed by platform ({"android": {...}, "ios": {...}}), False when flat."""
    match = (account or {}).get("token_match") or {}
    if not isinstance(match, dict) or (any(isinstance(v, dict) for v in match.values())
                                       and not all(isinstance(v, dict) for v in match.values())):
        raise HarnessError(f"token_match of account {(account or {}).get('alias')!r} in config/test-accounts.local.json is "
                           "either headers ({\"X-Header\": \"value\"}) or one header set per platform "
                           "({\"android\": {...}, \"ios\": {...}})")
    return bool(match) and all(isinstance(v, dict) for v in match.values())


def token_filter(data: dict, platform: str | None, account: dict | None) -> dict:
    """What the request of the account's token carries: {"headers": {lowercase name: value}, "subject": the account's
    `token_subject` or None, "dropped": {name: value} of `token_match` headers the platform header overrode}.
    One filter for borrow, describe and the flow headers of api_run.py (module docstring)."""
    match = (account or {}).get("token_match") or {}
    keyed = by_platform(account)
    subject = (account or {}).get("token_subject") or None
    if not platform:
        return {"headers": {} if keyed else _lower(match), "subject": subject, "dropped": {}}
    headers = _lower(((data.get("api") or {}).get("platform_headers") or {}).get(platform) or {})
    extra = _lower(match.get(platform) or {}) if keyed else _lower(match)
    dropped = {k: v for k, v in extra.items() if k in headers and headers[k] != v}
    headers.update({k: v for k, v in extra.items() if k not in headers})
    return {"headers": headers, "subject": subject, "dropped": dropped}


def candidates(har: dict, wanted: dict, now: float | None = None, subject: str | None = None) -> list[dict]:
    """Bearer tokens in a HAR, newest first, with the time left and the matching filter (headers and, when given, the
    subject reference). Tokens stay in the entries."""
    now = now or time.time()
    found = []
    for entry in (har.get("log") or {}).get("entries") or []:
        headers = {h.get("name", "").lower(): h.get("value", "") for h in (entry.get("request") or {}).get("headers") or []}
        auth = headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            continue
        token = auth.split(None, 1)[1].strip()
        claims = jwt_claims(token)
        exp = claims.get("exp")
        found.append({"token": token, "started": entry.get("startedDateTime") or "", "exp": exp,
                      "seconds_left": int(exp - now) if isinstance(exp, (int, float)) else None,
                      "matches": all(headers.get(k) == v for k, v in wanted.items())
                      and (subject is None or subject_ref(claims) == subject), "subject": subject_ref(claims),
                      "headers": {k: headers.get(k) for k in wanted}})
    return sorted(found, key=lambda c: c["started"], reverse=True)


def _export(host: str, minutes: int, mcp_factory) -> dict:
    from scripts.proxy_ctl import _mcp
    folder = Path(tempfile.mkdtemp(prefix="qa-token-"))  # 0700, outside the run folder and the repository
    try:
        target = folder / "flows.har"
        since = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            with (mcp_factory or _mcp)() as client:
                answer = client.call("export_flows", {"format": "har", "path": str(target), "host_filter": host, "since": since})
        except Exception as exc:  # noqa: BLE001
            raise TokenUnavailable(f"Proxyman is not reachable ({exc}); start Proxyman and open the app with the proxy on") from None
        if answer.get("is_error") or not target.is_file():
            raise TokenUnavailable(f"Proxyman exported no flows of {host} in the last {minutes} minutes; open the app on "
                                   "the device with the proxy on and retry")
        return json.loads(target.read_text(encoding="utf-8"))
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def borrow(data: dict, environment: str | None, platform: str | None = None, account: dict | None = None,
           mcp_factory=None, now: float | None = None) -> dict:
    """The newest matching token with at least MIN_VALIDITY_S left. Raises TokenUnavailable with the unblocking step."""
    host = api_host(data, environment)
    settings = (data.get("api") or {}).get("token") or {}
    if settings.get("source", "proxyman_bearer") != "proxyman_bearer":
        raise HarnessError(f"api.token.source {settings.get('source')!r} is not supported by this build of the harness")
    wanted = token_filter(data, platform, account)
    alias = (account or {}).get("alias")
    if not platform and by_platform(account):
        raise TokenUnavailable(f"token_match of account {alias} names one header set per platform; give the platform of "
                               "the request (--platform)")
    found = candidates(_export(host, int(settings.get("lookback_minutes", LOOKBACK_MIN)), mcp_factory), wanted["headers"],
                       now, wanted["subject"])
    minimum = int(settings.get("min_validity_seconds", MIN_VALIDITY_S))
    # expired tokens of an account signed out earlier on that phone do not make the choice ambiguous
    subjects = sorted({c["subject"] for c in found if c["matches"] and (c["seconds_left"] or 0) >= minimum})
    if wanted["dropped"] and not wanted["subject"] and len(subjects) > 1:
        dropped = ", ".join(f"{k}: {v}" for k, v in wanted["dropped"].items())
        raise TokenUnavailable(f"The harness cannot tell which session token is account {alias}'s: its token_match "
                               f"({dropped}) gives way to the {platform} platform headers, and the matching traffic of "
                               f"{host} carries tokens of {len(subjects)} subjects ({', '.join(subjects)}); the tester adds "
                               "\"token_subject\" to the account in config/test-accounts.local.json, the account's subject "
                               f"reference as python3 qa.py api tokens <run> --platform {platform} shows it while only that "
                               "account is signed in there, then retry")
    valid = [c for c in found if c["matches"] and (c["seconds_left"] or 0) >= minimum]
    if not valid:
        who = (f"account {alias}" if account else f"platform {platform}") + \
            (f" (token_subject {wanted['subject']})" if wanted["subject"] else "")
        seen = sum(1 for c in found if c["matches"])
        raise TokenUnavailable(f"No valid session token of {who} in the recent traffic of {host} ({seen} matching, all "
                               "expired or too close to expiry); open the app on that device with the proxy on, pull to "
                               "refresh or reopen a screen that calls the API, then retry")
    best = valid[0]
    return {"token": best["token"], "seconds_left": best["seconds_left"], "subject": best["subject"], "seen_at": best["started"]}


def describe(data: dict, environment: str | None, platform: str | None = None, account: dict | None = None,
             mcp_factory=None, now: float | None = None) -> list[dict]:
    """`qa.py api tokens`: what the recent traffic offers, without any token value."""
    host = api_host(data, environment)
    wanted = token_filter(data, platform, account)
    return [{k: v for k, v in c.items() if k != "token"}
            for c in candidates(_export(host, LOOKBACK_MIN, mcp_factory), wanted["headers"], now, wanted["subject"])][:20]
