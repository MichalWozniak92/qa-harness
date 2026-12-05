"""Build step 7 (decision 2026-12-05): the scripted UI comparison of an app screenshot with its Figma frame. CIEDE2000
against Sharma, Wu and Dalal (2005), the Swift tool's call and fallback with fakes, and the real comparison on
synthetic PNGs written here (skipped without /usr/bin/swift)."""
from __future__ import annotations

import json
import os
import struct
import subprocess
import zlib
from pathlib import Path

import pytest

from scripts import ui_compare
from scripts.common import HarnessError

HAVE_SWIFT = Path(ui_compare.SWIFT).exists()


def real(test):
    """A test that runs the Swift comparison: slow, and skipped without swift."""
    test = pytest.mark.skipif(not HAVE_SWIFT, reason="needs /usr/bin/swift (Xcode or its command line tools)")(test)
    return pytest.mark.slow(test)


WHITE, GREY, DARK = (255, 255, 255), (229, 229, 234), (40, 40, 48)
RED, BLUE = (220, 40, 40), (40, 90, 220)


# --- synthetic images -----------------------------------------------------------------------------------------------

def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


class Canvas:
    """An RGBA image with filled rectangles, saved as an sRGB-tagged PNG (zlib and struct only)."""

    def __init__(self, width: int, height: int, background=WHITE):
        self.width, self.height = width, height
        self.pixels = bytearray(bytes((*background, 255)) * (width * height))

    def rect(self, x: int, y: int, w: int, h: int, color) -> Canvas:
        row = bytes((*color, 255)) * w
        for yy in range(y, y + h):
            start = (yy * self.width + x) * 4
            self.pixels[start:start + w * 4] = row
        return self

    def save(self, path: Path) -> Path:
        stride = self.width * 4
        raw = b"".join(b"\x00" + bytes(self.pixels[y * stride:(y + 1) * stride]) for y in range(self.height))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", struct.pack(">IIBBBBB", self.width, self.height, 8, 6,
                                                                              0, 0, 0))
                         + _chunk(b"sRGB", b"\x00") + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b""))
        return path


def screen(width: int = 120, height: int = 240, scale: int = 1) -> Canvas:
    """A phone-like screen: a header bar, two cards with text stripes and a button; coordinates times `scale`."""
    s = scale
    canvas = Canvas(width * s, height * s)
    canvas.rect(0, 20 * s, width * s, 24 * s, GREY)
    for top in (60, 140):
        canvas.rect(8 * s, top * s, (width - 16) * s, 64 * s, GREY)
        for line in range(3):
            canvas.rect(16 * s, (top + 10 + line * 14) * s, (width - 48 - line * 12) * s, 6 * s, DARK)
    return canvas


def png_size(path: Path) -> tuple[int, int]:
    return struct.unpack(">II", path.read_bytes()[16:24])


def _overlaps(box, rect) -> bool:
    x, y, w, h = box
    rx, ry, rw, rh = rect
    return x < rx + rw and rx < x + w and y < ry + rh and ry < y + h


@pytest.fixture(scope="module")
def engine_root(tmp_path_factory) -> Path:
    """One harness root for the real tests, so the Swift source is compiled once per module."""
    return tmp_path_factory.mktemp("engine-root")


# --- CIEDE2000 ------------------------------------------------------------------------------------------------------

SHARMA_2005 = [  # Table 1 of Sharma, Wu, Dalal (2005): Lab 1, Lab 2, delta E00
    ((50.0000, 2.6772, -79.7751), (50.0000, 0.0000, -82.7485), 2.0425),
    ((50.0000, 3.1571, -77.2803), (50.0000, 0.0000, -82.7485), 2.8615),
    ((50.0000, -1.3802, -84.2814), (50.0000, 0.0000, -82.7485), 1.0000),
    ((50.0000, 0.0000, 0.0000), (50.0000, -1.0000, 2.0000), 2.3669),
    ((50.0000, 2.4900, -0.0010), (50.0000, -2.4900, 0.0009), 7.1792),
    ((50.0000, 2.4900, -0.0010), (50.0000, -2.4900, 0.0011), 7.2195),
    ((50.0000, -0.0010, 2.4900), (50.0000, 0.0011, -2.4900), 4.7461),
    ((50.0000, 2.5000, 0.0000), (73.0000, 25.0000, -18.0000), 27.1492),
    ((50.0000, 2.5000, 0.0000), (61.0000, -5.0000, 29.0000), 22.8977),
    ((50.0000, 2.5000, 0.0000), (56.0000, -27.0000, -3.0000), 31.9030),
    ((60.2574, -34.0099, 36.2677), (60.4626, -34.1751, 39.4387), 1.2644),
    ((63.0109, -31.0961, -5.8663), (62.8187, -29.7946, -4.0864), 1.2630),
    ((22.7233, 20.0904, -46.6940), (23.0331, 14.9730, -42.5619), 2.0373),
    ((90.9257, -0.5406, -0.9208), (88.6381, -0.8985, -0.7239), 1.5381),
    ((2.0776, 0.0795, -1.1350), (0.9033, -0.0636, -0.5514), 0.9082),
]


