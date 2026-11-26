"""AI enrichment of defects in the project database (brief section 10, rule 53, gate 30).

Selects issues of `enrich_issue_types` whose content hash differs from the stored enrichment, sends them in
batches of `enrich_batch_size` to Haiku through an isolated `claude -p` (no tools, no session context) with
only key, title, sanitized description, environment, components and the area dictionary, validates every
record (schema, area from config/areas.json or `unknown`, summary of at most 25 words, steps only from a
non-empty description) and stores valid records. Invalid records are not stored and return next time.

Budget: `enrich_budget_usd` caps one run. While it is not set (first deployment) the script runs at most
`pilot_batches` batches and proposes a budget: measured cost per record x `enrich_backfill_limit` x 1.5,
for the tester to accept (brief section 10). A repeated run without Jira changes sends nothing.
"""
from __future__ import annotations

import contextlib
import json
import random
import re
import sqlite3
from pathlib import Path

from scripts import claude_print, profile as profile_mod, qa_db
from scripts.common import ROOT, HarnessError, iso, read_json, sha256_text, write_text_atomic
from scripts.jsonschema_lite import validate

PROMPT = "prompts/enrich.md"
SCHEMA = "config/enrichment.schema.json"
AREAS = "config/areas.json"
MAX_DESCRIPTION = 4000
MAX_SUMMARY_WORDS = 25
PILOT_BATCHES = 2
MARGIN = 1.5


def load_areas(root: Path) -> dict[str, str]:
    path = Path(root) / AREAS
    if not path.is_file():
        raise HarnessError("config/areas.json is missing: the area dictionary comes from the code map in discovery")
    data = read_json(path)
    areas = data.get("areas", {})
    return {code: (value.get("description", "") if isinstance(value, dict) else str(value)) for code, value in areas.items()}


def prompt_version(root: Path) -> str:
    text = (Path(root) / PROMPT).read_text(encoding="utf-8")
    match = re.search(r"prompt-version:\s*([\w.-]+)", text)
    return f"{match.group(1) if match else 'enrich'}+{sha256_text(text)[:8]}"


def candidates(conn: sqlite3.Connection, data: dict, limit: int | None) -> list[dict]:
    types = data.get("enrich_issue_types") or ["Bug"]
    sql = (f"SELECT i.key, i.title, i.description_md, i.environment, i.components, i.content_hash FROM jira_issues i "
           f"LEFT JOIN enrichment e ON e.key = i.key WHERE i.issue_type IN ({', '.join('?' for _ in types)}) "
           f"AND (e.key IS NULL OR e.content_hash != i.content_hash) ORDER BY i.created_at DESC")
    rows = conn.execute(sql + (" LIMIT ?" if limit else ""), [*types, *([limit] if limit else [])]).fetchall()
    keys = ["key", "title", "description", "environment", "components", "content_hash"]
    return [dict(zip(keys, row)) for row in rows]


def batch_input(rows: list[dict], areas: dict[str, str]) -> str:
    issues = [{"key": r["key"], "title": r["title"], "description": (r["description"] or "")[:MAX_DESCRIPTION],
               "environment": r["environment"] or "", "components": json.loads(r["components"] or "[]")} for r in rows]
    return json.dumps({"areas": areas, "issues": issues}, ensure_ascii=False)


def record_errors(record: dict, row: dict | None, areas: dict[str, str], root: Path) -> list[str]:
    errors = validate({"records": [record]}, read_json(Path(root) / SCHEMA))
    if row is None:
        errors.append("key not in the batch")
        return errors
    if record.get("area") not in areas and record.get("area") != "unknown":
        errors.append(f"area {record.get('area')!r} is not in config/areas.json")
    words = len(str(record.get("summary", "")).split())
    if words > MAX_SUMMARY_WORDS:
        errors.append(f"summary has {words} words (max {MAX_SUMMARY_WORDS})")
    if len((row.get("description") or "").strip()) < 20 and record.get("repro_steps"):
        errors.append("repro steps without a description (rule 19: empty list instead of a guess)")
    return errors


def store(conn: sqlite3.Connection, record: dict, row: dict, model: str, version: str) -> None:
    conn.execute(
        "INSERT INTO enrichment(key, summary, repro_steps, area, symptom, platforms, confidence, model, prompt_version, "
        "content_hash, enriched_at) VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET summary=excluded.summary, "
        "repro_steps=excluded.repro_steps, area=excluded.area, symptom=excluded.symptom, platforms=excluded.platforms, "
        "confidence=excluded.confidence, model=excluded.model, prompt_version=excluded.prompt_version, "
        "content_hash=excluded.content_hash, enriched_at=excluded.enriched_at",
        (row["key"], record["summary"], json.dumps(record["repro_steps"], ensure_ascii=False), record["area"],
         record["symptom"], json.dumps(sorted(set(record["platforms"]))), int(record["confidence"]), model, version,
         row["content_hash"], iso()))


