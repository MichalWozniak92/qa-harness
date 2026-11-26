import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import REPO
from scripts import docs_ingest
from scripts.common import HarnessError

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
P = 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
RELS = 'xmlns="http://schemas.openxmlformats.org/package/2006/relationships"'
REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"


# --- fixture builders ---

def make_zip(path, parts: dict):
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        for name, text in parts.items():
            zf.writestr(name, text)
    return path


def make_docx(path, body, styles=None):
    parts = {"word/document.xml": f"<w:document {W}><w:body>{body}</w:body></w:document>"}
    if styles is not None:
        parts["word/styles.xml"] = f"<w:styles {W}>{styles}</w:styles>"
    return make_zip(path, parts)


def para(text, style=None, extra_ppr="", runs=None):
    ppr = (f'<w:pStyle w:val="{style}"/>' if style else "") + extra_ppr
    body = runs if runs is not None else f"<w:r><w:t>{text}</w:t></w:r>"
    return f"<w:p>{f'<w:pPr>{ppr}</w:pPr>' if ppr else ''}{body}</w:p>"


def rels(items):
    body = "".join(f'<Relationship Id="{i}" Type="{REL_TYPE}{t}" Target="{target}"{extra}/>'
                   for i, t, target, extra in items)
    return f"<Relationships {RELS}>{body}</Relationships>"


def shape(texts, ph=None):
    placeholder = f'<p:nvPr><p:ph type="{ph}"/></p:nvPr>' if ph else "<p:nvPr/>"
    paragraphs = "".join(f"<a:p><a:r><a:t>{t}</a:t></a:r></a:p>" for t in texts)
    return f"<p:sp><p:nvSpPr>{placeholder}</p:nvSpPr><p:txBody>{paragraphs}</p:txBody></p:sp>"


def slide(shapes, show=None):
    attr = f' show="{show}"' if show is not None else ""
    return f"<p:sld {P} {A} {R}{attr}><p:cSld><p:spTree>{''.join(shapes)}</p:spTree></p:cSld></p:sld>"


def make_pptx(path, with_presentation=True):
    parts = {
        "ppt/slides/slide1.xml": slide([shape(["Checkout flow"], "title"), shape(["Pay by card", "Pay by voucher"]),
                                        shape(["7"], "sldNum")]),
        "ppt/slides/slide2.xml": slide([shape(["Intro slide"])]),
        "ppt/slides/slide3.xml": slide([shape(["Hidden backup"])], show="0"),
        "ppt/slides/_rels/slide1.xml.rels": rels([("rId9", "notesSlide", "../notesSlides/notesSlide1.xml", "")]),
        "ppt/notesSlides/notesSlide1.xml": f"<p:notes {P} {A}><p:cSld><p:spTree>{shape(['1'], 'sldNum')}"
                                           f"{shape(['Speaker: mention the limit'], 'body')}</p:spTree></p:cSld></p:notes>",
    }
    if with_presentation:
        parts["ppt/presentation.xml"] = (f'<p:presentation {P} {R}><p:sldIdLst><p:sldId id="256" r:id="rId2"/>'
                                         f'<p:sldId id="257" r:id="rId1"/><p:sldId id="258" r:id="rId3"/>'
                                         f'<p:sldId id="259" r:id="rId404"/></p:sldIdLst></p:presentation>')
        parts["ppt/_rels/presentation.xml.rels"] = rels([
            ("rId1", "slide", "slides/slide1.xml", ""), ("rId2", "slide", "slides/slide2.xml", ""),
            ("rId3", "slide", "/ppt/slides/slide3.xml", ""),
            ("rId8", "hyperlink", "https://example.com", ' TargetMode="External"')])
    return make_zip(path, parts)


def sheet_xml(rows):
    return f"<worksheet {S}><sheetData>{''.join(rows)}</sheetData></worksheet>"


def make_xlsx(path, sheets, shared, styles=None, date1904=False):
    entries = "".join(f'<sheet name="{name}" sheetId="{n}" r:id="rId{n}"{extra}/>'
                      for n, (name, _, extra) in enumerate(sheets, 1))
    pr = '<workbookPr date1904="1"/>' if date1904 else ""
    parts = {
        "xl/workbook.xml": f'<workbook {S} {R}>{pr}<sheets>{entries}</sheets></workbook>',
        "xl/_rels/workbook.xml.rels": rels([(f"rId{n}", "worksheet", f"worksheets/sheet{n}.xml", "")
                                            for n in range(1, len(sheets) + 1)]
                                           + [("rIdS", "sharedStrings", "sharedStrings.xml", ""),
                                              ("rIdT", "styles", "styles.xml", "")]),
        "xl/sharedStrings.xml": f"<sst {S}>" + "".join(shared) + "</sst>",
    }
    if styles is not None:
        parts["xl/styles.xml"] = f"<styleSheet {S}>{styles}</styleSheet>"
    for n, (_, rows, _) in enumerate(sheets, 1):
        if rows is not None:
            parts[f"xl/worksheets/sheet{n}.xml"] = sheet_xml(rows)
    return make_zip(path, parts)