@pytest.mark.parametrize("lab1, lab2, expected", SHARMA_2005)
def test_delta_e00_matches_the_sharma_reference_pairs(lab1, lab2, expected):
    assert ui_compare.delta_e00_lab(lab1, lab2) == pytest.approx(expected, abs=1e-4)
    assert ui_compare.delta_e00_lab(lab2, lab1) == pytest.approx(expected, abs=1e-4)  # symmetric


def test_rgb_to_lab_and_rgb_delta():
    assert ui_compare.rgb_to_lab((255, 255, 255)) == pytest.approx((100.0, 0.0, 0.0), abs=1e-6)
    assert ui_compare.rgb_to_lab((0, 0, 0)) == pytest.approx((0.0, 0.0, 0.0), abs=1e-6)
    assert ui_compare.rgb_to_lab((255, 0, 0)) == pytest.approx((53.24, 80.09, 67.20), abs=0.02)  # sRGB red, D65
    assert ui_compare.delta_e00((10, 20, 30), (10, 20, 30)) == 0.0
    assert ui_compare.delta_e00(RED, BLUE) > 30 and ui_compare.delta_e00((200, 60, 60), (212, 66, 66)) < 5


def test_crop_fractions_per_platform_and_override():
    assert ui_compare.crop_fractions("ios") == {"top_pct": 0.059, "bottom_pct": 0.04}
    assert ui_compare.crop_fractions("android") == {"top_pct": 0.035, "bottom_pct": 0.035}
    assert ui_compare.crop_fractions("web") == {"top_pct": 0.0, "bottom_pct": 0.0}
    assert ui_compare.crop_fractions("ios", {"top_pct": 0.1}) == {"top_pct": 0.1, "bottom_pct": 0.04}
    for bad in ({"top_pct": 0.7}, {"top_pct": "0.1"}, {"left_pct": 0.1}):
        with pytest.raises(HarnessError):
            ui_compare.crop_fractions("ios", bad)
    with pytest.raises(HarnessError, match="Unknown platform"):
        ui_compare.crop_fractions("watchos")


# --- the tool call, with fakes --------------------------------------------------------------------------------------

FAKE_RESULT = {"width": 120, "height": 216, "height_design": 216, "height_app": 220, "diff_pixels": 600,
               "aa_pixels": 7, "source": {"design": [120, 240], "app": [120, 244]},
               "regions": [{"id": "r1", "box": [30, 86, 50, 40], "diff_pixels": 600,
                            "design_color": list(RED), "app_color": list(BLUE),
                            "crops": {"design": "prepped/r1-design.png", "app": "prepped/r1-app.png"}},
                           {"id": "r2", "box": [0, 0, 10, 10], "diff_pixels": 20,
                            "design_color": [255, 255, 255], "app_color": [254, 254, 254],
                            "crops": {"design": "prepped/r2-design.png", "app": "prepped/r2-app.png"}}]}


