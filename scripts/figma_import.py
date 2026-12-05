"""figma_import.py: Figma frames from the tester's manual export into a run folder (brief sections 8 and 10, build step 7).

The tester has no Dev seat: a View seat allows a few Figma MCP or REST calls a month and Figma's acceptable use policy
forbids programmatic access without the owner's permission, so the tester exports the frames as PNG and the harness does
the rest (decisions 2026-11-27 and 2026-12-05).

- `request` records the frames to export for a run (`design/requests.json`): screen, state, platform, the frame link
  with its node-id and the device scale, and prints the list the superagent puts in its one question to the tester.
- `import` moves `<screen>__<state>__<platform>.png` files from the design inbox (`design-inbox/` in the harness
  folder, ignored by git) into `<run>/design/figma/`, records each file's hash, size and import time in
  `design/frames.json` and updates the project's screen map `docs/figma-map.json` (the project has no screen-to-node
  mapping, so it grows with every export). A file named `...__screenshot.png` (or listed with `--screenshot`) is a
  screenshot of the frame taken because the file's owner disabled export: it is marked less accurate.
- `decline` records why a requested frame will not come (no frame, export blocked and no screenshot), so gate 22 sees a
  reason instead of a missing comparison.
- `library import | index | list | match | pick` (decision 2026-12-05): the tester exports every frame of a page at
  once (select all, "Export N layers": a ZIP of PNG files named like the layers) into the inbox; `library import` keeps
  them in `design-library/` (ignored: client designs) with an index and the text of every frame read by macOS Vision
  (`index` fills it for frames without it); `list --grep` searches names and that text; `match` proposes library frames
  for each requested screen and state by the words of their names and texts plus the labels the superagent passes with
  `--words` (a frame the project map already ties to a library name comes first) and writes
  `design/library-candidates.html` for the tester to look at; after the tester's confirmation `pick` copies the frame
  into the run under the harness's name and records the library name in `docs/figma-map.json`, so later tasks reuse
  the mapping and a new export is needed only when the design changes. Build step 7 demo: a page export of 980 layers
  had names like "Cart-6" or "Shipping details-5" and no node-ids, so names alone found nothing; the frames'
  own labels do.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import shutil
import struct
import subprocess
import zipfile
from pathlib import Path

from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic

PLATFORMS = ("ios", "android", "web", "any")
SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)*"
FRAME = re.compile(rf"^(?P<screen>{SLUG})__(?P<state>{SLUG})__(?P<platform>{'|'.join(PLATFORMS)})$")
INBOX = "design-inbox"
LIBRARY = "design-library"
MAP = "docs/figma-map.json"
FIGMA_LINK = re.compile(r"^https://(www\.)?figma\.com/(design|file|proto)/[A-Za-z0-9]+/[^?\s]*\?(.*&)?node-id=[0-9]+[-:][0-9]+")


def parse_name(name: str) -> dict:
    """`<screen>__<state>__<platform>` (lowercase words joined by hyphens), the frame's name in every file and record."""
    match = FRAME.match(name)
    if not match:
        raise HarnessError(f"{name!r} is not <screen>__<state>__<platform>: lowercase words joined by hyphens, two "
                           f"underscores between the parts, platform one of {', '.join(PLATFORMS)} "
                           "(e.g. checkout__empty-cart__ios)")
    return match.groupdict()


def png_size(path: Path) -> tuple[int, int]:
    """Width and height from the PNG header (no image library in the harness runtime)."""
    with open(path, "rb") as handle:
        head = handle.read(24)
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        raise HarnessError(f"{path.name} is not a PNG file; export the frame as PNG")
    return struct.unpack(">II", head[16:24])


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _design(run_dir: Path) -> Path:
    path = Path(run_dir) / "design"
    for sub in ("figma", "app", "compare"):
        (path / sub).mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def load_requests(run_dir: Path) -> dict:
    path = Path(run_dir) / "design/requests.json"
    return read_json(path) if path.is_file() else {"schema_version": 1, "frames": []}


