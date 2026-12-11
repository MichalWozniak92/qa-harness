"""account_mask.py: test account identifiers never stay in evidence, results or carry-over (decision 2026-12-02).

Executors switch test accounts themselves (rule 9, rule 14), so the identifiers of `config/test-accounts.local.json`
reach the device screen, the app logs and the API traffic. Every harness writer of evidence masks them here:
- text (logs, HAR, Maestro output, JSON): each identifier, also URL-encoded, becomes `[account:<alias>]`;
- an accessibility tree: the same replacement in its strings, and the rectangles of the smallest nodes that showed an
  identifier are returned so the screenshot of the same moment is masked there (`device shot`, `device tree`);
- a PNG screenshot: those rectangles are painted black (standard library only, 8 and 16 bit, grey, RGB, RGBA).
Since 0.7.6 the registry may hold a password per account (typed by `qa.py device type-secret`, injected by the secret
wrappers): every password is masked the same way, as `[password:<alias>]`, also JSON-escaped once or twice (a sign-in
body inside a HAR's postData text), and found by the same tree and OCR checks.
A result file with an identifier or a password is refused by the post-write validator (validate_written.py). One-time code values
are never captured: the account switch happens before the first case starts, without screenshots or trees. A code an
executor writes into a result anyway (a 6-8 digit number next to "code", "OTP" or "digits") is refused when written,
replaced by `[code]` when a result merges or an order is built, and by `qa.py mask-accounts` in older runs.

Evidence without a tree of the same moment (a screenshot without a tree, Maestro's own screenshots, screen recordings)
is checked by OCR with the macOS Vision framework through `/usr/bin/swift scripts/ocr_vision.swift` (no install): text
lines that show an identifier are painted black on images, and a recording gets a black box (ffmpeg `drawbox`) over
the frames that showed one. A file that cannot be checked or masked is not kept (tester's decision 2026-12-02).
Every rewrite of an evidence file keeps its modification time: evidence validation reads capture times from it.
"""
from __future__ import annotations

import json
import os
import re
import struct
import subprocess
import tempfile
import unicodedata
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
SWIFT = "/usr/bin/swift"
OCR_SCRIPT = Path(__file__).resolve().with_name("ocr_vision.swift")
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}
VIDEO_SUFFIXES = {".mp4", ".mov"}
OCR_IMAGE_DIRS = ("artifacts", "prepped", "findings")  # besides screenshots/ without a tree: Maestro's screenshots,
# prepped copies, an explore run's attachments waiting in findings/F-<n>/ for the platform answer
RECORDING_DIRS = ("recordings", "artifacts", "findings")
OCR_TIMEOUT = 180  # seconds per swift call before its images: the first call on the build Mac compiled for ~40 s
OCR_SECONDS_PER_IMAGE = 2  # measured: ~0.15 s for a phone screenshot with 30 lines
OCR_BATCH = 200  # images per swift call
MAX_FRAMES = 600  # frames OCR'd per recording; a longer recording is sampled less often than `fps`
FILTERS_PER_PASS = 64  # drawbox filters per ffmpeg pass; more ranges take further passes
MAX_RANGES = 512  # more time ranges are merged pairwise into coarser ones
FFMPEG_TIMEOUT = 120  # seconds, plus a few per second of video
OCR_CONFUSABLE = str.maketrans({"0": "o", "1": "l", "i": "l", "|": "l", "!": "l", ",": ".", ";": ".", "\u00b7": ".",
                                "\u00a9": "@"})


def load(root: Path = ROOT) -> list[dict]:
    """What the masker looks for in the registry (empty when the project has none): each identifier as
    {"alias", "identifier"} and, since 0.7.6, each stored password as {"alias", "identifier": <password>, "kind":
    "password"}, so every caller that masks or refuses identifiers masks and refuses passwords the same way. A password
    shorter than PASSWORD_MIN_LENGTH is left out: the wrappers refuse to type or inject it."""
    from scripts.common import PASSWORD_MIN_LENGTH, registry_secrets
    out = []
    for a in registry_secrets(root):
        alias = a.get("alias") or "account"
        if len(str(a.get("identifier") or "")) >= 3:
            out.append({"alias": alias, "identifier": a["identifier"]})
        if isinstance(a.get("password"), str) and len(a["password"]) >= PASSWORD_MIN_LENGTH:
            out.append({"alias": alias, "identifier": a["password"], "kind": "password"})
    return out


