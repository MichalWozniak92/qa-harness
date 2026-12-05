"""ui_compare.py: scripted comparison of an app screen with its Figma design frame (build step 7, decision 2026-12-05).

The tester exports the design frame as PNG (decision 2026-11-27); the executor captures the matching screen. This
script compares the two pixel by pixel and cuts the places that differ into small crops, so a model views only those
crops instead of two full screenshots. The pixel diff only points at places and never gives a verdict: font
anti-aliasing, live data and rendering differences make noise, and the reviewing role decides what a region means.

Steps (the pixel work runs in `scripts/ui_compare.swift` with ImageIO and CoreGraphics; nothing is installed):
1. Cut the status bar and the home indicator as fractions of each image's own height (per platform, or `crop`).
2. Scale both images to the common width min(design, app, 1170) keeping the aspect; compare the top min(height) rows
   and record both heights.
3. Diff like pixelmatch v5 (YIQ delta, threshold 0.1, anti-aliased pixels not counted).
4. Regions: 16 px cells with at least 4% differing pixels, 8-connected, boxes closer than 16 px merged, ranked by
   differing pixels (at most `max_regions`).
5. The dominant colour of every region in both images; CIEDE2000 between them here in Python, flagged above 5.0.
Output in `out_dir`: side-by-side.png, overlay.png, diff.png, `prepped/r<N>-design.png` and `prepped/r<N>-app.png`
(the guard lets a model read run-folder images only from a `prepped/` folder) and regions.json (the summary).

The Swift source is compiled once with `swiftc -O` into `.cache/bin/ui_compare-<source hash>` and reused; without
swiftc, or when compiling fails, it runs through `/usr/bin/swift` (slower).

    python3 -m scripts.ui_compare <design.png> <app.png> --out <dir> --platform ios|android|web
        [--threshold 0.1] [--max-regions 12] [--crop-top 0.06 --crop-bottom 0.04]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from scripts.common import ROOT, HarnessError, dumps, write_json_atomic

SWIFT = "/usr/bin/swift"
SWIFTC = "/usr/bin/swiftc"
SCRIPT = Path(__file__).resolve().with_name("ui_compare.swift")
OCR_CACHE = Path(".cache") / "ocr"
PARTIAL_ASPECT = 0.85  # the same limit as partialAspect in ui_compare.swift
CACHE_BIN = Path(".cache") / "bin"
TIMEOUT = 300  # seconds per swiftc or swift call
PLATFORM_CROP = {"ios": (0.059, 0.04), "android": (0.035, 0.035), "web": (0.0, 0.0)}
WIDTH_CAP = 1170
CELL = 16
HOT_RATIO = 0.04
MERGE = 16
PAD = 16
CROP_MAX_SIDE = 800
SUMMARY = "regions.json"
STALE_CROP = re.compile(r"r\d+-(design|app)\.png")


# --- colour difference (CIEDE2000) ----------------------------------------------------------------------------------

# sRGB (D65) to XYZ; the reference white is the sum of each row, so RGB white maps to exactly L 100, a 0, b 0.
_M = ((0.4124564, 0.3575761, 0.1804375), (0.2126729, 0.7151522, 0.0721750), (0.0193339, 0.1191920, 0.9503041))
_WHITE = tuple(sum(row) for row in _M)


def _linear(channel: float) -> float:
    c = channel / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _f(t: float) -> float:
    delta = 6.0 / 29.0
    return t ** (1.0 / 3.0) if t > delta ** 3 else t / (3 * delta * delta) + 4.0 / 29.0


def rgb_to_lab(rgb) -> tuple[float, float, float]:
    """CIE L*a*b* (D65) of an 8-bit sRGB colour."""
    linear = [_linear(float(c)) for c in rgb[:3]]
    fx, fy, fz = (_f(sum(m * c for m, c in zip(row, linear)) / white) for row, white in zip(_M, _WHITE))
    return 116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz)


def delta_e00_lab(lab1, lab2, kl: float = 1.0, kc: float = 1.0, kh: float = 1.0) -> float:
    """CIEDE2000 colour difference of two Lab colours (G. Sharma, W. Wu, E. N. Dalal, 2005)."""
    l1, a1, b1 = (float(v) for v in lab1)
    l2, a2, b2 = (float(v) for v in lab2)
    c_bar = (math.hypot(a1, b1) + math.hypot(a2, b2)) / 2.0
    g = 0.5 * (1.0 - math.sqrt(c_bar ** 7 / (c_bar ** 7 + 25.0 ** 7)))
    a1p, a2p = (1.0 + g) * a1, (1.0 + g) * a2
    c1p, c2p = math.hypot(a1p, b1), math.hypot(a2p, b2)
    h1p = math.degrees(math.atan2(b1, a1p)) % 360.0 if (a1p or b1) else 0.0
    h2p = math.degrees(math.atan2(b2, a2p)) % 360.0 if (a2p or b2) else 0.0
    d_lp, d_cp = l2 - l1, c2p - c1p
    if c1p * c2p == 0:
        d_hp = 0.0
    else:
        d_hp = h2p - h1p
        if d_hp > 180.0:
            d_hp -= 360.0
        elif d_hp < -180.0:
            d_hp += 360.0
    d_big_hp = 2.0 * math.sqrt(c1p * c2p) * math.sin(math.radians(d_hp / 2.0))
    l_barp, c_barp = (l1 + l2) / 2.0, (c1p + c2p) / 2.0
    if c1p * c2p == 0:
        h_barp = h1p + h2p
    elif abs(h1p - h2p) <= 180.0:
        h_barp = (h1p + h2p) / 2.0
    elif h1p + h2p < 360.0:
        h_barp = (h1p + h2p + 360.0) / 2.0
    else:
        h_barp = (h1p + h2p - 360.0) / 2.0
    t = (1.0 - 0.17 * math.cos(math.radians(h_barp - 30.0)) + 0.24 * math.cos(math.radians(2.0 * h_barp))
         + 0.32 * math.cos(math.radians(3.0 * h_barp + 6.0)) - 0.20 * math.cos(math.radians(4.0 * h_barp - 63.0)))
    d_theta = 30.0 * math.exp(-(((h_barp - 275.0) / 25.0) ** 2))
    r_c = 2.0 * math.sqrt(c_barp ** 7 / (c_barp ** 7 + 25.0 ** 7))
    s_l = 1.0 + 0.015 * (l_barp - 50.0) ** 2 / math.sqrt(20.0 + (l_barp - 50.0) ** 2)
    s_c = 1.0 + 0.045 * c_barp
    s_h = 1.0 + 0.015 * c_barp * t
    r_t = -math.sin(math.radians(2.0 * d_theta)) * r_c
    dl, dc, dh = d_lp / (kl * s_l), d_cp / (kc * s_c), d_big_hp / (kh * s_h)
    return math.sqrt(max(0.0, dl * dl + dc * dc + dh * dh + r_t * dc * dh))


def delta_e00(rgb1, rgb2) -> float:
    """CIEDE2000 between two 8-bit sRGB colours."""
    return delta_e00_lab(rgb_to_lab(rgb1), rgb_to_lab(rgb2))


# --- running the Swift script ---------------------------------------------------------------------------------------

def _tail(proc) -> str:
    """The last lines of the tool's stderr (stdout when stderr is empty), at most 300 characters."""
    text = (getattr(proc, "stderr", None) or getattr(proc, "stdout", None) or "").strip()
    return "\n".join(text.splitlines()[-5:])[-300:]


