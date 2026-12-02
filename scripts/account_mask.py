"""account_mask.py: test account identifiers never stay in evidence, results or carry-over (decision 2026-12-02).

Executors switch test accounts themselves (rule 9, rule 14), so the identifiers of `config/test-accounts.local.json`
reach the device screen, the app logs and the API traffic. Every harness writer of evidence masks them here:
- text (logs, HAR, Maestro output, JSON): each identifier, also URL-encoded, becomes `[account:<alias>]`;
- an accessibility tree: the same replacement in its strings, and the rectangles of the smallest nodes that showed an
  identifier are returned so the screenshot of the same moment is masked there (`device shot`, `device tree`);
- a PNG screenshot: those rectangles are painted black (standard library only, 8 and 16 bit, grey, RGB, RGBA).
A result file with an identifier is refused by the post-write validator (validate_written.py). One-time code values
are never captured: the account switch happens before the first case starts, without screenshots or trees. A code an
executor writes into a result anyway (a 6-8 digit number next to "code", "OTP" or "digits") is refused when written,
replaced by `[code]` when a result merges or an order is built, and by `qa.py mask-accounts` in older runs.
"""
from __future__ import annotations

import json
import re
import struct
import zlib
from pathlib import Path
from urllib.parse import quote, quote_plus

from scripts.common import ROOT, HarnessError, read_json

ACCOUNTS = "config/test-accounts.local.json"
TEXT_SUFFIXES = {".txt", ".log", ".har", ".json", ".jsonl", ".xml", ".md", ".ips", ".yaml", ".yml", ".csv", ".tsv", ".html"}
NODE_SKIP = {"ref", "type", "kind", "role"}
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
CODE_NUMBER = re.compile(r"(?<![\w.,:/+~-])\d{6,8}(?!\w|[.,:/-]\d)")
CODE_WORD = re.compile(r"(?i)\b(?:one[- ]time|otp|passcode|verification|code|kod|digits?)\b")


def load(root: Path = ROOT) -> list[dict]:
    """Aliases and identifiers of the registry (empty when the project has none)."""
    path = Path(root) / ACCOUNTS
    if not path.is_file():
        return []
    data = read_json(path)
    entries = data.get("accounts", []) if isinstance(data, dict) else data
    return [{"alias": a.get("alias") or "account", "identifier": a["identifier"]}
            for a in entries if isinstance(a, dict) and len(str(a.get("identifier") or "")) >= 3]


def _pattern(accounts: list[dict]) -> tuple[re.Pattern | None, dict]:
    forms = {}
    for account in accounts:
        identifier = account["identifier"]
        for form in {identifier, quote(identifier, safe=""), quote_plus(identifier), quote(identifier)}:
            forms[form.lower()] = account["alias"]
    if not forms:
        return None, forms
    ordered = sorted(forms, key=len, reverse=True)
    return re.compile("|".join(re.escape(f) for f in ordered), re.I), forms


def mask_text(text: str, accounts: list[dict]) -> tuple[str, int]:
    pattern, forms = _pattern(accounts)
    if pattern is None:
        return text, 0
    return pattern.subn(lambda m: f"[account:{forms[m.group(0).lower()]}]", text)


def mask_codes(text: str) -> tuple[str, int]:
    """Replace what looks like a one-time code with [code]: a standalone number of 6-8 digits with a code word ("code",
    "OTP", "digits", ...) within 40 characters of the same sentence."""
    parts, last, count = [], 0, 0
    for match in CODE_NUMBER.finditer(text):
        before = re.split(r"[\n.;]", text[max(0, match.start() - 40):match.start()])[-1]
        after = re.split(r"[\n;]|\.(?!\d)", text[match.end():match.end() + 40])[0]
        if CODE_WORD.search(before) or CODE_WORD.search(after):
            parts.append(text[last:match.start()] + "[code]")
            last, count = match.end(), count + 1
    parts.append(text[last:])
    return "".join(parts), count


def mask_secrets(text: str, accounts: list[dict]) -> tuple[str, int]:
    """Identifiers and one-time codes: for files roles write (results, orders), never for logs."""
    text, first = mask_text(text, accounts)
    text, second = mask_codes(text)
    return text, first + second


def contains(text: str, accounts: list[dict]) -> list[str]:
    """Aliases whose identifier appears in the text (for validators: the alias, never the identifier)."""
    pattern, forms = _pattern(accounts)
    return sorted({forms[m.group(0).lower()] for m in pattern.finditer(text)}) if pattern else []


def mask_file(path: Path, accounts: list[dict], codes: bool = False) -> int:
    """Mask one text file in place (one-time codes too for files roles write); binary files are left alone. Returns the
    number of replacements."""
    path = Path(path)
    if not (accounts or codes) or path.suffix.lower() not in TEXT_SUFFIXES or not path.is_file():
        return 0
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return 0
    masked, count = mask_secrets(text, accounts) if codes else mask_text(text, accounts)
    if count:
        path.write_text(masked, encoding="utf-8")
    return count


