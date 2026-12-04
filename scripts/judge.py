"""Judge: rubric scores with verbatim quotes in a fresh context (brief section 14, rules 26, 48 and 66).

`judge()` sends one rubric from evals/rubrics/<name>.md and one artifact through an isolated `claude -p`
(prompts/judge.md plus the rubric as the system prompt, the artifact as data, config/judge.schema.json,
no tools, no session). A score counts only when its criterion is in the rubric, is scored exactly once and
its quote occurs verbatim (whitespace-normalised) in the artifact; rejected scores come back as errors. A rubric
whose JSON block names `"view": "published-case"` judges the published view of a case file (what testomat.io
shows), and the quotes are checked against that view.

Calibration: before a rubric counts in gate 26 the tester scores at least 10 artifacts in a sheet
(`sheet`: the JSON sheet evals/rubrics/calibration/<rubric>.json is the machine source, its Markdown twin
with the same stem shows the rubric levels, an empty score table and every item as the judge sees it), the
judge scores the same items and `calibrate` writes the agreement (exact, within one point, mean absolute
difference, quadratic weighted Cohen's kappa) to evals/rubrics/calibration.json. That file keeps a history:
per rubric a list of records, one per round and model (`--round`, default the `-r<N>` of the scores file name,
else the next round). A run with a model other than the judge role's, or with `--control`, is a control run:
it is kept beside the main records and never becomes the rubric's current calibration, which is the newest
main record (what gate 26 and eval_golden.py read). A re-run of a round with the same model replaces that
record. Files written before 0.5.10 (one record per rubric) read as a one-entry history. `calibrate` returns a
decision-log row for docs/decision-log.md; a weak agreement proposes a rubric fix or the Opus judge (rule 48).

Usage:
  python3 scripts/judge.py score --rubric R --file F [--model M] [--max-budget-usd X]
  python3 scripts/judge.py sheet --rubric R --items DIR_OR_FILE [DIR_OR_FILE ...] --out F.json|F.md
  python3 scripts/judge.py calibrate --rubric R --scores F [--model M] [--round N] [--control] [--max-budget-usd X]
Exit codes: 0 done, 1 score with rejected or missing scores, 2 errors.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import claude_print, testcase_files  # noqa: E402
from scripts.common import (ROOT, HarnessError, is_relative_to, iso, now_utc, read_json, write_json_atomic,  # noqa: E402
                            write_text_atomic)
from scripts.jsonschema_lite import validate  # noqa: E402

RUBRICS = "evals/rubrics"
CALIBRATION = "evals/rubrics/calibration.json"
SCORES_DIR = "evals/rubrics/calibration"
PROMPT = "prompts/judge.md"
SCHEMA = "config/judge.schema.json"
ROLES = "config/roles.json"
DEFAULT_MODEL = "sonnet"
MIN_ITEMS = 10
MIN_QUOTE_CHARS = 4
GOOD_WITHIN_ONE = 0.8
GOOD_KAPPA = 0.6
CALL_CAP_USD = 0.5
MIN_CALL_USD = 0.01
SCALE = (1, 2, 3, 4, 5)
NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
VIEWS = {"published-case": testcase_files.public_text}
ROUND_IN_NAME = re.compile(r"(?:^|[-_.])r(\d+)(?=$|[-_.])", re.I)
FENCE = re.compile(r"^\s{0,3}(```|~~~)")
HEADING = re.compile(r"^(#{1,6})([ \t].*)?$")


def normalise(text: str) -> str:
    return " ".join(str(text).split())


def role_model(root: Path = ROOT) -> str:
    """Model of the judge role from config/roles.json (single source), Sonnet when the table lacks it."""
    path = Path(root) / ROLES
    roles = read_json(path).get("roles", {}) if path.is_file() else {}
    return (roles.get("judge") or {}).get("model") or DEFAULT_MODEL


def available(root: Path) -> list[str]:
    folder = Path(root) / RUBRICS
    return sorted(p.stem for p in folder.glob("*.md")) if folder.is_dir() else []


def load_rubric(root: Path, name: str) -> dict:
    """Rubric text and its criteria from the fenced ```json block at the end of evals/rubrics/<name>.md."""
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise HarnessError(f"Invalid rubric name {name!r}: lowercase letters, digits and dashes")
    path = Path(root) / RUBRICS / f"{name}.md"
    if not path.is_file():
        raise HarnessError(f"Rubric {name!r} not found in {RUBRICS}/ (available: {', '.join(available(root)) or 'none'})")
    text = path.read_text(encoding="utf-8")
    blocks = re.findall(r"```json[ \t]*\n(.*?)\n```", text, re.S)
    if not blocks:
        raise HarnessError(f"{RUBRICS}/{name}.md: no ```json block with the criteria at the end")
    try:
        meta = json.loads(blocks[-1])
    except json.JSONDecodeError as exc:
        raise HarnessError(f"{RUBRICS}/{name}.md: invalid criteria JSON ({exc.msg})") from None
    criteria = meta.get("criteria") if isinstance(meta, dict) else None
    if not isinstance(meta, dict) or meta.get("rubric") != name:
        raise HarnessError(f"{RUBRICS}/{name}.md: the JSON block must name the rubric {name!r}")
    if (not isinstance(criteria, list) or not criteria
            or any(not isinstance(c, dict) or not c.get("id") or not c.get("name") for c in criteria)):
        raise HarnessError(f"{RUBRICS}/{name}.md: criteria must be a non-empty list of {{\"id\", \"name\"}}")
    ids = [c["id"] for c in criteria]
    if len(set(ids)) != len(ids):
        raise HarnessError(f"{RUBRICS}/{name}.md: duplicate criterion ids")
    view = meta.get("view")
    if view is not None and view not in VIEWS:
        raise HarnessError(f"{RUBRICS}/{name}.md: unknown view {view!r} (known: {', '.join(sorted(VIEWS))})")
    return {"name": name, "text": text, "criteria": [{"id": c["id"], "name": c["name"]} for c in criteria], "view": view}