def _compiled(root: Path, runner) -> Path | None:
    """The binary compiled from the current source (compiled now when missing, binaries of older sources removed);
    None when swiftc is missing or fails, or the cache folder is not writable: the caller interprets instead."""
    digest = hashlib.sha256(SCRIPT.read_bytes()).hexdigest()[:12]
    target = Path(root).resolve() / CACHE_BIN / f"ui_compare-{digest}"
    if target.is_file() and os.access(target, os.X_OK):
        return target
    tmp = None
    try:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
        os.close(fd)
        proc = runner([SWIFTC, "-O", str(SCRIPT), "-o", tmp], capture_output=True, text=True, timeout=TIMEOUT)
        if proc.returncode != 0 or not os.path.getsize(tmp):
            return None
        os.chmod(tmp, 0o700)
        os.replace(tmp, target)  # atomic: a parallel call either sees no binary or a whole one
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)
    for old in target.parent.glob("ui_compare-*"):
        if old != target:
            try:
                old.unlink()
            except OSError:
                pass
    return target


def _call(runner, argv: list[str], label: str) -> dict:
    try:
        proc = runner(argv, capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise HarnessError(f"{label} took longer than {TIMEOUT} s") from None
    if proc.returncode != 0:
        raise HarnessError(f"{label} failed (exit {proc.returncode}): {_tail(proc) or 'no output'}")
    lines = [line for line in (proc.stdout or "").splitlines() if line.strip().startswith("{")]
    try:
        data = json.loads(lines[-1]) if lines else None
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict):
        raise HarnessError(f"{label} printed no JSON result: {_tail(proc) or 'no output'}")
    return data