def make_pdf(path, pages):
    objects = ["<< /Type /Catalog /Pages 2 0 R >>",
               f"<< /Type /Pages /Kids [{' '.join(f'{4 + 2 * i} 0 R' for i in range(len(pages)))}] /Count {len(pages)} >>",
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, text in enumerate(pages):
        content = f"BT /F1 18 Tf 72 700 Td ({text}) Tj ET" if text else ""
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> "
                       f"/Contents {5 + 2 * i} 0 R >>")
        objects.append(f"<< /Length {len(content)} >>\nstream\n{content}\nendstream")
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(out)
    return path


def fake_pdftotext(stdout: str, returncode=0, stderr=b""):
    calls = []

    def runner(command):
        calls.append(command)
        return SimpleNamespace(returncode=returncode, stdout=stdout.encode("utf-8"), stderr=stderr)
    runner.calls = calls
    return runner


@pytest.fixture
def pdf_tool(monkeypatch):
    monkeypatch.setattr(docs_ingest.shutil, "which", lambda name: "/fake/pdftotext")


def read_index(out):
    return json.loads((out / "index.json").read_text(encoding="utf-8"))


# --- PDF ---

def test_pdf_pages_markers_and_scanned_page(tmp_path, pdf_tool, monkeypatch):
    runner = fake_pdftotext("Scope of the release\n  Login   \f\f   \fPayment rules\fThe end\f")
    monkeypatch.setattr(docs_ingest, "_run", runner)
    src = tmp_path / "in"
    src.mkdir()
    (src / "Spec v2.PDF").write_bytes(b"%PDF fake")
    out = tmp_path / "docs" / "source"
    report = docs_ingest.ingest([src], out, hierarchy={"spec*.pdf": 1})
    assert runner.calls[0][:4] == ["/fake/pdftotext", "-layout", "-enc", "UTF-8"] and runner.calls[0][-1] == "-"
    assert report["converted"] == [{"id": "spec-v2", "source": "Spec v2.PDF"}]
    assert report["limitations"] == [{"source": "Spec v2.PDF",
                                      "detail": "no extractable text on page(s) 2, 3 of 5 (scanned image? needs OCR)"}]
    text = (out / "spec-v2.md").read_text(encoding="utf-8")
    first = text.splitlines()[0]
    assert first.startswith("<!-- source: Spec v2.PDF | sha256: ") and first.endswith("| converter: pdftotext | rank: 1 -->")
    assert "\n# Spec v2.PDF\n" in text
    assert text.count(docs_ingest.NO_TEXT) == 2
    assert "<!-- page 5 -->\n\nThe end" in text
    assert docs_ingest.page_of(text, "Payment   rules") == 4
    assert docs_ingest.page_of(text, "Scope of the release Login") == 1
    entry = read_index(out)["sources"][0]
    assert entry["pages"] == 5 and entry["kind"] == "pdf" and entry["markdown"] == "docs/source/spec-v2.md"
    assert entry["rank"] == 1 and entry["relative_path"] == "Spec v2.PDF" and "/" not in entry["file"]
    assert str(tmp_path) not in (out / "index.json").read_text(encoding="utf-8")


def test_pdf_failures(tmp_path, monkeypatch, pdf_tool):
    pdf = tmp_path / "broken.pdf"
    pdf.write_bytes(b"x")
    monkeypatch.setattr(docs_ingest, "_run", fake_pdftotext("", 1, f"I/O Error: Couldn't open file '{pdf}'".encode()))
    report = docs_ingest.ingest([pdf], tmp_path / "out")
    assert report["skipped"] == [{"source": "broken.pdf",
                                  "reason": "could not convert: pdftotext failed: I/O Error: Couldn't open file 'broken.pdf'"}]
    monkeypatch.setattr(docs_ingest, "_run", fake_pdftotext("", 1, b""))
    assert "no error output" in docs_ingest.ingest([pdf], tmp_path / "out")["skipped"][0]["reason"]