def artifact_view(spec: dict, artifact_text: str) -> str:
    """The text the judge sees: a rubric with `"view": "published-case"` judges a case file as testomat.io shows it
    (title, Basis, Automation, Setup, Preconditions, Data, steps, expected result; tester's decision 2026-12-04)."""
    view = VIEWS.get(spec.get("view")) if isinstance(spec, dict) else None
    return view(artifact_text) if view else str(artifact_text)


@dataclass
class Judgement:
    rubric: str
    criteria: list[str]
    scores: dict[str, int] = field(default_factory=dict)
    quotes: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    summary: str = ""
    result: claude_print.PrintResult | None = None

    @property
    def complete(self) -> bool:
        """Every criterion has exactly one accepted score."""
        return not self.errors and set(self.scores) == set(self.criteria)

    @property
    def mean(self) -> float | None:
        return round(sum(self.scores.values()) / len(self.scores), 4) if self.scores else None

    def to_dict(self) -> dict:
        result = self.result
        return {"rubric": self.rubric, "complete": self.complete, "mean": self.mean, "scores": self.scores,
                "quotes": self.quotes, "errors": self.errors, "summary": self.summary,
                "model": result.model if result else None, "cost_usd": round(result.cost_usd, 6) if result else 0.0}


def check_scores(output, criteria: list[str], artifact_text: str, schema: dict) -> tuple[dict, dict, list[str]]:
    """Accepted scores and quotes, plus errors for every rejected or missing score."""
    errors = [f"judge output: {e}" for e in validate(output, schema)]
    if errors:
        return {}, {}, errors
    haystack = normalise(artifact_text)
    counts = Counter(item["criterion"] for item in output["scores"])
    scores, quotes = {}, {}
    for item in output["scores"]:
        cid = item["criterion"]
        if cid not in criteria:
            errors.append(f"unknown criterion {cid!r} (the rubric has {', '.join(criteria)})")
        elif counts[cid] > 1:
            message = f"criterion {cid!r} scored {counts[cid]} times; none of them counts"
            if message not in errors:
                errors.append(message)
        elif len(normalise(item["quote"])) < MIN_QUOTE_CHARS:
            errors.append(f"{cid}: quote {item['quote']!r} is too short to support a score")
        elif normalise(item["quote"]) not in haystack:
            errors.append(f"{cid}: quote not found verbatim in the artifact: {item['quote'][:80]!r}")
        else:
            scores[cid], quotes[cid] = item["score"], item["quote"]
    errors += [f"criterion {cid!r} not scored" for cid in criteria if not counts[cid]]
    return scores, quotes, errors