def run_engine(request: dict, root: Path = ROOT, runner=subprocess.run) -> tuple[dict, str]:
    """The Swift script's JSON answer to `request` and the engine that gave it ("compiled" or "interpreted")."""
    payload = json.dumps(request, separators=(",", ":"))  # starts with "{": never read as an option
    binary = _compiled(root, runner)
    if binary is not None:
        try:
            return _call(runner, [str(binary), payload], f"ui_compare ({binary.name})"), "compiled"
        except OSError:  # a cached binary that cannot start (removed, not executable): interpret instead
            pass
    try:
        return _call(runner, [SWIFT, str(SCRIPT), payload], f"{SWIFT} {SCRIPT.name}"), "interpreted"
    except FileNotFoundError:
        raise HarnessError(f"UI comparison needs {SWIFT} (Xcode or its command line tools), which was not found") from None


# --- text lines (macOS Vision) and the alignment by shared labels -------------------------------------------------------

def ocr(paths: list[Path], root: Path = ROOT, runner=subprocess.run) -> dict[str, list[dict]]:
    """Text lines of every image, keyed by the resolved path: macOS Vision through `scripts/ocr_vision.swift` (the test
    account masking's OCR, build step 5), cached by the image's hash in `.cache/ocr/`. An image Vision cannot read gets
    no lines; a missing or failing swift raises HarnessError."""
    from scripts import account_mask
    cache = Path(root).resolve() / OCR_CACHE
    found, todo = {}, {}
    for path in paths:
        path = Path(path).resolve()
        cached = cache / f"{hashlib.sha256(path.read_bytes()).hexdigest()}.json"
        if cached.is_file():
            found[str(path)] = json.loads(cached.read_text(encoding="utf-8"))["lines"]
        else:
            todo[str(path)] = cached
    if todo:
        results, errors = account_mask._ocr_batches(list(todo), runner)
        for path, cached in todo.items():
            lines = results[path]["lines"] if path in results else []
            if path not in errors:
                cache.mkdir(mode=0o700, parents=True, exist_ok=True)
                write_json_atomic(cached, {"lines": lines})
            found[path] = lines
    return found


def _anchor_key(text: str) -> str:
    """A label's key: its words without digits and signs; a line with fewer than three letters is no anchor."""
    key = " ".join(re.findall(r"[a-z]+", text.lower()))
    return key if len(key.replace(" ", "")) >= 3 else ""


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2


def text_align(design_lines: list[dict], app_lines: list[dict], design_height: int) -> dict | None:
    """The design-to-app mapping `app = scale * design + (dx, dy)` (pixels, top left corners) from the labels both images
    show once (build step 7 demo: the frame was the summary card and the shot the whole screen, with other prices and
    a wider card). The scale is the ratio of vertical distances between two anchors (or of text heights) that most
    anchors agree with, within 2% of the frame's height, then the median of the agreeing pairs; the others are dropped.
    None with fewer than two agreeing anchors or fewer than half of them."""
    def unique(lines):
        keys = {}
        for line in lines:
            key = _anchor_key(line.get("text", ""))
            if key:
                keys.setdefault(key, []).append(line["box"])
        return {k: v[0] for k, v in keys.items() if len(v) == 1}
    design, app = unique(design_lines), unique(app_lines)
    anchors = sorted(set(design) & set(app), key=lambda k: design[k][1])
    if len(anchors) < 2:
        return None
    heights = _median([design[k][3] for k in anchors]) or 1
    pairs = [(a, b) for i, a in enumerate(anchors) for b in anchors[i + 1:]
             if abs(design[b][1] - design[a][1]) >= 2 * heights]
    candidates = [(app[b][1] - app[a][1]) / (design[b][1] - design[a][1]) for a, b in pairs]
    candidates.append(_median([app[k][3] / max(1, design[k][3]) for k in anchors]))  # the text height ratio
    best = None
    for scale in candidates:  # the scale most anchors agree with (one wrong label must not move the fit)
        if not 0.25 <= scale <= 4:
            continue
        limit = max(8.0, 0.02 * scale * design_height)
        dy = _median([app[k][1] - scale * design[k][1] for k in anchors])
        residuals = {k: abs(app[k][1] - (scale * design[k][1] + dy)) for k in anchors}
        inliers = [k for k in anchors if residuals[k] <= limit]
        key = (len(inliers), -sum(residuals[k] for k in inliers))
        if best is None or key > best[0]:
            best = (key, inliers)
    if best is None or len(best[1]) < 2 or len(best[1]) * 2 < len(anchors):
        return None
    inliers = best[1]
    ratios = [(app[b][1] - app[a][1]) / (design[b][1] - design[a][1]) for a, b in pairs if a in inliers and b in inliers]
    scale = _median(ratios) if ratios else _median([app[k][3] / max(1, design[k][3]) for k in inliers])
    dy = _median([app[k][1] - scale * design[k][1] for k in inliers])
    limit = max(8.0, 0.02 * scale * design_height)
    final = [k for k in anchors if abs(app[k][1] - (scale * design[k][1] + dy)) <= limit]
    inliers = final if len(final) >= 2 else inliers
    dx = _median([app[k][0] - scale * design[k][0] for k in inliers])
    return {"scale": round(scale, 4), "dx": round(dx, 1), "dy": round(dy, 1), "anchors": inliers,
            "dropped": [k for k in anchors if k not in inliers]}


