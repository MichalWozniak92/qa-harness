"""Decision 2026-12-02: evidence without an accessibility tree (screenshots without one, Maestro's own screenshots,
screen recordings) is checked by OCR (macOS Vision through /usr/bin/swift); identifiers found are painted black, recordings get
a drawbox over the frame range, and a file that cannot be checked is not kept. Rewrites keep the modification time."""
import json
import os
import shutil
import struct
import subprocess
import time
import zlib
from pathlib import Path

import pytest

from conftest import write_json
from exec_fakes import done
from scripts import account_mask
from scripts.common import HarnessError

IDENTIFIER = "qa+b@example.com"
ACCOUNTS = [{"alias": "B", "identifier": IDENTIFIER}]
OLD = 1_700_000_000  # a capture time in the past


def _line(text, box, confidence=1.0):
    return {"text": text, "confidence": confidence, "box": list(box)}


def _png(path, width=60, height=40):
    rows = b"".join(b"\x00" + bytes((x * 5 + y * 3 + 1) & 0x7F for x in range(width) for _ in range(3))
                    for y in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(account_mask.PNG_SIGNATURE + account_mask._chunk(b"IHDR", header)
                     + account_mask._chunk(b"IDAT", zlib.compress(rows)) + account_mask._chunk(b"IEND", b""))
    os.utime(path, (OLD, OLD))
    return path


def _pixel(path, x, y):
    chunks = list(account_mask._chunks(path.read_bytes()))
    width = struct.unpack(">I", next(d for k, d in chunks if k == b"IHDR")[:4])[0]
    raw = zlib.decompress(b"".join(d for k, d in chunks if k == b"IDAT"))
    stride, line = width * 3, bytearray(width * 3)
    for row in range(y + 1):
        start = row * (stride + 1)
        line = account_mask._unfilter(raw[start], bytearray(raw[start + 1:start + 1 + stride]), line, 3)
    return bytes(line[x * 3:x * 3 + 3])


class FakeTools:
    """swift with the OCR script, ffprobe and ffmpeg as the masking calls them. `lines` maps an image name, or the
    number of a recording frame (-frame_pts: seconds * rate), to its OCR lines; `unreadable` names images OCR cannot
    read and recordings ffprobe cannot read; `broken` names tools that fail ("encode": only the ffmpeg re-encode,
    "empty": it writes nothing)."""

    def __init__(self, lines=None, duration="4.000000", unreadable=(), broken=()):
        self.lines, self.duration = lines or {}, duration
        self.unreadable, self.broken = set(unreadable), set(broken)
        self.calls, self.filters = [], []

    def ocr_calls(self):
        return [c for c in self.calls if c[0] == account_mask.SWIFT and c[2:] != ["--check"]]

    def __call__(self, argv, **kwargs):
        argv = [str(a) for a in argv]
        assert kwargs.get("timeout") and kwargs.get("capture_output")
        self.calls.append(argv)
        tool = argv[0]
        if tool in self.broken:
            return done("", 1, f"{Path(tool).name}: broken")
        if tool == account_mask.SWIFT:
            assert argv[1] == str(account_mask.OCR_SCRIPT)
            if argv[2:] == ["--check"]:
                return done('{"check":"ok","revision":3}\n')
            out, code = [], 0
            for path in argv[2:]:
                assert os.path.isabs(path)
                name = Path(path).name
                if name in self.unreadable:
                    out.append({"path": path, "error": "cannot read image"})
                    code = 1
                    continue
                key = int(name.split("-")[1].split(".")[0]) if name.startswith("frame-") else name
                width, height = account_mask.png_size(path) if name.endswith(".png") else (1080, 2400)
                out.append({"path": path, "width": width, "height": height, "lines": self.lines.get(key, [])})
            return done("".join(json.dumps(o) + "\n" for o in out), code, "ocr_vision: cannot read image" if code else "")
        if "-version" in argv:
            return done(f"{tool} version 9.1\n")
        if tool == "ffprobe":
            return done("N/A\n" if Path(argv[-1]).name in self.unreadable else self.duration + "\n")
        if tool == "ffmpeg":
            target = Path(argv[-1])
            if "%08d" in target.name:
                rate = float(argv[argv.index("-vf") + 1].split("=")[1])
                for number in range(round(float(self.duration) * rate)):
                    (target.parent / f"frame-{number:08d}.jpg").write_bytes(b"jpeg")
                return done()
            if "encode" in self.broken:
                target.write_bytes(b"partial")
                return done("", 1, "Error while encoding")
            self.filters.append(argv[argv.index("-vf") + 1])
            target.write_bytes(b"" if "empty" in self.broken else Path(argv[argv.index("-i") + 1]).read_bytes() + b"+masked")
            return done()
        raise AssertionError(argv)


def _never(argv, **kwargs):
    raise AssertionError(f"no tool may run: {argv}")


# --- OCR calls ------------------------------------------------------------------------------------------

def test_ocr_runs_one_swift_call_per_batch_and_reports_failures(tmp_path, monkeypatch):
    a, b = _png(tmp_path / "a.png"), _png(tmp_path / "b.png")
    fake = FakeTools(lines={"a.png": [_line("Hello", (1, 2, 3, 4))]})
    got = account_mask.ocr([a, b], fake)
    assert set(got) == {str(a), str(b)} and got[str(a)]["lines"][0]["text"] == "Hello" and got[str(b)]["width"] == 60
    assert len(fake.calls) == 1 and account_mask.ocr([], fake) == {} and len(fake.calls) == 1
    monkeypatch.chdir(tmp_path)
    assert set(account_mask.ocr(["a.png"], fake)) == {"a.png"}  # an absolute path reaches swift, never an option
    monkeypatch.setattr(account_mask, "OCR_BATCH", 1)
    fake = FakeTools()
    account_mask.ocr([a, b], fake)
    assert len(fake.calls) == 2
    with pytest.raises(HarnessError, match=r"could not check 1 image\(s\), first b.png: cannot read image"):
        account_mask.ocr([a, b], FakeTools(unreadable={"b.png"}))

    def missing(argv, **kwargs):
        raise FileNotFoundError(argv[0])

    def slow(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
    with pytest.raises(HarnessError, match="needs /usr/bin/swift"):
        account_mask.ocr([a], missing)
    with pytest.raises(HarnessError, match="took longer than 182 s"):
        account_mask.ocr([a], slow)
    with pytest.raises(HarnessError, match="no such module 'Vision'"):
        account_mask.ocr([a], lambda argv, **kw: done("", 1, "error: no such module 'Vision'"))
    with pytest.raises(HarnessError, match="not JSON"):
        account_mask.ocr([a], lambda argv, **kw: done("{oops\n"))
    partial = lambda argv, **kw: done(json.dumps({"path": argv[2], "width": 1, "height": 1, "lines": []}) + "\n", 1, "crash")  # noqa: E731
    monkeypatch.setattr(account_mask, "OCR_BATCH", 200)
    with pytest.raises(HarnessError, match="no OCR result"):
        account_mask.ocr([a, b], partial)


def test_tool_check_runs_before_any_change():
    fake = FakeTools()
    account_mask.check_tools(fake, video=True)
    assert [c[0] for c in fake.calls] == [account_mask.SWIFT, "ffmpeg", "ffprobe"]
    with pytest.raises(HarnessError, match="OCR failed"):
        account_mask.check_tools(FakeTools(broken={account_mask.SWIFT}))
    with pytest.raises(HarnessError, match="no answer"):
        account_mask.check_tools(lambda argv, **kw: done("compiled\n"))
    with pytest.raises(HarnessError, match="ffprobe failed"):
        account_mask.check_tools(FakeTools(broken={"ffprobe"}), video=True)

    def no_ffmpeg(argv, **kwargs):
        if argv[0] == "ffmpeg":
            raise FileNotFoundError(argv[0])
        return FakeTools()(argv, **kwargs)
    with pytest.raises(HarnessError, match="ffmpeg needs ffmpeg"):
        account_mask.check_tools(no_ffmpeg, video=True)


# --- matching -------------------------------------------------------------------------------------------

def _boxes(*lines, accounts=ACCOUNTS, width=1000, height=800):
    return account_mask.ocr_identifier_boxes({"width": width, "height": height, "lines": list(lines)}, accounts)


@pytest.mark.parametrize("text", [
    "Signed in as QA+B@Example.com",  # case-insensitive, part of a longer line
    "qa+b @ example . com",  # OCR spaces around @ and .
    "qa+b@ example.com",
    "Qa+b@examp1e.c0m",  # 1 for l, 0 for o
    "qa+b@exarnple.com",  # rn for m
    "qa+b@example,com",
    "qa+b©example.com",
    "qa+b@examqle.com",  # one misread character
    "qa+b@exarnqle.corn",  # several kinds of noise at once
    "q=qa%2Bb%40example.com",  # URL-encoded form on a web page
])
def test_lines_with_an_identifier_mask_the_whole_line_with_a_margin(text):
    assert _boxes(_line(text, (100, 200, 400, 40)), _line("Settings", (100, 300, 200, 40))) == [(92, 192, 416, 56)]


@pytest.mark.parametrize("text", ["qa+c@example.org", "Contact support@example.com", "qa+b", "example.com", "Settings", ""])
def test_lines_without_an_identifier_are_left(text):
    assert _boxes(_line(text, (100, 200, 400, 40))) == []


def test_identifiers_split_over_neighbouring_lines_and_edges():
    same_row = _boxes(_line("qa+b@", (100, 300, 80, 30)), _line("example.com", (190, 302, 150, 30)))
    assert same_row == [(94, 294, 252, 44)]
    wrapped = _boxes(_line("Account qa+b@example.", (100, 400, 200, 30)), _line("com", (100, 436, 60, 30)))
    assert wrapped == [(87, 387, 226, 92)]  # the union of both lines, margin from its height
    assert _boxes(_line("qa+b@", (100, 300, 80, 30)), _line("example.com", (600, 700, 150, 30))) == []
    assert _boxes(_line(IDENTIFIER, (0, 0, 200, 20)), width=150, height=22) == [(0, 0, 150, 22)]  # clamped to the image
    assert _boxes(_line(IDENTIFIER, (5, 5, 20, 10)), _line(IDENTIFIER, (5, 5, 20, 10))) == [(1, 1, 28, 18)]  # once
    assert _boxes(_line(IDENTIFIER, (5, 5, 20, 10)), accounts=[]) == [] and _boxes() == []
    assert account_mask.ocr_identifier_boxes({"lines": [{"text": IDENTIFIER, "box": "bad"}]}, ACCOUNTS) == []
    username = [{"alias": "U", "identifier": "tester7"}]  # short: exact (normalised) only
    assert _boxes(_line("Hi Tester7!", (10, 10, 100, 20)), accounts=username) == [(6, 6, 108, 28)]
    assert _boxes(_line("Hi tester1", (10, 10, 100, 20)), accounts=username) == []


def test_approximate_match_counts_edits():
    assert account_mask._within("qa+b@example.com", "xxqa+b@exmple.coyy", 2)
    assert not account_mask._within("qa+b@example.com", "xxqa+b@exmple.oyy", 1)
    assert not account_mask._within("qa+b@example.com", "nothing like it at all", 2)


# --- time ranges ----------------------------------------------------------------------------------------

def _covered(ranges, t, box):
    return any(r["start"] <= t <= r["end"] and r["box"][0] <= box[0] and r["box"][1] <= box[1]
               and r["box"][0] + r["box"][2] >= box[0] + box[2] and r["box"][1] + r["box"][3] >= box[1] + box[3]
               for r in ranges)


def test_still_text_is_one_padded_range():
    box = (10, 20, 100, 30)
    assert account_mask.time_ranges([(t, [box]) for t in (1.5, 2.0, 2.5, 3.0, 3.5)], 0.5) == \
        [{"start": 1.0, "end": 4.0, "box": box}]
    jitter = [(0.0, [(10, 20, 100, 30)]), (0.5, [(11, 21, 100, 30)]), (1.5, [(10, 19, 101, 30)])]  # one missed sample
    assert account_mask.time_ranges(jitter, 0.5) == [{"start": 0.0, "end": 2.0, "box": (10, 19, 101, 32)}]
    apart = account_mask.time_ranges([(1.0, [box]), (5.0, [box]), (5.0, [(10, 900, 100, 30)])], 0.5)
    assert [(r["start"], r["end"]) for r in apart] == [(0.5, 1.5), (4.5, 5.5), (4.5, 5.5)]
    assert account_mask.time_ranges([], 0.5) == []


def test_moving_text_is_covered_between_samples():
    samples = [(1.0 + 0.5 * i, (10, 100 + 20 * i, 100, 30)) for i in range(8)]  # a slow scroll
    ranges = account_mask.time_ranges([(t, [b]) for t, b in samples], 0.5)
    for (t0, b0), (t1, b1) in zip(samples, samples[1:]):
        middle = (b0[0], (b0[1] + b1[1]) // 2, b0[2], b0[3])
        assert _covered(ranges, t0, b0) and _covered(ranges, (t0 + t1) / 2, middle) and _covered(ranges, t1, b1)
    assert _covered(ranges, 0.5, samples[0][1]) and _covered(ranges, 5.0, samples[-1][1])
    assert 1 < len(ranges) < len(samples) + 2


def test_many_ranges_are_merged_into_a_bounded_number(monkeypatch):
    monkeypatch.setattr(account_mask, "MAX_RANGES", 4)
    hits = [(10.0 * i, [(10 * i, 10, 20, 20)]) for i in range(10)]
    ranges = account_mask.time_ranges(hits, 0.5)
    assert len(ranges) <= 4 and all(_covered(ranges, t, boxes[0]) for t, boxes in hits)


# --- images ---------------------------------------------------------------------------------------------

def test_image_lines_are_painted_and_the_capture_time_kept(tmp_path):
    shot = _png(tmp_path / "shot.png")
    shot.chmod(0o640)
    fake = FakeTools(lines={"shot.png": [_line(f"Hi {IDENTIFIER}", (10, 10, 30, 10)), _line("Settings", (10, 28, 30, 10))]})
    assert account_mask.mask_image_ocr(shot, ACCOUNTS, fake) == 1
    assert _pixel(shot, 6, 6) == _pixel(shot, 43, 23) == b"\x00\x00\x00"  # line box (10, 10, 30, 10) plus 4 px
    assert _pixel(shot, 5, 5) != b"\x00\x00\x00" and _pixel(shot, 10, 30) != b"\x00\x00\x00"
    assert shot.stat().st_mtime == OLD and shot.stat().st_mode & 0o777 == 0o640
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".")]
    calls = len(fake.calls)
    assert account_mask.mask_image_ocr(shot, [], fake) == 0 and len(fake.calls) == calls  # no accounts: no swift
    clean = _png(tmp_path / "clean.png")
    before = clean.read_bytes()
    assert account_mask.mask_image_ocr(clean, ACCOUNTS, FakeTools(lines={"clean.png": [_line("Settings", (1, 1, 9, 9))]})) == 0
    assert clean.read_bytes() == before


def test_images_that_cannot_be_checked_or_masked_are_not_kept(tmp_path):
    unreadable = _png(tmp_path / "unreadable.png")
    with pytest.raises(HarnessError, match="unreadable.png not kept: it could not be checked .*cannot read image"):
        account_mask.mask_image_ocr(unreadable, ACCOUNTS, FakeTools(unreadable={"unreadable.png"}))
    assert not unreadable.exists()
    photo = tmp_path / "prepped.jpg"
    photo.write_bytes(b"\xff\xd8jpeg")
    with pytest.raises(HarnessError, match="could not be masked \\(not a PNG file\\)"):
        account_mask.mask_image_ocr(photo, ACCOUNTS, FakeTools(lines={"prepped.jpg": [_line(IDENTIFIER, (1, 1, 50, 9))]}))
    assert not photo.exists()
    a, b = _png(tmp_path / "a.png"), _png(tmp_path / "b.png")
    got = account_mask.mask_images_ocr([a, b], ACCOUNTS, FakeTools(broken={account_mask.SWIFT}))
    assert got["checked"] == 0 and set(got["deleted"]) == {str(a), str(b)} and not a.exists() and not b.exists()
    assert account_mask.mask_images_ocr([], ACCOUNTS, _never) == {"checked": 0, "masked": {}, "deleted": {}}


def test_text_and_screenshot_rewrites_keep_the_capture_time(tmp_path):
    log = tmp_path / "logcat.txt"
    log.write_text(f"user {IDENTIFIER}\n")
    log.chmod(0o600)
    os.utime(log, (OLD, OLD))
    assert account_mask.mask_file(log, ACCOUNTS) == 1
    assert log.read_text() == "user [account:B]\n" and log.stat().st_mtime == OLD and log.stat().st_mode & 0o777 == 0o600
    shot = _png(tmp_path / "s.png")
    assert account_mask.mask_screenshot(shot, [{"x": 2, "y": 2, "width": 5, "height": 3}], {"width": 60, "height": 40}) == 1
    assert shot.stat().st_mtime == OLD and _pixel(shot, 2, 2) == b"\x00\x00\x00"


# --- recordings -----------------------------------------------------------------------------------------

def _video(folder, name="L-aaaa01-20261202T100000Z-ab12-android-recording.mp4"):
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"mp4")
    path.chmod(0o640)
    os.utime(path, (OLD, OLD))
    return path


