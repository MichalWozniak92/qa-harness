"""env_check.py: readiness of the application's environment and test accounts before the first batch (gate 31).

- Services from `env_dependencies` of the run's environment in mode `real` or `sandbox` get their check: GET only,
  only on environments listed in the profile, never a production host (rule 8). `unavailable` blocks its cases
  at once; `proxyman_mock` is skipped (the mock answers). An http_get check sends the static `headers` of its
  profile entry (e.g. tenant context); a header that carries credentials skips the check (rule 9).
- Accounts named in the batch preconditions are looked up in `config/test-accounts.local.json` (identifiers and
  roles, no passwords). Without a profile endpoint for the user's role the check is the executor's first step after
  a normal login (brief section 8, rule 9).
- A failed service blocks the cases of its areas (all cases when it lists none) with what unblocks them; the rest
  runs (gate 31). `--apply` writes these BLOCKED statuses before the batch through qa.py state, marked
  `preset_source: envcheck`, and lifts the env check presets of cases it no longer blocks (the dependency answers
  now). Executed results, BLOCKED from executors and the tester's presets are never touched.
- Checks go straight to the service, never through the system proxy: a debugging proxy with SSL Proxying on the host
  (Proxyman, Charles) would fail TLS verification. A TLS verification error while a system proxy is set is reported as
  `intercepted` with a hint and blocks nothing.
"""
from __future__ import annotations

import ssl
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from scripts import profile as profile_mod
from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic
from scripts.jsonschema_lite import validate

ACCOUNTS = "config/test-accounts.local.json"
TIMEOUT = 10