def system_prompt(root: Path, rubric: dict) -> str:
    return (Path(root) / PROMPT).read_text(encoding="utf-8").rstrip() + f"\n\n## Rubric: {rubric['name']}\n\n" + rubric["text"]


def judge(root: Path, rubric, artifact_text: str, runner=None, model: str = DEFAULT_MODEL,
          budget: float = CALL_CAP_USD) -> Judgement:
    """Score one artifact with one rubric (name or loaded rubric). Rejected scores are errors, never counted."""
    root = Path(root)
    spec = rubric if isinstance(rubric, dict) else load_rubric(root, rubric)
    if not str(artifact_text).strip():
        raise HarnessError("The artifact to judge is empty")
    artifact_text = artifact_view(spec, artifact_text)
    body = str(artifact_text).replace("</artifact>", "<\\/artifact>")
    kwargs = {"runner": runner} if runner else {}
    result = claude_print.run(model, system_prompt(root, spec), f"<artifact>\n{body}\n</artifact>\n",
                              read_json(root / SCHEMA), max(float(budget), MIN_CALL_USD), **kwargs)
    verdict = Judgement(rubric=spec["name"], criteria=[c["id"] for c in spec["criteria"]], result=result)
    if result.is_error or not isinstance(result.output, dict):
        verdict.errors.append(f"judge call failed: {result.subtype or 'no structured output'}")
        return verdict
    verdict.scores, verdict.quotes, verdict.errors = check_scores(result.output, verdict.criteria, str(artifact_text),
                                                                  read_json(root / SCHEMA))
    verdict.summary = str(result.output.get("summary", ""))
    return verdict


# --- agreement ------------------------------------------------------------------------------------------

def weighted_kappa(first: list[int], second: list[int], categories=SCALE) -> float:
    """Quadratic weighted Cohen's kappa of two raters on an ordinal scale.

    kappa = 1 - sum(w * observed) / sum(w * expected), w(i, j) = (i - j)^2 / (k - 1)^2 and expected counts
    from the marginals. Without any expected disagreement (both raters always used one and the same score)
    the agreement is perfect and the result is 1.0.
    """
    if len(first) != len(second) or not first:
        raise HarnessError("kappa needs two equally long, non-empty lists of scores")
    index = {value: i for i, value in enumerate(categories)}
    size, n = len(categories), len(first)
    observed = [[0] * size for _ in range(size)]
    for a, b in zip(first, second):
        observed[index[a]][index[b]] += 1
    rows = [sum(row) for row in observed]
    cols = [sum(observed[i][j] for i in range(size)) for j in range(size)]
    weight = [[(i - j) ** 2 / (size - 1) ** 2 for j in range(size)] for i in range(size)]
    disagreement = sum(weight[i][j] * observed[i][j] for i in range(size) for j in range(size))
    chance = sum(weight[i][j] * rows[i] * cols[j] / n for i in range(size) for j in range(size))
    return 1.0 if chance == 0 else 1 - disagreement / chance


def agreement(pairs: list[tuple[int, int]]) -> dict:
    """Agreement of (tester, judge) score pairs."""
    tester, judged = [p[0] for p in pairs], [p[1] for p in pairs]
    diffs = [abs(a - b) for a, b in pairs]
    return {"pairs": len(pairs), "exact": round(sum(d == 0 for d in diffs) / len(pairs), 4),
            "within_one": round(sum(d <= 1 for d in diffs) / len(pairs), 4),
            "mad": round(sum(diffs) / len(pairs), 4), "kappa": round(weighted_kappa(tester, judged), 4)}


# --- calibration ----------------------------------------------------------------------------------------

def round_from_name(path) -> int | None:
    """The round in a scores file name (`test-case-r3.json` -> 3), None without one."""
    found = ROUND_IN_NAME.findall(Path(str(path)).stem)
    return int(found[-1]) if found else None


