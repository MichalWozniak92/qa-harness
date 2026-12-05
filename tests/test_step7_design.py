"""Build step 7: Figma frames from the manual export, the scripted comparison, the figma-compare proposal, the tester's
decisions (rule 41), gate 22 and the verdict of design comparison cases."""
from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path

import pytest

from conftest import write_json
from scripts import design_review, figma_import, run_folder, state
from scripts.common import HarnessError, iso

LINK = "https://www.figma.com/design/AbC123xyz/Shop?node-id=12-345"
CASE = "L-de5100"


def png(path: Path, width: int = 4, height: int = 8) -> Path:
    raw = b"".join(b"\x00" + b"\xff\xff\xff\xff" * width for _ in range(height))
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return path


def design_plan() -> dict:
    return {"level": "lite", "time_box_minutes": 30, "estimate_minutes": 10, "estimate_basis": "1 case", "risks": [],
            "cases": [{"id": CASE, "title": "Empty cart matches its design", "suite": "checkout", "priority": "P1",
                       "technique": "design comparison", "basis": "HEURISTIC: design frame checkout__empty-cart",
                       "classification": "extended", "platforms": ["ios"], "executor": "agent", "assertion_scope": "ui",
                       "automation": "none", "origin": "new", "steps": ["Open the empty cart"],
                       "expected": "The screen matches the design frame checkout__empty-cart",
                       "design_frames": ["checkout__empty-cart"]}],
            "cut_cases": []}


@pytest.fixture
def design_run(deployed):
    run = run_folder.create_run(deployed, "QAT-321", platforms=["ios"])
    write_json(run / "proposals/plan-1.json", {"schema_version": 1, "kind": "plan", "role": "planner", "created_at": iso(),
                                               "payload": design_plan(), "summary": "plan"})
    state.merge_proposal(run, run / "proposals/plan-1.json", deployed)
    state.accept_plan(run, "Tester", deployed)
    return run


def captured(run: Path, deployed: Path) -> None:
    """The executor's design shot and its INCONCLUSIVE/design_review_pending result."""
    run_id = state.load(run, "run.json", deployed)["run_id"]
    shot = png(run / "screenshots" / f"{CASE}-{run_id}-ios-design.png")
    png(run / "design/app" / f"{CASE}__checkout__empty-cart__ios.png")
    result = {"schema_version": 1, "run_id": run_id, "batch": 1, "executor": "exec-ios", "platform": "ios",
              "device": {"name": "iPhone", "os_version": "26.1", "build": "1.0 (1)"}, "returned": [], "carry_over": [],
              "usage": {}, "cases": [{"id": CASE, "status": "INCONCLUSIVE", "subtype": "design_review_pending",
                                      "reason": "captured for the Figma comparison", "executed_by": "agent",
                                      "attempts": [{"start": iso(), "end": iso(), "status": "INCONCLUSIVE"}],
                                      "evidence": [shot.relative_to(run).as_posix()]}]}
    write_json(run / "results/exec-ios-b1.json", result)
    state.merge_result(run, run / "results/exec-ios-b1.json", deployed)


def fake_engine(design, app, out, platform, crop=None, delta_e_limit=5.0, root=None):
    out = Path(out)
    for name in ("side-by-side.png", "overlay.png", "diff.png", "prepped/r1-design.png", "prepped/r1-app.png"):
        png(out / name)
    return {"design": Path(design).name, "app": Path(app).name, "platform": platform, "height_mismatch_px": 12,
            "diff_ratio": 0.02, "files": {"side_by_side": "side-by-side.png", "overlay": "overlay.png", "diff": "diff.png"},
            "regions": [{"id": "r1", "box": [10, 20, 100, 40], "diff_pixels": 900, "diff_ratio": 0.4,
                         "design_color": [255, 0, 0], "app_color": [0, 0, 255], "delta_e00": 52.9, "color_flag": True,
                         "crops": {"design": "prepped/r1-design.png", "app": "prepped/r1-app.png"}}]}


def fake_sips(argv, **_):
    png(Path(argv[-1]))
    return type("P", (), {"returncode": 0, "stdout": "", "stderr": ""})()


