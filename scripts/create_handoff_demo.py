"""Synthetic, product-neutral demo of the HTML run report and its check (brief section 12, gate 11).

Builds an issue folder `task-ACME-12/` for an "Example app" with a parent run (its report generated first) and a
retest run that holds every kind of row the report shows: one case on two platforms, requirement and extended
results, a FAIL with a defect draft and failure interpretation, BLOCKED with what unblocks it (from the executor
result), INCONCLUSIVE with an open question, NOT_RUN, a Mocked FE row that is UI only (rule 59), an API row, an
imported row whose evidence stays in the parent run, open risks, a risk acceptance, a rejected finding and a Jira
comment draft written from config/qa-comment-template.md. Images are generated (standard library only); nothing is
read from real runs. The report of the retest run is generated and checked: the demo is green. With
`--missing-evidence` one PASS screenshot is deleted before generation, so the check must fail.

Usage: python3 scripts/create_handoff_demo.py [--output NEW_DIR] [--missing-evidence]
"""
from __future__ import annotations

import argparse
import json
import os
import struct
import sys
import zlib
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import handoff_check, handoff_gallery, profile as profile_mod, run_folder  # noqa: E402
from scripts.common import ROOT, HarnessError, dumps, iso  # noqa: E402

ISSUE = "ACME-12"
PARENT = "20261201T090000Z-0a01"
RUN = "20261202T100000Z-0b02"
BUILD = "1.4.0 (412) abc1234"
MISSING = f"screenshots/L-0a0001-{RUN}-android-toggles.png"


