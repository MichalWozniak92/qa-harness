"""Decision 2026-12-02: executors switch test accounts; identifiers never stay in evidence, results or carry-over."""
import json
import struct
import zlib

import pytest

from exec_fakes import FakeDevice, done
from scripts import account_mask, devices, exec_queue, guards, state, validate_written
from conftest import write_json
from scripts.common import HarnessError, iso

IDENTIFIER = "qa+b@example.com"
ACCOUNTS = [{"alias": "B", "identifier": IDENTIFIER}]


def _accounts(root):
    write_json(root / "config/test-accounts.local.json", {"accounts": [
        {"alias": "A", "identifier": "qa+a@example.com", "role": "customer", "environment": "staging"},
        {"alias": "B", "identifier": IDENTIFIER, "role": "customer", "notes": "code in the mailbox app"},
        {"alias": "C", "role": "admin"}]})


# --- text -------------------------------------------------------------------------------------------

def test_text_forms_are_masked_and_named_by_alias():
    text = f"user={IDENTIFIER.upper()} q=qa%2Bb%40example.com other=a@example.org"
    masked, count = account_mask.mask_text(text, ACCOUNTS)
    assert count == 2 and masked == "user=[account:B] q=[account:B] other=a@example.org"
    assert account_mask.contains(text, ACCOUNTS) == ["B"] and account_mask.contains("nothing", ACCOUNTS) == []
    assert account_mask.mask_text(text, []) == (text, 0)


def test_files_and_folders(tmp_path, deployed):
    assert account_mask.load(deployed) == []
    _accounts(deployed)
    assert [a["alias"] for a in account_mask.load(deployed)] == ["A", "B"]  # C has no identifier
    (tmp_path / "case/logs").mkdir(parents=True)
    (tmp_path / "case/logs/app.log").write_text(f"signed in {IDENTIFIER}\n")
    (tmp_path / "case/logs/shot.png").write_bytes(b"\x89PNG" + IDENTIFIER.encode())
    (tmp_path / "case/logs/latin.txt").write_bytes(b"\xff\xfe" + IDENTIFIER.encode())
    assert account_mask.mask_folder(tmp_path / "case", ACCOUNTS) == {"files": 1, "replacements": 1}
    assert "[account:B]" in (tmp_path / "case/logs/app.log").read_text()
    assert IDENTIFIER.encode() in (tmp_path / "case/logs/shot.png").read_bytes()  # binary files are left alone
    assert account_mask.mask_folder(tmp_path / "none", ACCOUNTS) == {"files": 0, "replacements": 0}


# --- trees ------------------------------------------------------------------------------------------

def _tree(viewport=(20, 15)):
    return {"success": True, "data": {"viewport": {"width": viewport[0], "height": viewport[1]}, "nodes": [
        {"index": 0, "label": "App", "type": "Application", "rect": {"x": 0, "y": 0, "width": 20, "height": 15}},
        {"index": 1, "parentIndex": 0, "label": f"Personal details, {IDENTIFIER}", "rect": {"x": 0, "y": 0, "width": 20, "height": 8}},
        {"index": 2, "parentIndex": 1, "label": IDENTIFIER, "rect": {"x": 2, "y": 2, "width": 5, "height": 3}},
        {"index": 3, "parentIndex": 0, "label": "Notifications", "rect": {"x": 0, "y": 10, "width": 20, "height": 2}}]}}


def test_tree_rects_take_the_smallest_node_and_the_text_is_masked():
    rects, viewport = account_mask.identifier_rects(_tree(), ACCOUNTS)
    assert rects == [{"x": 2, "y": 2, "width": 5, "height": 3}] and viewport == {"width": 20, "height": 15}
    masked, rects2, _, count = account_mask.mask_tree(_tree(), ACCOUNTS)
    assert count == 2 and IDENTIFIER not in json.dumps(masked) and rects2 == rects
    no_viewport = {"nodes": [{"rect": {"x": 0, "y": 0, "width": 9, "height": 9}, "label": IDENTIFIER}]}
    assert account_mask.identifier_rects(no_viewport, ACCOUNTS)[1] == {"width": 9, "height": 9}
    assert account_mask.identifier_rects({"nodes": "bad"}, ACCOUNTS) == ([], None)