def test_missing_pdftotext_names_plan_b(tmp_path, monkeypatch):
    monkeypatch.setattr(docs_ingest.shutil, "which", lambda name: None)
    monkeypatch.setattr(docs_ingest, "PDFTOTEXT_FALLBACKS", ())
    (tmp_path / "a.pdf").write_bytes(b"x")
    with pytest.raises(HarnessError, match="install poppler.*PDFKit"):
        docs_ingest.ingest([tmp_path / "a.pdf"], tmp_path / "out")
    assert not (tmp_path / "out").exists()
    monkeypatch.setattr(docs_ingest, "PDFTOTEXT_FALLBACKS", ("/bin/sh",))
    assert docs_ingest._pdftotext() == "/bin/sh"


def test_unchanged_pdf_needs_no_pdftotext(tmp_path, monkeypatch, pdf_tool):
    monkeypatch.setattr(docs_ingest, "_run", fake_pdftotext("One\f"))
    (tmp_path / "a.pdf").write_bytes(b"x")
    docs_ingest.ingest([tmp_path / "a.pdf"], tmp_path / "out")
    monkeypatch.setattr(docs_ingest.shutil, "which", lambda name: None)
    monkeypatch.setattr(docs_ingest, "PDFTOTEXT_FALLBACKS", ())
    assert docs_ingest.ingest([tmp_path / "a.pdf"], tmp_path / "out", refresh=True)["unchanged"] == [{"id": "a", "source": "a.pdf"}]


@pytest.mark.skipif(not shutil.which("pdftotext"), reason="poppler pdftotext not installed")
def test_real_pdftotext_two_pages(tmp_path):
    pdf = make_pdf(tmp_path / "two.pdf", ["First page text", "Second page text", ""])
    report = docs_ingest.ingest([pdf], tmp_path / "out")
    text = (tmp_path / "out" / "two.md").read_text(encoding="utf-8")
    assert docs_ingest.page_of(text, "Second page text") == 2
    assert docs_ingest.page_of(text, "First page text") == 1
    assert read_index(tmp_path / "out")["sources"][0]["pages"] == 3
    assert report["limitations"][0]["detail"].startswith("no extractable text on page(s) 3 of 3")


# --- DOCX ---

def test_docx_headings_lists_tables_and_page_breaks(tmp_path):
    styles = ('<w:style w:styleId="Nagwek1"><w:name w:val="heading 1"/></w:style>'
              '<w:style w:styleId="Tytu"><w:name w:val="Title"/></w:style>'
              '<w:style w:styleId="ListBullet"><w:name w:val="List Bullet"/></w:style>'
              '<w:style w:styleId="Plain"/>')
    body = "".join([
        para("Product spec", "Tytu"),
        para("Overview", "Nagwek1"),
        para("Second level", "Heading2"),
        para("Outline heading", extra_ppr='<w:outlineLvl w:val="2"/>'),
        para("", runs='<w:r><w:t xml:space="preserve">Line one</w:t><w:br/><w:t>line two</w:t><w:tab/><w:t>tabbed</w:t></w:r>'),
        para("Bullet item", "ListBullet"),
        para("Nested item", extra_ppr='<w:numPr><w:ilvl w:val="1"/><w:numId w:val="3"/></w:numPr>'),
        para("Plain style text", "Plain", extra_ppr='<w:tabs><w:tab w:val="left" w:pos="720"/></w:tabs>'),
        para("", runs='<w:r><w:t>Before break</w:t><w:br w:type="page"/></w:r>'
                      '<w:r><w:lastRenderedPageBreak/><w:t>After break</w:t></w:r>'),
        para("Same page as after break"),
        '<w:sdt><w:sdtPr/><w:sdtContent>' + para("Inside content control") + '</w:sdtContent></w:sdt>',
        '<w:tbl><w:tblPr/><w:tr><w:tc><w:tcPr/>' + para("Case") + '</w:tc><w:tc>' + para("Result") + '</w:tc></w:tr>'
        '<w:tr><w:tc>' + para("Login") + '</w:tc><w:tc>' + para("Pass | ok") + '</w:tc></w:tr>'
        '<w:tr><w:tc>' + para("", runs='<w:r><w:lastRenderedPageBreak/><w:t>Logout</w:t></w:r>') + '</w:tc><w:tc>'
        + para("Fail") + '</w:tc></w:tr></w:tbl>',
        para("Starts a page", extra_ppr="<w:pageBreakBefore/>"),
        para("No break here", extra_ppr='<w:pageBreakBefore w:val="0"/>'),
        para("", runs='<w:r><w:t>Hyphen</w:t><w:noBreakHyphen/><w:t>ated</w:t><w:cr/><w:delText>gone</w:delText>'
                      '<w:instrText>PAGE</w:instrText></w:r>'),
        '<w:sectPr/>',
    ])
    make_docx(tmp_path / "Spec.docx", body, styles)
    text, pages, converter, notes = docs_ingest.convert_docx(tmp_path / "Spec.docx")
    assert converter == "docx-xml" and notes == []
    assert text.startswith("<!-- page 1 -->\n\n# Product spec\n\n# Overview\n\n## Second level\n\n### Outline heading")
    assert "Line one\nline two\ttabbed" in text
    assert "- Bullet item" in text and "  - Nested item" in text and "\nPlain style text\n" in text
    assert "Before break\n\n<!-- page 2 -->\n\nAfter break\n\nSame page as after break" in text
    assert "| Case | Result |\n| --- | --- |\n| Login | Pass \\| ok |\n\n<!-- page 3 -->\n\n| Logout | Fail |" in text
    assert "<!-- page 4 -->\n\nStarts a page\n\nNo break here" in text
    assert "Hyphen-ated" in text and "gone" not in text and "PAGE" not in text
    assert pages == 4
    assert docs_ingest.page_of(text, "Same page as after break") == 2
    assert docs_ingest.page_of(text, "Login Pass | ok") == 2
    assert docs_ingest.pages_of(text, "Logout") == [3]