def _forms(value: str) -> set[str]:
    """The ways a value appears in text: as typed, URL-encoded (queries, form bodies) and JSON-escaped once or twice (a
    JSON body inside a HAR's postData text), so a password with a quote or a backslash is found too."""
    encoded = {value, quote(value, safe=""), quote_plus(value), quote(value)}
    forms = set(encoded)
    for form in encoded:
        for ascii_only in (True, False):
            once = json.dumps(form, ensure_ascii=ascii_only)[1:-1]
            forms |= {once, json.dumps(once, ensure_ascii=ascii_only)[1:-1]}
    return forms


def _pattern(accounts: list[dict]) -> tuple[re.Pattern | None, dict]:
    """One pattern for every form of every value, and form -> (alias, kind)."""
    forms = {}
    for account in accounts:
        for form in _forms(account["identifier"]):
            forms.setdefault(form.lower(), (account["alias"], account.get("kind", "account")))
    if not forms:
        return None, forms
    ordered = sorted(forms, key=len, reverse=True)
    return re.compile("|".join(re.escape(f) for f in ordered), re.I), forms


def _label(found: tuple[str, str]) -> str:
    alias, kind = found
    return f"[password:{alias}]" if kind == "password" else f"[account:{alias}]"


def mask_text(text: str, accounts: list[dict]) -> tuple[str, int]:
    pattern, forms = _pattern(accounts)
    if pattern is None:
        return text, 0
    return pattern.subn(lambda m: _label(forms[m.group(0).lower()]), text)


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


def mask_json(value, accounts: list[dict], codes: bool = True):
    """mask_secrets (or mask_text when codes is False) on every string of a JSON value; keys, numbers and the structure
    stay as they are. Returns (masked copy, replacements). Masking the serialized text instead turned a JSON number next
    to a code word into [code] and broke the document (decision 2026-12-03)."""
    if isinstance(value, str):
        return mask_secrets(value, accounts) if codes else mask_text(value, accounts)
    if isinstance(value, dict):
        pairs = [(key, mask_json(item, accounts, codes)) for key, item in value.items()]
        return {key: masked for key, (masked, _) in pairs}, sum(n for _, (_, n) in pairs)
    if isinstance(value, list):
        items = [mask_json(item, accounts, codes) for item in value]
        return [masked for masked, _ in items], sum(n for _, n in items)
    return value, 0


def contains(text: str, accounts: list[dict]) -> list[str]:
    """Aliases whose identifier or password appears in the text (for validators: the alias, never the value)."""
    pattern, forms = _pattern(accounts)
    return sorted({forms[m.group(0).lower()][0] for m in pattern.finditer(text)}) if pattern else []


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
        _rewrite(path, masked.encode("utf-8"))
    return count


def _rewrite(path: Path, data: bytes) -> None:
    """Replace a file's content atomically, keeping its mode and modification time (capture times of evidence)."""
    path = Path(path)
    before = path.stat()
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(tmp, before.st_mode & 0o7777)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))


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
    """Paint pixel boxes (x, y, width, height) black in place, keeping the modification time. Rows above the first box
    keep their encoding; the changed rows and the row after them are stored unfiltered, so later rows still decode to
    the same pixels."""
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
    _rewrite(path, b"".join(out))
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




# --- OCR (macOS Vision through swift) ------------------------------------------------------------------

def _run_tool(runner, argv: list[str], timeout: float, label: str) -> subprocess.CompletedProcess:
    try:
        proc = runner(argv, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        need = f"{SWIFT} (Xcode or its command line tools)" if label == "OCR" else \
            f"{label} (pinned in config/tool-versions.json)"
        raise HarnessError(f"{label} needs {need}, which was not found") from None
    except subprocess.TimeoutExpired:
        raise HarnessError(f"{label} took longer than {timeout:.0f} s") from None
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-300:]
        raise HarnessError(f"{label} failed (exit {proc.returncode}): {detail}")
    return proc