def same_model(first, second) -> bool:
    """One model named twice (`opus` and `claude-opus-5-5` are the same; empty names never match)."""
    a, b = str(first or "").strip().lower(), str(second or "").strip().lower()
    return bool(a and b) and (a == b or a in b or b in a)


def _newest(record: dict) -> tuple:
    return str(record.get("calibrated_at") or ""), record["round"]


def history_entries(value) -> list[dict]:
    """One rubric's calibration history, oldest first. A record of the format before 0.5.10 (one dict per rubric)
    is a one-entry history: its round comes from its scores file name (else 1), its model from judge_model."""
    raw = [value] if isinstance(value, dict) else value if isinstance(value, list) else []
    entries = []
    for record in raw:
        if not isinstance(record, dict):
            continue
        record = dict(record)
        number = record.get("round")
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            record["round"] = round_from_name(record.get("scores_file") or "") or 1
        record["model"] = record.get("model") or record.get("judge_model")
        record["control"] = bool(record.get("control"))
        entries.append(record)
    return sorted(entries, key=_newest)


def current_record(value) -> dict | None:
    """The rubric's current calibration: the newest record of the main (judge role) model; control runs never count."""
    main = [r for r in history_entries(value) if not r["control"]]
    return main[-1] if main else None


def load_history(root: Path = ROOT) -> dict[str, list[dict]]:
    """calibration.json as {rubric: [record, ...]} (oldest first), old single-record files included."""
    path = Path(root) / CALIBRATION
    data = read_json(path) if path.is_file() else {}
    if not isinstance(data, dict):
        return {}
    return {name: entries for name, value in data.items() if (entries := history_entries(value))}


def load_calibration(root: Path = ROOT) -> dict:
    """{rubric: current record} for every rubric with a main record (the shape gate 26 and eval_golden.py read)."""
    return {name: record for name, entries in load_history(root).items() if (record := current_record(entries))}


def is_calibrated(record) -> bool:
    """Calibrated: an agreement record computed from at least 10 tester-scored items (a history: its current record)."""
    if isinstance(record, list):
        record = current_record(record)
    return isinstance(record, dict) and int(record.get("items") or 0) >= MIN_ITEMS and "kappa" in record and "within_one" in record


def _artifact(root: Path, scores_path: Path, item: dict) -> tuple[str | None, str | None]:
    if isinstance(item.get("artifact_text"), str) and item["artifact_text"].strip():
        return item["artifact_text"], None
    relative = item.get("artifact_path")
    if not isinstance(relative, str) or not relative:
        return None, "needs artifact_path or artifact_text"
    for base in (Path(root), scores_path.parent):
        candidate = Path(relative) if Path(relative).is_absolute() else base / relative
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8", errors="replace"), None
    return None, f"artifact_path {relative!r} not found"


def load_scores(root: Path, rubric: dict, path: Path) -> list[dict]:
    """The tester's scored items, with readable errors for anything missing or out of range."""
    path = Path(path)
    if not path.is_file():
        raise HarnessError(f"{path}: scores file not found (create it with: python3 scripts/judge.py sheet ...)")
    data = read_json(path)
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise HarnessError(f"{path}: expected {{\"rubric\": ..., \"items\": [...]}}")
    criteria = [c["id"] for c in rubric["criteria"]]
    errors, items, seen = [], [], set()
    if data.get("rubric") != rubric["name"]:
        errors.append(f"rubric is {data.get('rubric')!r}, expected {rubric['name']!r}")
    if len(data["items"]) < MIN_ITEMS:
        errors.append(f"{len(data['items'])} items; calibration needs at least {MIN_ITEMS} scored by the tester")
    for number, item in enumerate(data["items"], 1):
        if not isinstance(item, dict) or not item.get("id"):
            errors.append(f"item {number}: needs an id")
            continue
        label = f"item {number} ({item['id']})"
        if item["id"] in seen:
            errors.append(f"{label}: duplicate id")
        seen.add(item["id"])
        text, problem = _artifact(root, path, item)
        if problem:
            errors.append(f"{label}: {problem}")
        scores = item.get("scores") if isinstance(item.get("scores"), dict) else {}
        for cid in criteria:
            value = scores.get(cid)
            if value is None:
                errors.append(f"{label}: no score for {cid!r} yet (replace null with 1-5)")
            elif isinstance(value, bool) or not isinstance(value, int) or value not in SCALE:
                errors.append(f"{label}: score for {cid!r} must be a whole number 1-5, got {value!r}")
        extra = sorted(set(scores) - set(criteria))
        if extra:
            errors.append(f"{label}: unknown criteria {extra} (the rubric has {', '.join(criteria)})")
        items.append({"id": item["id"], "text": text, "scores": scores})
    if errors:
        raise HarnessError(f"{path}:\n  " + "\n  ".join(errors))
    return items


