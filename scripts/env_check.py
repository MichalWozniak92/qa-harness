"""env_check.py: readiness of the application's environment and test accounts before the first batch (gate 31).

- Services from `env_dependencies` of the run's environment in mode `real` or `sandbox` get their check: GET only,
  only on environments listed in the profile, never a production host (rule 8). `unavailable` blocks its cases
  at once; `proxyman_mock` is skipped (the mock answers).
- Accounts named in the batch preconditions are looked up in `config/test-accounts.local.json` (identifiers and
  roles, no passwords). Without a profile endpoint for the user's role the check is the executor's first step after
  a normal login (brief section 8, rule 9).
- A failed service blocks the cases of its areas (all cases when it lists none) with what unblocks them; the rest
  runs (gate 31). `--apply` writes these BLOCKED statuses before the batch through qa.py state.
"""
from __future__ import annotations

import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from scripts import profile as profile_mod
from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic
from scripts.jsonschema_lite import validate

ACCOUNTS = "config/test-accounts.local.json"
TIMEOUT = 10


def http_get(url: str, timeout: float = TIMEOUT) -> int:
    request = urllib.request.Request(url, method="GET", headers={"User-Agent": "qa-harness-env-check"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - only profile URLs
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code


def _allowed(url: str, data: dict, environment: str | None) -> str | None:
    host = urlsplit(url).hostname or ""
    if urlsplit(url).scheme not in {"https", "http"}:
        return "only http(s) checks"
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


def check(run_dir: Path, root: Path = ROOT, getter=http_get) -> dict:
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
            refused = _allowed(check_spec["url"], data, environment)
            if refused:
                entry.update(status="skipped", detail=f"not checked: {refused}")
            else:
                try:
                    code = getter(check_spec["url"])
                    expected = check_spec.get("expect_status")
                    ok = code == expected if expected else 200 <= code < 400
                    entry.update(status="ok" if ok else "failed", http_status=code, detail=f"GET answered {code}")
                except (OSError, ValueError) as exc:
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


def apply(run_dir: Path, report: dict, root: Path = ROOT) -> int:
    """Gate 31: BLOCKED before the batch for the dependent cases, on every platform of the run."""
    from scripts import state
    if not report["blocked_cases"]:
        return 0
    run = state.load(Path(run_dir), "run.json", root)
    plan = state.load(Path(run_dir), "plan.json", root)
    planned = {c["id"]: c["platforms"] for c in plan["cases"]}
    total = 0
    for platform in run["platforms"]:
        items = [dict(b, status="BLOCKED") for b in report["blocked_cases"] if platform in planned.get(b["id"], [])]
        if items:
            total += state.preset_results(Path(run_dir), platform, items, root)
    return total


def render(report: dict) -> str:
    lines = [f"Environment {report['environment']} checked {report['checked_at']}"]
    lines += [f"  {s['status']:<7} {s['service']} ({s['mode']}): {s['detail']}" for s in report["services"]]
    lines += [f"  account {a['alias']}: {a['detail']} ({len(a['cases'])} cases)" for a in report["accounts"]]
    lines += [f"  BLOCKED {b['id']}: {b['reason']}" for b in report["blocked_cases"]] or ["  No case is blocked (gate 31)."]
    return "\n".join(lines)