def check_tools(runner=subprocess.run, video: bool = False) -> None:
    """Raise HarnessError unless OCR (swift with the Vision framework) and, for recordings, ffmpeg and ffprobe run; a
    caller checks this before it changes or deletes any file."""
    proc = _run_tool(runner, [SWIFT, str(OCR_SCRIPT), "--check"], OCR_TIMEOUT, "OCR")
    if '"check":"ok"' not in (proc.stdout or "").replace(" ", ""):
        raise HarnessError(f"OCR check gave no answer: {(proc.stderr or proc.stdout or '').strip()[-300:]}")
    if video:
        for tool in ("ffmpeg", "ffprobe"):
            _run_tool(runner, [tool, "-hide_banner", "-version"], FFMPEG_TIMEOUT, tool)


def _ocr_call(paths: list[str], runner) -> tuple[dict, dict]:
    """One swift call: results and per-image errors by the path passed; a failure of the tool itself raises."""
    timeout = OCR_TIMEOUT + OCR_SECONDS_PER_IMAGE * len(paths)
    try:
        proc = runner([SWIFT, str(OCR_SCRIPT), *paths], capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise HarnessError(f"OCR needs {SWIFT} (Xcode or its command line tools), which was not found") from None
    except subprocess.TimeoutExpired:
        raise HarnessError(f"OCR of {len(paths)} image(s) took longer than {timeout} s") from None
    results, errors = {}, {}
    for line in (proc.stdout or "").splitlines():
        if not line.strip().startswith("{"):
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            raise HarnessError("OCR printed a line that is not JSON") from None
        if isinstance(item, dict) and isinstance(item.get("path"), str):
            if "error" in item:
                errors[item["path"]] = str(item["error"])
            else:
                results[item["path"]] = item
    stderr = (proc.stderr or "").strip()[-300:]
    if not results and not errors:
        raise HarnessError(f"OCR failed (exit {proc.returncode}): {stderr or 'no output'}")
    for path in paths:
        if path not in results and path not in errors:
            errors[path] = f"no OCR result (exit {proc.returncode})"
    return results, errors


def _ocr_batches(paths, runner) -> tuple[dict, dict]:
    given = list(dict.fromkeys(str(p) for p in paths))
    results, errors = {}, {}
    for start in range(0, len(given), OCR_BATCH):
        absolute = {os.path.abspath(p): p for p in given[start:start + OCR_BATCH]}  # never read as a swift option
        got, failed = _ocr_call(list(absolute), runner)
        results.update({absolute[k]: v for k, v in got.items() if k in absolute})
        errors.update({absolute[k]: v for k, v in failed.items() if k in absolute})
    return results, errors


def ocr(paths, runner=subprocess.run) -> dict[str, dict]:
    """OCR of images in as few swift calls as possible: {path as given: {"width", "height", "lines": [{"text",
    "confidence", "box": [x, y, w, h]}]}} in pixels with the origin at the top left. Raises HarnessError when swift is
    missing or fails, or when an image could not be read."""
    results, errors = _ocr_batches(paths, runner)
    if errors:
        path, reason = next(iter(errors.items()))
        raise HarnessError(f"OCR could not check {len(errors)} image(s), first {Path(path).name}: {reason}")
    return results


# --- identifiers in OCR lines ---------------------------------------------------------------------------

def _ocr_norm(text: str) -> str:
    """Lower case without spaces or underscores (OCR splits words and drops underscores), with the characters OCR
    confuses folded together (0/o, 1/l/i, comma/full stop, (c)/@, rn/m)."""
    text = re.sub(r"[\s_]+", "", unicodedata.normalize("NFKC", str(text)).lower()).translate(OCR_CONFUSABLE)
    return text.replace("rn", "m").replace("vv", "w")


def _needles(accounts: list[dict]) -> list[tuple[str, int]]:
    """Normalised identifier forms with the number of OCR errors tolerated (none below 8 characters)."""
    forms = set()
    for account in accounts:
        identifier = account["identifier"]
        forms |= {_ocr_norm(f) for f in (identifier, quote(identifier, safe=""), quote_plus(identifier))}
    return [(f, 0 if len(f) < 8 else (1 if len(f) < 16 else 2))
            for f in sorted(forms, key=len, reverse=True) if len(f) >= 3]


def _within(needle: str, text: str, k: int) -> bool:
    """True when the needle occurs in the text with at most k edits (approximate substring match)."""
    if needle in text:
        return True
    if k == 0 or len(text) < len(needle) - k:
        return False
    size = len(needle) // (k + 1)
    if not any(needle[i * size:(i + 1) * size if i < k else None] in text for i in range(k + 1)):
        return False  # k edits leave one of k + 1 pieces intact
    column = list(range(len(needle) + 1))
    for char in text:
        row = [0]
        for i, wanted in enumerate(needle, 1):
            row.append(min(column[i - 1] + (wanted != char), column[i] + 1, row[i - 1] + 1))
        if row[-1] <= k:
            return True
        column = row
    return False


def _found(text: str, needles: list[tuple[str, int]]) -> bool:
    return any(_within(needle, text, k) for needle, k in needles)


def _union(a, b) -> tuple[int, int, int, int]:
    x, y = min(a[0], b[0]), min(a[1], b[1])
    return x, y, max(a[0] + a[2], b[0] + b[2]) - x, max(a[1] + a[3], b[1] + b[3]) - y


def _neighbours(boxes: list[tuple]) -> list[tuple[int, int]]:
    """Pairs of OCR lines that may hold one identifier split by OCR: the second right of the first on the same row,
    or just below it (a wrapped line)."""
    pairs = []
    for i, (x1, y1, w1, h1) in enumerate(boxes):
        for j, (x2, y2, w2, h2) in enumerate(boxes):
            if i == j:
                continue
            size = max(h1, h2)
            rows = min(y1 + h1, y2 + h2) - max(y1, y2)
            columns = min(x1 + w1, x2 + w2) - max(x1, x2)
            same_row = rows >= 0.5 * min(h1, h2) and x2 >= x1 + w1 / 2 and x2 - (x1 + w1) <= 2 * size
            below = y2 >= y1 + h1 / 2 and y2 - (y1 + h1) <= size and columns > 0
            if same_row or below:
                pairs.append((i, j))
    return pairs


def ocr_identifier_boxes(result: dict, accounts: list[dict]) -> list[tuple[int, int, int, int]]:
    """Pixel boxes (x, y, w, h) of the OCR lines of one image that show an identifier: case-insensitive, tolerant of
    spaces OCR puts around "@" or ".", of characters it confuses and, for identifiers of 8 characters or more, of one or
    two misread characters. An identifier split over two neighbouring lines masks both. The whole line box is
    returned, with a margin, also when only part of the line is the identifier."""
    needles = _needles(accounts)
    lines = [line for line in (result or {}).get("lines") or []
             if isinstance(line, dict) and isinstance(line.get("box"), list) and len(line["box"]) == 4]
    if not needles or not lines:
        return []
    boxes = [tuple(int(v) for v in line["box"]) for line in lines]
    texts = [_ocr_norm(line.get("text") or "") for line in lines]
    single = [_found(text, needles) for text in texts]
    hits = [boxes[i] for i in range(len(lines)) if single[i]]
    hits += [_union(boxes[i], boxes[j]) for i, j in _neighbours(boxes)
             if not single[i] and not single[j] and _found(texts[i] + texts[j], needles)]
    width, height = result.get("width"), result.get("height")
    out = []
    for x, y, w, h in hits:
        margin = max(4, round(0.2 * h))
        x0, y0, x1, y1 = max(0, x - margin), max(0, y - margin), x + w + margin, y + h + margin
        x1, y1 = (min(x1, width) if width else x1), (min(y1, height) if height else y1)
        box = (x0, y0, x1 - x0, y1 - y0)
        if box[2] > 0 and box[3] > 0 and box not in out:
            out.append(box)
    return out


# --- images ----------------------------------------------------------------------------------------------

def _paint(path: Path, result: dict, accounts: list[dict]) -> int:
    boxes = ocr_identifier_boxes(result, accounts)
    if not boxes:
        return 0
    rects = [{"x": x, "y": y, "width": w, "height": h} for x, y, w, h in boxes]
    return mask_screenshot(path, rects, {"width": result.get("width"), "height": result.get("height")}, pad=0)


def mask_images_ocr(paths, accounts: list[dict], runner=subprocess.run) -> dict:
    """OCR of images in one batch; lines that show an identifier are painted black (PNG). An image that cannot be
    checked, or shows an identifier and cannot be painted (JPEG, palette PNG), is deleted. Returns {"checked": n,
    "masked": {path: boxes}, "deleted": {path: reason}}; with no test accounts nothing runs."""
    paths = list(dict.fromkeys(str(p) for p in paths))
    summary = {"checked": 0, "masked": {}, "deleted": {}}
    if not accounts or not paths:
        return summary
    try:
        results, errors = _ocr_batches(paths, runner)
    except HarnessError as exc:
        results, errors = {}, {p: str(exc) for p in paths}
    for path in paths:
        if path not in results:
            Path(path).unlink(missing_ok=True)
            reason = errors.get(path, "no result")
            summary["deleted"][path] = f"could not be checked for test account identifiers ({reason})"
            continue
        summary["checked"] += 1
        try:
            count = _paint(Path(path), results[path], accounts)
        except (HarnessError, OSError, struct.error, zlib.error) as exc:
            Path(path).unlink(missing_ok=True)
            summary["deleted"][path] = f"shows a test account identifier and could not be masked ({exc})"
            continue
        if count:
            summary["masked"][path] = count
    return summary


def mask_image_ocr(path: Path, accounts: list[dict], runner=subprocess.run) -> int:
    """OCR one image and paint the lines that show an identifier; returns the number of boxes painted. An image that
    cannot be checked or masked is deleted and HarnessError says why (a file that cannot be checked is not kept)."""
    got = mask_images_ocr([path], accounts, runner)
    if str(path) in got["deleted"]:
        raise HarnessError(f"{Path(path).name} not kept: it {got['deleted'][str(path)]}")
    return got["masked"].get(str(path), 0)


# --- recordings ------------------------------------------------------------------------------------------

def _iou(a, b) -> float:
    w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    inter = w * h
    return inter / float(a[2] * a[3] + b[2] * b[3] - inter)


def _near(a, b) -> bool:
    """b overlaps a grown by a's height on every side (the same text, moved a little between two frames)."""
    grow = a[3]
    return (b[0] < a[0] + a[2] + grow and a[0] - grow < b[0] + b[2]
            and b[1] < a[1] + a[3] + grow and a[1] - grow < b[1] + b[3])


def time_ranges(hits: list[tuple[float, list]], step: float, pad: float = 0.5) -> list[dict]:
    """Merge OCR boxes of sampled frames ([(seconds, [box, ...]), ...], one sample every `step` seconds) into drawbox
    ranges [{"start", "end", "box"}]. A box seen in neighbouring samples (one missed sample allowed) at about the same
    place is one track; a still track is one range from `pad` before its first sample to `pad` after its last, and a
    moving one covers each stretch between two samples with the union of both boxes."""
    tracks: list[list] = []
    for t, boxes in sorted(hits, key=lambda hit: hit[0]):
        for box in boxes:
            box = tuple(box)
            for track in tracks:
                last_t, last_box = track[-1]
                if last_t < t <= last_t + 2 * step + 1e-6 and _near(last_box, box):
                    track.append((t, box))
                    break
            else:
                tracks.append([(t, box)])
    ranges = []
    for track in tracks:
        segments = [[track[0][0] - pad, track[0][0], track[0][1]]]
        segments += [[a, b, _union(p, q)] for (a, p), (b, q) in zip(track, track[1:])]
        segments.append([track[-1][0], track[-1][0] + pad, track[-1][1]])
        merged = [segments[0]]
        for start, end, box in segments[1:]:
            last = merged[-1]
            if _iou(last[2], box) >= 0.6:
                last[1], last[2] = max(last[1], end), _union(last[2], box)
            else:
                merged.append([start, end, box])
        ranges += [{"start": round(max(0.0, s), 3), "end": round(e, 3), "box": tuple(b)} for s, e, b in merged]
    ranges.sort(key=lambda r: (r["start"], r["box"]))
    while len(ranges) > MAX_RANGES:  # bounded filter graph: neighbours in time become one coarser box
        pairs = [ranges[i:i + 2] for i in range(0, len(ranges), 2)]
        ranges = [{"start": min(r["start"] for r in pair), "end": max(r["end"] for r in pair),
                   "box": _union(pair[0]["box"], pair[-1]["box"])} for pair in pairs]
    return ranges


def _duration(path: Path, runner) -> float:
    proc = _run_tool(runner, ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                              "-of", "default=noprint_wrappers=1:nokey=1", str(path)], FFMPEG_TIMEOUT, "ffprobe")
    try:
        value = float((proc.stdout or "").split()[0])
    except (ValueError, IndexError):
        value = 0.0
    if not 0 < value < float("inf"):
        size = path.stat().st_size if path.is_file() else 0
        said = " ".join(((proc.stdout or "") + " " + (proc.stderr or "")).split())[:120] or "nothing"
        raise HarnessError(f"ffprobe found no duration ({size} bytes; ffprobe said: {said}); an empty or unfinished "
                           "recording")
    return value