def imported(run: Path, deployed: Path, tmp_path: Path) -> None:
    figma_import.request(run, [f"checkout__empty-cart__ios={LINK}"], 3, deployed)
    inbox = tmp_path / "inbox"
    png(inbox / "checkout__empty-cart__ios.png")
    figma_import.import_inbox(run, deployed, inbox)


def proposal(run: Path, **diff_changes) -> Path:
    pair = f"{CASE}__checkout__empty-cart__ios"
    base = f"design/compare/{pair}/prepped"
    diff = {"id": "D-1", "region": "r1", "category": "colour", "description": "Button colour: design red, app blue",
            "design_crop": f"{base}/r1-design.png", "app_crop": f"{base}/r1-app.png", "delta_e00": 52.9, "weight": "medium",
            "confidence": 8, "classification": "extended", "basis": None}
    diff.update(diff_changes)
    return write_json(run / "proposals/design-review-1.json", {"schema_version": 1, "order": "orders/figma-compare-1.md",
                                                               "screens": [{"pair": pair, "verdict": "differences",
                                                                            "differences": [diff]}]})


# --- frames --------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["Checkout__empty__ios", "checkout_empty_ios", "checkout__empty__desktop", "a__b"])
def test_frame_names_are_checked(name):
    with pytest.raises(HarnessError, match="screen>__<state>__<platform>"):
        figma_import.parse_name(name)


def test_request_import_and_the_screen_map(design_run, deployed, tmp_path):
    out = figma_import.request(design_run, [f"checkout__empty-cart__ios={LINK}", "checkout__full__any"], 3, deployed)
    assert "checkout__empty-cart__ios.png" in out["text"] and "3x" in out["text"] and "design-inbox/" in out["text"]
    with pytest.raises(HarnessError, match="node-id"):
        figma_import.request(design_run, ["checkout__x__ios=https://www.figma.com/design/AbC/Shop"], None, deployed)
    inbox = tmp_path / "inbox"
    png(inbox / "checkout__empty-cart__ios.png", 390, 844)
    png(inbox / "checkout__full__any__screenshot.png")
    (inbox / "Wrong Name.png").write_bytes(b"x")
    (inbox / "notes.txt").write_text("x")
    result = figma_import.import_inbox(design_run, deployed, inbox)
    records = {r["name"]: r for r in result["imported"]}
    assert records["checkout__empty-cart__ios"]["width"] == 390 and records["checkout__empty-cart__ios"]["link"] == LINK
    assert records["checkout__full__any"]["accuracy"] == "screenshot"
    assert {s["file"] for s in result["skipped"]} == {"Wrong Name.png", "notes.txt"} and result["waiting"] == []
    assert (design_run / "design/figma/checkout__empty-cart__ios.png").is_file()
    project_map = json.loads((deployed / "docs/figma-map.json").read_text())
    assert [f["name"] for f in project_map["frames"]] == ["checkout__empty-cart__ios"]  # only frames with a link
    png(inbox / "checkout__empty-cart__ios.png", 390, 844)  # the same file again
    again = figma_import.import_inbox(design_run, deployed, inbox)
    reasons = {s["file"]: s["reason"] for s in again["skipped"]}
    assert reasons["checkout__empty-cart__ios.png"] == "same file already imported" and not again["imported"]
    assert figma_import.frame_for(design_run, "checkout", "full", "ios")["name"] == "checkout__full__any"
    assert figma_import.request(design_run, ["checkout__empty-cart__ios"], None, deployed)["requests"][0]["link"] == LINK


def test_decline_needs_a_requested_frame_and_a_reason(design_run, deployed):
    figma_import.request(design_run, ["checkout__error__ios"], None, deployed)
    with pytest.raises(HarnessError, match="reason"):
        figma_import.decline(design_run, "checkout__error__ios", " ")
    with pytest.raises(HarnessError, match="was not requested"):
        figma_import.decline(design_run, "checkout__other__ios", "no frame")
    assert figma_import.decline(design_run, "checkout__error__ios", "no frame in Figma")["status"] == "declined"
    assert design_review.gate_problems(design_run)["reasons"] == ["checkout__error__ios: no frame in Figma"]