def direct_opener() -> urllib.request.OpenerDirector:
    """An opener without proxies: neither the environment nor the macOS system proxy settings apply."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http_get(url: str, headers: dict | None = None, timeout: float = TIMEOUT) -> int:
    request = urllib.request.Request(url, method="GET", headers={"User-Agent": "qa-harness-env-check", **(headers or {})})
    try:
        with direct_opener().open(request, timeout=timeout) as response:  # noqa: S310 - only profile URLs
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code


def system_proxy(url: str) -> str | None:
    """The proxy the system (environment or macOS settings) names for this URL, if any."""
    parts = urlsplit(url)
    try:
        proxies = urllib.request.getproxies()
        if parts.hostname and urllib.request.proxy_bypass(parts.hostname):
            return None
    except Exception:  # noqa: BLE001 - proxy settings are a hint only
        return None
    return proxies.get(parts.scheme) or proxies.get("all")


def _tls_verify_error(exc: BaseException) -> bool:
    reason = getattr(exc, "reason", None)
    return (isinstance(exc, ssl.SSLCertVerificationError) or isinstance(reason, ssl.SSLCertVerificationError)
            or "CERTIFICATE_VERIFY_FAILED" in str(exc))


CREDENTIAL_HEADERS = {"authorization", "proxy-authorization", "cookie"}
CREDENTIAL_MARKERS = ("key", "token", "secret", "password", "session")


def _credential_header(headers: dict) -> str | None:
    for name in headers:
        lowered = name.lower()
        if lowered in CREDENTIAL_HEADERS or any(marker in lowered for marker in CREDENTIAL_MARKERS):
            return name
    return None


def _allowed(url: str, data: dict, environment: str | None, headers: dict | None = None) -> str | None:
    host = urlsplit(url).hostname or ""
    if urlsplit(url).scheme not in {"https", "http"}:
        return "only http(s) checks"
    credential = _credential_header(headers or {})
    if credential:
        return f"header {credential} carries credentials; secrets never go into the profile (rule 9)"
    if environment and profile_mod.is_production(environment, data):
        return "production environment"
    if any(marker and marker.lower() in host.lower() for marker in data.get("production_markers", [])):
        return f"host {host} matches a production marker (rule 8)"
    return None


def load_accounts(root: Path) -> list[dict]:
    path = Path(root) / ACCOUNTS
    if not path.is_file():
        return []
    data = read_json(path)
    return data.get("accounts", []) if isinstance(data, dict) else []


def check(run_dir: Path, root: Path = ROOT, getter=http_get, proxy_for=system_proxy) -> dict:
    from scripts import state
    run_dir = Path(run_dir)
    data = profile_mod.load(root)
    run = state.load(run_dir, "run.json", root)
    plan = state.load(run_dir, "plan.json", root)
    environment = run.get("environment")
    services, blocked = [], {}
    for dep in data.get("env_dependencies", []):
        if environment and dep["environment"] not in {environment, "*"}:
            continue
        check_spec = dep.get("check") or {}
        entry = {"service": dep["service"], "mode": dep["mode"], "owner": dep.get("owner", ""), "areas": dep.get("areas", []),
                 "http_status": None}
        if dep["mode"] == "unavailable":
            entry.update(status="failed", detail="marked unavailable in the profile")
        elif dep["mode"] == "proxyman_mock":
            entry.update(status="skipped", detail="answered by a Proxyman mock")
        elif check_spec.get("type") == "http_get" and check_spec.get("url"):
            headers = check_spec.get("headers") or {}
            refused = _allowed(check_spec["url"], data, environment, headers)
            if refused:
                entry.update(status="skipped", detail=f"not checked: {refused}")
            else:
                try:
                    code = getter(check_spec["url"], headers)
                    expected = check_spec.get("expect_status")
                    ok = code == expected if expected else 200 <= code < 400
                    entry.update(status="ok" if ok else "failed", http_status=code, detail=f"GET answered {code}")
                except (OSError, ValueError) as exc:
                    proxy = proxy_for(check_spec["url"]) if _tls_verify_error(exc) else None
                    if proxy:
                        host = urlsplit(check_spec["url"]).hostname
                        entry.update(status="intercepted", detail=(
                            f"TLS verification failed while the system proxy {proxy} is set ({str(exc)[:80]}); a debugging "
                            f"proxy likely intercepts {host}: turn off SSL Proxying for {host} (Proxyman, Charles) and "
                            "run envcheck again. No case is blocked for it."))
                    else:
                        entry.update(status="failed", detail=f"GET failed: {type(exc).__name__}: {str(exc)[:120]}")
        elif check_spec.get("type") == "postman_request":
            entry.update(status="skipped", detail="Postman request checks arrive with the API executor (build step 4)")
        else:
            entry.update(status="skipped", detail="no check defined")
        services.append(entry)
        if entry["status"] == "failed":
            areas = {a.lower() for a in entry["areas"]}
            for case in plan["cases"]:
                if not areas or (case.get("suite") or "").lower() in areas or areas & {l.lower() for l in case.get("labels", [])}:
                    blocked.setdefault(case["id"], {"id": case["id"], "reason": f"{dep['service']} is unavailable ({entry['detail']})",
                                                    "unblock": f"{dep['service']} answers its check; owner: {dep.get('owner') or 'unknown'}"})
    accounts = []
    registry = load_accounts(root)
    for account in registry:
        if account.get("environment") not in (None, environment):
            continue
        names = [n for n in (account.get("identifier"), account.get("alias")) if n]
        cases = [c["id"] for c in plan["cases"] if any(n in (c.get("preconditions") or "") + (c.get("data") or "") for n in names)]
        if cases:
            accounts.append({"alias": account.get("alias") or account.get("identifier"), "identifier": account.get("identifier", ""),
                             "role": account.get("role"), "status": "executor_first_step", "check": "executor_first_step",
                             "detail": "no profile endpoint: the executor confirms role and data state after a normal login",
                             "cases": cases})
    report = {"schema_version": 1, "run_id": run["run_id"], "environment": environment, "checked_at": iso(),
              "services": services, "accounts": accounts, "blocked_cases": list(blocked.values())}
    errors = validate(report, read_json(Path(root) / "config/env-check.schema.json"))
    if errors:
        raise HarnessError("env-check.json is invalid: " + "; ".join(errors[:5]))
    write_json_atomic(run_dir / "env-check.json", report)
    return report


def apply(run_dir: Path, report: dict, root: Path = ROOT) -> dict:
    """Gate 31: BLOCKED before the batch for the dependent cases, on every platform of the run; the env check presets
    of cases this report no longer blocks are lifted. A case with any other result (executed, BLOCKED from an executor,
    the tester's preset) keeps it and is listed in `kept`."""
    from scripts import state
    run_dir = Path(run_dir)
    services = [d["service"] for d in profile_mod.load(root).get("env_dependencies", [])]
    lifted = state.lift_presets(run_dir, {b["id"] for b in report["blocked_cases"]}, services, root)
    run = state.load(run_dir, "run.json", root)
    plan = state.load(run_dir, "plan.json", root)
    results = {(s["id"], s["platform"]): s for s in state.load(run_dir, "run-results.json", root)["scenarios"]}
    planned = {c["id"]: c["platforms"] for c in plan["cases"]}
    total, kept = 0, []
    for platform in run["platforms"]:
        items = []
        for blocked in report["blocked_cases"]:
            if platform not in planned.get(blocked["id"], []):
                continue
            scenario = results.get((blocked["id"], platform))
            if scenario and not state.is_envcheck_preset(scenario, services):
                kept.append({"id": blocked["id"], "platform": platform, "status": scenario["status"]})
                continue
            items.append(dict(blocked, status="BLOCKED"))
        if items:
            total += state.preset_results(run_dir, platform, items, root, source="envcheck")
    return {"preset": total, "lifted": lifted, "kept": kept}


def render(report: dict) -> str:
    lines = [f"Environment {report['environment']} checked {report['checked_at']}"]
    lines += [f"  {s['status']:<11} {s['service']} ({s['mode']}): {s['detail']}" for s in report["services"]]
    lines += [f"  account {a['alias']}: {a['detail']} ({len(a['cases'])} cases)" for a in report["accounts"]]
    lines += [f"  BLOCKED {b['id']}: {b['reason']}" for b in report["blocked_cases"]] or ["  No case is blocked (gate 31)."]
    return "\n".join(lines)