def _draw(path: Path, ranges: list[dict], runner, duration: float, before: os.stat_result) -> int:
    """Re-encode with black filled drawbox filters, FILTERS_PER_PASS per pass, then replace the file atomically with its
    mode and modification time kept. Returns the number of passes."""
    filters = [f"drawbox=x={b[0]}:y={b[1]}:w={b[2]}:h={b[3]}:color=black:t=fill:"
               f"enable='between(t,{r['start']:.3f},{r['end']:.3f})'" for r in ranges for b in [r["box"]]]
    chunks = [filters[i:i + FILTERS_PER_PASS] for i in range(0, len(filters), FILTERS_PER_PASS)]
    temps = [path.with_name(f".{path.stem}.masking-{n}{path.suffix}") for n in range(len(chunks))]
    source = path
    try:
        for chunk, target in zip(chunks, temps):
            _run_tool(runner, ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(source),
                               "-vf", ",".join(chunk + ["pad=ceil(iw/2)*2:ceil(ih/2)*2"]),
                               "-map", "0:v:0", "-map", "0:a?", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                               "-pix_fmt", "yuv420p", "-c:a", "copy", "-map_metadata", "0", "-movflags", "+faststart",
                               str(target)], FFMPEG_TIMEOUT + 4 * duration, "ffmpeg")
            if not target.is_file() or target.stat().st_size == 0:
                raise HarnessError("ffmpeg wrote no video")
            source = target
        os.chmod(source, before.st_mode & 0o7777)
        os.replace(source, path)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    finally:
        for temp in temps:
            temp.unlink(missing_ok=True)
    return len(chunks)