def png(width: int, height: int, top: tuple[int, int, int], bottom: tuple[int, int, int]) -> bytes:
    """A small two-band RGB image: an illustration, not a product screenshot."""
    rows = b"".join(b"\x00" + bytes(top if y < height // 3 else bottom) * width for y in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def _write(path: Path, data: bytes | str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_text(data, encoding="utf-8")


def _tree(*labels: str) -> str:
    return dumps({"synthetic": True, "nodes": [{"role": "switch", "label": label, "value": "on"} for label in labels]})


def _row(case_id: str, platform: str, title: str, status: str, **fields) -> dict:
    row = {"id": case_id, "platform": platform, "title": title, "classification": "requirement", "status": status,
           "status_source": "verifier", "final": True, "data_mode": "Live", "assertion_scope": "ui", "evidence": [],
           "executed_by": "agent", "build": BUILD}
    row.update(fields)
    return row


def _results(run_id: str, scenarios: list[dict], **fields) -> dict:
    data = {"schema_version": 2, "revision": 1, "run_id": run_id, "issue": ISSUE,
            "issue_title": "Example app: notification settings", "scope": "Synthetic demo of the run report; no "
            "application was tested", "test_plan": None,
            "requirements": [
                {"id": "ACME-12-AC1", "title": "Settings shows the three notification toggles", "source": "ACME-12 description, AC1"},
                {"id": "ACME-12-AC2", "title": "Turning a toggle off is saved", "source": "ACME-12 description, AC2"},
                {"id": "ACME-12-AC3", "title": "Toggles keep their state after signing in again", "source": "ACME-12 comment, AC3"}],
            "context": [], "timing": {"actual": "Not recorded", "estimated": "Not recorded"}, "limitations": [],
            "open_risks": [], "scenarios": scenarios}
    data.update(fields)
    return data


def _parent(base: Path) -> Path:
    run = base / PARENT
    shot, tree = f"screenshots/L-0a0005-{PARENT}-android-relogin.png", f"a11y/L-0a0005-{PARENT}-android-relogin.json"
    _write(run / shot, png(60, 100, (21, 44, 70), (238, 243, 250)))
    _write(run / tree, _tree("Order updates", "Promotions", "Reminders"))
    row = _row("L-0a0005", "android", "Toggles keep their state after signing in again", "PASS",
               requirement_id="ACME-12-AC3", evidence=[shot, tree], priority="P1")
    _write(run / "run-results.json", dumps(_results(PARENT, [row], open_risks=["Tablet layouts were not covered."])))
    _write(run / "risk-acceptance.json", dumps({"schema_version": 1, "revision": 1, "acceptances": []}))
    return run


def _comment(run: str) -> str:
    return f"""## Outcome and conditions
**QA result:** FAIL
**Device/Browser:** iPhone (example), iOS 18.1; Pixel (example), Android 15
**Environment:** staging
**Build:** {BUILD}
**Testing run:** {run}
**Account:** customer A
**Configuration:** English, default feature flags
**Data:** Live; L-0a0003 on iOS used Mocked FE

## Task tags and platforms
Task tags: mobile, ios, android
iOS: INCONCLUSIVE - L-0a0004 waits for a product answer
Android: FAIL - L-0a0002 Order updates turns back on (`L-0a0002-{run}-android-reopened.png`)
API: PASS - L-0a0006 (`L-0a0006-{run}-api-pytest.xml`)

## Requirements
- ACME-12-AC1 Settings shows the three notification toggles: PASS on iOS and Android
- ACME-12-AC2 Turning a toggle off is saved: PASS on iOS, FAIL on Android (ACME-31)
- ACME-12-AC3 Toggles keep their state after signing in again: PASS on Android (run {PARENT})

### Requirement failure: Order updates turns back on after reopening Settings on Android
**Expected:** Order updates stays off after Settings is reopened (ACME-12-AC2)
1. Open Account.
2. Open Settings.
3. Turn Order updates off.
4. Reopen Settings.

**Actual:** Order updates is on again, 2 of 2 attempts (`L-0a0002-{run}-android-reopened.png`)
Assertion target: the Order updates switch state after Settings is reopened
Requirement source: ACME-12-AC2
Evidence boundary: the screenshot and the accessibility tree show the switch state; the API state check failed too
Contradiction check: no feature flag or account setting turns the switch back on

## Extended test plan
- Promotions toggle with a mocked settings response: PASS on iOS (Mocked FE, UI only); BLOCKED on Android
- Settings API returns the saved values: PASS on API

## Mocked FE and limitations
L-0a0003 on iOS used a mocked settings response because the staging settings service was unavailable; the backend saving of Promotions was not checked.

## Open risks
- Tablet layouts were not covered: no tablet was available.
- Push delivery depends on the example.com push service, which staging stubs.

## Attachments
- `L-0a0002-{run}-android-reopened.png` - Android: Order updates is on again after reopening Settings
- `L-0a0001-{run}-ios-toggles.png` - iOS: the three toggles

## Time
Estimated execution time: 40 min (8 rows x 5 min)
Actual execution time: 52 min, including the API state checks
"""


def _defect(run: str) -> str:
    return f"""# Notification settings: Order updates switch turns back on after reopening Settings

## Environment
- Build: {BUILD}
- Device: Pixel (example), Android 15
- Backend: staging

## Steps to reproduce
1. Sign in as customer A.
2. Open Account.
3. Open Settings.
4. Turn Order updates off.
5. Close Settings.
6. Open Settings.

## Expected result
Order updates stays off after Settings is reopened (ACME-12-AC2).
Classification: Requirement

## Actual result
Order updates is on again after Settings is reopened, 2 of 2 attempts.

## User impact
Customers who turn order updates off keep receiving them. Workaround: none.

## Attachments
- screenshots/L-0a0002-{run}-android-reopened.png
"""


def build(output: Path, root: Path = ROOT, missing_evidence: bool = False) -> dict[str, Path]:
    """Write the demo issue folder under `output` (a new folder) and generate the parent run's report."""
    output = Path(output)
    if output.exists():
        raise HarnessError(f"{output} exists; the demo writes into a new folder")
    old = os.umask(0o077)
    try:
        output.mkdir(parents=True)
        base = output / f"task-{ISSUE}"
        rejected = output / "docs" / "rejected-findings.jsonl"
        _write(rejected, "".join(json.dumps(r) + "\n" for r in [
            {"issue": ISSUE, "title": "Toggle labels use title case", "reason": "Matches the design system",
             "rejected_by": "Tester", "rejected_at": "2026-12-02T11:00:00Z", "case": "L-0a0001", "platform": "ios",
             "fingerprint": "f00dfeed00000001"},
            {"issue": "ACME-99", "title": "Another issue's finding", "reason": "Out of scope"}]))
        parent = _parent(base)
        handoff_gallery.generate(parent, root, rejected)
        run = base / f"retest_{PARENT}_{RUN}"
        files = {}
        for case_id, platform, label, colors in [
                ("L-0a0001", "ios", "toggles", ((21, 44, 70), (238, 243, 250))),
                ("L-0a0001", "android", "toggles", ((18, 91, 187), (238, 243, 250))),
                ("L-0a0002", "ios", "saved", ((24, 85, 54), (218, 241, 228))),
                ("L-0a0002", "android", "reopened", ((138, 37, 37), (251, 226, 226))),
                ("L-0a0003", "ios", "promotions", ((109, 76, 11), (255, 245, 217)))]:
            name = f"{case_id}-{RUN}-{platform}-{label}"
            files[(case_id, platform, "shot")] = f"screenshots/{name}.png"
            files[(case_id, platform, "tree")] = f"a11y/{name}.json"
            _write(run / f"screenshots/{name}.png", png(60, 100, *colors))
            _write(run / f"a11y/{name}.json", _tree("Order updates", "Promotions", "Reminders"))
        junit = f"junit/L-0a0001-{RUN}-android-maestro.xml"
        _write(run / junit, '<testsuite name="settings" tests="1" failures="0"><testcase name="L-0a0001 toggles" '
                            'classname="settings"/></testsuite>\n')
        api_junit = f"junit/L-0a0006-{RUN}-api-pytest.xml"
        _write(run / api_junit, '<testsuite name="api" tests="1" failures="0"><testcase name="L-0a0006 settings" '
                                'classname="api"/></testsuite>\n')
        for platform, status in (("ios", "PASS"), ("android", "FAIL")):
            _write(run / f"state-checks/L-0a0002-{platform}-state.json",
                   dumps({"status": status, "checked_at": "2026-12-02T10:20:00Z", "record": "settings.order_updates"}))
        f = files
        scenarios = [
            _row("L-0a0001", "ios", "Settings shows the three toggles", "PASS", requirement_id="ACME-12-AC1", priority="P0",
                 evidence=[f["L-0a0001", "ios", "shot"], f["L-0a0001", "ios", "tree"]], expected="Order updates, "
                 "Promotions and Reminders are shown", timing={"minutes": 4.5}),
            _row("L-0a0001", "android", "Settings shows the three toggles", "PASS", requirement_id="ACME-12-AC1",
                 priority="P0", executed_by="maestro", evidence=[f["L-0a0001", "android", "shot"], junit],
                 automation_status="full", timing={"minutes": 2.0}),
            _row("L-0a0002", "ios", "Turning Order updates off saves it", "PASS", requirement_id="ACME-12-AC2",
                 priority="P1", executed_by="tester", assertion_scope="ui+state", checked_scope="ui+state",
                 state_check={"status": "PASS", "record": "settings.order_updates"},
                 evidence=[f["L-0a0002", "ios", "shot"], "state-checks/L-0a0002-ios-state.json"]),
            _row("L-0a0002", "android", "Turning Order updates off saves it", "FAIL", requirement_id="ACME-12-AC2",
                 priority="P1", assertion_scope="ui+state", checked_scope="ui",
                 state_check={"status": "FAIL", "record": "settings.order_updates", "reason": "order_updates is true"},
                 evidence=[f["L-0a0002", "android", "shot"], f["L-0a0002", "android", "tree"],
                           "state-checks/L-0a0002-android-state.json"],
                 observed="Order updates is on again after Settings is reopened", reason="The saved value is not kept",
                 defects=[{"jira_key": "ACME-31"}], retest_of="ACME-30", timing={"minutes": 6.0}),
            _row("L-0a0003", "ios", "Promotions toggle with a mocked settings response", "PASS", classification="extended",
                 data_mode="Mocked FE", assertion_scope="ui+state", checked_scope="ui",
                 mock={"fixture": "settings-promotions-off.json", "reason": "The staging settings service was unavailable",
                       "backend_limits": "Saving Promotions on the backend is not verified"},
                 evidence=[f["L-0a0003", "ios", "shot"], f["L-0a0003", "ios", "tree"]]),
            _row("L-0a0003", "android", "Promotions toggle with a mocked settings response", "BLOCKED",
                 classification="extended", reason="The proxy rule for Android is not available yet"),
            _row("L-0a0004", "ios", "Reminders toggle follows the system setting", "INCONCLUSIVE",
                 requirement_id="ACME-12-AC2", subtype="clarification_needed", reason="The requirement does not say "
                 "what happens when system notifications are off", open_questions=[
                     "Should Reminders show as off when system notifications are off?"]),
            _row("L-0a0004", "android", "Reminders toggle follows the system setting", "NOT_RUN",
                 requirement_id="ACME-12-AC2", subtype="over_time", reason="Cut at the time box; risk recorded"),
            _row("L-0a0005", "android", "Toggles keep their state after signing in again", "PASS",
                 requirement_id="ACME-12-AC3", status_source="imported", imported_from=PARENT, priority="P1",
                 evidence=[f"screenshots/L-0a0005-{PARENT}-android-relogin.png"]),
            _row("L-0a0006", "api", "Settings API returns the saved values", "PASS", classification="extended",
                 executed_by="api-framework", evidence=[api_junit]),
        ]
        verdict = {"status": "FAIL", "computed_at": "2026-12-02T11:30:00Z",
                   "platforms": {"ios": "INCONCLUSIVE", "android": "FAIL", "api": "PASS"},
                   "requirements": {"ACME-12-AC1": "PASS", "ACME-12-AC2": "FAIL", "ACME-12-AC3": "PASS"}, "p0": "PASS",
                   "reasons": ["ACME-12-AC2 failed on Android (L-0a0002)", "L-0a0004 on iOS waits for a product answer"],
                   "imported": 1}
        results = _results(RUN, scenarios, verdict=verdict, parent_run_id=PARENT, context=[
            {"label": "iOS device", "value": "iPhone (example), iOS 18.1", "verification": "verified"},
            {"label": "Android device", "value": "Pixel (example), Android 15", "verification": "verified"},
            {"label": "Environment", "value": "staging", "verification": "stated_by_tester"},
            {"label": "Build", "value": BUILD, "verification": "verified"},
            {"label": "Account", "value": "customer A", "verification": "unverified"}],
            timing={"estimated": "40 min (8 rows x 5 min)", "actual": "52 min, including the API state checks"},
            limitations=["Mocked FE rows prove frontend behaviour only."],
            open_risks=["Tablet layouts were not covered: no tablet was available.",
                        "Push delivery depends on the example.com push service, which staging stubs."])
        _write(run / "run-results.json", dumps(results))
        _write(run / "risk-acceptance.json", dumps({"schema_version": 1, "revision": 2, "acceptances": [
            {"risk": "Tablet layouts are not covered in this release", "scope": {"cases": ["L-0a0001"], "platforms": ["android"]},
             "accepted_by": "Product owner (example)", "accepted_at": "2026-12-02T11:40:00Z",
             "link": "https://example.com/acme/ACME-12#comment-1"}]}))
        _write(run / "results/exec-android-b2.json", dumps({
            "schema_version": 1, "run_id": RUN, "batch": 2, "executor": "exec-android", "platform": "android",
            "device": {"name": "Pixel (example)", "os_version": "15", "build": BUILD},
            "cases": [{"id": "L-0a0003", "status": "BLOCKED", "reason": "The proxy rule for Android is not available yet",
                       "unblock": "A proxy rule for the settings response on Android (build step 8)",
                       "executed_by": "agent", "attempts": [], "evidence": []}],
            "returned": [], "carry_over": [], "usage": {"minutes": 3}}))
        _write(run / "clarification-questions.md", "# Clarification questions\n\n## Product owner\n\n1. Should Reminders "
                                                   "show as off when system notifications are off? Affects L-0a0004 "
                                                   "(ACME-12-AC2); unblocks its expected result.\n")
        _write(run / "defect-handoff/bug-draft.md", _defect(RUN))
        _write(run / "tracker-handoff/comment.md", _comment(RUN))
        if missing_evidence:
            (run / MISSING).unlink()
    finally:
        os.umask(old)
    return {"output": output, "run": run, "parent": parent, "rejected": rejected}


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, help="New folder for the demo (default: <artifact_root>/handoff-demo/<time>)")
    parser.add_argument("--missing-evidence", action="store_true", help="Delete one PASS screenshot: the check must fail")
    args = parser.parse_args(argv)
    try:
        output = args.output or (run_folder.artifact_root(root, profile_mod.load(root, require_project=False))
                                 / "handoff-demo" / iso().replace(":", "").replace("-", ""))
        paths = build(output, root, args.missing_evidence)
        report = handoff_gallery.generate(paths["run"], root, paths["rejected"])
        problems = handoff_check.check(paths["run"], root, report.name, paths["rejected"])
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"Report: {report / 'index.html'}")
    if problems:
        print(f"handoff-check: {len(problems)} problem(s)")
        print("\n".join(f"- {p}" for p in problems))
    else:
        print("handoff-check: green")
    expected = bool(problems) == args.missing_evidence
    print("As expected for this demo." if expected else "Unexpected check result for this demo.")
    return 0 if expected else 1


if __name__ == "__main__":
    raise SystemExit(main())