def _plus_months(day: date, months: int) -> date:
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    for candidate in range(day.day, 0, -1):
        try:
            return date(year, month, candidate)
        except ValueError:
            continue
    return day + timedelta(days=30 * months)  # pragma: no cover - unreachable, day 1 always exists


def decision_row(rubric: str, record: dict) -> str:
    """A docs/decision-log.md row for the superagent to record (Date | Decision | Source | Owner | Review | Area | Replaces)."""
    day = date.fromisoformat(record["calibrated_at"][:10])
    stats = (f"exact {record['exact']:.2f}, within one point {record['within_one']:.2f}, mean absolute difference "
             f"{record['mad']:.2f}, weighted kappa {record['kappa']:.2f}")
    label = f" (round {record['round']})" if record.get("round") else ""
    text = (f"Rubric `{rubric}` calibrated against the tester on {record['items']} items with {record['judge_model']}"
            f"{label}: {stats}; ")
    if record.get("control"):
        text += f"control run, verdict {record['verdict']}; the rubric's current calibration (main model) stays"
    elif record["verdict"] == "good":
        text += "verdict good, the rubric counts in gate 26"
    else:
        weakest = sorted(record["per_criterion"].items(), key=lambda kv: (kv[1]["within_one"], kv[1]["kappa"]))[:2]
        names = ", ".join(f"`{cid}`" for cid, _ in weakest)
        text += f"verdict weak (good needs within one >= {GOOD_WITHIN_ONE} and kappa >= {GOOD_KAPPA}): propose sharper level descriptions for {names}"
        text += "" if "opus" in str(record["judge_model"]).lower() else " or switching the judge to Opus"
        text += " (rule 48)"
    return (f"| {day.isoformat()} | {text} | `judge.py calibrate` ({CALIBRATION}) | tester | "
            f"{_plus_months(day, 3).isoformat()} | Rubrics and judge (section 14) | — |")