def test_png_size_refuses_other_files(tmp_path):
    (tmp_path / "a.png").write_bytes(b"GIF89a....................")
    with pytest.raises(HarnessError, match="not a PNG"):
        figma_import.png_size(tmp_path / "a.png")


# --- comparison, review, decisions, gate 22, verdict ---------------------------------------------

def test_the_whole_design_path(design_run, deployed, tmp_path):
    imported(design_run, deployed, tmp_path)
    captured(design_run, deployed)
    summary = design_review.compare(design_run, deployed, runner=fake_sips, engine=fake_engine)
    pair = summary["pairs"][0]
    assert pair["case"] == CASE and pair["frame"] == "design/figma/checkout__empty-cart__ios.png"
    assert pair["regions"][0]["crops"]["design"].endswith("/prepped/r1-design.png") and pair["overview"]
    order = design_review.write_order(design_run, deployed)
    text = (design_run / order["order"]).read_text()
    assert "qa-design-compare" in text and "52.9" in text and "prepped/r1-app.png" in text and "#ff0000" in text
    assert design_review.gate(design_run, deployed)["problems"] == [f"{pair['pair']}: no entry in design-review.md "
                                                                   "(python3 qa.py figma order, then review)"]
    assert "design_review_pending" not in json.dumps([])  # the Verifier never gets the row:
    from scripts import verify_order
    results = state.load(design_run, "run-results.json", deployed)
    assert verify_order.rows_to_verify(results) == []
    design_review.review(design_run, proposal(design_run), deployed)
    review_md = (design_run / "design-review.md").read_text()
    assert "| D-1 |" in review_md and "pending" in review_md and "Extended" in review_md
    with pytest.raises(HarnessError, match="decides every difference"):
        design_review.verdict(design_run, "Tester", deployed)
    design_review.decide(design_run, "D-1", "confirmed", "Tester", "visible at once")
    assert design_review.gate(design_run, deployed)["passed"]
    out = design_review.verdict(design_run, "Tester", deployed)
    assert out["rows"] == [{"id": CASE, "platform": "ios", "status": "FAIL"}] and out["ledger_rows"] == 1
    row = state.load(design_run, "run-results.json", deployed)["scenarios"][0]
    assert row["final"] and row["status_source"] == "tester" and "subtype" not in row and row["classification"] == "extended"
    assert "design-review.md" in row["evidence"] and row["verification"]["failure_interpretation"]["contradiction_check"]
    assert design_review.verdict(design_run, "Tester", deployed)["updates"] == 0  # final rows stay


def not_comparable(run: Path) -> Path:
    pair = f"{CASE}__checkout__empty-cart__ios"
    return write_json(run / "proposals/design-review-1.json", {
        "schema_version": 1, "order": "orders/figma-compare-1.md",
        "screens": [{"pair": pair, "verdict": "not_comparable", "differences": [],
                     "note": "The frame shows the basket card, the shot the whole order screen"}]})


def test_a_not_comparable_screen_is_never_a_pass_without_the_testers_decision(design_run, deployed, tmp_path):
    """Build step 7 demo: the verdict turned a not_comparable screen into a PASS without any comparison."""
    imported(design_run, deployed, tmp_path)
    captured(design_run, deployed)
    design_review.compare(design_run, deployed, runner=fake_sips, engine=fake_engine)
    design_review.review(design_run, not_comparable(design_run), deployed)
    pair = f"{CASE}__checkout__empty-cart__ios"
    assert "Tester: pending, decides from the side by side" in (design_run / "design-review.md").read_text()
    assert design_review.gate(design_run, deployed)["pending_decisions"] == [
        f"{pair} (not_comparable: the tester decides from the side by side)"]
    with pytest.raises(HarnessError, match="decides every difference"):
        design_review.verdict(design_run, "Tester", deployed)
    with pytest.raises(HarnessError, match="--note"):
        design_review.decide_screen(design_run, pair, "pass", "Tester", " ")
    with pytest.raises(HarnessError, match="pass or fail"):
        design_review.decide_screen(design_run, pair, "confirmed", "Tester", "x")
    with pytest.raises(HarnessError, match="not a screen"):
        design_review.decide_screen(design_run, "L-000000__a__b__ios", "pass", "Tester", "x")
    assert design_review.main(["decide", str(design_run), "--pair", pair, "--decision", "fail", "--by", "Tester",
                               "--note", "Continue button: design dark, app light"], deployed) == 0
    assert "Tester: fail (Tester: Continue button" in (design_run / "design-review.md").read_text()
    design_review.review(design_run, design_run / "proposals/design-review-1.json", deployed)  # the same comparison:
    assert design_review.load_review(design_run)["screens"][0]["tester"]["status"] == "fail"  # the decision stays
    out = design_review.verdict(design_run, "Tester", deployed)
    assert out["rows"] == [{"id": CASE, "platform": "ios", "status": "FAIL"}]
    row = state.load(design_run, "run-results.json", deployed)["scenarios"][0]
    assert row["classification"] == "extended" and "decided by the tester" in row["verification"]["notes"]
    assert "side by side" in row["verification"]["failure_interpretation"]["evidence_boundary"]