def test_docx_without_styles_or_breaks(tmp_path):
    make_docx(tmp_path / "long.docx", para("Heading", "Heading3") + "".join(para("x" * 100) for _ in range(40)))
    text, pages, _, notes = docs_ingest.convert_docx(tmp_path / "long.docx")
    assert text.startswith("<!-- page 1 -->\n\n### Heading") and pages == 1
    assert notes == ["no page breaks recorded in the file; all text is attributed to page 1"]
    make_zip(tmp_path / "nobody.docx", {"word/document.xml": f"<w:document {W}/>"})
    assert docs_ingest.convert_docx(tmp_path / "nobody.docx")[:2] == ("<!-- page 1 -->\n", 1)


# --- PPTX ---

def test_pptx_slides_in_presentation_order_with_notes(tmp_path):
    make_pptx(tmp_path / "deck.pptx")
    text, pages, converter, _ = docs_ingest.convert_pptx(tmp_path / "deck.pptx")
    assert pages == 3 and converter == "pptx-xml"
    assert text.startswith("<!-- slide 1 -->\n\nIntro slide\n\n<!-- slide 2 -->\n\nCheckout flow\n\nPay by card\n\nPay by voucher")
    assert "**Notes:**\n\nSpeaker: mention the limit" in text
    assert "\n7\n" not in text and "\n1\n" not in text
    assert "<!-- slide 3 -->\n\n_(hidden slide)_\n\nHidden backup" in text
    assert docs_ingest.page_of(text, "Pay by voucher") == 2
    assert docs_ingest.find_quote(text, "Pay by card")[0]["kind"] == "slide"


def test_pptx_without_presentation_part_uses_slide_numbers(tmp_path):
    make_pptx(tmp_path / "loose.pptx", with_presentation=False)
    text, pages, _, _ = docs_ingest.convert_pptx(tmp_path / "loose.pptx")
    assert pages == 3 and text.startswith("<!-- slide 1 -->\n\nCheckout flow")


# --- XLSX ---

def test_xlsx_tables_shared_inline_numbers_dates_and_cap(tmp_path, monkeypatch):
    shared = ["<si><t>ID</t></si>", "<si><r><t>Ti</t></r><r><t>tle</t></r><rPh><t>x</t></rPh></si>", "<si><t>Login | SSO</t></si>"]
    styles = ('<numFmts><numFmt numFmtId="164" formatCode="yyyy\\-mm\\-dd"/><numFmt numFmtId="165" formatCode="0.0&quot;d&quot;"/>'
              '</numFmts><cellXfs><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="164"/><xf numFmtId="165"/></cellXfs>')
    cases = [
        '<row r="1"><c r="B1" t="s"><v>0</v></c><c r="C1" t="s"><v>1</v></c><c r="D1" t="inlineStr"><is><t>Due</t></is></c>'
        '<c r="E1" t="inlineStr"/><c r="F1" t="str"><v>Ok?</v></c></row>',
        '<row r="2"><c r="B2"><v>1</v></c><c r="C2" t="s"><v>2</v></c><c r="D2" s="1"><v>45000</v></c>'
        '<c r="F2" t="b"><v>1</v></c></row>',
        '<row r="4"><c r="B4"><v>2.5</v></c><c r="C4" t="s"><v>99</v></c><c r="D4" s="2"><v>45000.5</v></c>'
        '<c r="F4" t="b"><v>0</v></c><c r="G4" s="3"><v>3</v></c></row>',
        '<row><c><v>abc</v></c><c t="e"><v>#DIV/0!</v></c><c><v></v></c></row>',
    ]
    many = [f'<row r="{n}"><c r="A{n}"><v>{n}</v></c></row>' for n in range(1, 8)]
    make_xlsx(tmp_path / "plan.xlsx", [("Cases", cases, ""), ("Big", many, ' state="hidden"'), ("Chart", None, ""),
                                       ("Empty", [], "")], shared, styles)
    monkeypatch.setattr(docs_ingest, "ROW_CAP", 5)
    text, pages, converter, notes = docs_ingest.convert_xlsx(tmp_path / "plan.xlsx")
    assert pages == 4 and converter == "xlsx-xml"
    assert "<!-- sheet Cases -->\n\n## Cases\n\n|  | ID | Title | Due |  | Ok? |  |\n| --- |" in text
    assert "|  | 1 | Login \\| SSO | 2023-03-15 |  | TRUE |  |" in text
    assert "|  | 2.5 |  | 2023-03-15 12:00:00 |  | FALSE | 3 |" in text
    assert "| abc | #DIV/0! |  |  |  |  |  |" in text
    assert "<!-- sheet Big -->\n\n## Big\n\n_(hidden sheet)_" in text
    assert "_(truncated: showing 5 of 7 rows)_" in text and notes == ["sheet Big: truncated to 5 of 7 rows"]
    assert "<!-- sheet Chart -->\n\n## Chart\n\n_(empty sheet)_" in text
    assert docs_ingest.find_quote(text, "Login | SSO") == [{"kind": "sheet", "label": "Cases", "page": None}]
    assert docs_ingest.page_of(text, "Login | SSO") is None