def run(root: Path = ROOT, data: dict | None = None, backfill: bool = False, limit: int | None = None,
        dry_run: bool = False, runner=None, db: Path | None = None, model: str = "haiku") -> dict:
    root = Path(root)
    data = data or profile_mod.load(root)
    policy = data.get("ai_policy") or {}
    if not policy.get("confirmed") or policy.get("ticket_text") not in {"allowed", "sanitized_only"}:
        raise HarnessError("The client's AI policy does not allow ticket titles and descriptions to reach Claude "
                           "(ai_policy.ticket_text); enrichment is off (rule 25)")
    areas = load_areas(root)
    path = Path(db or qa_db.db_path(root))
    if not path.is_file():
        raise HarnessError("The project database does not exist; run python3 qa.py sync first")
    size = int(data.get("enrich_batch_size", 20))
    budget = data.get("enrich_budget_usd")
    pilot = budget is None
    cap = limit or (int(data.get("enrich_backfill_limit", 500)) if backfill else None)
    with contextlib.closing(sqlite3.connect(path)) as conn:
        rows = candidates(conn, data, cap)
    batches = [rows[i:i + size] for i in range(0, len(rows), size)]
    if pilot:
        batches = batches[:PILOT_BATCHES]
    report = {"candidates": len(rows), "batches_planned": len(batches), "pilot": pilot, "stored": 0, "rejected": [],
              "cost_usd": 0.0, "calls": 0, "model": None, "budget_usd": budget, "stopped": None}
    if dry_run or not rows:
        report["input_chars"] = sum(len(batch_input(b, areas)) for b in batches)
        return report
    prompt = (Path(root) / PROMPT).read_text(encoding="utf-8")
    version = prompt_version(root)
    schema = read_json(Path(root) / SCHEMA)
    results = []
    kwargs = {"runner": runner} if runner else {}
    per_call_cap = 0.5 if pilot else None
    for batch in batches:
        remaining = None if pilot else float(budget) - report["cost_usd"]
        if remaining is not None and remaining <= 0:
            report["stopped"] = "enrich_budget_usd reached"
            break
        cap_usd = per_call_cap if remaining is None else max(min(remaining, 1.0), 0.01)
        result = claude_print.run(model, prompt, batch_input(batch, areas), schema, cap_usd, **kwargs)
        results.append(result)
        report["calls"] += 1
        report["cost_usd"] += result.cost_usd
        report["model"] = result.model
        if result.is_error or not isinstance(result.output, dict):
            report["rejected"] += [{"key": r["key"], "errors": [f"model call failed: {result.subtype or 'no output'}"]} for r in batch]
            if result.subtype == "error_max_budget_usd":
                report["stopped"] = "per-call budget cap reached"
                break
            continue
        by_key = {r["key"]: r for r in batch}
        seen = set()
        with contextlib.closing(sqlite3.connect(path)) as conn, conn:
            for record in result.output.get("records", []):
                key = record.get("key")
                errors = record_errors(record, by_key.get(key), areas, root)
                if key in seen:
                    errors.append("duplicate record for the key")
                if errors:
                    report["rejected"].append({"key": key, "errors": errors})
                    continue
                seen.add(key)
                store(conn, record, by_key[key], result.model, version)
                report["stored"] += 1
        report["rejected"] += [{"key": k, "errors": ["no record returned"]} for k in by_key if k not in seen
                               and not any(r["key"] == k for r in report["rejected"])]
    claude_print.append_token_log(root, "enrich" + (" (pilot)" if pilot else ""), results,
                                  f"{report['stored']} stored, {len(report['rejected'])} rejected")
    processed = report["stored"] + len(report["rejected"])
    if processed:
        per_record = report["cost_usd"] / processed
        report["cost_per_record_usd"] = round(per_record, 6)
        backlog = int(data.get("enrich_backfill_limit", 500))
        report["proposed_enrich_budget_usd"] = round(max(per_record * backlog * MARGIN, 0.05), 2)
    report["cost_usd"] = round(report["cost_usd"], 6)
    return report


def sample(root: Path = ROOT, n: int = 10, seed: int | None = None, db: Path | None = None) -> Path:
    """Write a review sheet of n random enriched records for the tester to .local/review/ (client data)."""
    path = Path(db or qa_db.db_path(root))
    with contextlib.closing(sqlite3.connect(path)) as conn:
        rows = conn.execute("SELECT i.key, i.title, i.description_md, e.summary, e.repro_steps, e.area, e.symptom, "
                            "e.platforms, e.confidence FROM enrichment e JOIN jira_issues i ON i.key = e.key ORDER BY i.key").fetchall()
    if not rows:
        raise HarnessError("No enriched records yet")
    chosen = random.Random(seed).sample(rows, min(n, len(rows)))
    lines = ["# Enrichment sample for review", "", f"{len(chosen)} random records of {len(rows)}. For each record mark "
             "whether the area and the steps are right; tell the superagent the counts.", ""]
    for key, title, description, summary, steps, area, symptom, platforms, confidence in chosen:
        excerpt = (description or "").strip().replace("\n", " ")[:400]
        lines += [f"## {key}: {title}", "", f"- Description (excerpt): {excerpt or '(empty)'}", f"- Summary: {summary}",
                  f"- Area: `{area}` | symptom: {symptom} | platforms: {', '.join(json.loads(platforms)) or '-'} | confidence {confidence}",
                  "- Steps: " + ("; ".join(json.loads(steps)) or "(none)"), "- Area correct: [ ] yes [ ] no   Steps correct: [ ] yes [ ] no", ""]
    target = Path(root) / ".local/review" / f"enrichment-sample-{iso()[:10]}.md"
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_text_atomic(target, "\n".join(lines))
    return target