def test_a_compared_screen_is_decided_by_its_differences_and_a_visual_pass(design_run, deployed, tmp_path):
    imported(design_run, deployed, tmp_path)
    captured(design_run, deployed)
    design_review.compare(design_run, deployed, runner=fake_sips, engine=fake_engine)
    design_review.review(design_run, proposal(design_run), deployed)
    with pytest.raises(HarnessError, match="decide its differences with --diff"):
        design_review.decide_screen(design_run, f"{CASE}__checkout__empty-cart__ios", "pass", "Tester", "looks the same")
    design_review.review(design_run, not_comparable(design_run), deployed)
    design_review.decide_screen(design_run, f"{CASE}__checkout__empty-cart__ios", "pass", "Tester", "card rows match",
                                basis=None)
    assert design_review.verdict(design_run, "Tester", deployed)["rows"][0]["status"] == "PASS"


@pytest.mark.parametrize("located, words", [
    (None, "top aligned"),
    ({"mode": "text", "anchors": ["items", "subtotal"], "scale": 0.97, "design_rows_outside": [0, 221]},
     "placed by the labels both show (items, subtotal) at scale 0.97; 0 rows above and 221 below"),
    ({"mode": "part", "score": 0.31, "design_rows_outside": [0, 0]}, "score 0.31 (low"),
    ({"mode": "page", "score": 0.9, "app_rows_outside": [0, 0]}, "whole scrolling page"),
])
def test_placement_words_for_the_order(located, words):
    assert words in design_review.placement(located)


def test_a_rejected_difference_gives_a_pass(design_run, deployed, tmp_path):
    imported(design_run, deployed, tmp_path)
    captured(design_run, deployed)
    design_review.compare(design_run, deployed, runner=fake_sips, engine=fake_engine)
    design_review.review(design_run, proposal(design_run), deployed)
    design_review.decide(design_run, "D-1", "rejected", "Tester")
    assert design_review.verdict(design_run, "Tester", deployed)["rows"][0]["status"] == "PASS"
    with pytest.raises(HarnessError, match="not a difference"):
        design_review.decide(design_run, "D-9", "confirmed", "Tester")


@pytest.mark.parametrize("changes, message", [
    ({"delta_e00": 3.0}, "CIEDE2000 above 5"),
    ({"app_crop": "screenshots/x.png"}, "crops from both images"),
    ({"classification": "requirement_failure"}, "names the requirement"),
    ({"region": "r7"}, "not a region of this pair"),
    ({"delta_e00": 40.0}, "differs from the script's"),
])
def test_the_review_refuses_a_weak_proposal(design_run, deployed, tmp_path, changes, message):
    imported(design_run, deployed, tmp_path)
    captured(design_run, deployed)
    design_review.compare(design_run, deployed, runner=fake_sips, engine=fake_engine)
    with pytest.raises(HarnessError, match=message):
        design_review.review(design_run, proposal(design_run, **changes), deployed)