def test_xlsx_1904_dates_without_styles(tmp_path):
    styles = '<cellXfs><xf numFmtId="15"/></cellXfs>'
    make_xlsx(tmp_path / "a.xlsx", [("S", ['<row r="1"><c r="A1" s="0"><v>0</v></c></row>'], "")], [], styles, date1904=True)
    assert "| 1904-01-01 |" in docs_ingest.convert_xlsx(tmp_path / "a.xlsx")[0]
    make_xlsx(tmp_path / "b.xlsx", [("S", ['<row r="1"><c r="A1" s="1"><v>1e20</v></c></row>'], "")], [])
    assert "| 1e+20 |" in docs_ingest.convert_xlsx(tmp_path / "b.xlsx")[0]
    make_zip(tmp_path / "c.xlsx", {"xl/workbook.xml": f"<workbook {S}><sheets/></workbook>",
                                   "xl/styles.xml": f"<styleSheet {S}/>"})
    assert docs_ingest.convert_xlsx(tmp_path / "c.xlsx")[:2] == ("", 0)
    assert docs_ingest._col("AB12") == 28 and docs_ingest._is_date_format('[h]:mm "days"') is False


# --- HTML, text, CSV, textutil ---

def test_html_to_markdown(tmp_path):
    html = """<html><head><title>T</title><style>p{}</style></head><body>
    <h1>API   docs</h1><p>Intro <b>text</b><br>next line</p><script>var x = 1;</script>
    <ul><li>One<li>Two<ol><li>Nested</li></ol></li></ul>
    <table><tr><th>Field</th><th>Type</th></tr><tr><td>id</td><td>int<br>64</td></tr>
    <tr><td><table><tr><td>inner</td></tr></table></td><td>x</td></tr></table>
    <pre>  code
  block</pre><div>Caf&eacute; &amp; more</div></body></html>"""
    (tmp_path / "api.html").write_text(html, encoding="utf-8")
    text, pages, converter, notes = docs_ingest.convert_html(tmp_path / "api.html")
    assert pages is None and converter == "html-parser" and notes == []
    assert text.startswith("# API docs\n\nIntro text\nnext line\n\n- One\n\n- Two\n\n  1. Nested")
    assert "var x" not in text and "p{}" not in text and "\nT\n" not in text
    assert "| Field | Type |\n| --- | --- |\n| id | int 64 |\n| inner | x |" in text
    assert "```\n  code\n  block\n```" in text and "Café & more" in text