class FakeTools:
    """swiftc and swift as the comparison calls them. `compile` is "ok" (writes the -o file), "fail" or "missing";
    `swift` is "ok", "missing", "fail", "slow" or "garbage"."""

    def __init__(self, compile="ok", swift="ok"):
        self.compile, self.swift, self.calls = compile, swift, []

    def __call__(self, argv, **kwargs):
        self.calls.append(list(argv))
        assert kwargs.get("timeout") == ui_compare.TIMEOUT and kwargs.get("capture_output")
        if argv[0] == ui_compare.SWIFTC:
            if self.compile == "missing":
                raise FileNotFoundError(argv[0])
            if self.compile == "fail":
                return subprocess.CompletedProcess(argv, 1, "", "error: something\n")
            Path(argv[argv.index("-o") + 1]).write_text("#!/bin/sh\n")
            return subprocess.CompletedProcess(argv, 0, "", "")
        if self.swift == "missing":
            raise FileNotFoundError(argv[0])
        if self.swift == "slow":
            raise subprocess.TimeoutExpired(argv, ui_compare.TIMEOUT)
        if self.swift == "fail":
            return subprocess.CompletedProcess(argv, 1, "", "noise\n" * 100 + "ui_compare: cannot read image /x.png\n")
        if self.swift == "garbage":
            return subprocess.CompletedProcess(argv, 0, "not json\n", "")
        return subprocess.CompletedProcess(argv, 0, "warning: x\n" + json.dumps(FAKE_RESULT) + "\n", "")

    def runs(self):
        return [call for call in self.calls if call[0] != ui_compare.SWIFTC]


def _pair(tmp_path):
    return screen().save(tmp_path / "design.png"), screen().save(tmp_path / "app.png")


def test_fake_compiled_run_builds_the_summary_and_reuses_the_binary(tmp_path):
    design, app = _pair(tmp_path)
    fake, root, out = FakeTools(), tmp_path / "root", tmp_path / "run" / "compare"
    stale = root / ".cache" / "bin" / "ui_compare-000000000000"  # compiled from an older source
    stale.parent.mkdir(parents=True)
    stale.write_text("old")
    summary = ui_compare.compare(design, app, out, "ios", root=root, runner=fake)
    assert not stale.exists()
    compiled = [call for call in fake.calls if call[0] == ui_compare.SWIFTC]
    assert len(compiled) == 1 and compiled[0][1:3] == ["-O", str(ui_compare.SCRIPT)]
    binary = Path(fake.runs()[0][0])
    assert binary.parent == root.resolve() / ".cache" / "bin" and binary.name.startswith("ui_compare-")
    request = json.loads(fake.runs()[0][1])
    assert request["design"] == str(design.resolve()) and request["out_dir"] == str(out.resolve())
    assert request["crop"] == {"design": [0.059, 0.04], "app": [0.059, 0.04]} and request["width_cap"] == 1170
    assert summary["engine"] == "compiled" and summary["design"] == "design.png" and summary["platform"] == "ios"
    assert summary["height_mismatch_px"] == 4 and summary["diff_ratio"] == round(600 / (120 * 216), 6)
    first, second = summary["regions"]
    assert first["color_flag"] is True and first["delta_e00"] > 5 and first["diff_ratio"] == 0.3
    assert second["color_flag"] is False and second["delta_e00"] < 1
    assert json.loads((out / "regions.json").read_text()) == summary
    assert (out.stat().st_mode & 0o777) == 0o700 and (out / "prepped").is_dir()
    ui_compare.compare(design, app, out, "ios", root=root, runner=fake)
    assert len([call for call in fake.calls if call[0] == ui_compare.SWIFTC]) == 1  # compiled once, then reused


@pytest.mark.parametrize("compile", ["fail", "missing"])
def test_fake_compile_problem_falls_back_to_the_interpreter(tmp_path, compile):
    design, app = _pair(tmp_path)
    fake = FakeTools(compile=compile)
    summary = ui_compare.compare(design, app, tmp_path / "out", "web", crop={"top_pct": 0.1}, root=tmp_path, runner=fake)
    assert summary["engine"] == "interpreted" and summary["crop"] == {"top_pct": 0.1, "bottom_pct": 0.0}
    argv = fake.runs()[0]
    assert argv[:2] == [ui_compare.SWIFT, str(ui_compare.SCRIPT)] and argv[2].startswith("{")
    assert not list((tmp_path / ".cache" / "bin").glob("*"))  # no half-written binary is left


