"""qa.py explore: the tester's own exploration findings in an explore run (exploration P1, design 7.2).

The tester leaves one folder per finding in exploration-inbox/ (the folder name is the title; attachments and an
optional note.txt inside). `import` copies the attachments into the run under evidence names with a finding ID F-<n>
(or into findings/F-<n>/ while the platform is unknown), masks test account identifiers in all of them
(account_mask.mask_run), writes findings/F-<n>.json with the questions the files and the note leave open (identifiers
and one-time codes masked in the title, note and answers too), and moves the folder to
exploration-inbox/imported/<run_id>/<F-n> <title>/. `answer` records the tester's answer to one question; `list` shows
the findings. The Reporter writes the defect draft from findings/F-<n>.json and
the evidence (qa-bug-report); the tester found and saw the defect, so rule 22 is met for these findings.

Usage: python3 qa.py explore import <run> | answer <run> --finding F-n --field <field> --text "<answer>" | list <run>
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import unicodedata
from pathlib import Path

from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic

INBOX = "exploration-inbox"
IMPORTED = "imported"
NOTE = "note.txt"
ANSWER_FIELDS = ("platform", "steps", "frequency", "build", "expected")
ROUTES = {"screenshots": {".png", ".jpg", ".jpeg"}, "recordings": {".mp4", ".mov"}, "logs": {".log", ".txt"}}
LABEL_MAX = 40
FINDING_FILE = re.compile(r"^F-([1-9][0-9]*)\.json$")
PLATFORM_IN_NAME = re.compile(r"(?<![a-z])(ios|android)(?![a-z])")
# letters NFKD does not decompose into an ASCII base
ASCII_LETTERS = str.maketrans({"Ł": "L", "ł": "l", "Đ": "D", "đ": "d", "Ø": "O", "ø": "o", "ß": "ss", "Æ": "AE",
                               "æ": "ae", "Œ": "OE", "œ": "oe"})


def label(text: str, taken: set[str]) -> str:
    """An ASCII, lowercase, hyphenated label of at most 40 characters, unique within `taken` (which it extends)."""
    plain = unicodedata.normalize("NFKD", text.translate(ASCII_LETTERS)).encode("ascii", "ignore").decode()
    base = re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")[:LABEL_MAX].strip("-") or "evidence"
    candidate, number = base, 2
    while candidate in taken:
        suffix = f"-{number}"
        candidate = base[:LABEL_MAX - len(suffix)].rstrip("-") + suffix
        number += 1
    taken.add(candidate)
    return candidate


def _explore_run(run_dir: Path, root: Path) -> dict:
    from scripts import state
    run = state.load(run_dir, "run.json", root)
    if run["kind"] != "explore":
        raise HarnessError("qa.py explore works only in an explore run (python3 qa.py start --mode explore)")
    return run


def _route(name: str) -> str | None:
    suffix = Path(name).suffix.lower()
    if name.lower() == NOTE:
        return None
    return next((folder for folder, suffixes in ROUTES.items() if suffix in suffixes), None)


def _note_answers(note: str | None) -> dict[str, str]:
    answers = {}
    for line in (note or "").splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip().lower() in ANSWER_FIELDS and value.strip():
            answers.setdefault(key.strip().lower(), value.strip())
    return answers


def _platform(answers: dict, names: list[str], run: dict) -> str | None:
    allowed = run.get("platforms") or []
    given = answers.get("platform", "").lower()
    if given:
        return given if given in allowed else None
    named = {m.group(1) for name in names for m in [PLATFORM_IN_NAME.search(name.lower())] if m}
    if len(named) == 1 and next(iter(named)) in allowed:
        return named.pop()
    mobile = [p for p in allowed if p in {"ios", "android"}]
    return mobile[0] if len(mobile) == 1 else None


def _questions(finding: dict, run_dir: Path) -> list[str]:
    answers, files = finding["answers"], finding["files"]
    has_recording = any(Path(p).suffix.lower() in ROUTES["recordings"] for p in files)
    open_ = [("platform", finding["platform"] is None), ("attachments", not files),
             ("steps", not has_recording and "steps" not in answers), ("frequency", "frequency" not in answers),
             ("build", not (run_dir / "build-provenance.json").is_file() and "build" not in answers)]
    return [name for name, missing in open_ if missing]


def _place(run_dir: Path, finding_id: str, run_id: str, platform: str | None, source: Path, taken: set[str]) -> Path:
    from scripts import evidence_names
    name = label(source.stem, taken)
    if platform is None:  # evidence names need a platform: wait in findings/F-<n>/ until the tester answers
        return run_dir / "findings" / finding_id / f"{name}{source.suffix.lower()}"
    return run_dir / _route(source.name) / f"{evidence_names.stem(finding_id, run_id, platform, name)}{source.suffix.lower()}"


def _next_number(run_dir: Path) -> int:
    numbers = [int(m.group(1)) for p in (run_dir / "findings").glob("F-*.json") for m in [FINDING_FILE.match(p.name)] if m]
    return max(numbers, default=0) + 1


def _apply_deletions(findings_: list[dict], report: dict) -> None:
    deleted = {d["file"]: d.get("reason", "") for d in report.get("deleted") or []}
    for finding in findings_:
        for path in [p for p in finding["files"] if p in deleted]:
            finding["files"].remove(path)
            finding["deleted"].append({"file": path, "reason": deleted[path]})


def _default_mask(run_dir: Path, root: Path) -> dict:
    from scripts import account_mask
    return account_mask.mask_run(run_dir, root)


def _write(run_dir: Path, finding: dict, root: Path) -> dict:
    """Writes the finding with test account identifiers and one-time codes masked (the tester's title, note and answers
    are text a model reads); returns what was written."""
    from scripts import account_mask
    masked, _ = account_mask.mask_json(finding, account_mask.load(root))
    (run_dir / "findings").mkdir(exist_ok=True, mode=0o700)
    write_json_atomic(run_dir / "findings" / f"{finding['id']}.json", masked)
    return masked


def import_inbox(run_dir: Path, root: Path = ROOT, mask=None) -> list[dict]:
    """Every folder of exploration-inbox/ becomes a finding of this explore run; returns the new findings."""
    from scripts import state
    run_dir, root = Path(run_dir), Path(root)
    run = _explore_run(run_dir, root)
    inbox = root / INBOX
    folders = sorted(p for p in inbox.iterdir() if p.is_dir() and p.name != IMPORTED and not p.name.startswith(".")) \
        if inbox.is_dir() else []
    if not folders:
        return []
    number, created = _next_number(run_dir), []
    for folder in folders:
        finding_id = f"F-{number}"
        note_path = next((p for p in folder.iterdir() if p.name.lower() == NOTE), None)
        note = note_path.read_text(encoding="utf-8") if note_path else None
        sources = sorted(p for p in folder.iterdir() if p.is_file() and not p.name.startswith(".") and p != note_path)
        answers = _note_answers(note)
        platform = _platform(answers, [p.name for p in sources], run)
        answers.pop("platform", None)
        finding = {"id": finding_id, "title": folder.name, "note": note, "platform": platform, "files": [],
                   "refused": [], "deleted": [], "found_by": "tester", "source_folder": None, "imported_at": iso(),
                   "questions": [], "answers": answers}
        taken: set[str] = set()
        for source in sources:
            if _route(source.name) is None:
                finding["refused"].append(source.name)
                continue
            target = _place(run_dir, finding_id, run["run_id"], platform, source, taken)
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copy2(source, target)
            finding["files"].append(target.relative_to(run_dir).as_posix())
        created.append((finding, folder))
        number += 1
    _apply_deletions([f for f, _ in created], (mask or _default_mask)(run_dir, root))
    written = []
    for finding, folder in created:
        # the finding ID keeps two folders with the same title apart
        destination = root / INBOX / IMPORTED / run["run_id"] / f"{finding['id']} {folder.name}"
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(folder), str(destination))
        finding["source_folder"] = destination.relative_to(root).as_posix()
        finding["questions"] = _questions(finding, run_dir)
        written.append(_write(run_dir, finding, root))
    ids = [f["id"] for f in written]
    state.set_step(run_dir, "explore", "in_progress", note=f"imported {ids[0]}..{ids[-1]} from {INBOX}/", root=root)
    return written


def findings(run_dir: Path) -> list[dict]:
    paths = [(int(m.group(1)), p) for p in (Path(run_dir) / "findings").glob("F-*.json") for m in [FINDING_FILE.match(p.name)] if m]
    return [read_json(p) for _, p in sorted(paths)]


def answer(run_dir: Path, finding_id: str, field: str, text: str, root: Path = ROOT) -> dict:
    """Record the tester's answer; a platform answer moves waiting files (masked at import) to evidence names."""
    run_dir, root = Path(run_dir), Path(root)
    run = _explore_run(run_dir, root)
    path = run_dir / "findings" / f"{finding_id}.json"
    if not FINDING_FILE.match(path.name) or not path.is_file():
        raise HarnessError(f"No finding {finding_id} in this run (qa.py explore list)")
    if field not in ANSWER_FIELDS:
        raise HarnessError(f"Answer one of: {', '.join(ANSWER_FIELDS)}")
    if not text.strip():
        raise HarnessError("An answer needs text")
    finding = read_json(path)
    if field == "platform":
        platform = text.strip().lower()
        if platform not in (run.get("platforms") or []):
            raise HarnessError(f"Platform must be one of the run's platforms: {', '.join(run.get('platforms') or [])}")
        waiting = [p for p in finding["files"] if Path(p).parts[:2] == ("findings", finding_id)]
        if waiting:
            taken: set[str] = set()
            for rel in waiting:
                source = run_dir / rel
                target = _place(run_dir, finding_id, run["run_id"], platform, source, taken)
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                shutil.move(str(source), str(target))
                finding["files"][finding["files"].index(rel)] = target.relative_to(run_dir).as_posix()
        finding["platform"] = platform
    else:
        finding["answers"][field] = text.strip()
    finding["questions"] = _questions(finding, run_dir)
    return _write(run_dir, finding, root)