def test_copy_csv_and_encodings(tmp_path, monkeypatch):
    (tmp_path / "notes.md").write_text("# Notes\n\nKeep it.\n\n", encoding="utf-8")
    assert docs_ingest.convert_copy(tmp_path / "notes.md") == ("# Notes\n\nKeep it.", None, "copy", [])
    (tmp_path / "api.yaml").write_text("openapi: 3.0.0\n", encoding="utf-8")
    assert docs_ingest.convert_copy(tmp_path / "api.yaml")[0] == "```yaml\nopenapi: 3.0.0\n```"
    (tmp_path / "doc.json").write_text('{"a": "```"}', encoding="utf-8")
    assert docs_ingest.convert_copy(tmp_path / "doc.json")[0].startswith("````json\n")
    (tmp_path / "legacy.txt").write_bytes("Zażółć".encode("cp1250"))
    assert docs_ingest.convert_copy(tmp_path / "legacy.txt")[3] == ["not UTF-8; decoded as cp1252, check diacritics"]
    (tmp_path / "latin.txt").write_bytes(b"\x81\x8d")
    assert "Latin-1" in docs_ingest.convert_copy(tmp_path / "latin.txt")[3][0]
    (tmp_path / "wide.txt").write_bytes("Ünïcode".encode("utf-16"))
    assert docs_ingest.convert_copy(tmp_path / "wide.txt")[0] == "Ünïcode"
    (tmp_path / "cases.csv").write_text("id;title\n1;Login\n2;Pay | card\n3;Logout\n", encoding="utf-8")
    assert docs_ingest.convert_csv(tmp_path / "cases.csv")[0] == \
        "| id | title |\n| --- | --- |\n| 1 | Login |\n| 2 | Pay \\| card |\n| 3 | Logout |"
    monkeypatch.setattr(docs_ingest, "ROW_CAP", 2)
    (tmp_path / "one.csv").write_text("a\nb\nc\n", encoding="utf-8")
    text, _, converter, notes = docs_ingest.convert_csv(tmp_path / "one.csv")
    assert text.endswith("_(truncated: showing 2 of 3 rows)_") and notes == ["truncated to 2 rows"] and converter == "csv"
    assert docs_ingest.md_table([["", " "]]) == ""


def test_textutil_converter(tmp_path, monkeypatch):
    doc = tmp_path / "old.doc"
    doc.write_bytes(b"x")
    monkeypatch.setattr(docs_ingest, "TEXTUTIL", str(tmp_path / "no-textutil"))
    with pytest.raises(docs_ingest.ConversionError, match="macOS only"):
        docs_ingest.convert_textutil(doc)
    monkeypatch.setattr(docs_ingest, "TEXTUTIL", "/bin/sh")
    monkeypatch.setattr(docs_ingest, "_run", lambda command: SimpleNamespace(returncode=0, stdout=b"Converted text\n", stderr=b""))
    assert docs_ingest.convert_textutil(doc) == ("Converted text", None, "textutil", [])
    monkeypatch.setattr(docs_ingest, "_run", lambda command: SimpleNamespace(returncode=1, stdout=b"", stderr=b"bad file\n"))
    with pytest.raises(docs_ingest.ConversionError, match="textutil failed: bad file"):
        docs_ingest.convert_textutil(doc)


@pytest.mark.skipif(not shutil.os.access(docs_ingest.TEXTUTIL, shutil.os.X_OK), reason="macOS textutil not available")
def test_real_textutil_rtf(tmp_path):
    (tmp_path / "memo.rtf").write_text(r"{\rtf1\ansi Hello from RTF\par}", encoding="ascii")
    report = docs_ingest.ingest([tmp_path / "memo.rtf"], tmp_path / "out")
    assert report["converted"] == [{"id": "memo", "source": "memo.rtf"}]
    assert "Hello from RTF" in (tmp_path / "out" / "memo.md").read_text(encoding="utf-8")


# --- ingest: discovery, index, refresh, missing, sanitize ---

def build_materials(root):
    (root / "specs" / "__MACOSX").mkdir(parents=True)
    (root / "specs" / "__MACOSX" / "junk.md").write_text("junk")
    (root / ".hidden").mkdir()
    (root / ".hidden" / "x.md").write_text("x")
    (root / "specs" / ".DS_Store").write_text("x")
    (root / "specs" / "~$lock.docx").write_text("x")
    (root / "specs" / "Notes.md").write_text("Release notes\n", encoding="utf-8")
    (root / "notes.MD").write_text("Other notes with the same stem\n", encoding="utf-8")
    (root / "Zażółć gęślą.txt").write_text("Polish file name\n", encoding="utf-8")
    (root / "screen.PNG").write_bytes(b"img")
    (root / "demo.mov").write_bytes(b"vid")
    (root / "archive.zip").write_bytes(b"zip")
    (root / "README").write_text("no extension")
    (root / "draft.pages").write_bytes(b"x")
    (root / "broken.docx").write_bytes(b"not a zip")
    make_zip(root / "empty.pptx", {"ppt/slides/slide1.xml": "<not-closed"})
    make_zip(root / "partless.docx", {"word/other.xml": "<x/>"})
    return root