def test_fake_unwritable_cache_falls_back_to_the_interpreter(tmp_path):
    design, app = _pair(tmp_path)
    (tmp_path / ".cache").write_text("a file where the cache folder belongs")
    fake = FakeTools()
    assert ui_compare.compare(design, app, tmp_path / "out", "web", root=tmp_path, runner=fake)["engine"] == "interpreted"
    assert [call[0] for call in fake.calls] == [ui_compare.SWIFT]


@pytest.mark.parametrize("swift, message", [("missing", "needs /usr/bin/swift"), ("slow", "longer than 300 s"),
                                            ("fail", "(?s)exit 1.*cannot read image"), ("garbage", "no JSON result")])
def test_fake_tool_failures_become_harness_errors(tmp_path, swift, message):
    design, app = _pair(tmp_path)
    with pytest.raises(HarnessError, match=message) as info:
        ui_compare.compare(design, app, tmp_path / "out", "web", root=tmp_path, runner=FakeTools("missing", swift))
    assert len(str(info.value)) < 400  # only the tail of stderr


def test_fake_cached_binary_that_cannot_start_and_incomplete_results(tmp_path):
    design, app = _pair(tmp_path)
    fake = FakeTools()

    def unstartable(argv, **kwargs):
        if "ui_compare-" in argv[0]:
            raise PermissionError(argv[0])
        return fake(argv, **kwargs)

    summary = ui_compare.compare(design, app, tmp_path / "out", "web", root=tmp_path, runner=unstartable)
    assert summary["engine"] == "interpreted" and fake.runs()[-1][0] == ui_compare.SWIFT

    def partial(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 0, '{"width": 120}\n', "")

    with pytest.raises(HarnessError, match="incomplete result"):
        ui_compare.compare(design, app, tmp_path / "out", "web", root=tmp_path, runner=partial)


def test_bad_input_is_refused_before_any_tool_runs(tmp_path):
    design, app = _pair(tmp_path)
    fake = FakeTools()
    for kwargs, message in (({"platform": "tv"}, "Unknown platform"), ({"threshold": 2}, "threshold"),
                            ({"max_regions": -1}, "max_regions"), ({"app": tmp_path / "none.png"}, "does not exist")):
        args = {"design": design, "app": app, "out_dir": tmp_path / "out", "platform": "ios", "root": tmp_path,
                "runner": fake, **kwargs}
        with pytest.raises(HarnessError, match=message):
            ui_compare.compare(**args)
    assert fake.calls == []


def test_stale_crops_of_an_earlier_comparison_are_removed(tmp_path):
    design, app = _pair(tmp_path)
    prepped = tmp_path / "out" / "prepped"
    prepped.mkdir(parents=True)
    (prepped / "r7-design.png").write_bytes(b"old")
    (prepped / "screen.png").write_bytes(b"keep")
    ui_compare.compare(design, app, tmp_path / "out", "web", root=tmp_path, runner=FakeTools())
    assert sorted(p.name for p in prepped.iterdir()) == ["screen.png"]


def test_cli_passes_the_options_and_prints_the_summary(tmp_path, monkeypatch, capsys):
    seen = {}

    def fake_compare(design, app, out, platform, crop, threshold, max_regions):
        seen.update(design=design, out=out, platform=platform, crop=crop, threshold=threshold, max_regions=max_regions)
        return {"regions": [], "engine": "compiled"}

    monkeypatch.setattr(ui_compare, "compare", fake_compare)
    argv = ["d.png", "a.png", "--out", str(tmp_path / "o"), "--platform", "android", "--threshold", "0.05",
            "--max-regions", "3", "--crop-top", "0.06"]
    assert ui_compare.main(argv) == 0
    assert json.loads(capsys.readouterr().out) == {"regions": [], "engine": "compiled"}
    assert seen == {"design": Path("d.png"), "out": tmp_path / "o", "platform": "android", "crop": {"top_pct": 0.06},
                    "threshold": 0.05, "max_regions": 3}
    monkeypatch.undo()
    assert ui_compare.main(["missing.png", "a.png", "--out", str(tmp_path / "o"), "--platform", "web"]) == 2
    assert "does not exist" in capsys.readouterr().err


# --- the real comparison --------------------------------------------------------------------------------------------