CANDIDATE = re.compile(r"(CH-[1-9][0-9]*)-(ios|android|web)-([1-9][0-9]*)")


def promote(run_dir: Path, candidate: str, reproduced_by: str, root: Path = ROOT) -> dict:
    """An agent's finding the tester reproduced (rule 22) becomes findings/F-<n>.json (exploration P2, design 7.3), so
    the phase 1 path writes its defect draft: the agent's steps and attempts answer those questions, its evidence that
    still exists is the finding's files, the rest is listed under deleted."""
    run_dir, root = Path(run_dir), Path(root)
    run = _explore_run(run_dir, root)
    match = CANDIDATE.fullmatch(candidate or "")
    if not match:
        raise HarnessError("A candidate is CH-<n>-<platform>-<k> as exploration.md lists it")
    if not (reproduced_by or "").strip():
        raise HarnessError("--reproduced-by names the tester who reproduced the finding (rule 22)")
    charter_id, platform, k = match.group(1), match.group(2), int(match.group(3))
    session_file = run_dir / "exploration" / f"{charter_id}-{platform}.json"
    if not session_file.is_file():
        raise HarnessError(f"No session of {charter_id} on {platform} in this run (exploration.md)")
    session = read_json(session_file)
    if k > len(session["findings"]):
        raise HarnessError(f"{candidate}: the session of {charter_id} on {platform} has {len(session['findings'])} findings")
    done = next((f for f in findings(run_dir) if f.get("candidate") == candidate), None)
    if done:
        raise HarnessError(f"{candidate} is already {done['id']}")
    source = session["findings"][k - 1]
    files = [rel for rel in source.get("evidence") or [] if (run_dir / rel).is_file()]
    masked_out = {d["file"]: d["reason"] for d in session.get("deleted") or []}  # recordings the merge could not mask
    answers = {key: value for key, value in (("steps", " > ".join(source.get("steps") or [])),
                                             ("frequency", source.get("attempts"))) if value}
    finding = {"id": f"F-{_next_number(run_dir)}", "title": source["title"], "note": source["observed"],
               "platform": platform if platform in (run.get("platforms") or []) else None, "files": files, "refused": [],
               "deleted": [{"file": rel, "reason": masked_out.get(rel, "missing at promotion")}
                           for rel in source.get("evidence") or [] if rel not in files],
               "found_by": "agent", "candidate": candidate, "reproduced_by": reproduced_by.strip(), "reproduced_at": iso(),
               "expected_source": source.get("expected_source"), "source_folder": None, "imported_at": iso(),
               "questions": [], "answers": answers}
    finding["questions"] = _questions(finding, run_dir)
    return _write(run_dir, finding, root)