def calibrate(root: Path, rubric: str, tester_scores_path: Path, runner=None, model: str | None = None,
              max_budget_usd: float = 2.0, now=None, round_number: int | None = None, control: bool = False) -> dict:
    """Judge the tester's items, compute the agreement, add it to the rubric's history in calibration.json.

    The round is `round_number`, else the `-r<N>` of the scores file name, else the next round of the rubric. A
    model other than the judge role's (or `control=True`) makes a control record that never becomes current; a
    record of the same round, model and kind is replaced. Returns record, decision-log row and the replaced
    record's date (None when nothing was replaced)."""
    root = Path(root)
    spec = load_rubric(root, rubric)
    scores_path = Path(tester_scores_path)
    scores_path = scores_path if scores_path.is_absolute() else root / scores_path
    items = load_scores(root, spec, scores_path)
    role = role_model(root)
    model = model or role
    control = bool(control) or not same_model(model, role)
    history = load_history(root)
    if round_number is None:
        round_number = round_from_name(scores_path) or max((r["round"] for r in history.get(rubric, [])), default=0) + 1
    if isinstance(round_number, bool) or not isinstance(round_number, int) or round_number < 1:
        raise HarnessError(f"The calibration round must be a whole number of at least 1, got {round_number!r}")
    criteria = [c["id"] for c in spec["criteria"]]
    pairs: dict[str, list[tuple[int, int]]] = {cid: [] for cid in criteria}
    results, judge_errors, judged, spent, stopped, retried = [], [], 0, 0.0, None, 0
    per_item = []  # step 5: without the judge's own scores a weak verdict could not be discussed item by item
    for item in items:
        remaining = float(max_budget_usd) - spent
        if remaining < MIN_CALL_USD:
            stopped = f"max budget reached (USD {spent:.4f} of {float(max_budget_usd):.2f})"
            break
        verdict = judge(root, spec, item["text"], runner=runner, model=model, budget=min(remaining, CALL_CAP_USD))
        results.append(verdict.result)
        spent += verdict.result.cost_usd
        if len(verdict.scores) < len(criteria) and float(max_budget_usd) - spent >= MIN_CALL_USD:
            retried += 1  # step 2: one incomplete answer dropped an item; ask once more, keep the second answer
            verdict = judge(root, spec, item["text"], runner=runner, model=model,
                            budget=min(float(max_budget_usd) - spent, CALL_CAP_USD))
            results.append(verdict.result)
            spent += verdict.result.cost_usd
        judge_errors += [f"{item['id']}: {e}" for e in verdict.errors]
        for cid, score in verdict.scores.items():
            pairs[cid].append((item["scores"][cid], score))
        judged += bool(verdict.scores)
        per_item.append({"item": item["id"], "tester": {c: item["scores"][c] for c in criteria},
                         "judge": {c: verdict.scores.get(c) for c in criteria}})
    claude_print.append_token_log(root, f"judge calibrate {rubric}", results, f"{judged} of {len(items)} items judged")
    everything = [pair for cid in criteria for pair in pairs[cid]]
    if not everything:
        raise HarnessError("The judge returned no valid score: " + ("; ".join(judge_errors[:5]) or stopped or "no items"))
    overall = agreement(everything)
    good = judged >= MIN_ITEMS and overall["within_one"] >= GOOD_WITHIN_ONE and overall["kappa"] >= GOOD_KAPPA
    record = {"round": round_number, "model": model, "control": control,
              "items": judged, **overall, "per_criterion": {cid: agreement(pairs[cid]) for cid in criteria if pairs[cid]},
              "calibrated_at": iso(now or now_utc()), "judge_model": results[-1].model if results else model,
              "verdict": "good" if good else "weak", "judge_errors": judge_errors, "stopped": stopped, "retried": retried,
              "scores_file": scores_path.relative_to(root).as_posix() if is_relative_to(scores_path, root) else str(scores_path),
              "cost_usd": round(spent, 6), "per_item": per_item}
    entries, replaced = [], None
    for old in history.get(rubric, []):
        if old["round"] == round_number and old["control"] == control and same_model(old["model"], model):
            replaced = old.get("calibrated_at") or "unknown date"  # a re-run of the round: one entry, not a duplicate
        else:
            entries.append(old)
    history[rubric] = sorted(entries + [record], key=_newest)
    target = root / CALIBRATION
    target.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(target, {name: history[name] for name in sorted(history)})
    return {"rubric": rubric, "record": record, "decision_row": decision_row(rubric, record), "replaced": replaced,
            "current": current_record(history[rubric])}


def sheet_paths(out: Path) -> tuple[Path, Path]:
    """The JSON scoring sheet (machine source) and its Markdown twin for reading, from one --out name: `x.md` and
    `x.json` both give (x.json, x.md); another name keeps the JSON there and adds `<name>.md`."""
    out = Path(out)
    suffix = out.suffix.lower()
    if suffix == ".md":
        return out.with_suffix(".json"), out
    if suffix == ".json":
        return out, out.with_suffix(".md")
    return out, out.with_name(out.name + ".md")


def _cell(value) -> str:
    """One Markdown table cell: a single line, `|` escaped."""
    return " ".join(str(value).split()).replace("|", "\\|")


def _demote(text: str, top: int) -> str:
    """Headings of an embedded Markdown text moved down so that its highest one has level `top` (at most 6); fenced
    code stays as written."""
    lines, fenced, found = str(text).splitlines(), False, []
    for line in lines:
        if FENCE.match(line):
            fenced = not fenced
            found.append(None)
            continue
        found.append(None if fenced else HEADING.match(line))
    levels = [len(m.group(1)) for m in found if m]
    shift = max(0, top - min(levels)) if levels else 0
    if not shift:
        return "\n".join(lines)
    return "\n".join("#" * min(6, len(m.group(1)) + shift) + (m.group(2) or "") if m else line
                     for line, m in zip(lines, found))


