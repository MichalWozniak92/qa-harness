"""The project's exploration log (exploration P2, design 7.6): one row per charter session in ledger/exploration.jsonl.

The merge of a charter result (state._merge_charter) appends the row; no model writes it. A row holds what the session
explored (area, critical path, screens, entry points, accounts by alias, data variants, heuristics), how its hypotheses
ended, the candidate IDs of its findings (CH-<n>-<platform>-<k>), the build, the minutes and the run's trigger and
variant. The Planner reads the log only through `python3 qa.py explore coverage` (rule 52).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from scripts.common import iso, parse_iso

LOG = "ledger/exploration.jsonl"
RESULTS = ("confirmed", "refuted", "not_checked")


def candidate_ids(charter_id: str, platform: str, findings: list[dict]) -> list[str]:
    return [f"{charter_id}-{platform}-{k}" for k in range(1, len(findings) + 1)]


def row(run: dict, batch: dict, session: dict, platform: str, charter: dict | None, build: str | None) -> dict:
    charter = charter or {}
    return {
        "date": iso(), "run": run["run_id"], "trigger": run.get("trigger") or "task",
        "variant": (run.get("explore") or {}).get("variant"), "platform": platform, "build": build,
        "batch": batch["id"], "charter": session["id"], "area": charter.get("area"),
        "critical_path": charter.get("critical_path"),
        "screens": list(session.get("screens") or []), "entry_points": list(session.get("entry_points") or []),
        "accounts": list(session.get("accounts") or []), "data_variants": list(session.get("data_variants") or []),
        "heuristics": list(session.get("heuristics") or charter.get("heuristics") or []),
        "hypotheses": {result: sum(1 for h in session["hypotheses"] if h["result"] == result) for result in RESULTS},
        "candidates": candidate_ids(session["id"], platform, session["findings"]),
        "minutes": session.get("minutes"), "cost_usd": None,
    }


def append(root: Path, entry: dict) -> None:
    path = Path(root) / LOG
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


DEFAULT_MAX_AGE_DAYS = 14


def _rows(root: Path) -> tuple[list[dict], int]:
    """The log's rows and the number of lines that are not a row (not JSON, not an object, no date)."""
    path = Path(root) / LOG
    if not path.is_file():
        return [], 0
    rows, skipped = [], 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
            if not isinstance(entry, dict) or not entry.get("date"):
                raise ValueError("not a row")
            at = parse_iso(str(entry["date"]))
            entry["_at"] = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):  # json.JSONDecodeError is a ValueError
            skipped += 1
            continue
        rows.append(entry)
    return rows, skipped


def coverage(root: Path, data: dict, now: datetime | None = None) -> dict:
    """Per area the sessions, the last date and build, the heuristics and data used (oldest area first), and per critical
    path of the profile its age: stale when never swept or older than explore.critical_path_max_age_days."""
    now = now or datetime.now(timezone.utc)
    rows, skipped = _rows(root)
    areas: dict[str, dict] = {}
    for entry in sorted(rows, key=lambda r: r["_at"]):
        area = areas.setdefault(entry.get("area") or "(no area)", {"sessions": 0, "heuristics": set(), "data_variants": set()})
        area.update(sessions=area["sessions"] + 1, last=entry["date"], last_build=entry.get("build"), _at=entry["_at"])
        area["heuristics"].update(entry.get("heuristics") or [])
        area["data_variants"].update(entry.get("data_variants") or [])
    listed = [{"area": name, "sessions": a["sessions"], "last": a["last"], "last_build": a["last_build"],
               "heuristics": sorted(a["heuristics"]), "data_variants": sorted(a["data_variants"])}
              for name, a in sorted(areas.items(), key=lambda item: item[1]["_at"])]
    max_age = int((data.get("explore") or {}).get("critical_path_max_age_days") or DEFAULT_MAX_AGE_DAYS)
    paths = []
    for path in data.get("critical_paths") or []:
        swept = [r for r in rows if r.get("critical_path") == path["path"]]
        last = max(swept, key=lambda r: r["_at"]) if swept else None
        age = (now - last["_at"]).days if last else None
        paths.append({"name": path["path"], "last": last["date"] if last else None, "age_days": age,
                      "stale": age is None or age > max_age})
    return {"as_of": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "max_age_days": max_age, "areas": listed,
            "critical_paths": paths, "skipped_lines": skipped}


def render(cov: dict) -> str:
    lines = [f"Exploration coverage as of {cov['as_of']} ({LOG}"
             + (f"; {cov['skipped_lines']} lines skipped: not a row" if cov["skipped_lines"] else "") + ")", "",
             "Areas, least recently explored first:"]
    lines += [f"- {a['area']}: {a['sessions']} sessions, last {a['last'][:10]} (build {a['last_build'] or 'unknown'}); "
              f"heuristics: {', '.join(a['heuristics']) or 'none'}; data: {', '.join(a['data_variants']) or 'none'}"
              for a in cov["areas"]] or ["- None explored yet."]
    lines += ["", f"Critical paths (stale after {cov['max_age_days']} days):"]
    lines += [f"- {p['name']}: " + ("never explored" if p["last"] is None else f"last {p['last'][:10]}, {p['age_days']} days ago")
              + (" (stale)" if p["stale"] else "") for p in cov["critical_paths"]] or ["- None in the profile."]
    return "\n".join(lines)
