"""mutation_probe.py: gate 17's probe of an automation's assertion (brief section 9, review of automation, point 2).

The new or changed flow runs once with a `qa-` rule in Proxyman that breaks the data its assertion depends on (a
different amount, an empty list, an HTTP 500 instead of a success), declared in the flow's header:

    # qa-mutation: status 500 GET https://api.example.com/v1/orders*
    # qa-mutation: status 200 GET https://api.example.com/v1/orders* body=payloads/mocked/empty-orders.json
    # qa-mutation-none: the asserted labels are static texts of the app bundle

The flow must FAIL, and in an assertion; a flow that still passes has an apparent assertion and goes back to its author
(gate 17 refuses it). A failure outside an assertion, or a rule that no request hit, is inconclusive.

Apps whose own HTTP client ignores the device proxy route it through a debug-menu proxy that may switch off at every app
start (each Maestro `launchApp`). The probe therefore runs a probe copy of the suite in the run folder in which the
project's proxy-on subflow (`automation.proxy_on_subflow`, relative to automation/maestro/) is inserted right after every
`launchApp`; the subflow reads `${QA_PROXY}` (`automation.proxy_host` per platform and Proxyman's port). The rule is
created through `proxyman_rules.py` (consent `proxyman-rule`, recorded and removed after the run), its proof read from
the flows it handled.

Usage: python3 qa.py automation probe <run> --case L-x --platform ios|android
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from scripts import automation_agent, automation_index, profile as profile_mod
from scripts.common import ROOT, HarnessError, iso, write_json_atomic

DEFAULT_PROXY_HOST = {"ios": "127.0.0.1", "android": "10.0.2.2"}
LAUNCH = re.compile(r"^-\s+launchApp\b")
TOP = re.compile(r"^-\s")


def insert_after_launch(text: str, subflow_ref: str) -> tuple[str, int]:
    """Insert `- runFlow: <subflow>` after every top-level launchApp command (and its block) of a Maestro file."""
    lines = text.splitlines()
    out: list[str] = []
    inserted, i = 0, 0
    after_separator = "---" not in [l.strip() for l in lines]
    while i < len(lines):
        line = lines[i]
        out.append(line)
        if line.strip() == "---":
            after_separator = True
        if after_separator and LAUNCH.match(line):
            j = i + 1
            while j < len(lines) and not TOP.match(lines[j]) and (lines[j].startswith((" ", "\t")) or not lines[j].strip()):
                out.append(lines[j])
                j += 1
            out.append(f"- runFlow: {subflow_ref}")
            inserted += 1
            i = j
            continue
        i += 1
    return "\n".join(out) + "\n", inserted


def probe_copy(root: Path, run_dir: Path, case_id: str, platform: str, subflow: str) -> tuple[Path, int]:
    """A copy of the suite with the proxy-on subflow after every launch; returns the copied flow and the insert count."""
    suite = Path(root) / automation_index.SUITE
    target = Path(run_dir) / "automation-probes" / f"{case_id}-{platform}" / "maestro"
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(suite, target, ignore=shutil.ignore_patterns(".DS_Store"))
    proxy_file = (target / subflow).resolve()
    if not proxy_file.is_file():
        raise HarnessError(f"automation.proxy_on_subflow {subflow} is not a file under {automation_index.SUITE}/")
    count = 0
    for path in target.rglob("*.y*ml"):
        if path.resolve() == proxy_file or path.name in {"config.yaml", "config.yml"}:
            continue
        ref = Path(os.path.relpath(proxy_file, path.parent)).as_posix()
        text, inserted = insert_after_launch(path.read_text(encoding="utf-8"), ref)
        if inserted:
            path.write_text(text, encoding="utf-8")
            count += inserted
    return target, count


def probe(run_dir: Path, case_id: str, platform: str, root: Path = ROOT, by: str = "superagent", runner=subprocess.run,
          mcp_factory=None) -> dict:
    from scripts import proxyman_rules
    run_dir, root = Path(run_dir).resolve(), Path(root)
    entry = automation_index.lookup(root, case_id)
    if entry is None:
        raise HarnessError(f"{case_id} has no automation in automation/index.json")
    out_path = run_dir / "automation-probes" / f"{case_id}-{platform}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    base = {"schema_version": 1, "case": case_id, "platform": platform, "flow": entry["path"], "flow_sha": entry.get("sha256"),
            "checked_at": iso()}
    mutation = entry.get("mutation")
    if not mutation:
        raise HarnessError(f"{entry['path']} has no '# qa-mutation:' or '# qa-mutation-none:' line (gate 17)")
    if mutation["kind"] == "none":
        data = dict(base, verdict="not_applicable", detail=mutation["reason"])
        write_json_atomic(out_path, data)
        return data
    data = profile_mod.load(root)
    cfg = automation_agent.settings(data)
    subflow = cfg.get("proxy_on_subflow")
    if not subflow:
        raise HarnessError("automation.proxy_on_subflow is not set: a subflow that turns the app's proxy on with ${QA_PROXY} "
                           "(the probe inserts it after every launchApp)")
    host = (cfg.get("proxy_host") or {}).get(platform) or DEFAULT_PROXY_HOST[platform]
    proxy = f"{host}:{(data.get('proxyman') or {}).get('port', 9090)}"
    copy, inserted = probe_copy(root, run_dir, case_id, platform, subflow)
    if not inserted:
        raise HarnessError("No launchApp found in the suite: the proxy-on subflow could not be inserted")
    flow = copy / Path(entry["path"]).relative_to(automation_index.SUITE)
    scenario = f"mut-{case_id.lower()}-{platform}"  # proxyman_rules: lowercase letters, digits and hyphens
    domain = urlsplit(mutation["url"].replace("*", "x")).hostname
    if domain:
        proxyman_rules.ssl_add(run_dir, domain, by, root, mcp_factory)
    rule = proxyman_rules.add(run_dir, scenario, mutation["kind"], mutation["url"], by, mutation.get("method") or "ANY",
                              mutation.get("status"), mutation.get("body"), case_id, root, mcp_factory)
    if not rule.get("enabled"):
        proxyman_rules.toggle(run_dir, scenario, True, by, root, mcp_factory)
    try:
        outcome = automation_agent.run_flow(run_dir, flow, platform, "probe", root, env={"QA_PROXY": proxy}, runner=runner,
                                            config=copy / "config.yaml")
        proof = proxyman_rules.proof(run_dir, scenario, case_id, platform, outcome["started"], outcome["ended"], root,
                                     mcp_factory)
    finally:
        proxyman_rules.remove(run_dir, scenario, by, root, mcp_factory)
    failure = outcome.get("failure") or {}
    hit = bool(proof.get("flows"))
    if outcome["passed"]:
        verdict, detail = "survived", "the flow passed with the rule on: the assertion does not depend on the broken data"
    elif failure.get("infrastructure"):
        verdict, detail = "inconclusive", (f"Maestro lost the target ({failure.get('cause')}): python3 qa.py automation "
                                           f"restart <run> --platform {platform}, then probe again")
    elif not hit:
        verdict, detail = "inconclusive", "no request hit the rule (proxy not active on the target, or a wrong URL pattern)"
    elif failure.get("in_assertion") and failure.get("in_final_assertion") is False:
        verdict, detail = "failed_elsewhere", (f"failed in {failure.get('command')} before the flow's '# Assert' section (a wait "
                                               "or check of the way there): the rule broke navigation, not the final assertion")
    elif failure.get("in_assertion"):
        verdict, detail = "killed_in_assertion", f"failed in {failure.get('command') or 'an assertion'}: {failure.get('message', '')}"
    else:
        verdict, detail = "failed_elsewhere", f"failed outside an assertion: {failure.get('command')} {failure.get('message', '')}"
    result = dict(base, verdict=verdict, detail=detail[:400], rule=rule["name"], mutation=mutation, proxy=proxy,
                  inserted_proxy_steps=inserted, junit=outcome["junit"], failure=failure, proof=proof.get("path"),
                  flows_hit=len(proof.get("flows") or []))
    write_json_atomic(out_path, result)
    return result
