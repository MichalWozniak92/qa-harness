"""qa.py daily: the daily summary written by Haiku from script facts only (brief section 12, rule 42).

`daily_digest.collect()` gathers the facts without a model. One isolated `claude -p` call (`claude_print.py`: no
tools, no session context, a small `--max-budget-usd`) with `prompts/daily.md` turns them into three sections,
Yesterday, Today and Blockers, in the profile's `daily_language` (else `artifact_language`): at most 6 bullets, each a ticket key and one
sentence, no harness jargon. The script checks every bullet against the facts: the key must be in the facts,
Yesterday only for tickets worked on in the window, Today only for tickets with an open run step, a decision or
consent waiting, or a retest waiting, Blockers only for tickets with a blocker or an open question. A refused answer
gets one retry with the reasons; after that the script shows the facts table instead of a model text. The text is
returned for the chat and copied to the private `<artifact_root>/daily/YYYY-MM-DD.md` (0600); the cost goes to
`docs/token-log.md`.

Usage: python3 scripts/daily.py [--date YYYY-MM-DD] [--json]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import claude_print, daily_digest, profile as profile_mod, run_folder
from scripts.common import ROOT, HarnessError, read_json, write_text_atomic
from scripts.jsonschema_lite import validate

PROMPT = "prompts/daily.md"
SECTIONS = ("yesterday", "today", "blockers")
DEFAULT_HEADINGS = {"yesterday": "Yesterday", "today": "Today", "blockers": "Blockers", "none": "Nothing to report."}
MAX_BULLETS = 6
MAX_BUDGET_USD = 0.05
ATTEMPTS = 2
KEY_PATTERN = "^[A-Z][A-Z0-9_]*-[1-9][0-9]*$"
SENTENCE_END = re.compile(r"[.!?](?=\s+\S)")


def _bullets() -> dict:
    return {"type": "array", "maxItems": MAX_BULLETS, "items": {
        "type": "object", "additionalProperties": False, "required": ["key", "text"],
        "properties": {"key": {"type": "string", "pattern": KEY_PATTERN},
                       "text": {"type": "string", "minLength": 3, "maxLength": 220}}}}


SUMMARY_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": list(SECTIONS),
    "properties": {
        **{section: _bullets() for section in SECTIONS},
        "headings": {"type": "object", "additionalProperties": False,
                     "properties": {name: {"type": "string", "minLength": 1, "maxLength": 40} for name in DEFAULT_HEADINGS}},
    },
}


def model_name(root: Path) -> str:
    path = Path(root) / "config/roles.json"
    roles = read_json(path).get("roles", {}) if path.is_file() else {}
    return (roles.get("daily") or {}).get("model") or "haiku"


def eligible(facts: dict) -> dict[str, set[str]]:
    """Which ticket keys each section may name (rule 42: every bullet is covered by the facts)."""
    tickets = facts["tickets"]
    retest = {item["key"] for item in facts["retest_queue"]["items"]}
    return {
        "known": {t["key"] for t in tickets} | retest,
        "yesterday": {t["key"] for t in tickets if t["worked_in_window"]},
        "today": {t["key"] for t in tickets if t["open_steps"] or t["waiting"]} | retest,
        "blockers": {t["key"] for t in tickets if t["blockers"] or t["open_questions"]},
    }


WHY = {"yesterday": "was not worked on in the window", "today": "has no open step, waiting decision or retest",
       "blockers": "has no blocker or open question"}


def check_summary(summary, facts: dict) -> list[str]:
    """Reasons to refuse the model's summary; empty when every bullet is covered by the facts."""
    if not isinstance(summary, dict):
        return ["no structured summary returned"]
    errors = validate(summary, SUMMARY_SCHEMA)
    if errors:
        return errors
    keys = eligible(facts)
    total = sum(len(summary[s]) for s in SECTIONS)
    if total > MAX_BULLETS:
        errors.append(f"{total} bullets; at most {MAX_BULLETS} in total")
    for section in SECTIONS:
        for bullet in summary[section]:
            key, text = bullet["key"], bullet["text"]
            if key not in keys["known"]:
                errors.append(f"{section}: {key} is not in the facts")
            elif key not in keys[section]:
                errors.append(f"{section}: {key} {WHY[section]}")
            for other in sorted(set(daily_digest.KEY.findall(text)) - keys["known"]):
                errors.append(f"{section}: {key} names {other}, which is not in the facts")
            for kind in daily_digest.jargon(text):
                errors.append(f"{section}: {key} contains a {kind}")
            if "\n" in text or SENTENCE_END.search(text.strip()):
                errors.append(f"{section}: {key} has more than one sentence")
    return errors


def _strip_key(key: str, text: str) -> str:
    return re.sub(rf"^\s*{re.escape(key)}\s*[:\-–—]?\s*", "", text).strip()


def render(summary: dict, language: str) -> str:
    headings = dict(DEFAULT_HEADINGS)
    if not language.startswith("en"):
        headings.update(summary.get("headings") or {})
    lines = []
    for section in SECTIONS:
        lines.append(f"**{headings[section]}**")
        bullets = [f"- {b['key']}: {_strip_key(b['key'], b['text'])}" for b in summary[section]]
        lines += bullets or [f"- {headings['none']}"]
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _results(ticket: dict) -> str:
    return ", ".join(f"{n} {status}" for status, n in ticket["results"].items() if n) or "none yet"