def load_frames(run_dir: Path) -> dict:
    path = Path(run_dir) / "design/frames.json"
    return read_json(path) if path.is_file() else {"schema_version": 1, "frames": []}


def load_map(root: Path = ROOT) -> dict:
    path = Path(root) / MAP
    return read_json(path) if path.is_file() else {"schema_version": 1, "frames": []}


def _map_entry(data: dict, name: str) -> dict | None:
    return next((f for f in data["frames"] if f["name"] == name), None)


def request(run_dir: Path, frames: list[str], scale: float | None = None, root: Path = ROOT) -> dict:
    """Record frames to export: `NAME=LINK` or `NAME` (the link then comes from the screen map)."""
    design = _design(run_dir)
    data = load_requests(run_dir)
    known = load_map(root)
    added = []
    for item in frames:
        name, _, link = item.partition("=")
        name, link = name.strip(), link.strip() or None
        parts = parse_name(name)
        if link is None:
            link = (_map_entry(known, name) or {}).get("link")
        if link and not FIGMA_LINK.match(link):
            raise HarnessError(f"{name}: {link!r} is not a Figma frame link with a node-id (copy the frame's link in Figma: "
                               "right click, Copy link to selection)")
        entry = next((f for f in data["frames"] if f["name"] == name), None)
        if entry is None:
            entry = {"name": name, **parts, "requested_at": iso(), "status": "requested", "reason": None}
            data["frames"].append(entry)
        entry.update(link=link, scale=scale if scale is not None else entry.get("scale"))
        added.append(entry)
    write_json_atomic(design / "requests.json", data)
    return {"requests": added, "inbox": f"{INBOX}/", "text": export_list(data["frames"])}


def export_list(frames: list[dict]) -> str:
    """The list for the superagent's single question: what to export, how to name it, where to put it."""
    lines = [f"Export these frames from Figma as PNG (scale {_scale(frames)}) into {INBOX}/ in the harness folder, "
             "named exactly as below; when the file's owner disabled export, take a screenshot of the frame and add "
             "__screenshot before .png:"]
    for frame in frames:
        if frame.get("status") in {"requested", None}:
            lines.append(f"- {frame['name']}.png  <- {frame.get('link') or 'link unknown: paste the frame link'}")
    return "\n".join(lines)


def _scale(frames: list[dict]) -> str:
    scales = sorted({f.get("scale") for f in frames if f.get("scale")})
    return " / ".join(f"{s:g}x" for s in scales) if scales else "of the target device, e.g. 3x for an iPhone"


def decline(run_dir: Path, name: str, reason: str) -> dict:
    data = load_requests(run_dir)
    entry = next((f for f in data["frames"] if f["name"] == name), None)
    if entry is None:
        raise HarnessError(f"{name} was not requested: python3 qa.py figma request <run> --frame {name}=<link>")
    if not reason.strip():
        raise HarnessError("A declined frame needs its reason (gate 22): no frame in Figma, export blocked, out of scope")
    entry.update(status="declined", reason=reason.strip(), declined_at=iso())
    write_json_atomic(_design(run_dir) / "requests.json", data)
    return entry


