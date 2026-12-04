"""Publication of an accepted change list to testomat.io (brief section 10, steps 3-5; rules 6 and 60; gate 20).

Only after the tester accepted the change list (`qa.py state consent <run> --action testomatio-publish --scope
"all"|"L-x,L-y"`), from the superagent and with the tester confirming the command:

1. the target comes from the profile (`testomatio.publish_target`: the project, or a sandbox test project whose key is
   the project's own keychain entry `qa-harness.<slug>.testomat-sandbox`, decision 2026-12-02);
2. a fresh pull of the target is compared with the baseline pulled at task start; a case changed upstream in the
   meantime is held back and shown to the tester with both versions, never overwritten (gate 20);
3. the published view of the accepted drafts (`testcase_files.public_text`: Basis, Automation, Setup, Preconditions,
   Data, steps, expected result) is written into a temporary folder named after the root suite and pushed with
   `check-tests push --update-ids` (the step 2 check: the folder becomes the root suite, IDs are written back);
4. a verifying read pulls the target again and checks every pushed ID and title;
5. the IDs go to `testcases/id-map.json` and the drafts to the project's `testcases/` (project target only; a sandbox
   keeps its IDs in the run folder), every step recorded in `run.json` `external_writes` with an idempotency key
   (rule 60).

`delete_sandbox` removes what a run published to the sandbox and checks the deletion by reading.

Usage: python3 qa.py testomat publish <run>; python3 qa.py testomat delete-sandbox <run>
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

from scripts import profile as profile_mod, state, testcase_files, testomat
from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic, write_text_atomic

CONSENT = "testomatio-publish"
TEST_BLOCK = re.compile(r"(<!-- test\b.*?-->)", re.S)
SUITE_ID = re.compile(r"(@S[0-9a-f]{8})\b")


def accepted_items(run: dict, changes: dict) -> list[dict]:
    consents = [c for c in run.get("consents", []) if c["action"] == CONSENT]
    if not consents:
        raise HarnessError("No acceptance of the change list in run.json: the tester accepts it first "
                           f"(qa.py state consent <run> --action {CONSENT} --scope all|L-x,...; rule 6, gate 20)")
    scope = consents[-1]["scope"].strip()
    items = [i for i in changes["items"] if i["kind"] in {"new", "update"}]
    if scope.lower() == "all":
        return items
    wanted = {s.strip() for s in re.split(r"[,\s]+", scope) if s.strip()}
    unknown = wanted - {i["id"] for i in changes["items"]}
    if unknown:
        raise HarnessError(f"The acceptance names items that are not on the change list: {', '.join(sorted(unknown))}")
    return [i for i in items if i["id"] in wanted]


def _root_suite(data: dict) -> str:
    return (data.get("testomatio") or {}).get("root_suite") or data.get("project_name") or "QA"


def build_push_folder(run_dir: Path, items: list[dict], root_suite: str) -> tuple[Path, dict[str, list[str]]]:
    """One Markdown file per suite in <run>/testomat-push/<root suite>/; returns the folder and the case order per file."""
    base = Path(run_dir) / "testomat-push"
    if base.exists():
        shutil.rmtree(base)
    folder = base / re.sub(r"[^A-Za-z0-9 ._-]+", "-", root_suite).strip() or "QA"
    folder.mkdir(parents=True)
    order: dict[str, list[str]] = {}
    texts: dict[str, list[str]] = {}
    for item in items:
        # testomat.io gets the published view: Basis, Automation, Setup, Preconditions, Data, steps and the
        # expected result; the harness fields stay in the project's case file (tester, 2026-12-04)
        draft = testcase_files.public_text((Path(run_dir) / item["draft"]).read_text(encoding="utf-8"))
        if item.get("testomat_id"):
            # check-tests updates a test in place only when its block carries the test's ID; without it every update
            # became a new test next to the old one (0.5.9, found on the first project's rework publication)
            draft = draft.replace("<!-- test\n", f"<!-- test\nid: {item['testomat_id']}\n", 1)
        # check-tests push takes only **/*.test.md without --files (step 5 demo: a .md file pushed nothing, exit 0)
        name = re.sub(r"[^a-z0-9]+", "-", item["suite"].lower()).strip("-") + ".test.md"
        if name not in texts:
            texts[name] = [draft.strip()]
        else:  # one suite header per file: keep only the test block of later drafts
            texts[name].append(draft[draft.index("<!-- test"):].strip())
        order.setdefault(name, []).append(item["id"])
    for name, parts in texts.items():
        write_text_atomic(folder / name, "\n\n".join(parts) + "\n", mode=0o600)
    return folder, order


def read_ids(folder: Path, order: dict[str, list[str]]) -> dict[str, str]:
    """Test IDs check-tests wrote back, matched to the local IDs by block order."""
    found = {}
    for name, case_ids in order.items():
        blocks = TEST_BLOCK.findall((folder / name).read_text(encoding="utf-8"))
        for case_id, block in zip(case_ids, blocks):
            match = testomat.TEST_ID.search(block)
            if match:
                found[case_id] = match.group(1)
    return found


def _write(run_dir: Path, key: str, status: str, target: str, result: str | None = None) -> None:
    state.external_write(run_dir, key, "testomatio", "publish" if not key.endswith(":delete") else "delete",
                         target, status, result)


def publish(run_dir: Path, root: Path = ROOT, runner=subprocess.run, cred_runner=None) -> dict:
    run_dir = Path(run_dir).resolve()
    data = profile_mod.load(root)
    run = state.load(run_dir, "run.json", root)
    changes_path = run_dir / "testcase-changes.json"
    if not changes_path.is_file():
        raise HarnessError("No change list: python3 qa.py maintenance changes <run>")
    items = accepted_items(run, read_json(changes_path))
    if not items:
        return {"published": [], "held_back": [], "note": "nothing accepted to publish"}
    target = testomat.publish_target(data)
    key = f"testomatio:{run['run_id']}:{target}"
    _write(run_dir, key, "planned", target)
    held = []
    updates = [i for i in items if i.get("testomat_id")]
    if updates:
        baseline = run_dir / "testomat-baseline"
        if not baseline.is_dir():
            raise HarnessError("Updates need the baseline pulled at task start (qa.py testomat pull --run <run>) for the "
                               "conflict check (gate 20)")
        fresh = run_dir / f"testomat-fresh-{target}"
        testomat.pull(data, fresh, runner=runner, cred_runner=cred_runner, where=target)
        conflicts = {c["id"]: c for c in testomat.conflicts(baseline, fresh, [i["testomat_id"] for i in updates])}
        held = [dict(i, conflict=conflicts[i["testomat_id"]]) for i in updates if i["testomat_id"] in conflicts]
        items = [i for i in items if not (i.get("testomat_id") in conflicts)]
    if not items:
        _write(run_dir, key, "done", target, f"nothing pushed; {len(held)} held back")
        return {"published": [], "held_back": held, "target": target}
    folder, order = build_push_folder(run_dir, items, _root_suite(data))
    result = testomat.check_tests(data, ["push", "-d", str(folder), "--update-ids", "--sync", "--force"], folder.parent,
                                  runner, cred_runner, target=target)
    if result["returncode"] != 0:
        _write(run_dir, key, "failed", target, (result["stderr"] or result["stdout"])[-300:])
        raise HarnessError("check-tests push failed: " + (result["stderr"] or result["stdout"])[-400:])
    ids = read_ids(folder, order)
    suites = sorted({m for name in order for m in SUITE_ID.findall((folder / name).read_text(encoding="utf-8"))})
    missing = [i["id"] for i in items if i["id"] not in ids]
    after = run_dir / f"testomat-after-{target}"
    testomat.pull(data, after, runner=runner, cred_runner=cred_runner, where=target)
    pulled = testomat.index_pulled(after)
    unreadable = [f"{case}={tid}" for case, tid in ids.items() if tid not in pulled]
    titles = {i["id"]: i["title"] for i in items}
    wrong = [case for case, tid in ids.items() if tid in pulled and titles[case].lower() not in pulled[tid]["text"].lower()]
    record = {"target": target, "at": iso(), "ids": ids, "suites": suites, "held_back": [h["id"] for h in held],
              "verified": not (missing or unreadable or wrong)}
    if not ids:
        record["push_output"] = (result["stdout"] or result["stderr"] or "")[-400:]
    confirmed = {case: tid for case, tid in ids.items() if tid in pulled and case not in wrong}
    if target == "sandbox":
        write_json_atomic(run_dir / "testomat-sandbox-ids.json", record)
    else:
        if confirmed:  # only cases read back from testomat.io become the project's cases
            id_map = testomat.id_map(root)
            id_map.update(confirmed)
            (Path(root) / "testcases").mkdir(parents=True, exist_ok=True)
            write_json_atomic(Path(root) / "testcases/id-map.json", id_map, mode=0o644)
        for item in (i for i in items if i["id"] in confirmed):
            source = run_dir / item["draft"]
            dest = Path(root) / "testcases" / Path(item["draft"]).relative_to("testcases")
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
        write_json_atomic(run_dir / "testomat-published.json", record)
    status = "verified" if record["verified"] else "failed"
    _write(run_dir, key, status, target, f"{len(ids)} pushed, verified {record['verified']}, {len(held)} held back"
           + ("" if ids else f"; check-tests said: {' '.join(record['push_output'].split())[-200:]}"))
    return {"published": sorted(ids), "suites": suites, "held_back": held, "target": target, "verified": record["verified"],
            "missing_ids": missing, "not_read_back": unreadable, "title_mismatch": wrong}


def delete_sandbox(run_dir: Path, root: Path = ROOT, client_factory=None) -> dict:
    """Remove the tests and suites this run published to the sandbox, then read each ID back (it must be gone)."""
    run_dir = Path(run_dir).resolve()
    data = profile_mod.load(root)
    if testomat.publish_target(data) != "sandbox":
        raise HarnessError("Deletion is only for the sandbox target; the project's cases are never deleted by the harness")
    path = run_dir / "testomat-sandbox-ids.json"
    if not path.is_file():
        raise HarnessError("This run published nothing to the sandbox")
    record = read_json(path)
    run = state.load(run_dir, "run.json", root)
    key = f"testomatio:{run['run_id']}:sandbox:delete"
    _write(run_dir, key, "planned", "sandbox")
    factory = client_factory or (lambda: testomat.mcp(data, tools="full", target="sandbox"))
    deleted, still = [], []
    with factory() as client:
        for tid in record["ids"].values():
            answer = client.call("tests", {"command": "delete", "test_id": testomat.api_id(tid)})
            if testomat.api_error(answer) is None:
                deleted.append(tid)
        for sid in reversed(record.get("suites") or []):
            answer = client.call("suites", {"command": "delete", "suite_id": testomat.api_id(sid)})
            if testomat.api_error(answer) is None:
                deleted.append(sid)
        for tid in record["ids"].values():
            if testomat.api_error(client.call("tests", {"command": "get", "test_id": testomat.api_id(tid)})) is None:
                still.append(tid)
    record.update(deleted_at=iso(), deleted=deleted, still_present=still)
    write_json_atomic(path, record)
    # a test counts as gone only when this call deleted it and the read-back no longer finds it
    gone = not still and all(tid in deleted for tid in record["ids"].values())
    _write(run_dir, key, "verified" if gone else "failed", "sandbox", f"{len(deleted)} deleted, {len(still)} still present")
    return {"deleted": deleted, "still_present": still}