@real
def test_real_identical_images_have_no_regions(tmp_path, engine_root):
    design, app = _pair(tmp_path)
    summary = ui_compare.compare(design, app, tmp_path / "out", "ios", root=engine_root)
    assert summary["diff_pixels"] == 0 and summary["regions"] == [] and summary["aa_pixels"] == 0
    assert (summary["width"], summary["height"]) == (120, 240 - 14 - 10)  # 5.9% and 4% of 240 rounded
    assert summary["height_mismatch_px"] == 0 and summary["engine"] == "compiled"
    out = tmp_path / "out"
    assert png_size(out / "side-by-side.png") == (3 * 120 + 2 * 16, 216)
    assert png_size(out / "overlay.png") == (120, 216) and png_size(out / "diff.png") == (120, 216)


@real
def test_real_different_rectangle_is_one_flagged_region_with_crops(tmp_path, engine_root):
    rect = (60, 400, 220, 120)  # a 390x844 screen, one card in another colour
    design = Canvas(390, 844).rect(0, 60, 390, 70, GREY).rect(*rect, RED).save(tmp_path / "design.png")
    app = Canvas(390, 844).rect(0, 60, 390, 70, GREY).rect(*rect, BLUE).save(tmp_path / "app.png")
    summary = ui_compare.compare(design, app, tmp_path / "out", "ios", root=engine_root)
    top = round(844 * 0.059)
    assert summary["width"] == 390 and summary["height"] == 844 - top - round(844 * 0.04)
    assert len(summary["regions"]) == 1, summary["regions"]
    region = summary["regions"][0]
    assert _overlaps(region["box"], (rect[0], rect[1] - top, rect[2], rect[3]))
    assert region["box"] == [rect[0], rect[1] - top, rect[2], rect[3]] and region["diff_pixels"] == 220 * 120
    assert region["design_color"] == list(RED) and region["app_color"] == list(BLUE)
    assert region["color_flag"] is True and region["id"] == "r1" and region["diff_ratio"] == 1.0
    out = tmp_path / "out"
    for path in region["crops"].values():
        assert path.startswith("prepped/") and (out / path).is_file()
    assert png_size(out / region["crops"]["app"]) == (220 + 32, 120 + 32)
    assert json.loads((out / "regions.json").read_text()) == summary


@real
def test_real_slight_colour_change_is_found_but_not_flagged(tmp_path, engine_root):
    rect = (20, 100, 80, 60)
    design = screen().rect(*rect, (200, 60, 60)).save(tmp_path / "design.png")
    app = screen().rect(*rect, (212, 66, 66)).save(tmp_path / "app.png")
    assert ui_compare.compare(design, app, tmp_path / "default", "web", root=engine_root)["regions"] == []
    summary = ui_compare.compare(design, app, tmp_path / "out", "web", threshold=0.02, root=engine_root)
    assert len(summary["regions"]) == 1 and _overlaps(summary["regions"][0]["box"], rect)
    region = summary["regions"][0]
    assert region["color_flag"] is False and 0 < region["delta_e00"] < 5


@real
def test_real_design_twice_as_wide_is_scaled_to_the_app_width(tmp_path, engine_root):
    design = screen(scale=2).save(tmp_path / "design@2x.png")
    app = screen().save(tmp_path / "app.png")
    summary = ui_compare.compare(design, app, tmp_path / "out", "ios", root=engine_root)
    assert summary["width"] == 120 and summary["height_design"] == summary["height_app"] == 216
    assert len(summary["regions"]) <= 1 and summary["diff_ratio"] < 0.01, summary


@real
def test_real_status_bar_difference_is_cut_on_ios_and_found_on_web(tmp_path, engine_root):
    design = screen().save(tmp_path / "design.png")
    app = screen().rect(20, 2, 60, 9, DARK).save(tmp_path / "app.png")  # a clock in the top 5% only
    assert ui_compare.compare(design, app, tmp_path / "ios", "ios", root=engine_root)["regions"] == []
    web = ui_compare.compare(design, app, tmp_path / "web", "web", root=engine_root)
    assert len(web["regions"]) == 1 and web["regions"][0]["box"] == [20, 2, 60, 9]


@real
def test_real_unreadable_image_is_a_harness_error(tmp_path, engine_root):
    design = screen().save(tmp_path / "design.png")
    broken = tmp_path / "-app.png"  # a leading dash: the absolute path is never read as an option
    broken.write_text("not an image")
    with pytest.raises(HarnessError, match="cannot read image"):
        ui_compare.compare(design, broken, tmp_path / "out", "web", root=engine_root)