def import_inbox(run_dir: Path, root: Path = ROOT, inbox: Path | None = None, screenshots: list[str] | None = None) -> dict:
    """Move matching PNG files from the inbox into the run; anything else stays in the inbox and is reported."""
    inbox = Path(inbox) if inbox else Path(root) / INBOX
    design = _design(run_dir)
    requests = load_requests(run_dir)
    frames = load_frames(run_dir)
    project_map = load_map(root)
    marked = set(screenshots or [])
    imported, skipped = [], []
    for path in sorted(inbox.glob("*")) if inbox.is_dir() else []:
        if path.name.startswith(".") or not path.is_file():
            continue
        stem = path.stem
        accuracy = "export"
        if stem.endswith("__screenshot"):
            stem, accuracy = stem[: -len("__screenshot")], "screenshot"
        if stem in marked:
            accuracy = "screenshot"
        if path.suffix.lower() != ".png":
            skipped.append({"file": path.name, "reason": "not a PNG file"})
            continue
        try:
            parts = parse_name(stem)
            width, height = png_size(path)
        except HarnessError as exc:
            skipped.append({"file": path.name, "reason": str(exc)})
            continue
        digest = _sha(path)
        target = design / "figma" / f"{stem}.png"
        previous = next((f for f in frames["frames"] if f["name"] == stem), None)
        if previous and previous["sha256"] == digest and target.is_file():
            path.unlink()
            skipped.append({"file": path.name, "reason": "same file already imported"})
            continue
        shutil.move(str(path), target)
        target.chmod(0o600)
        request_entry = next((f for f in requests["frames"] if f["name"] == stem), None)
        link = (request_entry or {}).get("link") or (_map_entry(project_map, stem) or {}).get("link")
        record = {"name": stem, **parts, "file": f"design/figma/{stem}.png", "sha256": digest, "width": width,
                  "height": height, "imported_at": iso(), "accuracy": accuracy, "link": link,
                  "requested": request_entry is not None, "replaces": previous["sha256"] if previous else None}
        frames["frames"] = [f for f in frames["frames"] if f["name"] != stem] + [record]
        if request_entry is not None:
            request_entry.update(status="screenshot" if accuracy == "screenshot" else "imported")
        if link:
            _update_map(project_map, record)
        imported.append(record)
    write_json_atomic(design / "frames.json", frames)
    write_json_atomic(design / "requests.json", requests)
    if any(r["link"] for r in imported):
        project_map["updated_at"] = iso()
        write_json_atomic(Path(root) / MAP, project_map)
    waiting = [f["name"] for f in requests["frames"] if f.get("status") == "requested"]
    return {"imported": imported, "skipped": skipped, "waiting": waiting}


def _update_map(project_map: dict, record: dict) -> None:
    entry = _map_entry(project_map, record["name"])
    if entry is None:
        entry = {"name": record["name"], "screen": record["screen"], "state": record["state"], "platform": record["platform"]}
        project_map["frames"].append(entry)
    entry.update(link=record["link"], last_export=record["imported_at"][:10], sha256=record["sha256"],
                 accuracy=record["accuracy"])
    project_map["frames"].sort(key=lambda f: f["name"])


def frame_for(run_dir: Path, screen: str, state: str, platform: str) -> dict | None:
    """The run's frame for a screen and state: the platform's own frame first, else the shared `any` frame."""
    frames = {f["name"]: f for f in load_frames(run_dir)["frames"]}
    return frames.get(f"{screen}__{state}__{platform}") or frames.get(f"{screen}__{state}__any")


# --- frame library (bulk export) -------------------------------------------------------------------

def load_library(root: Path = ROOT) -> dict:
    path = Path(root) / LIBRARY / "index.json"
    return read_json(path) if path.is_file() else {"schema_version": 1, "frames": []}


def _layer_name(name: str) -> str:
    """Figma names an exported layer by its path; keep it readable: `Checkout / Summary - Collection`."""
    return re.sub(r"\s+", " ", Path(name).with_suffix("").as_posix().replace("/", " / ")).strip()