def test_recording_frames_with_an_identifier_get_a_black_box(tmp_path):
    video = _video(tmp_path / "recordings")
    fake = FakeTools(lines={n: [_line(f"Profile {IDENTIFIER}", (10, 20, 100, 30))] for n in (3, 4, 5)})
    report = account_mask.mask_recording(video, ACCOUNTS, fake)
    assert report == {"path": str(video), "status": "masked", "frames": 8, "ranges": 1, "passes": 1}
    assert fake.filters == ["drawbox=x=4:y=14:w=112:h=42:color=black:t=fill:enable='between(t,1.000,3.000)',"
                            "pad=ceil(iw/2)*2:ceil(ih/2)*2"]  # frames 3-5 at 2 fps: 1.5-2.5 s, padded by 0.5 s
    extract = next(c for c in fake.calls if c[0] == "ffmpeg" and "-frame_pts" in c)
    assert extract[extract.index("-vf") + 1] == "fps=2.000000"
    assert len(fake.ocr_calls()) == 1 and len(fake.ocr_calls()[0]) == 2 + 8  # every frame in one swift call
    assert video.read_bytes() == b"mp4+masked" and video.stat().st_mtime == OLD and video.stat().st_mode & 0o777 == 0o640
    assert [p.name for p in video.parent.iterdir()] == [video.name]  # frames and the temporary output are gone
    clean = _video(tmp_path / "clean")
    fake = FakeTools()
    assert account_mask.mask_recording(clean, ACCOUNTS, fake)["status"] == "unchanged" and not fake.filters
    assert clean.read_bytes() == b"mp4" and clean.stat().st_mtime == OLD
    assert account_mask.mask_recording(clean, [], _never)["status"] == "unchanged"