def mask_folder(folder: Path, accounts: list[dict]) -> dict:
    """Every text file below a folder (a case's artifacts, Maestro's debug output)."""
    files, count = 0, 0
    if accounts and Path(folder).is_dir():
        for path in sorted(Path(folder).rglob("*")):
            n = mask_file(path, accounts)
            if n:
                files, count = files + 1, count + n
    return {"files": files, "replacements": count}


# --- accessibility trees -----------------------------------------------------------------------------

def _nodes(tree: dict) -> tuple[list[dict], dict | None]:
    data = tree.get("tree", tree)
    data = data.get("data", data) if isinstance(data, dict) else {}
    nodes = data.get("nodes") if isinstance(data, dict) else None
    return (nodes if isinstance(nodes, list) else []), (data.get("viewport") if isinstance(data, dict) else None)


def _strings(node: dict):
    for key, value in node.items():
        if key not in NODE_SKIP and isinstance(value, str):
            yield value


def identifier_rects(tree: dict, accounts: list[dict]) -> tuple[list[dict], dict | None]:
    """Rectangles (tree units) of the smallest nodes that show an identifier, and the viewport they refer to."""
    pattern, _ = _pattern(accounts)
    nodes, viewport = _nodes(tree)
    if pattern is None or not nodes:
        return [], viewport
    hits = {n.get("index", i) for i, n in enumerate(nodes) if any(pattern.search(s) for s in _strings(n))}
    parent = {n.get("index", i): n.get("parentIndex") for i, n in enumerate(nodes)}

    def ancestors(index):
        seen = set()
        while index is not None and index not in seen:
            seen.add(index)
            index = parent.get(index)
            if index is not None:
                yield index
    covering = {a for h in hits for a in ancestors(h) if a in hits}
    rects = [n["rect"] for i, n in enumerate(nodes)
             if n.get("index", i) in hits - covering and isinstance(n.get("rect"), dict)]
    if viewport is None and nodes and isinstance(nodes[0].get("rect"), dict):
        viewport = {"width": nodes[0]["rect"].get("width"), "height": nodes[0]["rect"].get("height")}
    return rects, viewport


def mask_tree(tree: dict, accounts: list[dict]) -> tuple[dict, list[dict], dict | None, int]:
    """The masked tree, the rectangles to paint on the screenshot of the same moment, the viewport, replacements."""
    rects, viewport = identifier_rects(tree, accounts)
    text, count = mask_text(json.dumps(tree), accounts)
    return (json.loads(text) if count else tree), rects, viewport, count


# --- PNG ---------------------------------------------------------------------------------------------

def _chunks(blob: bytes):
    if not blob.startswith(PNG_SIGNATURE):
        raise HarnessError("not a PNG file")
    at = len(PNG_SIGNATURE)
    while at + 8 <= len(blob):
        length, kind = struct.unpack(">I4s", blob[at:at + 8])
        yield kind, blob[at + 8:at + 8 + length]
        at += 12 + length


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if pa <= pb and pa <= pc else (b if pb <= pc else c)


def _unfilter(kind: int, line: bytearray, prev: bytearray, bpp: int) -> bytearray:
    n = len(line)
    if kind == 0:
        return line
    if kind == 2:  # Up: bytewise sum without carries between bytes, on one big integer
        a, b = int.from_bytes(line, "big"), int.from_bytes(prev, "big")
        low = int.from_bytes(b"\x7f" * n, "big")
        high = int.from_bytes(b"\x80" * n, "big")
        return bytearray((((a & low) + (b & low)) ^ ((a ^ b) & high)).to_bytes(n, "big"))
    out = line
    if kind == 1:
        for i in range(bpp, n):
            out[i] = (out[i] + out[i - bpp]) & 0xFF
    elif kind == 3:
        for i in range(n):
            left = out[i - bpp] if i >= bpp else 0
            out[i] = (out[i] + ((left + prev[i]) >> 1)) & 0xFF
    elif kind == 4:
        for i in range(n):
            if i >= bpp:
                out[i] = (out[i] + _paeth(out[i - bpp], prev[i], prev[i - bpp])) & 0xFF
            else:
                out[i] = (out[i] + prev[i]) & 0xFF
    else:
        raise HarnessError(f"unknown PNG filter {kind}")
    return out