def test_review_needs_every_pair_and_a_proposal_in_the_run(design_run, deployed, tmp_path):
    imported(design_run, deployed, tmp_path)
    captured(design_run, deployed)
    design_review.compare(design_run, deployed, runner=fake_sips, engine=fake_engine)
    path = write_json(design_run / "proposals/design-review-2.json", {"schema_version": 1, "order": "orders/figma-compare-1.md",
                                                                      "screens": [{"pair": f"{CASE}__other__state__ios",
                                                                                   "verdict": "matches", "differences": []}]})
    with pytest.raises(HarnessError, match="has no entry in the proposal"):
        design_review.review(design_run, path, deployed)
    outside = write_json(tmp_path / "p.json", {})
    with pytest.raises(HarnessError, match="proposals/ folder"):
        design_review.review(design_run, outside, deployed)


def test_gate_names_missing_frames_shots_and_requests(design_run, deployed, tmp_path):
    figma_import.request(design_run, ["checkout__loading__ios"], None, deployed)
    png(design_run / "design/app" / f"{CASE}__checkout__nothing__ios.png")
    summary = design_review.compare(design_run, deployed, runner=fake_sips, engine=fake_engine)
    assert summary["missing_frames"][0]["pair"] == f"{CASE}__checkout__nothing__ios"
    problems = design_review.gate(design_run, deployed)["problems"]
    assert any("no frame checkout__nothing__ios" in p for p in problems)
    assert any("checkout__loading__ios: requested but not in the inbox" in p for p in problems)
    with pytest.raises(HarnessError, match="Gate 22"):
        design_review.verdict(design_run, "Tester", deployed)
    with pytest.raises(HarnessError, match="has no pair"):
        design_review.write_order(design_run, deployed)


def test_design_copy_of_a_screenshot(tmp_path):
    from scripts import devices
    shot = png(tmp_path / "shot.png")
    target = devices.design_copy(tmp_path, shot, CASE, "checkout__empty-cart", "android")
    assert target.name == f"{CASE}__checkout__empty-cart__android.png" and target.read_bytes() == shot.read_bytes()
    with pytest.raises(HarnessError):
        devices.design_copy(tmp_path, shot, CASE, "Bad Frame", "android")


def test_qa_figma_command_line(design_run, deployed, tmp_path, capsys):
    assert design_review.main(["request", str(design_run), "--frame", f"checkout__empty-cart__ios={LINK}"], deployed) == 0
    assert "checkout__empty-cart__ios.png" in capsys.readouterr().out
    assert design_review.main(["gate", str(design_run)], deployed) == 1
    assert design_review.main(["map"], deployed) == 0
    assert design_review.main(["decline", str(design_run), "--frame", "checkout__empty-cart__ios", "--reason", "blocked"],
                              deployed) == 0
    assert design_review.main(["gate", str(design_run)], deployed) == 0


# --- frame library (bulk export) and the automated export (decision 2026-12-05) -------------------

def figma_zip(path: Path, names: list[str]) -> Path:
    import io
    import zipfile
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in names:
            png_file = path.parent / "tmp.png"
            png(png_file, 6, 12)
            archive.writestr(name, png_file.read_bytes())
            png_file.unlink()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(buffer.getvalue())
    return path