@pytest.mark.parametrize("fake,reason", [
    (FakeTools(unreadable={"L-aaaa01-20261202T100000Z-ab12-android-recording.mp4"}), "ffprobe found no duration"),
    (FakeTools(broken={"ffprobe"}), "ffprobe failed"),
    (FakeTools(broken={account_mask.SWIFT}), "OCR failed"),
    (FakeTools(unreadable={"frame-00000002.jpg"}), "could not check 1 image"),
    (FakeTools(broken={"ffmpeg"}), "ffmpeg failed"),
    (FakeTools(lines={1: [_line(IDENTIFIER, (10, 20, 100, 30))]}, broken={"encode"}), "ffmpeg failed"),
    (FakeTools(lines={1: [_line(IDENTIFIER, (10, 20, 100, 30))]}, broken={"empty"}), "ffmpeg wrote no video"),
])
def test_recordings_that_cannot_be_checked_are_deleted(tmp_path, fake, reason):
    video = _video(tmp_path / "recordings")
    report = account_mask.mask_recording(video, ACCOUNTS, fake)
    assert report["status"] == "deleted" and reason in report["reason"] and not video.exists()
    assert not list(video.parent.iterdir())


def test_long_recordings_stay_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(account_mask, "FILTERS_PER_PASS", 2)
    video = _video(tmp_path / "recordings")
    seen = {10: (10, 20, 100, 30), 50: (10, 400, 100, 30), 100: (10, 800, 100, 30), 200: (10, 20, 100, 30),
            300: (500, 20, 100, 30)}
    fake = FakeTools(lines={n: [_line(IDENTIFIER, box)] for n, box in seen.items()}, duration="3600.0")
    report = account_mask.mask_recording(video, ACCOUNTS, fake)
    assert report["frames"] == account_mask.MAX_FRAMES and report["ranges"] == 5 and report["passes"] == 3
    extract = next(c for c in fake.calls if c[0] == "ffmpeg" and "-frame_pts" in c)
    assert extract[extract.index("-vf") + 1] == "fps=0.166667"  # 600 frames over an hour, a range padded by 6 s
    assert [f.count("drawbox") for f in fake.filters] == [2, 2, 1] and "between(t,54.000,66.000)" in fake.filters[0]
    passes = [c for c in fake.calls if c[0] == "ffmpeg" and "-frame_pts" not in c]
    assert passes[1][passes[1].index("-i") + 1] == passes[0][-1]  # each pass reads the previous output
    assert video.read_bytes() == b"mp4+masked+masked+masked" and [p.name for p in video.parent.iterdir()] == [video.name]