def _levels(spec: dict, criterion: dict) -> str:
    """The criterion's level descriptions: its `## <id>:` section of the rubric text, up to the next section."""
    pattern = rf"^##[ \t]+{re.escape(criterion['id'])}:[^\n]*\n(.*?)(?=^#{{1,2}}[ \t]|^```|\Z)"
    match = re.search(pattern, spec["text"], re.M | re.S)
    return match.group(1).strip() if match else ""


def markdown_sheet(spec: dict, entries: list[dict], texts: list[str], json_name: str) -> str:
    """The scoring sheet for reading: rubric criteria and levels, an empty score table (one row per item, one column
    per criterion, a note column) and every item's text as the judge sees it (`artifact_view`)."""
    rubric, ids = spec["name"], [c["id"] for c in spec["criteria"]]
    width = max(2, len(str(len(entries))))
    labels = [str(n).zfill(width) for n in range(1, len(entries) + 1)]
    example = " ".join(["5"] * (len(ids) - 1) + ["4"])
    lines = [f"# Calibration sheet: {rubric} rubric", "",
             f"Score each item from 1 to 5 per criterion with the rubric below (levels 1, 3 and 5 are described; 2 and 4 "
             f"lie between). Score each item on its own, from what it says as shown here, and never reward length. "
             f"Calibration needs at least {MIN_ITEMS} items.", "",
             f"Fill the table, or reply one line per item in the column order of the table with a short note where a score "
             f"is below 5, for example `{labels[0]}: {example} - <note>`. The scores go into `{json_name}` (the machine "
             f"source of this sheet; item ids are the File lines below), then run "
             f"`python3 scripts/judge.py calibrate --rubric {rubric} --scores {json_name}`.", ""]
    if spec.get("view"):
        lines += [f"Items are shown in the `{spec['view']}` view, the text the judge scores.", ""]
    lines += [f"## Criteria ({RUBRICS}/{rubric}.md)", ""]
    for criterion in spec["criteria"]:
        levels = _levels(spec, criterion)
        lines += [f"### {criterion['id']}: {criterion['name']}", ""] + ([_demote(levels, 4), ""] if levels else [])
    lines += ["## Scores", "",
              "| " + " | ".join(["Item", *(_cell(cid) for cid in ids), "Note"]) + " |",
              "| " + " | ".join(["---"] * (len(ids) + 2)) + " |"]
    lines += [f"| {label} |" + "   |" * (len(ids) + 1) for label in labels]
    lines += ["", "## Items", ""]
    for label, entry, text in zip(labels, entries, texts):
        body = _demote(text, 4).strip() or "(empty file)"
        lines += [f"### {label}", "", f"File: `{entry['artifact_path']}`", "", body, ""]
    return "\n".join(lines).rstrip() + "\n"


def template_sheet(root: Path, rubric: str, items: list, out: Path) -> Path:
    """Write the tester's scoring sheet: the JSON machine source (one entry per artifact file with a null score for
    each criterion) and its Markdown twin for reading (sheet_paths). Returns the JSON path."""
    root = Path(root)
    spec = load_rubric(root, rubric)
    files: list[Path] = []
    for item in items:
        path = Path(item) if Path(item).is_absolute() else root / item
        if path.is_dir():
            files += sorted(p for p in path.rglob("*") if p.is_file() and not p.name.startswith("."))
        elif path.is_file():
            files.append(path)
        else:
            raise HarnessError(f"{item}: no such file or folder")
    if not files:
        raise HarnessError("No artifact files to score")
    out = Path(out) if Path(out).is_absolute() else root / out
    out, readable = sheet_paths(out)
    for path in (out, readable):
        if path.exists():
            raise HarnessError(f"{path} exists and may hold the tester's scores; choose another --out or remove it first")
    entries, seen, texts = [], set(), []
    for path in dict.fromkeys(files):
        name = path.resolve().relative_to(root.resolve()).as_posix() if is_relative_to(path, root) else str(path.resolve())
        if name in seen:
            continue
        seen.add(name)
        entries.append({"id": name, "artifact_path": name, "scores": {c["id"]: None for c in spec["criteria"]}})
        texts.append(artifact_view(spec, path.read_text(encoding="utf-8", errors="replace")))
    sheet = {"rubric": rubric,
             "instructions": (f"Score every item with {RUBRICS}/{rubric}.md: replace each null with a whole number 1-5 "
                              f"(levels 1, 3 and 5 are described, 2 and 4 lie between). At least {MIN_ITEMS} items. Then run "
                              f"python3 scripts/judge.py calibrate --rubric {rubric} --scores <this file>."),
             "criteria": spec["criteria"], "items": entries}
    out.parent.mkdir(parents=True, exist_ok=True)
    json_name = out.resolve().relative_to(root.resolve()).as_posix() if is_relative_to(out, root) else str(out)
    write_json_atomic(out, sheet)
    write_text_atomic(readable, markdown_sheet(spec, entries, texts, json_name))
    return out