def mask_recording(path: Path, accounts: list[dict], runner=subprocess.run, fps: float = 2) -> dict:
    """Mask a screen recording in place: frames sampled with ffmpeg (`fps` per second, at most MAX_FRAMES) into a
    temporary folder next to it, OCR'd in one swift call, boxes merged into time ranges (padded by half a second or one
    sample), then a black drawbox over each range. A recording that cannot be checked or masked (ffprobe, ffmpeg or OCR
    failing) is deleted. Returns {"path", "status": unchanged|masked|deleted, "frames", "ranges", "passes"?, "reason"?};
    with no test accounts nothing runs."""
    path = Path(path)
    report = {"path": str(path), "status": "unchanged", "frames": 0, "ranges": 0}
    if not accounts or not path.is_file():
        return report
    try:
        before = path.stat()
        duration = _duration(path, runner)
        rate = min(float(fps), MAX_FRAMES / duration)
        hits = []
        with tempfile.TemporaryDirectory(prefix=".ocr-frames-", dir=path.parent) as tmp:
            _run_tool(runner, ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-vf", f"fps={rate:.6f}",
                               "-q:v", "3", "-frame_pts", "1", str(Path(tmp) / "frame-%08d.jpg")],
                      FFMPEG_TIMEOUT + 2 * duration, "ffmpeg")
            frames = sorted(Path(tmp).glob("frame-*.jpg"))
            if not frames:
                raise HarnessError("ffmpeg extracted no frames")
            results = ocr(frames, runner)
            for frame in frames:
                boxes = ocr_identifier_boxes(results[str(frame)], accounts)
                if boxes:
                    hits.append((int(frame.stem.split("-")[-1]) / rate, boxes))  # -frame_pts: number = seconds * rate
        report["frames"] = len(frames)
        ranges = time_ranges(hits, 1.0 / rate, max(0.5, 1.0 / rate))
        report["ranges"] = len(ranges)
        if ranges:
            report["passes"] = _draw(path, ranges, runner, duration, before)
            report["status"] = "masked"
    except (HarnessError, OSError) as exc:
        path.unlink(missing_ok=True)
        report.update(status="deleted", reason=f"could not be checked or masked for test account identifiers ({exc})")
    return report