# --- a run folder ---------------------------------------------------------------------------------------

def _registry(root):
    write_json(root / "config/test-accounts.local.json", {"accounts": [{"alias": "B", "identifier": IDENTIFIER}]})


def _tree():
    return {"case_id": "L-aaaa01", "tree": {"success": True, "data": {"viewport": {"width": 60, "height": 40}, "nodes": [
        {"index": 0, "label": "App", "rect": {"x": 0, "y": 0, "width": 60, "height": 40}},
        {"index": 1, "parentIndex": 0, "label": IDENTIFIER, "rect": {"x": 10, "y": 10, "width": 10, "height": 5}}]}}}


def _run_evidence(run):
    stem = f"L-aaaa01-{run.name}-android"
    files = {
        "paired": _png(run / f"screenshots/{stem}-pass.png"),
        "lonely": _png(run / f"screenshots/{stem}-lonely.png"),
        "unreadable": _png(run / f"screenshots/{stem}-broken.png"),
        "maestro_clean": _png(run / "artifacts/L-aaaa01/android/maestro-pass-1/screenshot-1.png"),
        "maestro_account": _png(run / "artifacts/L-aaaa01/android/maestro-pass-1/screenshot-2.png"),
        "prepped": run / "prepped/shot.jpg",
        "recording": _video(run / "recordings", f"{stem}-recording.mp4"),
        "recording_broken": _video(run / "recordings", f"L-aaaa02-{run.name}-ios-recording.mp4"),
        "tree": write_json(run / f"a11y/{stem}-pass.json", _tree()),
    }
    files["prepped"].parent.mkdir(exist_ok=True)
    files["prepped"].write_bytes(b"\xff\xd8jpeg")
    os.utime(files["tree"], (OLD, OLD))
    fake = FakeTools(lines={f"{stem}-lonely.png": [_line(f"Signed in as {IDENTIFIER}", (2, 2, 40, 8))],
                            "screenshot-2.png": [_line(IDENTIFIER.upper(), (2, 20, 40, 8))],
                            "screenshot-1.png": [_line("Settings", (2, 2, 20, 8))],
                            "shot.jpg": [_line(IDENTIFIER, (1, 1, 30, 8))],
                            2: [_line(IDENTIFIER, (10, 20, 100, 30))]},
                     unreadable={f"{stem}-broken.png", f"L-aaaa02-{run.name}-ios-recording.mp4"})
    return files, fake