def library_import(root: Path = ROOT, source: Path | None = None, runner=subprocess.run, text_index: bool = True) -> dict:
    """ZIP files and PNG files with Figma's own names from the inbox (or `source`) into the library."""
    root = Path(root)
    inbox = Path(source) if source else root / INBOX
    stamp = iso().replace(":", "").replace("-", "")[:15]
    target = root / LIBRARY / stamp
    index = load_library(root)
    added, skipped = [], []
    items: list[tuple[str, bytes]] = []
    paths = [inbox] if inbox.is_file() else sorted(inbox.glob("*")) if inbox.is_dir() else []
    for path in paths:
        if path.suffix.lower() == ".zip":
            with zipfile.ZipFile(path) as archive:
                for info in archive.infolist():
                    if not info.is_dir() and info.filename.lower().endswith(".png") and not info.filename.startswith("__MACOSX"):
                        items.append((info.filename, archive.read(info)))
            path.unlink()
        elif path.suffix.lower() == ".png" and not FRAME.match(path.stem.removesuffix("__screenshot")):
            items.append((path.name, path.read_bytes()))
            path.unlink()
    for name, data in items:
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            skipped.append({"file": name, "reason": "not a PNG file"})
            continue
        layer = _layer_name(name)
        digest = hashlib.sha256(data).hexdigest()
        current = next((f for f in index["frames"] if f["name"] == layer), None)
        if current and current["sha256"] == digest:
            skipped.append({"file": name, "reason": "unchanged since the last export"})
            continue
        file = target / f"{len(added) + 1:03d}.png"
        file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        file.write_bytes(data)
        file.chmod(0o600)
        width, height = struct.unpack(">II", data[16:24])
        record = {"name": layer, "file": file.relative_to(root).as_posix(), "sha256": digest, "width": width,
                  "height": height, "imported_at": iso(), "replaces": current["sha256"] if current else None}
        index["frames"] = [f for f in index["frames"] if f["name"] != layer] + [record]
        added.append(record)
    index["frames"].sort(key=lambda f: f["name"].lower())
    index["updated_at"] = iso()
    (root / LIBRARY).mkdir(parents=True, exist_ok=True, mode=0o700)
    write_json_atomic(root / LIBRARY / "index.json", index)
    out = {"added": len(added), "changed": sum(1 for a in added if a["replaces"]), "skipped": skipped,
           "frames": len(index["frames"])}
    if added and text_index:
        try:
            out["text_index"] = library_index(root, runner)
        except HarnessError as exc:
            out["text_index"] = {"error": str(exc), "retry": "python3 qa.py figma library index"}
    return out


OCR_MIN_SIDE = 200  # icons, arrows and lines carry no text worth indexing
TEXT_LIMIT = 600


def library_index(root: Path = ROOT, runner=subprocess.run, force: bool = False) -> dict:
    """The text of library frames that have none yet (macOS Vision through scripts/ui_compare.ocr), in index.json."""
    from scripts import ui_compare
    root = Path(root)
    index = load_library(root)
    todo = [f for f in index["frames"] if (force or "text" not in f) and max(f["width"], f["height"]) >= OCR_MIN_SIDE]
    if todo:
        lines = ui_compare.ocr([root / f["file"] for f in todo], root, runner)
        for frame in todo:
            found = lines.get(str((root / frame["file"]).resolve()), [])
            frame["text"] = " | ".join(line["text"] for line in found)[:TEXT_LIMIT]
        index["updated_at"] = iso()
        write_json_atomic(root / LIBRARY / "index.json", index)
    return {"indexed": len(todo), "with_text": sum(1 for f in index["frames"] if f.get("text")),
            "frames": len(index["frames"])}


def _words(text: str) -> set[str]:
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    return {w for w in re.split(r"[^a-z0-9]+", text.lower()) if len(w) > 1}


PLATFORM_WORDS = {"ios": {"ios", "iphone"}, "android": {"android", "pixel"}, "web": {"web", "desktop"}, "any": set()}


def library_list(root: Path = ROOT, grep: str | None = None) -> list[dict]:
    """Library frames whose name or text contains `grep` (case-insensitive), with size and a text excerpt."""
    found = []
    for frame in load_library(root)["frames"]:
        text = frame.get("text") or ""
        if not grep or grep.lower() in frame["name"].lower() or grep.lower() in text.lower():
            found.append({"name": frame["name"], "size": f"{frame['width']}x{frame['height']}",
                          **({"text": text[:160]} if text else {})})
    return found