def test_library_import_match_pick_and_reuse(design_run, deployed, tmp_path):
    inbox = deployed / figma_import.INBOX
    figma_zip(inbox / "Shop.zip", ["Checkout/Empty cart - iOS.png", "Checkout/Full cart.png", "Home/Hero.png", "notes.txt"])
    out = figma_import.library_import(deployed)
    assert out["added"] == 3 and out["frames"] == 3 and not (inbox / "Shop.zip").exists()
    assert [f["name"] for f in figma_import.library_list(deployed, "checkout")] == ["Checkout / Empty cart - iOS",
                                                                                   "Checkout / Full cart"]
    figma_zip(inbox / "Again.zip", ["Checkout/Full cart.png"])
    assert figma_import.library_import(deployed)["skipped"][0]["reason"] == "unchanged since the last export"
    figma_import.request(design_run, ["checkout__empty-cart__ios", "home__hero__any"], None, deployed)
    matches = {m["frame"]: m for m in figma_import.library_match(design_run, deployed)}
    assert matches["checkout__empty-cart__ios"]["candidates"][0]["name"] == "Checkout / Empty cart - iOS"
    assert matches["home__hero__any"]["candidates"][0]["name"] == "Home / Hero"
    picked = figma_import.library_pick(design_run, ["checkout__empty-cart__ios=Checkout / Empty cart - iOS"], deployed)
    assert picked["waiting"] == ["home__hero__any"] and (design_run / "design/figma/checkout__empty-cart__ios.png").is_file()
    record = next(f for f in figma_import.load_frames(design_run)["frames"] if f["name"] == "checkout__empty-cart__ios")
    assert record["source"] == {"library": "Checkout / Empty cart - iOS"}
    mapped = json.loads((deployed / "docs/figma-map.json").read_text())["frames"][0]
    assert mapped["library_name"] == "Checkout / Empty cart - iOS"
    with pytest.raises(HarnessError, match="not in the frame library"):
        figma_import.library_pick(design_run, ["home__hero__any=Nope"], deployed)
    other = run_folder.create_run(deployed, "QAT-322", platforms=["ios"])  # a later task reuses the mapping
    figma_import.request(other, ["checkout__empty-cart__ios"], None, deployed)
    again = figma_import.library_match(other, deployed)[0]
    assert again["mapped"] == "Checkout / Empty cart - iOS" and again["candidates"][0]["score"] == figma_import.MAPPED_SCORE


def test_library_text_index_search_and_match_by_labels(design_run, deployed, monkeypatch, capsys):
    """Build step 7 demo: 980 layers named like "Cart-6" had no screen names; the frames' own text finds them."""
    from scripts import ui_compare
    library = deployed / figma_import.LIBRARY
    frames = []
    for number, (name, size) in enumerate([("Cart-6", (1173, 1119)), ("Shipping details-5", (1125, 2436)),
                                           ("Vector 50", (40, 40)), ("Order details - iOS", (1125, 2436))], 1):
        file = png(library / "s1" / f"{number:03d}.png", 4, 8)
        frames.append({"name": name, "file": file.relative_to(deployed).as_posix(), "sha256": str(number),
                       "width": size[0], "height": size[1], "imported_at": iso(), "replaces": None})
    write_json(library / "index.json", {"schema_version": 1, "frames": frames, "updated_at": iso()})
    texts = {"001.png": ["Items", "Discount code", "Subtotal", "Collection", "Free", "Total"],
             "002.png": ["Delivery address", "Postcode"], "004.png": ["Order details", "Pay now"]}
    seen = []

    def fake_ocr(paths, root, runner):
        seen.extend(Path(p).name for p in paths)
        return {str(Path(p).resolve()): [{"text": t, "box": [0, 0, 1, 1]} for t in texts.get(Path(p).name, [])]
                for p in paths}
    monkeypatch.setattr(ui_compare, "ocr", fake_ocr)
    figma_import.request(design_run, ["order-details__breakdown-open-collection__ios"], None, deployed)
    assert figma_import.without_text(deployed) == 3
    assert figma_import.main(["library", "match", str(design_run)], deployed) == 0
    assert "index_first" in capsys.readouterr().out
    assert figma_import.library_index(deployed) == {"indexed": 3, "with_text": 3, "frames": 4}
    assert sorted(seen) == ["001.png", "002.png", "004.png"]  # the 40 px vector is not read
    assert figma_import.library_index(deployed)["indexed"] == 0  # read once
    assert [f["name"] for f in figma_import.library_list(deployed, "subtotal")] == ["Cart-6"]
    assert figma_import.without_text(deployed) == 0
    plain = figma_import.library_match(design_run, deployed)[0]["candidates"]
    assert plain[0]["name"] == "Order details - iOS"  # by name, the card is not found
    labelled = figma_import.library_match(design_run, deployed, words=["Items, Subtotal, Collection, Total"])[0]
    assert labelled["candidates"][0]["name"] == "Cart-6" and "Subtotal" in labelled["candidates"][0]["text"]
    sheet = (design_run / "design/library-candidates.html").read_text()
    assert "Cart-6" in sheet and "file://" in sheet and "order-details__breakdown-open-collection__ios" in sheet
    assert figma_import.library_index(deployed, force=True)["indexed"] == 3
    assert figma_import.main(["library", "list", "--grep", "postcode"], deployed) == 0


