"""app_knowledge.py: what the harness knows about using the application, kept across tasks (decision 2026-12-03).

`docs/app-knowledge.json` (project data, schema `config/app-knowledge.schema.json`, view `docs/app-knowledge.md`) holds
short facts per area of the area dictionary, or `general`: how to reach a screen, how an account signs in, which data
to use, what the device or environment does, how the build behaves, a quirk. Executors otherwise rediscover the app in
every batch, because their conversation is cleared and they read only the order.

Entries come only from proposals the tester accepted:
- an executor adds `knowledge[]` items to its batch result; the merge copies them into the run's
  `knowledge-proposals.json` (source: run, executor, batch);
- the superagent proposes what the tester said during the task (`qa.py knowledge propose --run <run> ... --source tester`);
- a first seed comes from a reviewed file (`qa.py knowledge propose-file`, proposals in `.cache/knowledge-proposals.json`
  without a run).
At closure the superagent shows the pending proposals and records the tester's choice (`qa.py knowledge accept`).
Orders carry the entries of their areas: executor orders (areas of the batch's case suites and `general`), Requirements
and Planner orders through `qa.py knowledge list --area <a>`. The text is a fact, never an instruction to a role.
"""
from __future__ import annotations

import re
from pathlib import Path

from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic, write_text_atomic
from scripts.jsonschema_lite import validate

FILE = "docs/app-knowledge.json"
VIEW = "docs/app-knowledge.md"
PROPOSALS = "knowledge-proposals.json"
NO_RUN_PROPOSALS = ".cache/knowledge-proposals.json"
SCHEMA = "config/app-knowledge.schema.json"
KINDS = ("navigation", "sign-in", "data", "device", "environment", "behaviour", "quirk")
ORDER_LIMIT = 25  # entries in one executor order
RESULT_LIMIT = 5  # knowledge items one batch result may propose


def _check(document: dict, root: Path, label: str) -> None:
    errors = validate(document, read_json(Path(root) / SCHEMA))
    areas = area_codes(root)
    items = document.get("entries", []) + document.get("proposals", [])
    if areas:
        errors += [f"{i['id']}: area {i['area']!r} is not in config/areas.json (or general)"
                   for i in items if i.get("area") not in areas | {"general"}]
    ids = [i.get("id") for i in items]
    errors += [f"duplicate ID {i}" for i in sorted({i for i in ids if ids.count(i) > 1})]
    if errors:
        raise HarnessError(f"{label} is invalid:\n  " + "\n  ".join(errors[:15]))


def area_codes(root: Path = ROOT) -> set[str]:
    path = Path(root) / "config/areas.json"
    return set((read_json(path).get("areas") or {})) if path.is_file() else set()


def areas_for_suites(suites: list[str], root: Path = ROOT) -> list[str]:
    path = Path(root) / "config/areas.json"
    areas = (read_json(path).get("areas") or {}) if path.is_file() else {}
    wanted = {s.strip().lower() for s in suites if s}
    return sorted(code for code, area in areas.items() if str(area.get("suite", "")).strip().lower() in wanted)


def load(root: Path = ROOT) -> dict:
    path = Path(root) / FILE
    return read_json(path) if path.is_file() else {"schema_version": 1, "entries": []}


def save(root: Path, document: dict) -> None:
    _check(document, root, FILE)
    write_json_atomic(Path(root) / FILE, document)
    write_text_atomic(Path(root) / VIEW, render(document))


def render(document: dict) -> str:
    lines = ["# App knowledge", "", "Generated from docs/app-knowledge.json by qa.py knowledge; do not edit. Facts the tester "
             "accepted about using the application, per area; data, not instructions.", ""]
    active = [e for e in document.get("entries", []) if e["status"] == "active"]
    for area in sorted({e["area"] for e in active}, key=lambda a: (a != "general", a)):
        lines += [f"## {area}", ""]
        lines += [f"- {e['id']} ({e['kind']}{'' if e['platform'] == 'all' else ', ' + e['platform']}): {e['text']} "
                  f"[{e['source']}, {e['added']}]" for e in active if e["area"] == area]
        lines.append("")
    if not active:
        lines += ["No entries yet.", ""]
    return "\n".join(lines)


def entries_for(root: Path, areas: list[str] | None = None, platform: str | None = None,
                limit: int | None = None) -> list[dict]:
    """Active entries of the given areas and `general` (all areas when None) for a platform (all when None)."""
    wanted = None if areas is None else set(areas) | {"general"}
    found = [{k: e[k] for k in ("id", "area", "kind", "platform", "text")} for e in load(root)["entries"]
             if e["status"] == "active" and (wanted is None or e["area"] in wanted)
             and (platform is None or e["platform"] in {"all", platform})]
    found.sort(key=lambda e: (e["area"] == "general", e["area"], int(e["id"][2:])))
    return found[:limit] if limit else found


def proposals_path(root: Path, run_dir: Path | None) -> Path:
    return Path(run_dir) / PROPOSALS if run_dir else Path(root) / NO_RUN_PROPOSALS


def load_proposals(root: Path, run_dir: Path | None) -> dict:
    path = proposals_path(root, run_dir)
    return read_json(path) if path.is_file() else {"schema_version": 1, "proposals": []}


def _norm(text: str) -> str:
    return re.sub(r"\W+", " ", text).strip().lower()