def test_ingest_discovery_ids_skips_and_index(tmp_path, monkeypatch):
    root = build_materials(tmp_path / "materials")
    single = tmp_path / "Contract.md"
    single.write_text("Signed scope\n", encoding="utf-8")
    out = tmp_path / "docs" / "source"
    report = docs_ingest.ingest([root, single], out, hierarchy={"Contract.md": 1, "specs/*": 2, "*.md": 4})
    ids = {item["source"]: item["id"] for item in report["converted"]}
    assert ids["notes.MD"] == "notes" and ids["specs/Notes.md"].startswith("notes-") and len(ids["specs/Notes.md"]) == 12
    assert ids["Zażółć gęślą.txt"] == "zazolc-gesla" and ids["Contract.md"] == "contract"
    reasons = {item["source"]: item["reason"] for item in report["skipped"]}
    assert reasons["screen.PNG"] == reasons["demo.mov"] == docs_ingest.MEDIA_REASON
    assert reasons["archive.zip"] == "unsupported file type: .zip" and reasons["README"] == "unsupported file type: no extension"
    assert reasons["draft.pages"].startswith("Apple Pages")
    assert reasons["broken.docx"].startswith("could not convert: not a valid Office Open XML file")
    assert reasons["partless.docx"].startswith("could not convert: missing part in the file")
    assert reasons["empty.pptx"].startswith("could not convert:")
    assert not any("junk" in s or ".hidden" in s or "lock" in s or "DS_Store" in s for s in reasons)
    index = read_index(out)
    assert [e["id"] for e in index["sources"]] == sorted(e["id"] for e in index["sources"])
    ranks = {e["relative_path"]: e["rank"] for e in index["sources"]}
    assert ranks == {"Contract.md": 1, "specs/Notes.md": 2, "notes.MD": 4, "Zażółć gęślą.txt": None}
    assert (out / "contract.md").read_text(encoding="utf-8").splitlines()[0].endswith("| converter: copy | rank: 1 -->")
    assert (out / "zazolc-gesla.md").read_text(encoding="utf-8").splitlines()[0].endswith("| rank: none -->")
    assert (out / "index.json").stat().st_mode & 0o777 == 0o600
    # Idempotent second run: nothing converted, the index is byte-identical.
    before = (out / "index.json").read_text(encoding="utf-8")
    again = docs_ingest.ingest([root, single], out, hierarchy={"Contract.md": 1, "specs/*": 2, "*.md": 4})
    assert again["converted"] == [] and len(again["unchanged"]) == 4
    assert (out / "index.json").read_text(encoding="utf-8") == before


def test_refresh_changed_missing_rank_and_reappearing(tmp_path):
    root = tmp_path / "m"
    root.mkdir()
    (root / "a.md").write_text("Alpha v1\n", encoding="utf-8")
    (root / "b.md").write_text("Beta\n", encoding="utf-8")
    out = tmp_path / "out"
    docs_ingest.ingest([root], out)
    (root / "a.md").write_text("Alpha v2\n", encoding="utf-8")
    (root / "b.md").rename(tmp_path / "b.md")
    report = docs_ingest.ingest([root], out, hierarchy={"a.md": 3}, refresh=True)
    assert report["refresh"] is True
    assert report["converted"] == [{"id": "a", "source": "a.md"}] and report["missing"] == [{"id": "b", "source": "b.md"}]
    assert "Alpha v2" in (out / "a.md").read_text(encoding="utf-8")
    index = {e["id"]: e for e in read_index(out)["sources"]}
    assert index["b"]["missing"] is True and index["a"]["rank"] == 3 and (out / "b.md").exists()
    # The file comes back; a rank change on an unchanged source rewrites only the header and the index.
    (tmp_path / "b.md").rename(root / "b.md")
    report = docs_ingest.ingest([root], out, hierarchy={"b.md": 2})
    assert report["missing"] == [] and report["converted"] == []
    index = {e["id"]: e for e in read_index(out)["sources"]}
    assert "missing" not in index["b"] and index["b"]["rank"] == 2 and index["a"]["rank"] is None
    assert (out / "b.md").read_text(encoding="utf-8").splitlines()[0].endswith("| rank: 2 -->")
    # A deleted Markdown file is regenerated even though the source did not change.
    (out / "b.md").unlink()
    assert docs_ingest.ingest([root], out)["converted"] == [{"id": "b", "source": "b.md"}]