# --- a run folder made before the masking existed ----------------------------------------------------

def _evidence(run_dir: Path, folders, suffixes) -> list[Path]:
    found = set()
    for folder in folders:
        for path in (run_dir / folder).rglob("*"):
            rel = path.relative_to(run_dir).parts
            if path.is_file() and path.suffix.lower() in suffixes and not any(p.startswith(".") for p in rel):
                found.add(path)
    return sorted(found)


def mask_run(run_dir: Path, root: Path = ROOT, runner=subprocess.run) -> dict:
    """One pass over a run folder: screenshots masked from the tree of the same stem (before the trees themselves),
    screenshots without a readable tree, images under artifacts/ (Maestro's screenshots), prepped/ and findings/ (an
    explore run's waiting attachments) checked by OCR, recordings (recordings/, artifacts/, findings/) masked frame by
    frame, every text file, and run-results.json through the state lock. plan.json and run.json are left as they are (state the tester accepted). A file that cannot be checked or
    masked is deleted and listed under "deleted" with the reason; when OCR or ffmpeg cannot run at all, HarnessError is
    raised before any file changes. With no test accounts no image or recording is opened."""
    from scripts import state
    run_dir = Path(run_dir)
    accounts = load(root)
    summary = {"accounts": len(accounts), "screenshots_masked": [], "images_masked": [], "recordings_masked": [],
               "deleted": [], "images_checked": 0, "recordings_checked": 0, "files": 0, "replacements": 0,
               "state_files": []}
    rel = lambda p: Path(p).relative_to(run_dir).as_posix()  # noqa: E731
    if accounts:
        trees = {p.stem: p for p in _evidence(run_dir, ["a11y"], {".json"})}
        paired, images = [], []
        for shot in _evidence(run_dir, ["screenshots"], IMAGE_SUFFIXES):
            if shot.stem not in trees:
                images.append(shot)
                continue
            try:
                paired.append((shot, *identifier_rects(read_json(trees[shot.stem]), accounts)))
            except (HarnessError, OSError):
                images.append(shot)  # an unreadable tree: OCR instead
        images += [p for p in _evidence(run_dir, OCR_IMAGE_DIRS, IMAGE_SUFFIXES) if p not in images]
        recordings = _evidence(run_dir, RECORDING_DIRS, VIDEO_SUFFIXES)
        if images or recordings:
            try:
                check_tools(runner, video=bool(recordings))
            except HarnessError as exc:
                raise HarnessError(f"{exc}; no file was changed: fix it and run mask-accounts again") from None
        for shot, rects, viewport in paired:
            try:
                if rects and mask_screenshot(shot, rects, viewport):
                    summary["screenshots_masked"].append(shot.name)
            except (HarnessError, OSError, struct.error, zlib.error) as exc:
                shot.unlink(missing_ok=True)
                summary["deleted"].append({"file": rel(shot), "reason": f"shows a test account identifier and could "
                                                                        f"not be masked ({exc})"})
        got = mask_images_ocr(images, accounts, runner)
        summary["images_checked"] = got["checked"]
        summary["images_masked"] = [rel(p) for p in got["masked"]]
        summary["deleted"] += [{"file": rel(p), "reason": reason} for p, reason in got["deleted"].items()]
        for video in recordings:
            report = mask_recording(video, accounts, runner)
            if report["status"] == "deleted":
                summary["deleted"].append({"file": rel(video), "reason": report["reason"]})
                continue
            summary["recordings_checked"] += 1
            if report["status"] == "masked":
                summary["recordings_masked"].append(rel(video))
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
            masked, n = mask_json(state.load(run_dir, "run-results.json", root), accounts)
            if n:
                state.save(run_dir, "run-results.json", masked, root)
                summary["state_files"].append("run-results.json")
                summary["replacements"] += n
    return summary