@real
def test_real_compiled_binary_is_reused(tmp_path, engine_root):
    calls = []

    def counting(argv, **kwargs):
        calls.append(argv[0])
        return subprocess.run(argv, **kwargs)

    design, app = _pair(tmp_path)
    first = ui_compare.compare(design, app, tmp_path / "one", "web", root=engine_root, runner=counting)
    binaries = list((engine_root / ".cache" / "bin").glob("ui_compare-*"))
    assert first["engine"] == "compiled" and len(binaries) == 1 and calls.count(ui_compare.SWIFTC) <= 1
    stamp = binaries[0].stat().st_mtime_ns
    compiles = calls.count(ui_compare.SWIFTC)
    second = ui_compare.compare(design, app, tmp_path / "two", "web", root=engine_root, runner=counting)
    assert second["engine"] == "compiled" and calls.count(ui_compare.SWIFTC) == compiles
    assert binaries[0].stat().st_mtime_ns == stamp and calls[-1] == str(binaries[0])


@real
def test_real_interpreter_fallback_gives_the_same_result(tmp_path, engine_root):
    def no_swiftc(argv, **kwargs):
        if argv[0] == ui_compare.SWIFTC:
            raise FileNotFoundError(argv[0])
        return subprocess.run(argv, **kwargs)

    rect = (20, 100, 80, 60)
    design = screen().rect(*rect, RED).save(tmp_path / "design.png")
    app = screen().rect(*rect, BLUE).save(tmp_path / "app.png")
    interpreted = ui_compare.compare(design, app, tmp_path / "i", "android", root=tmp_path / "fresh", runner=no_swiftc)
    compiled = ui_compare.compare(design, app, tmp_path / "c", "android", root=engine_root)
    assert interpreted["engine"] == "interpreted" and compiled["engine"] == "compiled"
    assert interpreted["regions"] == compiled["regions"] and len(compiled["regions"]) == 1


# --- a frame that is part of the screen (build step 7 demo) ---------------------------------------------------------

def _line(text, x, y, w=30, h=6):
    return {"text": text, "box": [x, y, w, h], "confidence": 1.0}


def test_text_align_from_the_labels_both_images_show():
    design = [_line("Items", 10, 5), _line("Subtotal", 10, 25), _line("Total •", 10, 45), _line("£9.00", 80, 5),
              _line("Home", 5, 55), _line("Home", 40, 55)]
    app = [_line("Items", 8, 150), _line("Subtotal", 8, 170), _line("Total", 8, 215), _line("£7.49", 80, 150),
           _line("Home", 5, 230)]
    align = ui_compare.text_align(design, app, 60)
    assert align == {"scale": 1.0, "dx": -2.0, "dy": 145.0, "anchors": ["items", "subtotal"], "dropped": ["total"]}
    assert ui_compare.text_align(design, [_line("Items", 8, 150)], 60) is None  # one anchor is no fit
    assert ui_compare.text_align([_line("12", 1, 1), _line("ab", 1, 9)], [_line("12", 1, 1), _line("ab", 1, 9)], 20) is None
    wrong = [_line("Items", 8, 150), _line("Subtotal", 8, 400), _line("Total", 8, 30)]
    assert ui_compare.text_align(design, wrong, 60) is None  # no two labels agree on one placement
    assert ui_compare._visible_rows(align, 60, 180) == pytest.approx(35 / 60)


class AlignTools(FakeTools):
    """The fake engine for a partial frame: the Swift answer carries the text placement."""

    def __call__(self, argv, **kwargs):
        proc = super().__call__(argv, **kwargs)
        if argv[0] != ui_compare.SWIFTC:
            self.request = json.loads(argv[1])
            located = {"mode": "text", "in": "app", "box": [0, 145, 120, 60], "scale": 1.0,
                       "design_rows_outside": [0, 0], "design_cols_outside": [0, 0]}
            return subprocess.CompletedProcess(argv, 0, json.dumps({**FAKE_RESULT, "located": located}) + "\n", "")
        return proc


