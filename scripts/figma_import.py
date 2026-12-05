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
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import struct
from pathlib import Path

from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic

PLATFORMS = ("ios", "android", "web", "any")
SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)*"
FRAME = re.compile(rf"^(?P<screen>{SLUG})__(?P<state>{SLUG})__(?P<platform>{'|'.join(PLATFORMS)})$")
INBOX = "design-inbox"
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
    args = parser.parse_args(argv)
    if args.op == "map":
        print(json.dumps(load_map(root), indent=2, ensure_ascii=False))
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