def test_mask_run_checks_every_kind_of_evidence(exec_run, deployed):
    files, fake = _run_evidence(exec_run)
    clean = files["maestro_clean"].read_bytes()
    _registry(deployed)
    summary = account_mask.mask_run(exec_run, deployed, fake)
    rel = lambda key: files[key].relative_to(exec_run).as_posix()  # noqa: E731
    assert summary["screenshots_masked"] == [files["paired"].name]
    assert summary["images_masked"] == [rel("lonely"), rel("maestro_account")] and summary["images_checked"] == 4
    assert summary["recordings_masked"] == [rel("recording")] and summary["recordings_checked"] == 1
    assert sorted(d["file"] for d in summary["deleted"]) == sorted([rel("unreadable"), rel("prepped"), rel("recording_broken")])
    assert all("could not be" in d["reason"] for d in summary["deleted"])
    assert not any(files[k].exists() for k in ("unreadable", "prepped", "recording_broken"))
    assert "screenshots_unchecked" not in summary and "recordings_unchecked" not in summary
    assert _pixel(files["paired"], 10, 10) == _pixel(files["lonely"], 2, 2) == _pixel(files["maestro_account"], 2, 20) == b"\x00" * 3
    assert files["maestro_clean"].read_bytes() == clean
    assert IDENTIFIER not in files["tree"].read_text() and summary["files"] >= 1
    for key in ("paired", "lonely", "maestro_account", "recording", "tree"):
        assert files[key].stat().st_mtime == OLD, key
    assert len(fake.ocr_calls()) == 2  # all images in one call, the recording's frames in another
    assert not [p for p in exec_run.rglob(".*") if p.name != ".state.lock"]  # no frames or temporary files left