def test_library_import_reports_a_failed_text_index(deployed, monkeypatch):
    from scripts import ui_compare
    inbox = deployed / figma_import.INBOX
    png(inbox / "Big screen.png", 300, 600)

    def broken(*_, **__):
        raise HarnessError("Vision is not available")
    monkeypatch.setattr(ui_compare, "ocr", broken)
    out = figma_import.library_import(deployed)
    assert out["added"] == 1 and out["text_index"]["retry"] == "python3 qa.py figma library index"


def test_library_match_needs_a_library(design_run, deployed):
    figma_import.request(design_run, ["checkout__empty-cart__ios"], None, deployed)
    with pytest.raises(HarnessError, match="library is empty"):
        figma_import.library_match(design_run, deployed)


def test_library_command_line(design_run, deployed, capsys):
    figma_zip(deployed / figma_import.INBOX / "a.zip", ["Checkout/Empty cart.png"])
    assert design_review.main(["library", "import"], deployed) == 0
    assert design_review.main(["library", "list", "--grep", "empty"], deployed) == 0
    assert "Checkout / Empty cart" in capsys.readouterr().out
    with pytest.raises(HarnessError, match="needs the run"):
        figma_import.main(["library", "match"], deployed)


def test_automated_export_needs_the_flag_and_the_owners_consent(design_run, deployed):
    from conftest import set_profile
    from scripts import figma_export
    with pytest.raises(HarnessError, match="not 'automated'"):
        figma_export.export(design_run, deployed)
    set_profile(deployed, figma_export="automated")
    with pytest.raises(HarnessError, match="owner's written consent"):
        figma_export.login(deployed)
    set_profile(deployed, figma_export_consent={"by": "Org owner", "date": "2026-12-06", "reference": "mail link"})
    with pytest.raises(HarnessError, match="No Figma session"):
        figma_export.export(design_run, deployed)
    (deployed / figma_export.PROFILE_DIR).mkdir(parents=True)
    with pytest.raises(HarnessError, match="No requested frame with a link"):
        figma_export.export(design_run, deployed)
    figma_import.request(design_run, [f"checkout__empty-cart__ios={LINK}", f"checkout__full__ios={LINK}"], 3, deployed)
    seen = {}

    def runner(argv, **kwargs):
        config = json.loads(Path(argv[-1]).read_text())
        seen.update(config)
        png(Path(config["inbox"]) / "checkout__empty-cart__ios.png")
        png(Path(config["inbox"]) / "checkout__full__ios__screenshot.png")
        frames = [{"name": "checkout__empty-cart__ios", "accuracy": "export"},
                  {"name": "checkout__full__ios", "accuracy": "screenshot", "reason": "dialog not found"}]
        return type("P", (), {"returncode": 0, "stdout": json.dumps({"command": "export", "frames": frames}), "stderr": ""})()

    out = figma_export.export(design_run, deployed, runner)
    assert [f["name"] for f in seen["frames"]] == ["checkout__empty-cart__ios", "checkout__full__ios"]
    assert sorted(out["imported"]) == ["checkout__empty-cart__ios", "checkout__full__ios"] and out["waiting"] == []
    accuracy = {f["name"]: f["accuracy"] for f in figma_import.load_frames(design_run)["frames"]}
    assert accuracy == {"checkout__empty-cart__ios": "export", "checkout__full__ios": "screenshot"}
    login_runner = lambda argv, **k: type("P", (), {"returncode": 0, "stdout": '{"command": "login"}', "stderr": ""})()
    assert "signed in" in figma_export.login(deployed, login_runner)["figma"]
    figma_import.request(design_run, [f"checkout__error__ios={LINK}"], 3, deployed)
    failing = lambda argv, **k: type("P", (), {"returncode": 1, "stdout": '{"error": "no canvas"}', "stderr": ""})()
    with pytest.raises(HarnessError, match="no canvas"):
        figma_export.export(design_run, deployed, failing)