def test_fake_partial_frame_is_placed_by_shared_labels(tmp_path, monkeypatch):
    design = Canvas(120, 60).save(tmp_path / "card.png")
    app = screen().save(tmp_path / "app.png")
    lines = {str(design.resolve()): [_line("Items", 10, 5), _line("Subtotal", 10, 25)],
             str(app.resolve()): [_line("Items", 8, 150), _line("Subtotal", 8, 170)]}
    calls = []

    def fake_ocr(paths, root, runner):
        calls.append([Path(p).name for p in paths])
        return lines
    monkeypatch.setattr(ui_compare, "ocr", fake_ocr)
    fake = AlignTools()
    summary = ui_compare.compare(design, app, tmp_path / "out", "ios", root=tmp_path / "root", runner=fake)
    assert calls == [["card.png", "app.png"]] and fake.request["align"] == {"scale": 1.0, "dx": -2.0, "dy": 145.0}
    assert summary["located"]["anchors"] == ["items", "subtotal"] and summary["located"]["mode"] == "text"
    whole = ui_compare.compare(app, app, tmp_path / "out2", "ios", root=tmp_path / "root", runner=AlignTools())
    assert len(calls) == 1 and "align" not in json.loads(json.dumps(whole)).get("request", {})  # same shape: no OCR
    monkeypatch.setattr(ui_compare, "ocr", lambda *a, **k: (_ for _ in ()).throw(HarnessError("no Vision")))
    fallback = AlignTools()
    ui_compare.compare(design, app, tmp_path / "out3", "ios", root=tmp_path / "root", runner=fallback)
    assert "align" not in fallback.request  # the Swift script locates the frame by pixels instead


def test_fake_ocr_uses_the_vision_script_once_per_image_and_caches_the_lines(tmp_path):
    from scripts import account_mask
    images = [screen().save(tmp_path / "a.png"), screen().rect(0, 0, 10, 10, RED).save(tmp_path / "b.png")]
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        assert argv[:2] == [account_mask.SWIFT, str(account_mask.OCR_SCRIPT)]
        lines = [json.dumps({"path": p, "width": 120, "height": 240, "lines": [_line("Items", 1, 2)]}) if p.endswith("a.png")
                 else json.dumps({"path": p, "error": "cannot read the image"}) for p in argv[2:]]
        return subprocess.CompletedProcess(argv, 1, "\n".join(lines) + "\n", "ocr_vision: cannot read\n")
    root = tmp_path / "root"
    found = ui_compare.ocr(images, root, runner)
    assert found[str(images[0].resolve())][0]["text"] == "Items" and found[str(images[1].resolve())] == []
    ui_compare.ocr(images[:1], root, runner)
    assert len(calls) == 1  # the read image comes from the cache
    assert len(list((root / ".cache" / "ocr").glob("*.json"))) == 1  # the unreadable one is tried again next time


@real
def test_real_card_frame_is_located_in_the_whole_screen(tmp_path, engine_root):
    """The frame is one card plus a footer the app lacks; the app shot is the whole screen with the card near the
    bottom. Without OCR anchors (no text in synthetic images) the Swift script locates it by pixel correlation."""
    def card(canvas, top):
        canvas.rect(20, top, 350, 200, GREY)
        for line, width in enumerate((300, 180, 260, 120, 220)):
            canvas.rect(36, top + 16 + line * 36, width, 14, DARK)
        return canvas
    app = card(Canvas(390, 844).rect(0, 60, 390, 70, GREY).rect(20, 160, 350, 120, BLUE), 560).save(tmp_path / "app.png")
    design = card(Canvas(390, 280), 20).rect(0, 240, 390, 40, RED).save(tmp_path / "card.png")
    summary = ui_compare.compare(design, app, tmp_path / "out", "ios", root=engine_root)
    located = summary["located"]
    top = round(844 * 0.059)
    assert located["mode"] == "part" and located["score"] > 0.8, located
    assert abs(located["box"][1] - (560 - 20 - top)) <= 2 and located["design_rows_outside"][0] == 0
    assert summary["height_mismatch_px"] == 0
    assert any(_overlaps(r["box"], (0, 220, 390, 40)) for r in summary["regions"])  # the footer the app lacks
    assert not any(_overlaps(r["box"], (36, 36, 300, 14)) for r in summary["regions"])  # the card's lines align