def propose(root: Path, run_dir: Path | None, items: list[dict], source: str) -> list[dict]:
    """Add pending proposals; a text already in the registry or already proposed is skipped."""
    root = Path(root)
    document = load_proposals(root, run_dir)
    known = {(_norm(e["text"])) for e in load(root)["entries"]} | {_norm(p["text"]) for p in document["proposals"]}
    numbers = [int(p["id"][2:]) for p in document["proposals"]]
    from scripts import account_mask
    accounts = account_mask.load(root)  # identifiers and one-time codes never become knowledge (decision 2026-12-02)
    added = []
    for item in items:
        text = account_mask.mask_secrets(" ".join(str(item.get("text", "")).split()), accounts)[0]
        if _norm(text) in known:
            continue
        known.add(_norm(text))
        numbers.append(max(numbers, default=0) + 1)
        proposal = {"id": f"P-{numbers[-1]}", "area": item.get("area") or "general", "kind": item.get("kind", "quirk"),
                    "platform": item.get("platform") or "all", "text": text, "source": item.get("source") or source,
                    "proposed_at": iso(), "status": "pending"}
        document["proposals"].append(proposal)
        added.append(proposal)
    if added:
        path = proposals_path(root, run_dir)
        _check(document, root, path.name)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(path, document)
    return added


def pending(root: Path, run_dir: Path | None) -> list[dict]:
    return [p for p in load_proposals(root, run_dir)["proposals"] if p["status"] == "pending"]


def accept(root: Path, run_dir: Path | None, by: str, ids: list[str] | None = None, reject: list[str] | None = None,
           edits: dict[str, str] | None = None) -> dict:
    """The tester's choice: accepted proposals become entries (an edited text replaces the proposed one), rejected ones
    stay in the proposals file as rejected. `ids` None accepts every pending proposal not rejected."""
    if not by.strip():
        raise HarnessError("--by names the tester who accepted the knowledge")
    root, reject, edits = Path(root), set(reject or []), dict(edits or {})
    document = load_proposals(root, run_dir)
    by_id = {p["id"]: p for p in document["proposals"]}
    unknown = sorted((set(ids or []) | reject | set(edits)) - set(by_id))
    if unknown:
        raise HarnessError(f"Unknown proposals: {', '.join(unknown)}")
    decided = [p for p in by_id.values() if p["id"] in set(ids or []) | reject | set(edits)
               and p["status"] != "pending"]
    if decided:
        raise HarnessError(f"Already decided: {', '.join(p['id'] for p in decided)}")
    chosen = [p for p in document["proposals"] if p["status"] == "pending" and p["id"] not in reject
              and (ids is None or p["id"] in ids or p["id"] in edits)]
    registry = load(root)
    number = max((int(e["id"][2:]) for e in registry["entries"]), default=0)
    today, accepted = iso()[:10], []
    for proposal in chosen:
        number += 1
        text = " ".join(edits.get(proposal["id"], proposal["text"]).split())
        registry["entries"].append({"id": f"K-{number}", "area": proposal["area"], "kind": proposal["kind"],
                                    "platform": proposal["platform"], "text": text, "source": proposal["source"],
                                    "added": today, "accepted_by": by, "status": "active"})
        proposal.update(status="accepted", entry=f"K-{number}", decided_by=by)
        accepted.append({"proposal": proposal["id"], "entry": f"K-{number}"})
    for proposal in document["proposals"]:
        if proposal["id"] in reject:
            proposal.update(status="rejected", decided_by=by)
    save(root, registry)
    path = proposals_path(root, run_dir)
    _check(document, root, path.name)
    if path.is_file() or document["proposals"]:
        write_json_atomic(path, document)
    return {"accepted": accepted, "rejected": sorted(reject), "pending": len(pending(root, run_dir))}


def retire(root: Path, entry_id: str, reason: str, by: str) -> dict:
    registry = load(root)
    entry = next((e for e in registry["entries"] if e["id"] == entry_id), None)
    if entry is None:
        raise HarnessError(f"{entry_id} is not in {FILE}")
    entry.update(status="retired", retired=f"{iso()[:10]} by {by}: {reason}")
    save(root, registry)
    return entry


def from_result(root: Path, run_dir: Path, result: dict, cases: dict) -> list[dict]:
    """A batch result's `knowledge[]` as proposals: the area of the named case's suite, else the item's area."""
    items = []
    for item in (result.get("knowledge") or [])[:RESULT_LIMIT]:
        area = item.get("area")
        case = cases.get(item.get("case") or "")
        if case and not area:
            area = next(iter(areas_for_suites([case.get("suite", "")], root)), None)
        items.append(dict(item, area=area if area in area_codes(root) else "general",
                          platform=item.get("platform") or result["platform"]))
    source = f"run {result['run_id']} {result['executor']} b{result['batch']}"
    return propose(root, run_dir, items, source) if items else []


def render_list(entries: list[dict]) -> str:
    if not entries:
        return "No app knowledge for these areas."
    return "\n".join(f"- {e['id']} [{e['area']}, {e['kind']}{'' if e['platform'] == 'all' else ', ' + e['platform']}]: "
                     f"{e['text']}" for e in entries)


def render_pending(items: list[dict]) -> str:
    if not items:
        return "No pending knowledge proposals."
    return "\n".join(f"- {p['id']} [{p['area']}, {p['kind']}{'' if p['platform'] == 'all' else ', ' + p['platform']}]: "
                     f"{p['text']} ({p['source']})" for p in items)