# --- PNG --------------------------------------------------------------------------------------------

def _png(width, height, color=6, depth=8, interlace=0):
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
    bpp = channels * depth // 8
    stride = width * bpp
    rows = [bytes((x * 7 + y * 13 + i * 3 + 1) & 0xFF for x in range(width) for i in range(bpp)) for y in range(height)]
    raw, prev = b"", bytes(stride)
    for y, row in enumerate(rows):
        kind = y % 5
        out = bytearray(stride)
        for i in range(stride):
            a = row[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            out[i] = (row[i] - [0, a, b, (a + b) >> 1, account_mask._paeth(a, b, c)][kind]) & 0xFF
        raw += bytes([kind]) + bytes(out)
        prev = row
    header = struct.pack(">IIBBBBB", width, height, depth, color, 0, 0, interlace)
    blob = (account_mask.PNG_SIGNATURE + account_mask._chunk(b"IHDR", header)
            + account_mask._chunk(b"tEXt", b"Software\x00test") + account_mask._chunk(b"IDAT", zlib.compress(raw)[:10])
            + account_mask._chunk(b"IDAT", zlib.compress(raw)[10:]) + account_mask._chunk(b"IEND", b""))
    return blob, rows, bpp


def _decode(path):
    chunks = list(account_mask._chunks(path.read_bytes()))
    width, height, depth, color = struct.unpack(">IIBB", next(d for k, d in chunks if k == b"IHDR")[:10])
    bpp = {0: 1, 2: 3, 4: 2, 6: 4}[color] * depth // 8
    raw = zlib.decompress(b"".join(d for k, d in chunks if k == b"IDAT"))
    rows, prev, stride = [], bytearray(width * bpp), width * bpp
    for y in range(height):
        start = y * (stride + 1)
        line = account_mask._unfilter(raw[start], bytearray(raw[start + 1:start + 1 + stride]), prev, bpp)
        rows.append(bytes(line))
        prev = line
    return rows


@pytest.mark.parametrize("color,depth", [(6, 8), (2, 8), (6, 16), (0, 8), (4, 16)])
def test_png_boxes_are_painted_and_nothing_else_changes(tmp_path, color, depth):
    blob, rows, bpp = _png(24, 20, color, depth)
    path = tmp_path / "shot.png"
    path.write_bytes(blob)
    assert account_mask.mask_png(path, [(3, 4, 5, 3), (20, 18, 30, 30), (40, 40, 2, 2)]) == 2
    after = _decode(path)
    alpha = color in (4, 6)
    size = depth // 8
    black = bytes([0] * (bpp - (size if alpha else 0)) + [0xFF] * (size if alpha else 0))
    for y in range(20):
        for x in range(24):
            inside = (3 <= x < 8 and 4 <= y < 7) or (x >= 20 and y >= 18)
            pixel = after[y][x * bpp:(x + 1) * bpp]
            assert pixel == (black if inside else rows[y][x * bpp:(x + 1) * bpp]), (x, y)
    assert b"tEXt" in path.read_bytes() and account_mask.png_size(path) == (24, 20)
    assert account_mask.mask_png(path, [(50, 50, 4, 4)]) == 0


def test_png_formats_that_cannot_be_masked(tmp_path):
    path = tmp_path / "p.png"
    path.write_bytes(_png(4, 4, color=3)[0])
    with pytest.raises(HarnessError, match="colour type 3"):
        account_mask.mask_png(path, [(0, 0, 2, 2)])
    path.write_bytes(_png(4, 4, interlace=1)[0])
    with pytest.raises(HarnessError, match="interlace 1"):
        account_mask.mask_png(path, [(0, 0, 2, 2)])
    path.write_bytes(b"GIF89a")
    with pytest.raises(HarnessError, match="not a PNG"):
        account_mask.mask_png(path, [(0, 0, 2, 2)])
    path.write_bytes(account_mask.PNG_SIGNATURE + account_mask._chunk(b"IEND", b""))
    with pytest.raises(HarnessError, match="without a header"):
        account_mask.mask_png(path, [(0, 0, 2, 2)])
    bad = bytearray(_png(4, 4)[1][0])
    with pytest.raises(HarnessError, match="unknown PNG filter"):
        account_mask._unfilter(7, bad, bytearray(len(bad)), 4)


def test_screenshot_rects_are_scaled_from_tree_units(tmp_path):
    path = tmp_path / "s.png"
    path.write_bytes(_png(40, 30)[0])
    assert account_mask.mask_screenshot(path, [], None) == 0
    assert account_mask.mask_screenshot(path, [{"x": 2, "y": 2, "width": 5, "height": 3}], {"width": 20, "height": 15}, pad=0) == 1
    after = _decode(path)
    assert after[4][4 * 4:5 * 4] == b"\x00\x00\x00\xff" and after[10][14 * 4:15 * 4] != b"\x00\x00\x00\xff"


# --- device evidence --------------------------------------------------------------------------------

class AccountScreen(FakeDevice):
    """The Settings screen shows the signed-in identifier; snapshot fails when no session is open."""

    def __init__(self, session_open=True, **kwargs):
        super().__init__(**kwargs)
        self.session_open = session_open
        self.png = _png(40, 30)[0]

    def __call__(self, argv, **kwargs):
        argv = [str(a) for a in argv]
        if argv[0] == "agent-device" and argv[1] == "snapshot":
            self.calls.append(argv)
            return done(json.dumps(_tree((40, 30)))) if self.session_open else done("", 1, "no session")
        return super().__call__(argv, **kwargs)

    def adb(self, args):
        if args[:2] == ["exec-out", "screencap"]:
            return done(self.png)
        return super().adb(args)


def test_shot_and_tree_mask_the_identifier(exec_run, deployed):
    _accounts(deployed)
    fake = AccountScreen()
    devices.reserve(exec_run, "android", None, deployed, fake)
    shot = devices.shot(exec_run, "android", "L-aaaa01", "pass", deployed, fake)
    assert _decode(shot)[3][3 * 4:4 * 4] == b"\x00\x00\x00\xff"  # node at 2,2 (pad 4 px around it)
    tree = devices.tree(exec_run, "android", "L-aaaa01", "pass", deployed, fake)
    assert IDENTIFIER not in tree.read_text() and "[account:B]" in tree.read_text()
    closed = AccountScreen(session_open=False)
    with pytest.raises(HarnessError, match="Screenshot not kept"):
        devices.shot(exec_run, "android", "L-aaaa01", "s2", deployed, closed)
    assert not (exec_run / f"screenshots/L-aaaa01-{exec_run.name}-s2.png").exists()
    kept = devices.shot(exec_run, "android", "L-aaaa01", "s3", deployed, closed, mask="best_effort")
    assert kept.is_file()
    palette = AccountScreen()
    palette.png = _png(40, 30, color=3)[0]
    with pytest.raises(HarnessError, match="could not be masked"):
        devices.shot(exec_run, "android", "L-aaaa01", "s4", deployed, palette)


def test_account_command_gives_one_run_account(exec_run, deployed):
    _accounts(deployed)
    with pytest.raises(HarnessError, match="not an account of this run"):
        devices.account(exec_run, "android", "B", deployed)
    state.assign_account(exec_run, "android", "B", deployed)
    entry = devices.account(exec_run, "android", "B", deployed)
    assert entry == {"alias": "B", "identifier": IDENTIFIER, "role": "customer", "notes": "code in the mailbox app",
                     "password_stored": False}  # 0.7.6: whether a password is stored, never the password
    with pytest.raises(HarnessError, match="not an account of this run"):
        devices.account(exec_run, "android", "A", deployed)
    devices.reserve(exec_run, "android", None, deployed, FakeDevice())
    devices.note(exec_run, "android", "account", "A", "B", root=deployed)
    assert devices.account(exec_run, "android", "A", deployed)["identifier"] == "qa+a@example.com"
    state.assign_account(exec_run, "android", "C", deployed)
    with pytest.raises(HarnessError, match="has no identifier"):
        devices.account(exec_run, "android", "C", deployed)


# --- guard, validator, merge, env check, older runs -----------------------------------------------------

def test_executors_never_read_the_registry_file(deployed):
    path = str(deployed / "config/test-accounts.local.json")
    pane = {"QA_ROLE": "exec-android"}
    for tool, data in [("Read", {"file_path": path}), ("Grep", {"pattern": "alias", "path": "config", "glob": "test-accounts*"}),
                       ("Bash", {"command": "cat config/test-accounts.local.json"})]:
        decision = guards.pre_tool_use({"tool_name": tool, "tool_input": data, "cwd": str(deployed)}, deployed, pane)
        assert decision and decision.kind == "deny" and "device account" in decision.reason
    api = guards.pre_tool_use({"tool_name": "Read", "tool_input": {"file_path": path}, "agent_type": "exec-api"}, deployed, {})
    assert api and api.kind == "deny"
    # 0.7.6: the registry may hold passwords, so the superagent is refused too (test_account_passwords.py)
    superagent = guards.pre_tool_use({"tool_name": "Read", "tool_input": {"file_path": path}}, deployed, {})
    assert superagent and superagent.kind == "deny"


def test_written_explore_run_files_with_an_identifier_are_refused(explore_run, deployed):
    _accounts(deployed)
    draft = explore_run / "dev-notes.md"
    draft.write_text(f"Signed in as {IDENTIFIER}")
    errors = validate_written.validate(draft, deployed)
    assert any("test account B" in e for e in errors) and not any(IDENTIFIER in e for e in errors)


def test_written_run_files_with_an_identifier_are_refused(exec_run, deployed):
    _accounts(deployed)
    note = exec_run / "results/exec-android-b1.json"
    note.write_text(json.dumps({"observed": f"signed in as {IDENTIFIER}"}))
    errors = validate_written.validate(note, deployed)
    assert errors and "test account B" in errors[0] and IDENTIFIER not in errors[0]
    outside = deployed / "notes.md"
    outside.write_text(IDENTIFIER)
    assert validate_written.validate(outside, deployed) == []
    blob = exec_run / "results/raw.bin"
    blob.write_bytes(b"\xff" + IDENTIFIER.encode())
    assert validate_written.validate(blob, deployed) == []


def _blocked_result(exec_run, deployed):
    devices.reserve(exec_run, "android", None, deployed, FakeDevice())
    exec_queue.build_queue(exec_run, deployed)
    exec_queue.write_order(exec_run, "android-b1", deployed)
    now = iso()
    write_json(exec_run / "results/exec-android-b1.json", {
        "schema_version": 1, "run_id": exec_run.name, "batch": 1, "executor": "exec-android", "platform": "android",
        "device": {"name": "Pixel 7", "os_version": "17", "build": "1.0.1 (22)"},
        "cases": [{"id": "L-aaaa01", "status": "BLOCKED", "executed_by": "agent", "evidence": [],
                   "reason": f"sign in failed for {IDENTIFIER}", "unblock": "sign in B on Pixel 7",
                   "attempts": [{"start": now, "end": now, "status": "BLOCKED"}]}],
        "returned": [], "carry_over": [f"{IDENTIFIER} is signed in"], "usage": {"minutes": 1}})
    return exec_run / "results/exec-android-b1.json"


def test_merge_masks_an_identifier_written_around_the_validator(exec_run, deployed):
    _accounts(deployed)
    result = _blocked_result(exec_run, deployed)
    state.merge_result(exec_run, result, deployed)
    assert IDENTIFIER not in result.read_text() and "[account:B]" in result.read_text()
    assert IDENTIFIER not in (exec_run / "run-results.json").read_text()


def _no_text(argv, **kwargs):
    """OCR (swift) finds no text in any image; ffprobe cannot read the fake recording (decision 2026-12-02: OCR)."""
    if argv[0] == account_mask.SWIFT:
        if argv[2:] == ["--check"]:
            return done('{"check": "ok", "revision": 3}\n')
        return done("".join(json.dumps({"path": p, "width": 4, "height": 4, "lines": []}) + "\n" for p in argv[2:]))
    if "-version" in argv:
        return done(f"{argv[0]} version 9.1\n")
    return done("", 1, "moov atom not found")


def test_mask_run_handles_an_older_run(exec_run, deployed):
    assert account_mask.mask_run(exec_run, deployed)["accounts"] == 0
    state.merge_result(exec_run, _blocked_result(exec_run, deployed), deployed)  # merged before the registry existed
    assert IDENTIFIER in (exec_run / "run-results.json").read_text()
    _accounts(deployed)
    name = f"L-aaaa01-{exec_run.name}-pass"
    (exec_run / "a11y").mkdir(exist_ok=True)
    write_json(exec_run / f"a11y/{name}.json", {"case_id": "L-aaaa01", "tree": _tree((40, 30))})
    (exec_run / "screenshots").mkdir(exist_ok=True)
    (exec_run / f"screenshots/{name}.png").write_bytes(_png(40, 30)[0])
    (exec_run / "screenshots/L-aaaa01-x-lonely.png").write_bytes(_png(4, 4)[0])
    (exec_run / "artifacts/L-aaaa01").mkdir(parents=True, exist_ok=True)
    (exec_run / "artifacts/L-aaaa01/logcat.txt").write_text(f"user {IDENTIFIER}\n")
    (exec_run / "recordings").mkdir(exist_ok=True)
    (exec_run / "recordings/L-aaaa01-x-recording.mp4").write_bytes(b"mp4")
    summary = account_mask.mask_run(exec_run, deployed, _no_text)
    assert summary["screenshots_masked"] == [f"{name}.png"] and summary["images_checked"] == 1  # the lonely one by OCR
    assert summary["deleted"] == [{"file": "recordings/L-aaaa01-x-recording.mp4", "reason": "could not be checked or masked "
                                   "for test account identifiers (ffprobe failed (exit 1): moov atom not found)"}]
    assert summary["state_files"] == ["run-results.json"] and not (exec_run / "recordings/L-aaaa01-x-recording.mp4").exists()
    for path in [f"a11y/{name}.json", "artifacts/L-aaaa01/logcat.txt", "results/exec-android-b1.json", "run-results.json"]:
        assert IDENTIFIER not in (exec_run / path).read_text(), path


class SignedInLogs(FakeDevice):
    """The app logs the signed-in identifier inside the case window."""

    def adb(self, args):
        if args[0] == "logcat" and "crash" != args[args.index("-b") + 1]:
            return done(f"  {self.epoch:.3f}  100  100 I flutter: start\n"
                        f"  {self.epoch + 2:.3f}  100  100 E flutter: Exception: profile of {IDENTIFIER} failed\n")
        return super().adb(args)


def test_collector_masks_logs_flows_and_its_summary(exec_run, deployed, monkeypatch):
    from conftest import set_profile
    from exec_fakes import FakeMCP
    from scripts import collect_artifacts, proxy_ctl
    from exec_fakes import case_window as _window
    set_profile(deployed, env_dependencies=[{"service": "Gateway", "environment": "staging", "mode": "real", "owner": "x",
                                             "check": {"type": "http_get", "url": "https://gateway.staging.example.com/health"}}],
                platforms={"android": {"app_ids": {"staging": "com.fixture.shop.staging"}, "proxy_method": "system"}})
    _accounts(deployed)
    fake = SignedInLogs()
    monkeypatch.setattr(collect_artifacts.time, "time", lambda: fake.epoch)
    devices.reserve(exec_run, "android", None, deployed, fake)
    proxy_ctl.set_proxy(exec_run, "android", deployed, fake)
    har = {"log": {"entries": [{"request": {"url": "https://gateway.staging.example.com/v1/me", "headers": []},
                                "response": {"content": {"text": json.dumps({"email": IDENTIFIER})}}}]}}
    start, end = _window(fake)
    summary = collect_artifacts.collect(exec_run, "L-aaaa03", "android", start, end, "FAIL", deployed, fake, FakeMCP(har=har))
    folder = exec_run / "artifacts/L-aaaa03"
    assert IDENTIFIER not in json.dumps(summary) and any("[account:B]" in line["text"] for line in summary["error_lines"])
    assert any("identifiers masked" in note for note in summary["notes"])
    assert not any(IDENTIFIER in p.read_text(errors="ignore") for p in folder.rglob("*") if p.is_file())


def test_json_masking_keeps_numbers_and_structure():
    # A JSON number next to a code word in a sibling string is data, not a one-time code: masking the serialized text
    # turned "context_threshold_tokens": 150000 into [code] and broke a cleanup order (decision 2026-12-03).
    value = {"limits": {"context_threshold_tokens": 150000},
             "carry_over": ["Discount code SAVE20 was removed", f"{IDENTIFIER} got the OTP 482913"], "count": 3}
    masked, count = account_mask.mask_json(value, ACCOUNTS)
    assert masked == {"limits": {"context_threshold_tokens": 150000},
                      "carry_over": ["Discount code SAVE20 was removed", "[account:B] got the OTP [code]"], "count": 3}
    assert count == 2 and value["carry_over"][1].startswith(IDENTIFIER)  # the input stays as it was
    assert account_mask.mask_json(value, ACCOUNTS, codes=False) == (
        dict(value, carry_over=["Discount code SAVE20 was removed", "[account:B] got the OTP 482913"]), 1)


def test_one_time_codes_are_masked_and_refused(exec_run, deployed):
    text = "Sign-in code entry: agent-device type 246810-style digits lost the first digits; button at (120, 640)"
    assert account_mask.mask_codes(text) == (text.replace("246810", "[code]"), 1)
    for kept in ["session @e7~s135790 after the code", "run 20261201T100000Z-ab12 code", "phone +48123456789 code",
                 "Proxy 10.0.0.2:9090 code", "tap at 123456", "version 1234567.8 code", "code box. Then 123456 is the order"]:
        assert account_mask.mask_codes(kept) == (kept, 0), kept
    assert account_mask.mask_secrets(f"{IDENTIFIER} got the OTP 482913", ACCOUNTS) == ("[account:B] got the OTP [code]", 2)
    note = exec_run / "results/exec-android-b1.json"
    note.write_text(json.dumps({"carry_over": ["the code 482913 arrived late"]}))
    errors = validate_written.validate(note, deployed)
    assert errors and "one-time code" in errors[0] and "482913" not in " ".join(errors)
    log = exec_run / "artifacts/L-aaaa01/logcat.txt"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("verification code 482913 sent\n")
    account_mask.mask_run(exec_run, deployed)
    assert "[code]" in note.read_text() and "482913" in log.read_text()  # logs keep their numbers


def test_device_note_values_never_hold_identifiers_or_codes(exec_run, deployed):
    _accounts(deployed)
    devices.reserve(exec_run, "android", None, deployed, FakeDevice())
    entry = devices.note(exec_run, "android", "account", IDENTIFIER.upper(), "qa+a@example.com", root=deployed)
    assert (entry["before"], entry["after"]) == ("B", "A")
    other = devices.note(exec_run, "android", "profile", f"signed in as {IDENTIFIER}", "code 482913 typed",
                         text=f"mail to {IDENTIFIER}", root=deployed)
    assert (other["before"], other["after"], other["note"]) == ("signed in as B", "code [code] typed", "mail to B")
    assert IDENTIFIER not in (exec_run / "device-session-android.json").read_text()