VARIANTS = ("A", "B", "C")
PRESETS = ("smoke",)


def scope(run_dir: Path, variant: str, by: str, preset: str | None = None, base: str | None = None,
          root: Path = ROOT) -> dict:
    """The variant the tester chose at session start (exploration P2, design 7.4) and the smoke preset with its base
    revision (7.7); stored through the state lock."""
    from scripts import state
    if variant not in VARIANTS:
        raise HarnessError("The variant is A, B or C (A: the tester writes the charter, B: the harness proposes, C: the "
                           "agent chooses)")
    if preset is not None and preset not in PRESETS:
        raise HarnessError("The only preset is smoke")
    if preset and not base:
        raise HarnessError("The smoke preset needs --base <rev>: the revision the change is measured against")
    if base and not preset:
        raise HarnessError("--base belongs to --preset smoke")
    if not (by or "").strip():
        raise HarnessError("--by names the tester who chose the variant")
    return state.set_explore_scope(Path(run_dir), {"variant": variant, "preset": preset, "base": base, "by": by.strip()},
                                   Path(root))


def main(argv: list[str]) -> int:
    from scripts import run_folder
    parser = argparse.ArgumentParser(prog="qa.py explore", description=__doc__.splitlines()[0])
    ops = parser.add_subparsers(dest="op", required=True)
    ops.add_parser("import", help="Import every folder of exploration-inbox/ as a finding").add_argument("run")
    o = ops.add_parser("answer", help="Record the tester's answer to one open question")
    o.add_argument("run"); o.add_argument("--finding", required=True)
    o.add_argument("--field", required=True, choices=ANSWER_FIELDS); o.add_argument("--text", required=True)
    ops.add_parser("list", help="The run's findings with their open questions").add_argument("run")
    o = ops.add_parser("scope", help="The variant the tester chose at session start, and the smoke preset (exploration P2)")
    o.add_argument("run"); o.add_argument("--variant", required=True, choices=VARIANTS); o.add_argument("--by", required=True)
    o.add_argument("--preset", choices=PRESETS); o.add_argument("--base", help="Revision the smoke preset measures the change against")
    ops.add_parser("coverage", help="The exploration log per area and the age of each critical path (exploration P2)")
    o = ops.add_parser("promote", help="A candidate the tester reproduced becomes a finding F-<n> (exploration P2)")
    o.add_argument("run"); o.add_argument("--candidate", required=True); o.add_argument("--reproduced-by", required=True)
    args = parser.parse_args(argv)
    if args.op == "coverage":
        from scripts import explore_log, profile as profile_mod
        print(explore_log.render(explore_log.coverage(ROOT, profile_mod.load(ROOT))))
        return 0
    run_dir = run_folder.resolve_run(ROOT, args.run)
    if args.op == "promote":
        print(json.dumps(promote(run_dir, args.candidate, args.reproduced_by, ROOT), ensure_ascii=False, indent=2))
    elif args.op == "scope":
        print(json.dumps(scope(run_dir, args.variant, args.by, args.preset, args.base, ROOT), ensure_ascii=False, indent=2))
    elif args.op == "import":
        created = import_inbox(run_dir, ROOT)
        print(json.dumps(created, ensure_ascii=False, indent=2) if created else f"Nothing to import: {INBOX}/ has no folder")
    elif args.op == "answer":
        print(json.dumps(answer(run_dir, args.finding, args.field, args.text, ROOT), ensure_ascii=False, indent=2))
    else:
        for finding in findings(run_dir):
            questions = ", ".join(finding["questions"]) or "none"
            print(f"{finding['id']}  {finding['title']}  [{finding['platform'] or 'platform?'}]  open questions: {questions}")
    return 0