def main(argv: list[str] | None = None, root: Path = ROOT, runner=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("score", help="Score one artifact file with a rubric")
    s.add_argument("--rubric", required=True)
    s.add_argument("--file", required=True)
    s.add_argument("--model")
    s.add_argument("--max-budget-usd", type=float, default=CALL_CAP_USD)
    s = sub.add_parser("sheet", help="Write the tester's scoring sheet for calibration")
    s.add_argument("--rubric", required=True)
    s.add_argument("--items", nargs="+", required=True)
    s.add_argument("--out", required=True, help="x.json or x.md: writes both, the JSON is the machine source")
    s = sub.add_parser("calibrate", help="Compare the judge with the tester's scores")
    s.add_argument("--rubric", required=True)
    s.add_argument("--scores", required=True)
    s.add_argument("--model")
    s.add_argument("--round", type=int, help="calibration round (default: -r<N> in the scores file name, else the next)")
    s.add_argument("--control", action="store_true",
                   help="control run: kept in the history, never the rubric's current calibration "
                        "(implied by a --model other than the judge role's)")
    s.add_argument("--max-budget-usd", type=float, default=2.0)
    args = parser.parse_args(argv)
    root = Path(root)
    try:
        if args.command == "score":
            path = Path(args.file) if Path(args.file).is_absolute() else root / args.file
            if not path.is_file():
                raise HarnessError(f"{args.file}: file not found")
            verdict = judge(root, args.rubric, path.read_text(encoding="utf-8"), runner=runner,
                            model=args.model or role_model(root), budget=args.max_budget_usd)
            claude_print.append_token_log(root, f"judge score {args.rubric}", [verdict.result], args.file)
            print(json.dumps(verdict.to_dict(), indent=2, ensure_ascii=False))
            return 0 if verdict.complete else 1
        if args.command == "sheet":
            out = template_sheet(root, args.rubric, args.items, Path(args.out))
            count = len(read_json(out)["items"])
            print(f"Scoring sheet with {count} items written to {out} (machine source, the scores go here) and "
                  f"{sheet_paths(out)[1]} (for reading: rubric levels, score table, items)"
                  + (f"; calibration needs at least {MIN_ITEMS} items" if count < MIN_ITEMS else ""))
            return 0
        summary = calibrate(root, args.rubric, Path(args.scores), runner=runner, model=args.model,
                            max_budget_usd=args.max_budget_usd, round_number=args.round, control=args.control)
        record = summary["record"]
        kind = "control run, the current calibration stays the main model's" if record["control"] else "main record"
        print(f"Calibration of {args.rubric} round {record['round']} with {record['model']} ({kind}): verdict "
              f"{record['verdict']} ({record['items']} items, kappa {record['kappa']:.2f}, "
              f"within one {record['within_one']:.2f}); written to {CALIBRATION}")
        if summary["replaced"]:
            print(f"Replaced the earlier record of round {record['round']} with {record['model']} "
                  f"from {summary['replaced']} (same round and model)")
        if record.get("retried"):
            print(f"Incomplete judge answers asked again: {record['retried']}")
        if record["judge_errors"]:
            print(f"Rejected judge scores: {len(record['judge_errors'])} (not counted)")
        print("Decision-log row:")
        print(summary["decision_row"])
        return 0
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