MAPPED_SCORE = 3.0


def without_text(root: Path = ROOT) -> int:
    """Library frames large enough to carry text whose text was never read."""
    return sum(1 for f in load_library(root)["frames"] if "text" not in f and max(f["width"], f["height"]) >= OCR_MIN_SIDE)


def library_match(run_dir: Path, root: Path = ROOT, limit: int = 5, words: list[str] | None = None) -> list[dict]:
    """Library candidates for every requested frame without a file yet: the project map's earlier choice first, then by
    the words of the screen and state found in the frame's name and text, plus the labels in `words` (what the screen
    shows according to the ticket, e.g. "Subtotal", "Collection") found in its text; platform words break ties. Writes
    `design/library-candidates.html` with the candidates' images for the tester."""
    library = load_library(root)["frames"]
    if not library:
        raise HarnessError(f"The frame library is empty: export the page's frames at once into {INBOX}/ and run "
                           "python3 qa.py figma library import")
    known = {f["name"]: f.get("library_name") for f in load_map(root)["frames"]}
    labels = _words(" ".join(words or []))
    out = []
    for frame in load_requests(run_dir)["frames"]:
        if frame.get("status") != "requested":
            continue
        wanted = _words(frame["screen"]) | _words(frame["state"])
        scored = []
        for item in library:
            name_words, text_words = _words(item["name"]), _words(item.get("text") or "")
            score = len(wanted & name_words) / max(1, len(wanted)) + 0.5 * len(wanted & text_words) / max(1, len(wanted))
            if labels:
                score += len(labels & text_words) / len(labels)
            score += 0.1 * bool(PLATFORM_WORDS[frame["platform"]] & (name_words | text_words))
            if item["name"] == known.get(frame["name"]):
                score = MAPPED_SCORE
            if score > 0:
                scored.append({"name": item["name"], "score": round(score, 2), "size": f"{item['width']}x{item['height']}",
                               "file": item["file"], **({"text": item["text"][:120]} if item.get("text") else {})})
        scored.sort(key=lambda c: (-c["score"], len(c["name"])))
        out.append({"frame": frame["name"], "mapped": known.get(frame["name"]), "candidates": scored[:limit]})
    _candidate_sheet(run_dir, root, out)
    return out


def _candidate_sheet(run_dir: Path, root: Path, matches: list[dict]) -> Path:
    """An HTML page with every candidate's image for the tester (the images never reach a model's context)."""
    parts = ["<!doctype html><meta charset='utf-8'><title>Frame library candidates</title>",
             "<style>body{font:14px system-ui;margin:16px}figure{display:inline-block;margin:8px;vertical-align:top;"
             "max-width:300px}img{max-width:300px;max-height:520px;border:1px solid #ccc}</style>",
             "<p>Pick one frame per screen and state; tell the superagent its name (or that none fits).</p>"]
    for match in matches:
        parts.append(f"<h2>{html.escape(match['frame'])}</h2>")
        for number, candidate in enumerate(match["candidates"], 1):
            src = (Path(root).resolve() / candidate["file"]).as_uri()
            parts.append(f"<figure><img src='{html.escape(src)}' alt=''><figcaption>{number}. "
                         f"<b>{html.escape(candidate['name'])}</b> ({candidate['size']}, score {candidate['score']})"
                         "</figcaption></figure>")
        if not match["candidates"]:
            parts.append("<p>No candidate.</p>")
    path = _design(run_dir) / "library-candidates.html"
    path.write_text("\n".join(parts), encoding="utf-8")
    return path