def _visible_rows(align: dict, design_height: int, app_height: int) -> float:
    """The share of the frame's rows that the alignment puts on the app shot."""
    top = align["dy"]
    bottom = align["dy"] + align["scale"] * design_height
    return max(0.0, min(bottom, app_height) - max(top, 0.0)) / max(1.0, bottom - top)


# --- comparison -----------------------------------------------------------------------------------------------------

def crop_fractions(platform: str, crop: dict | None = None) -> dict:
    """The crop fractions of the platform, with `crop` overriding either side."""
    if platform not in PLATFORM_CROP:
        raise HarnessError(f"Unknown platform {platform!r}: use one of {', '.join(sorted(PLATFORM_CROP))}")
    top, bottom = PLATFORM_CROP[platform]
    crop = crop or {}
    unknown = set(crop) - {"top_pct", "bottom_pct"}
    if unknown:
        raise HarnessError(f"Unknown crop key(s) {', '.join(sorted(unknown))}: use top_pct and bottom_pct")
    values = {"top_pct": crop.get("top_pct", top), "bottom_pct": crop.get("bottom_pct", bottom)}
    for key, value in values.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < 0.5:
            raise HarnessError(f"crop {key} is a fraction of the image height from 0 to below 0.5, not {value!r}")
    return {key: float(value) for key, value in values.items()}


def _image(path: Path, label: str) -> Path:
    path = Path(path)
    if not path.is_file():
        raise HarnessError(f"The {label} image {path} does not exist")
    return path.resolve()


def _clear_stale_crops(prepped: Path) -> None:
    """Crops of an earlier comparison in the same folder would be read as regions of this one."""
    for path in prepped.glob("r*-*.png"):
        if STALE_CROP.fullmatch(path.name):
            path.unlink()


def _alignment(design: Path, app: Path, root: Path, runner) -> dict | None:
    """The label alignment of a frame that is not the shot's shape (a part of the screen, or a whole scrolling page),
    when Vision finds shared labels and they put at least 30% of the frame on the shot; else None (the Swift script
    then locates the frame by pixel correlation)."""
    from scripts import figma_import
    try:
        (dw, dh), (aw, ah) = figma_import.png_size(design), figma_import.png_size(app)
    except HarnessError:  # a JPEG app shot: no header sizes here, the Swift script locates the frame
        return None
    ratio = (dh / dw) / (ah / aw)
    if PARTIAL_ASPECT <= ratio <= 1 / PARTIAL_ASPECT:
        return None
    try:
        lines = ocr([design, app], root, runner)
    except HarnessError:
        return None
    align = text_align(lines.get(str(design), []), lines.get(str(app), []), dh)
    return align if align and _visible_rows(align, dh, ah) >= 0.3 else None