def mask_png(path: Path, boxes: list[tuple[int, int, int, int]]) -> int:
    """Paint pixel boxes (x, y, width, height) black in place. Rows above the first box keep their encoding; the
    changed rows and the row after them are stored unfiltered, so later rows still decode to the same pixels."""
    path = Path(path)
    blob = path.read_bytes()
    chunks = list(_chunks(blob))
    header = next((d for k, d in chunks if k == b"IHDR"), None)
    if header is None:
        raise HarnessError("PNG without a header")
    width, height, depth, color, _, _, interlace = struct.unpack(">IIBBBBB", header)
    channels = {0: 1, 2: 3, 4: 2, 6: 4}.get(color)
    if channels is None or depth not in (8, 16) or interlace:
        raise HarnessError(f"PNG colour type {color}, depth {depth}, interlace {interlace} cannot be masked")
    size = depth // 8
    bpp, stride = channels * size, width * channels * size
    boxes = [(max(0, x), max(0, y), min(width, x + w) - max(0, x), min(height, y + h) - max(0, y))
             for x, y, w, h in boxes]
    boxes = [b for b in boxes if b[2] > 0 and b[3] > 0]
    if not boxes:
        return 0
    raw = zlib.decompress(b"".join(d for k, d in chunks if k == b"IDAT"))
    first = min(y for _, y, _, _ in boxes)
    last = min(height - 1, max(y + h for _, y, _, h in boxes))  # the row after the last box, re-encoded too
    pixel = bytes([0] * size * (channels - (1 if color in (4, 6) else 0)) + [0xFF] * size * (1 if color in (4, 6) else 0))
    prev = bytearray(stride)
    rows_out = []
    for row in range(height):
        start = row * (stride + 1)
        if row > last:
            rows_out.append(raw[start:])
            break
        line = _unfilter(raw[start], bytearray(raw[start + 1:start + 1 + stride]), prev, bpp)
        if row < first:
            rows_out.append(raw[start:start + 1 + stride])
        else:
            painted = bytearray(line)
            for x, y, w, h in boxes:
                if y <= row < y + h:
                    painted[x * bpp:(x + w) * bpp] = pixel * w
            rows_out.append(b"\x00" + bytes(painted))
        prev = line  # the next row decodes against the original pixels
    data = zlib.compress(b"".join(rows_out), 6)
    out = [PNG_SIGNATURE]
    idat_done = False
    for kind, chunk in chunks:
        if kind == b"IDAT":
            if not idat_done:
                out.append(_chunk(b"IDAT", data))
                idat_done = True
            continue
        out.append(_chunk(kind, chunk))
    path.write_bytes(b"".join(out))
    return len(boxes)


def png_size(path: Path) -> tuple[int, int]:
    header = next(d for k, d in _chunks(Path(path).read_bytes()) if k == b"IHDR")
    return struct.unpack(">II", header[:8])


def mask_screenshot(png: Path, rects: list[dict], viewport: dict | None, pad: int = 4) -> int:
    """Paint the tree rectangles on the screenshot, scaled from the tree units (points on iOS) to its pixels."""
    if not rects:
        return 0
    width, height = png_size(png)
    sx = width / float((viewport or {}).get("width") or width)
    sy = height / float((viewport or {}).get("height") or height)
    boxes = [(int(r.get("x", 0) * sx) - pad, int(r.get("y", 0) * sy) - pad,
              int(r.get("width", 0) * sx) + 2 * pad, int(r.get("height", 0) * sy) + 2 * pad) for r in rects]
    return mask_png(png, boxes)


# --- a run folder made before the masking existed ----------------------------------------------------

def mask_run(run_dir: Path, root: Path = ROOT) -> dict:
    """One pass over a run folder: screenshots masked from the tree of the same name (before the trees themselves),
    every text file, and run-results.json through the state lock. plan.json and run.json are left as they are (state
    the tester accepted). Screenshots without a tree and recordings cannot be checked and are listed for the tester."""
    from scripts import state
    run_dir = Path(run_dir)
    accounts = load(root)
    summary = {"accounts": len(accounts), "screenshots_masked": [], "files": 0, "replacements": 0,
               "state_files": [], "screenshots_unchecked": [], "recordings_unchecked": []}
    trees = {p.stem: p for p in (run_dir / "a11y").glob("*.json")}
    for png in sorted((run_dir / "screenshots").glob("*.png")):
        if png.stem not in trees:
            summary["screenshots_unchecked"].append(png.name)
            continue
        rects, viewport = identifier_rects(read_json(trees[png.stem]), accounts)
        if rects and mask_screenshot(png, rects, viewport):
            summary["screenshots_masked"].append(png.name)
    summary["recordings_unchecked"] = sorted(p.name for p in run_dir.rglob("*.mp4"))
    skip = {run_dir / "run.json", run_dir / "plan.json", run_dir / "run-results.json"}
    written = {run_dir / "results", run_dir / "orders"}  # files roles write: one-time codes too
    for path in sorted(run_dir.rglob("*")):
        if path in skip:
            continue
        n = mask_file(path, accounts, codes=path.parent in written)
        if n:
            summary["files"] += 1
            summary["replacements"] += n
    with state.locked(run_dir):
        results = run_dir / "run-results.json"
        if results.is_file():
            text, n = mask_secrets(json.dumps(state.load(run_dir, "run-results.json", root)), accounts)
            if n:
                state.save(run_dir, "run-results.json", json.loads(text), root)
                summary["state_files"].append("run-results.json")
                summary["replacements"] += n
    return summary