def library_pick(run_dir: Path, choices: list[str], root: Path = ROOT) -> dict:
    """`<screen>__<state>__<platform>=<library name>`: the tester's confirmed choice into the run and the project map."""
    library = {f["name"]: f for f in load_library(root)["frames"]}
    inbox = Path(run_dir) / "design/.library-pick"
    inbox.mkdir(parents=True, exist_ok=True, mode=0o700)
    names = {}
    for choice in choices:
        frame, _, layer = choice.partition("=")
        parse_name(frame.strip())
        if layer.strip() not in library:
            raise HarnessError(f"{layer.strip()!r} is not in the frame library (python3 qa.py figma library list)")
        shutil.copyfile(Path(root) / library[layer.strip()]["file"], inbox / f"{frame.strip()}.png")
        names[frame.strip()] = layer.strip()
    result = import_inbox(run_dir, root, inbox)
    project_map = load_map(root)
    for record in result["imported"]:
        record["library_name"] = names.get(record["name"])
        entry = _map_entry(project_map, record["name"])
        if entry is None:
            entry = {"name": record["name"], "screen": record["screen"], "state": record["state"],
                     "platform": record["platform"], "link": record.get("link")}
            project_map["frames"].append(entry)
        entry.update(library_name=record["library_name"], last_export=record["imported_at"][:10], sha256=record["sha256"],
                     accuracy="export")
    frames = load_frames(run_dir)
    for record in frames["frames"]:
        if record["name"] in names:
            record["source"] = {"library": names[record["name"]]}
    write_json_atomic(Path(run_dir) / "design/frames.json", frames)
    project_map["frames"].sort(key=lambda f: f["name"])
    project_map["updated_at"] = iso()
    write_json_atomic(Path(root) / MAP, project_map)
    shutil.rmtree(inbox, ignore_errors=True)
    return {"picked": names, "waiting": result["waiting"]}


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    from scripts import run_folder
    parser = argparse.ArgumentParser(prog="qa.py figma", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="op", required=True)
    o = sub.add_parser("request"); o.add_argument("run"); o.add_argument("--frame", action="append", required=True)
    o.add_argument("--scale", type=float)
    o = sub.add_parser("import"); o.add_argument("run"); o.add_argument("--screenshot", action="append")
    o.add_argument("--inbox")
    o = sub.add_parser("decline"); o.add_argument("run"); o.add_argument("--frame", required=True)
    o.add_argument("--reason", required=True)
    sub.add_parser("map")
    o = sub.add_parser("library"); o.add_argument("action", choices=["import", "index", "list", "match", "pick"])
    o.add_argument("run", nargs="?"); o.add_argument("--from", dest="source"); o.add_argument("--grep")
    o.add_argument("--frame", action="append"); o.add_argument("--words", action="append")
    o.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    if args.op == "map":
        print(json.dumps(load_map(root), indent=2, ensure_ascii=False))
        return 0
    if args.op == "library":
        if args.action == "import":
            out = library_import(root, Path(args.source) if args.source else None)
        elif args.action == "index":
            out = library_index(root, force=args.force)
        elif args.action == "list":
            out = library_list(root, args.grep)
        else:
            from scripts import run_folder
            if not args.run:
                raise HarnessError(f"figma library {args.action} needs the run")
            run_dir = run_folder.resolve_run(root, args.run)
            if args.action == "match":
                matches = library_match(run_dir, root, words=args.words)
                out = {"matches": matches, "sheet": f"{run_dir}/design/library-candidates.html (the tester opens it)"}
                unread = without_text(root)
                if unread:
                    out["index_first"] = (f"{unread} library frames have no text yet, so only names were matched: "
                                          "python3 qa.py figma library index (about 0.15 s a frame), then match again")
            else:
                out = library_pick(run_dir, args.frame or [], root)
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0
    run_dir = run_folder.resolve_run(root, args.run)
    if args.op == "request":
        out = request(run_dir, args.frame, args.scale, root)
        print(out["text"])
        return 0
    if args.op == "import":
        out = import_inbox(run_dir, root, Path(args.inbox) if args.inbox else None, args.screenshot)
    else:
        out = decline(run_dir, args.frame, args.reason)
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0