def compare(design: Path, app: Path, out_dir: Path, platform: str, crop: dict | None = None,
            threshold: float = 0.1, max_regions: int = 12, delta_e_limit: float = 5.0,
            root: Path = ROOT, runner=subprocess.run, align_text: bool = True) -> dict:
    """Compare the design frame with the app screenshot; write the images and regions.json into `out_dir` and return
    the summary (paths relative to `out_dir`; `seconds` is the wall time of the call, a first compile included).
    Raises HarnessError for bad input or a failure of the Swift tool."""
    started = time.monotonic()
    fractions = crop_fractions(platform, crop)
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not 0 <= threshold <= 1:
        raise HarnessError(f"threshold is from 0 to 1, not {threshold!r}")
    if isinstance(max_regions, bool) or not isinstance(max_regions, int) or max_regions < 0:
        raise HarnessError(f"max_regions is a whole number from 0, not {max_regions!r}")
    design, app = _image(design, "design"), _image(app, "app")
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    prepped = out_dir / "prepped"
    prepped.mkdir(mode=0o700, exist_ok=True)
    _clear_stale_crops(prepped)
    pair = [fractions["top_pct"], fractions["bottom_pct"]]
    request = {"design": str(design), "app": str(app), "out_dir": str(out_dir),
               "crop": {"design": pair, "app": pair}, "width_cap": WIDTH_CAP, "threshold": float(threshold),
               "cell": CELL, "hot_ratio": HOT_RATIO, "merge": MERGE, "max_regions": max_regions, "pad": PAD,
               "crop_max_side": CROP_MAX_SIDE}
    align = _alignment(design, app, root, runner) if align_text else None
    if align:
        request["align"] = {k: align[k] for k in ("scale", "dx", "dy")}
    raw, engine = run_engine(request, root, runner)
    try:
        width, height = int(raw["width"]), int(raw["height"])
        regions = []
        for item in raw.get("regions", []):
            design_color = [int(c) for c in item["design_color"]]
            app_color = [int(c) for c in item["app_color"]]
            x, y, w, h = (int(v) for v in item["box"])
            diff_pixels = int(item["diff_pixels"])
            delta = delta_e00(design_color, app_color)
            regions.append({"id": item["id"], "box": [x, y, w, h], "diff_pixels": diff_pixels,
                            "diff_ratio": round(diff_pixels / max(1, w * h), 4),
                            "design_color": design_color, "app_color": app_color,
                            "delta_e00": round(delta, 2), "color_flag": delta > delta_e_limit,
                            "crops": {"design": item["crops"]["design"], "app": item["crops"]["app"]}})
        summary = {
            "design": design.name, "app": app.name, "platform": platform, "crop": fractions,
            "width": width, "height": height,
            "height_design": int(raw["height_design"]), "height_app": int(raw["height_app"]),
            "height_mismatch_px": abs(int(raw["height_design"]) - int(raw["height_app"])),
            "diff_pixels": int(raw["diff_pixels"]), "diff_ratio": round(int(raw["diff_pixels"]) / max(1, width * height), 6),
            "aa_pixels": int(raw["aa_pixels"]),
            "located": {**raw["located"], **({"anchors": align["anchors"], "dropped": align["dropped"]}
                                              if align and raw["located"].get("mode") == "text" else {})}
            if raw.get("located") else None,
            "files": {"side_by_side": "side-by-side.png", "overlay": "overlay.png", "diff": "diff.png"},
            "regions": regions,
            "engine": engine,
        }
    except (KeyError, TypeError, ValueError) as exc:
        raise HarnessError(f"ui_compare printed an incomplete result ({type(exc).__name__}: {exc})") from None
    summary["seconds"] = round(time.monotonic() - started, 2)
    write_json_atomic(out_dir / SUMMARY, summary)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("design", type=Path, help="Design frame exported from Figma (PNG)")
    parser.add_argument("app", type=Path, help="Screenshot of the same screen in the app (PNG or JPEG)")
    parser.add_argument("--out", type=Path, required=True, help="Output folder (created)")
    parser.add_argument("--platform", required=True, choices=sorted(PLATFORM_CROP))
    parser.add_argument("--threshold", type=float, default=0.1, help="pixelmatch threshold from 0 to 1 (default 0.1)")
    parser.add_argument("--max-regions", type=int, default=12, help="Regions to keep (default 12)")
    parser.add_argument("--crop-top", type=float, help="Fraction of the height cut at the top (default per platform)")
    parser.add_argument("--crop-bottom", type=float, help="Fraction cut at the bottom (default per platform)")
    args = parser.parse_args(argv)
    crop = {key: value for key, value in (("top_pct", args.crop_top), ("bottom_pct", args.crop_bottom))
            if value is not None}
    try:
        summary = compare(args.design, args.app, args.out, args.platform, crop or None, args.threshold,
                          args.max_regions)
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(dumps(summary), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