def facts_table(facts: dict, reason: str) -> str:
    """The fallback when the model text was refused twice: the facts themselves, written by the script."""
    lines = [reason, "", "| Ticket | Mode | Results | Executed by | Open steps and decisions | Blockers |",
             "| --- | --- | --- | --- | --- | --- |"]
    for t in facts["tickets"]:
        split = ", ".join(f"{who} {n}" for who, n in t["executed_by"].items()) or "-"
        todo = "; ".join(t["open_steps"] + t["waiting"]) or "-"
        blockers = "; ".join(t["blockers"] + ([f"{t['open_questions']} open questions"] if t["open_questions"] else [])) or "-"
        lines.append(f"| {t['key']} | {t['mode']} | {_results(t)} | {split} | {todo} | {blockers} |".replace("\n", " "))
    if not facts["tickets"]:
        lines.append("| - | - | - | - | - | - |")
    queue = facts["retest_queue"]
    if queue["items"]:
        lines += ["", "Ready for a retest: " + ", ".join(f"{i['key']} ({i['status']})" for i in queue["items"])]
    elif queue.get("message"):
        lines += ["", f"Retest queue: {queue['message']}"]
    return "\n".join(lines) + "\n"


def _empty_text(facts: dict) -> str:
    start = facts["window"]["start"][:10]
    message = facts["retest_queue"].get("message")
    return (f"Nothing recorded in the run folders since {start}, and no defect waits for a retest."
            + (f"\n\nRetest queue: {message}" if message else "") + "\n")


def _input(facts: dict, refused: list[str] | None) -> str:
    payload = {"language": facts["language"], "facts": facts}
    if refused:
        payload["previous_answer_refused_because"] = refused[:20]
    return json.dumps(payload, ensure_ascii=False)


def summary_path(root: Path, data: dict, day: str) -> Path:
    folder = run_folder.artifact_root(root, data) / "daily"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(folder, 0o700)
    return folder / f"{day}.md"


def run(root: Path = ROOT, today=None, runner=None, *, data: dict | None = None, jira=None, db: Path | None = None) -> dict:
    """Collect the facts, write the summary with Haiku, check it, save the private copy and return the text."""
    root = Path(root)
    data = data or profile_mod.load(root)
    if not (data.get("ai_policy") or {}).get("confirmed"):
        raise HarnessError("The client's AI and data policy is not confirmed; finish /qa-init first (rule 25)")
    facts = daily_digest.collect(root, today, data=data, jira=jira, db=db)
    language = facts["language"]
    results, errors, status, summary = [], [], "empty", None
    if facts["tickets"] or facts["retest_queue"]["items"]:
        prompt = (Path(root) / PROMPT).read_text(encoding="utf-8")
        model = model_name(root)
        kwargs = {"runner": runner} if runner else {}
        for _ in range(ATTEMPTS):
            try:
                result = claude_print.run(model, prompt, _input(facts, errors), SUMMARY_SCHEMA, MAX_BUDGET_USD, **kwargs)
            except HarnessError as exc:
                errors = [f"model call failed: {exc}"]
                if isinstance(exc, claude_print.UsageLimitError):
                    break
                continue
            results.append(result)
            if result.is_error:
                errors = [f"model call failed: {result.subtype or 'error'}"]
                continue
            errors = check_summary(result.output, facts)
            if not errors:
                summary = result.output
                break
        status = "model" if summary is not None else "facts_table"
    if status == "model":
        text = render(summary, language)
    elif status == "facts_table":
        text = facts_table(facts, "The model's summary did not match the facts, so here are the facts themselves.")
    else:
        text = _empty_text(facts)
    path = summary_path(root, data, facts["date"])
    write_text_atomic(path, f"# Daily {facts['date']}\n\n{text}", mode=0o600)
    if results:
        bullets = sum(len(summary[s]) for s in SECTIONS) if summary else 0
        claude_print.append_token_log(root, "daily", results, f"{status}, {bullets} bullets, {len(results)} attempts")
    return {"date": facts["date"], "path": str(path), "text": text, "status": status, "attempts": len(results),
            "errors": errors if status != "model" else [], "cost_usd": round(sum(r.cost_usd for r in results), 6),
            "model": results[-1].model if results else None, "facts": facts}


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description="Daily summary from the run folders and the project database")
    parser.add_argument("--date", help="Day of the summary, YYYY-MM-DD (default today)")
    parser.add_argument("--json", action="store_true", help="Print the result as JSON (with the facts)")
    args = parser.parse_args(argv)
    try:
        result = run(root, args.date)
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
        return 0
    print(result["text"].rstrip())
    note = f" (model text refused: {'; '.join(result['errors'][:3])})" if result["status"] == "facts_table" else ""
    print(f"\nSaved to {result['path']}; cost USD {result['cost_usd']:.4f}{note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