def test_same_relative_path_under_two_roots_and_sanitize(tmp_path, monkeypatch):
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "spec.md").write_text(f"Spec from {name} with secret-123\n", encoding="utf-8")
    out = tmp_path / "out"
    report = docs_ingest.ingest([tmp_path / "one", tmp_path / "two"], out, sanitize=lambda t: t.replace("secret-123", "[MASKED]"))
    assert [item["id"] for item in report["converted"]][0] == "spec" and len(report["converted"]) == 2
    texts = [p.read_text(encoding="utf-8") for p in sorted(out.glob("spec*.md"))]
    assert all("[MASKED]" in t and "secret-123" not in t for t in texts)
    assert docs_ingest.ingest([tmp_path / "one", tmp_path / "two"], out)["converted"] == []
    monkeypatch.setattr(docs_ingest, "_run", fake_pdftotext("A\fB\f"))
    monkeypatch.setattr(docs_ingest.shutil, "which", lambda name: "/fake/pdftotext")
    (tmp_path / "p.pdf").write_bytes(b"x")
    report = docs_ingest.ingest([tmp_path / "p.pdf"], out, sanitize=lambda t: t.replace("<!-- page 2 -->", ""))
    assert {"source": "p.pdf", "detail": "the sanitizer changed page markers; page citations may be wrong"} in report["limitations"]


def test_relative_out_dir_and_id_collisions(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "x.md").write_text("x", encoding="utf-8")
    docs_ingest.ingest([tmp_path / "x.md"], tmp_path / "docs" / "source")
    assert read_index(tmp_path / "docs" / "source")["sources"][0]["markdown"] == "docs/source/x.md"
    docs_ingest.ingest([Path("x.md")], Path("./rel/out"))
    assert read_index(tmp_path / "rel" / "out")["sources"][0]["markdown"] == "rel/out/x.md"
    first = docs_ingest._assign_id("a/x.md", {"x"})
    assert first.startswith("x-") and docs_ingest._assign_id("a/x.md", {"x", first}) != first
    assert docs_ingest.slugify("###.md") == "source"


def test_bad_inputs(tmp_path):
    with pytest.raises(HarnessError, match="input not found"):
        docs_ingest.ingest([tmp_path / "nope"], tmp_path / "out")
    with pytest.raises(HarnessError, match="must be an object"):
        docs_ingest.ingest([], tmp_path / "out", hierarchy=["a"])
    with pytest.raises(HarnessError, match="integer >= 1"):
        docs_ingest.ingest([], tmp_path / "out", hierarchy={"a": True})
    out = tmp_path / "out"
    out.mkdir()
    (out / "index.json").write_text('{"schema_version": 2, "sources": []}')
    with pytest.raises(HarnessError, match="unexpected index format"):
        docs_ingest.ingest([], out)
    (out / "index.json").write_text('{"schema_version": 1, "sources": [{"id": "a"}]}')
    with pytest.raises(HarnessError, match="needs id, relative_path and sha256"):
        docs_ingest.ingest([], out)
    assert docs_ingest.rank_for("a.md", {"b.md": 1}) is None


def test_find_quote_edge_cases():
    text = ("<!-- source: x -->\n\n# Title\n\n<!-- page 1 -->\n\nThe “quoted” word – dash\n\n<!-- page 2 -->\n\n"
            "## Spans pages\n\n- item one\n\n<!-- note -->\n\n<!-- page 3 -->\n\nfinal ﬁle")
    assert docs_ingest.page_of(text, 'The "quoted" word - dash') == 1
    assert docs_ingest.page_of(text, "dash Spans pages item one") == 1
    assert docs_ingest.page_of(text, "final file") == 3
    assert docs_ingest.page_of(text, "Title") is None
    assert docs_ingest.page_of(text, "absent") is None and docs_ingest.find_quote(text, "  ") == []
    assert docs_ingest.pages_of("<!-- page 1 -->\nok\n<!-- page 2 -->\nok", "ok") == [1, 2]


# --- CLI ---

def test_cli(tmp_path, capsys):
    (tmp_path / "a.md").write_text("Alpha", encoding="utf-8")
    hierarchy = tmp_path / "h.json"
    hierarchy.write_text('{"a.md": 1}', encoding="utf-8")
    assert docs_ingest.main(["--input", str(tmp_path / "a.md"), "--out", str(tmp_path / "out"),
                             "--hierarchy", str(hierarchy), "--refresh"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["converted"] == [{"id": "a", "source": "a.md"}] and report["refresh"] is True
    assert docs_ingest.main(["--input", str(tmp_path / "a.md"), "--out", str(tmp_path / "out"),
                             "--hierarchy", str(tmp_path / "missing.json")]) == 2
    assert "Error: hierarchy file not found" in capsys.readouterr().err


def test_cli_as_script(tmp_path):
    (tmp_path / "a.txt").write_text("Alpha", encoding="utf-8")
    proc = subprocess.run([sys.executable, str(REPO / "scripts" / "docs_ingest.py"), "--input",
                           str(tmp_path / "nope"), "--out", str(tmp_path / "out")], capture_output=True, text=True)
    assert proc.returncode == 2 and "Error: input not found" in proc.stderr