def test_mask_run_checks_files_waiting_in_findings(exec_run, deployed):
    waiting = _png(exec_run / "findings/F-1/basket.png")
    _registry(deployed)
    fake = FakeTools(lines={"basket.png": [_line(f"Signed in as {IDENTIFIER}", (2, 2, 40, 8))]})
    summary = account_mask.mask_run(exec_run, deployed, fake)
    assert summary["images_masked"] == ["findings/F-1/basket.png"] and _pixel(waiting, 2, 2) == b"\x00" * 3


def test_mask_run_without_accounts_or_tools_changes_nothing(exec_run, deployed):
    files, _ = _run_evidence(exec_run)
    before = {k: p.read_bytes() for k, p in files.items()}
    assert account_mask.mask_run(exec_run, deployed, _never)["accounts"] == 0  # no registry: no swift, no ffmpeg
    _registry(deployed)
    for broken in (account_mask.SWIFT, "ffmpeg"):
        with pytest.raises(HarnessError, match="no file was changed: fix it and run mask-accounts again"):
            account_mask.mask_run(exec_run, deployed, FakeTools(broken={broken}))
    assert {k: p.read_bytes() for k, p in files.items()} == before


# --- the real tools -------------------------------------------------------------------------------------

RENDER = r"""
import CoreGraphics
import CoreText
import Foundation
import ImageIO
import UniformTypeIdentifiers

let args = CommandLine.arguments  // <out.png> <text>: black 28 pt text at x 40, top 120 on a white 600x400 image
let context = CGContext(data: nil, width: 600, height: 400, bitsPerComponent: 8, bytesPerRow: 0,
                        space: CGColorSpace(name: CGColorSpace.sRGB)!,
                        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
context.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
context.fill(CGRect(x: 0, y: 0, width: 600, height: 400))
let font = CTFontCreateWithName("Helvetica" as CFString, 28, nil)
let attributes: [NSAttributedString.Key: Any] = [NSAttributedString.Key(kCTFontAttributeName as String): font,
    NSAttributedString.Key(kCTForegroundColorAttributeName as String): CGColor(red: 0, green: 0, blue: 0, alpha: 1)]
context.textPosition = CGPoint(x: 40, y: 400 - 120 - 28)
CTLineDraw(CTLineCreateWithAttributedString(NSAttributedString(string: args[2], attributes: attributes)), context)
let target = CGImageDestinationCreateWithURL(URL(fileURLWithPath: args[1]) as CFURL, UTType.png.identifier as CFString, 1, nil)!
CGImageDestinationAddImage(target, context.makeImage()!, nil)
exit(CGImageDestinationFinalize(target) ? 0 : 1)
"""
REAL_TOOLS = Path(account_mask.SWIFT).exists() and shutil.which("ffmpeg") and shutil.which("ffprobe")


@pytest.mark.slow
@pytest.mark.skipif(not REAL_TOOLS, reason="needs /usr/bin/swift (Xcode) and ffmpeg")
def test_real_ocr_finds_and_masks_a_rendered_identifier(tmp_path):
    started = time.monotonic()
    (tmp_path / "render.swift").write_text(RENDER)
    shot = tmp_path / "shot.png"
    proc = subprocess.run([account_mask.SWIFT, str(tmp_path / "render.swift"), str(shot), f"Signed in as {IDENTIFIER}"],
                          capture_output=True, text=True, timeout=600)
    assert proc.returncode == 0, proc.stderr[-500:]
    result = account_mask.ocr([shot])[str(shot)]
    assert (result["width"], result["height"]) == (600, 400)
    x, y, w, h = next(line["box"] for line in result["lines"] if "example" in line["text"])
    assert abs(x - 40) <= 8 and abs(y - 125) <= 12 and 18 <= h <= 45 and 300 <= w <= 560  # 28 pt at x 40, top 120
    assert account_mask.ocr_identifier_boxes(result, ACCOUNTS) == [(x - round(0.2 * h), y - round(0.2 * h),
                                                                    w + 2 * round(0.2 * h), h + 2 * round(0.2 * h))]
    video = tmp_path / "recording.mp4"  # two white seconds, then two with the identifier
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=white:s=600x400:r=30:d=2",
                    "-loop", "1", "-framerate", "30", "-t", "2", "-i", str(shot), "-filter_complex",
                    "[0:v][1:v]concat=n=2:v=1,format=yuv420p", "-c:v", "libx264", "-preset", "veryfast", str(video)],
                   check=True, capture_output=True, timeout=300)
    os.utime(video, (OLD, OLD))
    report = account_mask.mask_recording(video, ACCOUNTS)
    assert report["status"] == "masked" and report["frames"] == 8 and report["ranges"] == 1, report
    assert video.stat().st_mtime == OLD
    frames = tmp_path / "frames"
    frames.mkdir()
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(video), "-vf", "fps=4", str(frames / "f-%03d.png")],
                   check=True, capture_output=True, timeout=300)
    after = account_mask.ocr(sorted(frames.glob("*.png")))
    assert len(after) == 16 and not any(account_mask.ocr_identifier_boxes(r, ACCOUNTS) for r in after.values())
    assert account_mask.mask_image_ocr(shot, ACCOUNTS) == 1 and not account_mask.ocr_identifier_boxes(
        account_mask.ocr([shot])[str(shot)], ACCOUNTS)
    print(f"real OCR test: {time.monotonic() - started:.1f} s")
