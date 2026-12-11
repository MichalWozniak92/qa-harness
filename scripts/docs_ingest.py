"""Client materials to Markdown with page markers (discovery step 4).

Specs, PRDs, notes, contracts, prior test artifacts and API docs are converted to Markdown in
`docs/source/`, one file per source, plus `docs/source/index.json` (source, date, place in the source
hierarchy). Page, slide and sheet markers are HTML comments on their own line (`<!-- page N -->`,
`<!-- slide N -->`, `<!-- sheet NAME -->`), so a citation can point at a file and a page and the
citation validator can check both with `page_of()`.

Converters: PDF through poppler `pdftotext -layout` (plan B when it is missing: install poppler, or a
Swift PDFKit extractor), DOCX, PPTX and XLSX from their XML parts, HTML through html.parser, Markdown,
text, JSON and YAML copied, CSV as a table, RTF/DOC/ODT through macOS `textutil`. Images, video and
audio are listed as skipped. The index never stores absolute paths.

Usage: python3 scripts/docs_ingest.py --input PATH [--input PATH ...] --out docs/source
       [--hierarchy hierarchy.json] [--refresh]
"""
from __future__ import annotations

import argparse
import csv
import fnmatch
import hashlib
import io
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import unicodedata
import zipfile
from bisect import bisect_right
from datetime import datetime, time, timedelta
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.common import HarnessError, iso, read_json, write_json_atomic, write_text_atomic  # noqa: E402

SCHEMA_VERSION = 1
ROW_CAP = 500
MAX_PART_BYTES = 200 * 1024 * 1024
TEXTUTIL = "/usr/bin/textutil"
PDFTOTEXT_FALLBACKS = ("/opt/homebrew/bin/pdftotext", "/usr/local/bin/pdftotext")
NO_TEXT = "_(no extractable text on this page; scanned image?)_"
MEDIA_REASON = "media: not converted (frames/transcript need a separate tool)"
MEDIA = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".heif", ".bmp", ".tif", ".tiff", ".svg", ".ico",
    ".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm", ".wmv",
    ".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".opus",
})
SKIP_REASONS = {".pages": "Apple Pages: not converted (textutil cannot read it); export it to PDF or DOCX first"}
FENCED = {".json": "json", ".yaml": "yaml", ".yml": "yaml"}
LOCAL_FILE = re.compile(r"\.local\.[A-Za-z0-9]+$|^\.env")  # the .gitignore convention for secrets and local data
KINDS = {
    ".pdf": "pdf", ".docx": "docx", ".pptx": "pptx", ".xlsx": "xlsx", ".xlsm": "xlsx", ".html": "html",
    ".htm": "html", ".md": "markdown", ".markdown": "markdown", ".txt": "text", ".csv": "csv",
    ".json": "json", ".yaml": "yaml", ".yml": "yaml", ".rtf": "rtf", ".doc": "doc", ".odt": "odt",
}
MARKER = re.compile(r"^<!--\s*(page|slide|sheet)\s+(.*?)\s*-->$")
COMMENT = re.compile(r"<!--.*?-->", re.S)
TRANSLIT = str.maketrans({"ł": "l", "Ł": "L", "ø": "o", "Ø": "O", "đ": "d", "Đ": "D", "ß": "ss", "æ": "ae",
                          "Æ": "AE", "œ": "oe", "Œ": "OE", "þ": "th", "ð": "d"})
TYPOGRAPHY = str.maketrans({"‘": "'", "’": "'", "‚": "'", "“": '"', "”": '"',
                            "„": '"', "–": "-", "—": "-", "­": ""})


class ConversionError(Exception):
    """One source could not be converted; it is reported as skipped and the ingest goes on."""


# --- shared helpers ---

def _run(command: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, timeout=600)


def _first_line(data: bytes, path: Path) -> str:
    text = data.decode("utf-8", errors="replace").replace(str(path), path.name).strip()
    return text.splitlines()[0] if text else "no error output"


def _decode(data: bytes) -> tuple[str, str | None]:
    """Decode text bytes; the second value is a limitation note when the file was not UTF-8."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16"), None
    try:
        return data.decode("utf-8-sig"), None
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("cp1252"), "not UTF-8; decoded as cp1252, check diacritics"
    except UnicodeDecodeError:
        return data.decode("latin-1"), "not UTF-8; decoded as Latin-1, check diacritics"


def _cell(value) -> str:
    return " ".join(str(value).split()).replace("|", "\\|")


def md_table(rows: list[list]) -> str:
    """A Markdown table; the first non-empty row is the header."""
    rows = [row for row in rows if any(str(cell).strip() for cell in row)]
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    lines = []
    for number, row in enumerate(rows):
        cells = [_cell(cell) for cell in row] + [""] * (width - len(row))
        lines.append("| " + " | ".join(cells) + " |")
        if number == 0:
            lines.append("|" + "|".join([" --- "] * width) + "|")
    return "\n".join(lines)


def _cap(rows: list[list]) -> tuple[list[list], str | None]:
    if len(rows) <= ROW_CAP:
        return rows, None
    return rows[:ROW_CAP], f"_(truncated: showing {ROW_CAP} of {len(rows)} rows)_"


def _xml(zf: zipfile.ZipFile, name: str) -> ET.Element:
    """Parse one part of an Office file with namespace prefixes stripped from element tags."""
    info = zf.getinfo(name)
    if info.file_size > MAX_PART_BYTES:
        raise ConversionError(f"{name} is too large ({info.file_size} bytes)")
    root = ET.fromstring(zf.read(name))
    for element in root.iter():
        if "}" in element.tag:
            element.tag = element.tag.split("}", 1)[1]
    return root


def _attr(element: ET.Element | None, name: str) -> str | None:
    if element is None:
        return None
    for key, value in element.attrib.items():
        if key == name or key.endswith("}" + name):
            return value
    return None


def _rel_id(element: ET.Element) -> str | None:
    """The namespaced relationship id (r:id), not a plain `id` attribute."""
    for key, value in element.attrib.items():
        if key.startswith("{") and key.endswith("}id"):
            return value
    return None


def _rels(zf: zipfile.ZipFile, part: str) -> dict[str, tuple[str, str]]:
    folder, name = posixpath.split(part)
    try:
        root = _xml(zf, posixpath.join(folder, "_rels", name + ".rels"))
    except KeyError:
        return {}
    result = {}
    for rel in root.iter("Relationship"):
        if rel.get("TargetMode") == "External":
            continue
        target = rel.get("Target", "")
        resolved = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(folder, target))
        result[rel.get("Id")] = (rel.get("Type", ""), resolved)
    return result


def _walk(element: ET.Element, skip: frozenset[str]):
    yield element
    for child in element:
        if child.tag not in skip:
            yield from _walk(child, skip)


# --- PDF ---

def _pdftotext() -> str:
    found = shutil.which("pdftotext")
    if found:
        return found
    for candidate in PDFTOTEXT_FALLBACKS:
        if os.access(candidate, os.X_OK):
            return candidate
    raise HarnessError("pdftotext not found: install poppler (`brew install poppler`) or use plan B, a Swift "
                       "PDFKit text extractor. PDFs are never skipped silently")


def convert_pdf(path: Path):
    proc = _run([_pdftotext(), "-layout", "-enc", "UTF-8", str(path), "-"])
    if proc.returncode != 0:
        raise ConversionError(f"pdftotext failed: {_first_line(proc.stderr, path)}")
    pages = proc.stdout.decode("utf-8", errors="replace").split("\f")
    if len(pages) > 1 and not pages[-1].strip():
        pages.pop()
    lines, empty = [], []
    for number, page in enumerate(pages, 1):
        body = "\n".join(line.rstrip() for line in page.splitlines()).strip("\n")
        if not body.strip():
            empty.append(number)
        lines += [f"<!-- page {number} -->", "", body if body.strip() else NO_TEXT, ""]
    notes = []
    if empty:
        notes.append(f"no extractable text on page(s) {', '.join(map(str, empty))} of {len(pages)} "
                     "(scanned image? needs OCR)")
    return "\n".join(lines), len(pages), "pdftotext", notes


# --- DOCX ---

DOCX_SKIP = frozenset({"Fallback", "pPr", "rPr", "tblPr", "tcPr", "trPr", "sectPr", "tblGrid"})
HEADING = re.compile(r"(?i)^heading\s*([1-6])$")


class _PageWriter:
    """Collects Markdown blocks; a page break becomes a marker before the next non-empty block."""

    def __init__(self):
        self.lines = ["<!-- page 1 -->", ""]
        self.page = 1
        self.pending = False
        self.breaks = 0

    def page_break(self) -> None:
        self.pending = True
        self.breaks += 1

    def block(self, text: str) -> None:
        if not text.strip():
            return
        if self.pending:
            self.page += 1
            self.lines += [f"<!-- page {self.page} -->", ""]
            self.pending = False
        self.lines += [text, ""]


def _docx_styles(zf: zipfile.ZipFile) -> dict[str, str]:
    try:
        root = _xml(zf, "word/styles.xml")
    except KeyError:
        return {}
    names = {}
    for style in root.iter("style"):
        style_id = _attr(style, "styleId")
        if style_id:
            names[style_id] = _attr(style.find("name"), "val") or style_id
    return names


def _docx_prefix(ppr: ET.Element | None, styles: dict[str, str]) -> str:
    if ppr is None:
        return ""
    style_id = _attr(ppr.find("pStyle"), "val") or ""
    name = styles.get(style_id, style_id)
    for candidate in (name, style_id):
        match = HEADING.match(candidate.strip())
        if match:
            return "#" * int(match.group(1)) + " "
    if name.strip().lower() == "title":
        return "# "
    outline = _attr(ppr.find("outlineLvl"), "val")
    if outline and outline.isdigit() and int(outline) < 6:
        return "#" * (int(outline) + 1) + " "
    numbering = ppr.find("numPr")
    if numbering is not None or "list" in name.lower():
        level = _attr(numbering.find("ilvl") if numbering is not None else None, "val")
        return "  " * (int(level) if level and level.isdigit() else 0) + "- "
    return ""


def _docx_parts(element: ET.Element) -> list[str | None]:
    """Text pieces of a paragraph or table cell in document order; None marks a page break."""
    parts: list[str | None] = []
    for node in _walk(element, DOCX_SKIP):
        tag = node.tag
        if tag == "t":
            parts.append(node.text or "")
        elif tag == "tab":
            parts.append("\t")
        elif tag == "br":
            parts.append(None if _attr(node, "type") == "page" else "\n")
        elif tag == "cr":
            parts.append("\n")
        elif tag == "lastRenderedPageBreak":
            parts.append(None)
        elif tag == "noBreakHyphen":
            parts.append("-")
        elif tag == "p" and node is not element:
            parts.append("\n")
    return parts


def _docx_paragraph(paragraph: ET.Element, styles: dict[str, str], writer: _PageWriter) -> None:
    ppr = paragraph.find("pPr")
    prefix = _docx_prefix(ppr, styles)
    before = ppr.find("pageBreakBefore") if ppr is not None else None
    if before is not None and _attr(before, "val") not in ("0", "false", "off"):
        writer.page_break()
    segments: list[list[str]] = [[]]
    for part in _docx_parts(paragraph):
        if part is None:
            segments.append([])
        else:
            segments[-1].append(part)
    for number, pieces in enumerate(segments):
        if number:
            writer.page_break()
        text = "".join(pieces)
        text = (" ".join(text.split()) if prefix else text).strip()
        if text:
            writer.block(prefix + text)
            prefix = ""


def _docx_table(table: ET.Element, writer: _PageWriter) -> None:
    rows: list[list[str]] = []
    for row in table.findall("tr"):
        cells, broke = [], False
        for cell in row.findall("tc"):
            parts = _docx_parts(cell)
            broke = broke or None in parts
            cells.append(" ".join("".join(p for p in parts if p).split()))
        if broke:
            writer.block(md_table(rows))
            writer.page_break()
            rows = []
        rows.append(cells)
    writer.block(md_table(rows))


def _docx_blocks(container: ET.Element, styles: dict[str, str], writer: _PageWriter) -> None:
    for child in container:
        if child.tag == "p":
            _docx_paragraph(child, styles, writer)
        elif child.tag == "tbl":
            _docx_table(child, writer)
        elif child.tag in ("sdt", "sdtContent", "customXml", "ins", "smartTag"):
            _docx_blocks(child, styles, writer)


def convert_docx(path: Path):
    with zipfile.ZipFile(path) as zf:
        styles = _docx_styles(zf)
        root = _xml(zf, "word/document.xml")
    writer = _PageWriter()
    body = root.find("body")
    if body is not None:
        _docx_blocks(body, styles, writer)
    notes = []
    if writer.breaks == 0 and sum(len(line) for line in writer.lines) > 3000:
        notes.append("no page breaks recorded in the file; all text is attributed to page 1")
    return "\n".join(writer.lines), writer.page, "docx-xml", notes


# --- PPTX ---

PPTX_SKIP_PLACEHOLDERS = frozenset({"sldNum", "sldImg", "dt", "hdr", "ftr"})


def _pptx_paragraphs(root: ET.Element) -> list[str]:
    found: list[str] = []

    def visit(node: ET.Element) -> None:
        if node.tag == "sp" and _attr(node.find("nvSpPr/nvPr/ph"), "type") in PPTX_SKIP_PLACEHOLDERS:
            return
        if node.tag == "p":
            text = " ".join("".join((n.text or "") if n.tag == "t" else " " for n in node.iter()
                                    if n.tag in ("t", "br")).split())
            if text:
                found.append(text)
            return
        for child in node:
            visit(child)

    visit(root)
    return found


def _pptx_order(zf: zipfile.ZipFile) -> list[str]:
    names = set(zf.namelist())
    order = []
    if "ppt/presentation.xml" in names:
        rels = _rels(zf, "ppt/presentation.xml")
        for slide in _xml(zf, "ppt/presentation.xml").iter("sldId"):
            target = rels.get(_rel_id(slide), ("", ""))[1]
            if target in names:
                order.append(target)
    if not order:
        numbered = [n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
        order = sorted(numbered, key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
    return order


def convert_pptx(path: Path):
    lines: list[str] = []
    with zipfile.ZipFile(path) as zf:
        slides = _pptx_order(zf)
        names = set(zf.namelist())
        for number, part in enumerate(slides, 1):
            root = _xml(zf, part)
            lines += [f"<!-- slide {number} -->", ""]
            if root.get("show") == "0":
                lines += ["_(hidden slide)_", ""]
            for text in _pptx_paragraphs(root):
                lines += [text, ""]
            notes = [target for kind, target in _rels(zf, part).values() if kind.endswith("/notesSlide") and target in names]
            paragraphs = _pptx_paragraphs(_xml(zf, notes[0])) if notes else []
            if paragraphs:
                lines += ["**Notes:**", ""]
                for text in paragraphs:
                    lines += [text, ""]
    return "\n".join(lines), len(slides), "pptx-xml", []


# --- XLSX ---

BUILTIN_DATE_FORMATS = frozenset(set(range(14, 23)) | {45, 46, 47})


def _col(ref: str) -> int:
    number = 0
    for char in ref:
        if not char.isalpha():
            break
        number = number * 26 + ord(char.upper()) - 64
    return number


def _rich_text(node: ET.Element) -> str:
    parts = []
    for child in node:
        if child.tag == "t":
            parts.append(child.text or "")
        elif child.tag == "r":
            parts.extend(t.text or "" for t in child.findall("t"))
    return "".join(parts)


def _is_date_format(code: str) -> bool:
    return bool(re.search(r"[dy]", re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", code), re.I))


def _xlsx_date_styles(zf: zipfile.ZipFile, part: str | None) -> set[int]:
    if not part or part not in zf.namelist():
        return set()
    root = _xml(zf, part)
    custom = {int(fmt.get("numFmtId", "0")): fmt.get("formatCode", "") for fmt in root.iter("numFmt")}
    xfs = root.find("cellXfs")
    dates = set()
    for index, xf in enumerate(xfs.findall("xf") if xfs is not None else []):
        format_id = int(xf.get("numFmtId") or 0)
        if format_id in BUILTIN_DATE_FORMATS or (format_id in custom and _is_date_format(custom[format_id])):
            dates.add(index)
    return dates


def _excel_date(serial: float, date1904: bool) -> str:
    base = datetime(1904, 1, 1) if date1904 else datetime(1899, 12, 30)
    moment = base + timedelta(seconds=round(serial * 86400))
    return moment.date().isoformat() if moment.time() == time(0) else moment.isoformat(sep=" ")


def _number(value: float) -> str:
    return str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(value)


def _xlsx_value(cell: ET.Element, shared: list[str], dates: set[int], date1904: bool) -> str:
    kind = cell.get("t", "n")
    if kind == "inlineStr":
        node = cell.find("is")
        return _rich_text(node) if node is not None else ""
    raw = cell.findtext("v") or ""
    if raw == "":
        return ""
    if kind == "s":
        index = int(raw)
        return shared[index] if 0 <= index < len(shared) else ""
    if kind == "b":
        return "TRUE" if raw.strip() in ("1", "true") else "FALSE"
    if kind in ("str", "e", "d"):
        return raw
    try:
        number = float(raw)
    except ValueError:
        return raw
    if int(cell.get("s") or 0) in dates:
        return _excel_date(number, date1904)
    return _number(number)


def _xlsx_rows(root: ET.Element, shared: list[str], dates: set[int], date1904: bool) -> list[list[str]]:
    grid: dict[int, dict[int, str]] = {}
    row_number = 0
    for row in root.iter("row"):
        row_number = int(row.get("r") or row_number + 1)
        column = 0
        for cell in row.findall("c"):
            column = _col(cell.get("r")) if cell.get("r") else column + 1
            value = _xlsx_value(cell, shared, dates, date1904)
            if value.strip():
                grid.setdefault(row_number, {})[column] = value
    if not grid:
        return []
    first = min(min(cols) for cols in grid.values())
    last = max(max(cols) for cols in grid.values())
    return [[grid[r].get(c, "") for c in range(first, last + 1)] for r in sorted(grid)]


def convert_xlsx(path: Path):
    lines: list[str] = []
    notes: list[str] = []
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        workbook = _xml(zf, "xl/workbook.xml")
        rels = _rels(zf, "xl/workbook.xml")
        by_type = {kind.rsplit("/", 1)[-1]: target for kind, target in rels.values()}
        shared = []
        if by_type.get("sharedStrings") in names:
            shared = [_rich_text(si) for si in _xml(zf, by_type["sharedStrings"]).iter("si")]
        dates = _xlsx_date_styles(zf, by_type.get("styles"))
        date1904 = _attr(workbook.find("workbookPr"), "date1904") in ("1", "true")
        sheets = list(workbook.iter("sheet"))
        for sheet in sheets:
            name = sheet.get("name", "?")
            part = rels.get(_rel_id(sheet), ("", ""))[1]
            rows = _xlsx_rows(_xml(zf, part), shared, dates, date1904) if part in names else []
            shown, truncated = _cap(rows)
            lines += [f"<!-- sheet {name} -->", "", f"## {name}", ""]
            if sheet.get("state") in ("hidden", "veryHidden"):
                lines += ["_(hidden sheet)_", ""]
            lines += [md_table(shown) or "_(empty sheet)_", ""]
            if truncated:
                lines += [truncated, ""]
                notes.append(f"sheet {name}: truncated to {ROW_CAP} of {len(rows)} rows")
    return "\n".join(lines), len(sheets), "xlsx-xml", notes


# --- HTML ---

class _HtmlToMarkdown(HTMLParser):
    SKIP = frozenset({"script", "style", "head", "noscript", "template", "svg", "iframe"})
    BLOCK = frozenset({"p", "div", "section", "article", "header", "footer", "main", "aside", "nav", "blockquote",
                       "form", "fieldset", "figure", "figcaption", "address", "dl", "dt", "dd", "hr", "body"})

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks: list[str] = []
        self.buffer: list[str] = []
        self.prefix = ""
        self.skipping = 0
        self.lists: list[str] = []
        self.table: list[list[str]] | None = None
        self.table_depth = 0
        self.row: list[str] | None = None
        self.cell: list[str] | None = None
        self.pre = 0

    def flush(self) -> None:
        text = "".join(self.buffer)
        if not self.pre:
            text = "\n".join(" ".join(line.split()) for line in text.split("\n"))
        if text.strip():
            if self.pre:
                self.blocks.append("```\n" + text.strip("\n") + "\n```")
            else:
                self.blocks.append(self.prefix + text.strip())
        self.buffer, self.prefix = [], ""

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skipping += 1
        if self.skipping:
            return
        if self.table_depth and tag != "table":
            if tag == "tr" and self.table_depth == 1:
                self.row = []
            elif tag in ("td", "th") and self.table_depth == 1 and self.row is not None:
                self.cell = []
            elif tag == "br" and self.cell is not None:
                self.cell.append(" ")
            return
        if tag == "table":
            if not self.table_depth:
                self.flush()
                self.table = []
            self.table_depth += 1
        elif re.fullmatch(r"h[1-6]", tag):
            self.flush()
            self.prefix = "#" * int(tag[1]) + " "
        elif tag in ("ul", "ol"):
            self.flush()
            self.lists.append(tag)
        elif tag == "li":
            self.flush()
            marker = "1. " if self.lists and self.lists[-1] == "ol" else "- "
            self.prefix = "  " * max(len(self.lists) - 1, 0) + marker
        elif tag == "br":
            self.buffer.append("\n")
        elif tag == "pre":
            self.flush()
            self.pre += 1
        elif tag in self.BLOCK:
            self.flush()

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skipping = max(self.skipping - 1, 0)
            return
        if self.skipping:
            return
        if self.table_depth:
            if tag == "table":
                self.table_depth -= 1
                if not self.table_depth:
                    self.blocks.append(md_table(self.table or []))
                    self.table = None
            elif tag in ("td", "th") and self.table_depth == 1 and self.cell is not None and self.row is not None:
                self.row.append("".join(self.cell))
                self.cell = None
            elif tag == "tr" and self.table_depth == 1 and self.row is not None and self.table is not None:
                self.table.append(self.row)
                self.row = None
            return
        if tag in ("ul", "ol"):
            self.flush()
            if self.lists:
                self.lists.pop()
        elif tag == "pre":
            self.flush()
            self.pre = max(self.pre - 1, 0)
        elif tag == "li" or re.fullmatch(r"h[1-6]", tag) or tag in self.BLOCK:
            self.flush()

    def handle_data(self, data):
        if self.skipping:
            return
        if self.table_depth:
            if self.cell is not None:
                self.cell.append(data)
            return
        self.buffer.append(data)

    def markdown(self) -> str:
        self.flush()
        return "\n\n".join(block for block in self.blocks if block.strip())


def convert_html(path: Path):
    text, note = _decode(path.read_bytes())
    parser = _HtmlToMarkdown()
    parser.feed(text)
    parser.close()
    return parser.markdown(), None, "html-parser", [note] if note else []


# --- plain formats ---

def convert_copy(path: Path):
    text, note = _decode(path.read_bytes())
    language = FENCED.get(path.suffix.lower())
    if language:
        fence = "````" if "```" in text else "```"
        text = f"{fence}{language}\n{text.rstrip()}\n{fence}"
    return text.rstrip(), None, "copy", [note] if note else []


def convert_csv(path: Path):
    text, note = _decode(path.read_bytes())
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows, truncated = _cap([row for row in csv.reader(io.StringIO(text), dialect)])
    notes = [note] if note else []
    body = md_table(rows)
    if truncated:
        body += "\n\n" + truncated
        notes.append(f"truncated to {ROW_CAP} rows")
    return body, None, "csv", notes


def convert_textutil(path: Path):
    if not os.access(TEXTUTIL, os.X_OK):
        raise ConversionError("textutil not available (macOS only); export the file to DOCX or PDF first")
    proc = _run([TEXTUTIL, "-convert", "txt", "-stdout", str(path)])
    if proc.returncode != 0:
        raise ConversionError(f"textutil failed: {_first_line(proc.stderr, path)}")
    return proc.stdout.decode("utf-8", errors="replace").rstrip(), None, "textutil", []


CONVERTERS = {
    ".pdf": convert_pdf, ".docx": convert_docx, ".pptx": convert_pptx, ".xlsx": convert_xlsx, ".xlsm": convert_xlsx,
    ".html": convert_html, ".htm": convert_html, ".md": convert_copy, ".markdown": convert_copy, ".txt": convert_copy,
    ".json": convert_copy, ".yaml": convert_copy, ".yml": convert_copy, ".csv": convert_csv,
    ".rtf": convert_textutil, ".doc": convert_textutil, ".odt": convert_textutil,
}


# --- citations ---

def _normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).translate(TYPOGRAPHY)
    text = re.sub(r"(?m)^[ \t]*(?:#{1,6}|[-*+])[ \t]+", "", text)
    text = text.replace("\\|", " ").replace("|", " ").replace("**", "")
    return " ".join(text.split())


def citation_text(text: str) -> str:
    """The form both sides of a citation check compare: the merge, `validate citations` and the requirements eval
    (0.5.8: the eval compared whitespace only and refused quotes the merge accepts, such as an AC without `**`)."""
    return _normalise(text)


def find_quote(markdown_text: str, quote: str) -> list[dict]:
    """Every occurrence of a whitespace-normalised quote with the page, slide or sheet it starts on."""
    needle = _normalise(quote)
    if not needle:
        return []
    segments, kind, label, last = [], None, None, 0
    for match in COMMENT.finditer(markdown_text):
        segments.append((kind, label, markdown_text[last:match.start()]))
        marker = MARKER.match(match.group(0))
        if marker:
            kind, label = marker.group(1), marker.group(2)
        last = match.end()
    segments.append((kind, label, markdown_text[last:]))
    haystack, starts = "", []
    for kind, label, raw in segments:
        normalised = _normalise(raw)
        if normalised:
            haystack += " " if haystack else ""
            starts.append((len(haystack), kind, label))
            haystack += normalised
    offsets = [start[0] for start in starts]
    hits, index = [], haystack.find(needle)
    while index != -1:
        _, kind, label = starts[bisect_right(offsets, index) - 1]
        page = int(label) if kind in ("page", "slide") and label.isdigit() else None
        hits.append({"kind": kind, "label": label, "page": page})
        index = haystack.find(needle, index + 1)
    return hits


def pages_of(markdown_text: str, quote: str) -> list[int]:
    return sorted({hit["page"] for hit in find_quote(markdown_text, quote) if hit["page"] is not None})


def page_of(markdown_text: str, quote: str) -> int | None:
    """The page (or slide) number where the quote first occurs; None when absent or not paged."""
    hits = find_quote(markdown_text, quote)
    return hits[0]["page"] if hits else None


# --- ingest ---

def slugify(file_name: str) -> str:
    stem = PurePosixPath(file_name).stem or file_name
    ascii_text = unicodedata.normalize("NFKD", stem.translate(TRANSLIT)).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")[:80].strip("-")
    return slug or "source"


def _assign_id(relative_path: str, taken: set[str]) -> str:
    base = slugify(PurePosixPath(relative_path).name)
    salt = 0
    candidate = base
    while candidate in taken:
        seed = relative_path if salt == 0 else f"{relative_path}#{salt}"
        candidate = f"{base}-{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:6]}"
        salt += 1
    return candidate


def _check_hierarchy(hierarchy) -> dict[str, int]:
    if hierarchy is None:
        return {}
    if not isinstance(hierarchy, dict):
        raise HarnessError("hierarchy must be an object mapping a file name or glob to a rank")
    for pattern, rank in hierarchy.items():
        if isinstance(rank, bool) or not isinstance(rank, int) or rank < 1:
            raise HarnessError(f"hierarchy rank for {pattern!r} must be an integer >= 1 (1 = most authoritative)")
    return hierarchy


def rank_for(relative_path: str, hierarchy: dict[str, int] | None) -> int | None:
    """Exact file name or relative path wins; otherwise the lowest rank among matching globs."""
    if not hierarchy:
        return None
    path = relative_path.lower()
    name = PurePosixPath(path).name
    exact = {pattern.lower(): rank for pattern, rank in hierarchy.items()}
    for key in (path, name):
        if key in exact:
            return exact[key]
    ranks = [rank for pattern, rank in hierarchy.items()
             if fnmatch.fnmatchcase(path, pattern.lower()) or fnmatch.fnmatchcase(name, pattern.lower())]
    return min(ranks) if ranks else None


def _hidden(name: str) -> bool:
    return name.startswith((".", "~$")) or name == "__MACOSX"


def _discover(inputs: list[Path]) -> list[tuple[Path, str]]:
    found = []
    for item in map(Path, inputs):
        if not item.exists():
            raise HarnessError(f"input not found: {item}")
        if item.is_file():
            found.append((item, item.name))
            continue
        for folder, dirnames, filenames in os.walk(item):
            dirnames[:] = sorted(d for d in dirnames if not _hidden(d))
            for name in sorted(filenames):
                if not _hidden(name):
                    full = Path(folder) / name
                    found.append((full, full.relative_to(item).as_posix()))
    return found


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_index(path: Path) -> dict:
    if not path.is_file():
        return {"schema_version": SCHEMA_VERSION, "sources": []}
    data = read_json(path)
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION or not isinstance(data.get("sources"), list):
        raise HarnessError(f"{path.name}: unexpected index format (schema_version {SCHEMA_VERSION} with a sources list)")
    for entry in data["sources"]:
        if not isinstance(entry, dict) or not {"id", "relative_path", "sha256"} <= set(entry):
            raise HarnessError(f"{path.name}: every source needs id, relative_path and sha256")
    return data


def _link_prefix(out_dir: Path) -> str:
    if not out_dir.is_absolute():
        return out_dir.as_posix().removeprefix("./")
    try:
        return out_dir.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return "/".join(out_dir.parts[-2:])


def _header(file_name: str, digest: str, stamp: str, converter: str, rank: int | None) -> str:
    safe = file_name.replace("--", "- -").replace("|", "/")
    return (f"<!-- source: {safe} | sha256: {digest} | ingested: {stamp} | converter: {converter} | "
            f"rank: {rank if rank is not None else 'none'} -->")


def _markers(text: str) -> int:
    return sum(1 for line in text.splitlines() if MARKER.match(line.strip()))


def ingest(inputs: list[Path], out_dir: Path, hierarchy: dict[str, int] | None = None, refresh: bool = False,
           sanitize=None) -> dict:
    """Convert new and changed sources, keep unchanged ones, flag vanished ones as missing.

    Change detection is by the source's sha256 in both modes, so a repeated run is idempotent; `refresh`
    names the re-scan explicitly and is echoed in the report. Pass every material root in one call:
    sources not found among the inputs are flagged `missing` (the tester decides about deletion).
    """
    out_dir = Path(out_dir)
    hierarchy = _check_hierarchy(hierarchy)
    index_path = out_dir / "index.json"
    entries = {entry["id"]: entry for entry in _load_index(index_path)["sources"]}
    by_path: dict[str, list[str]] = {}
    for source_id in sorted(entries):
        by_path.setdefault(entries[source_id]["relative_path"], []).append(source_id)
    report: dict = {"refresh": bool(refresh), "converted": [], "unchanged": [], "missing": [], "skipped": [], "limitations": []}
    claimed: set[str] = set()
    plan = []
    for path, rel in _discover(inputs):
        ext = path.suffix.lower()
        if LOCAL_FILE.search(path.name):  # e.g. config/test-accounts.local.json with passwords (0.7.6, rule 9)
            report["skipped"].append({"source": rel, "reason": "a *.local.* file holds secrets or local data and is never ingested"})
        elif ext in MEDIA:
            report["skipped"].append({"source": rel, "reason": MEDIA_REASON})
        elif ext in SKIP_REASONS:
            report["skipped"].append({"source": rel, "reason": SKIP_REASONS[ext]})
        elif ext not in CONVERTERS:
            report["skipped"].append({"source": rel, "reason": f"unsupported file type: {ext or 'no extension'}"})
        else:
            source_id = next((i for i in by_path.get(rel, []) if i not in claimed), None) \
                or _assign_id(rel, set(entries) | claimed)
            claimed.add(source_id)
            digest = _file_sha256(path)
            entry = entries.get(source_id)
            unchanged = bool(entry) and entry["sha256"] == digest and (out_dir / f"{source_id}.md").is_file()
            plan.append((path, rel, ext, digest, source_id, rank_for(rel, hierarchy), unchanged))
    if any(ext == ".pdf" and not unchanged for _, _, ext, _, _, _, unchanged in plan):
        _pdftotext()
    out_dir.mkdir(parents=True, exist_ok=True)
    prefix = _link_prefix(out_dir)
    for path, rel, ext, digest, source_id, rank, unchanged in plan:
        markdown_path = out_dir / f"{source_id}.md"
        if unchanged:
            entry = entries[source_id]
            if entry.get("rank") != rank:
                text = markdown_path.read_text(encoding="utf-8")
                text = re.sub(r"\| rank: \S+ -->", f"| rank: {rank if rank is not None else 'none'} -->", text, count=1)
                write_text_atomic(markdown_path, text)
                entry["rank"] = rank
            report["unchanged"].append({"id": source_id, "source": rel})
            continue
        try:
            text, pages, converter, notes = CONVERTERS[ext](path)
        except HarnessError:
            raise
        except (ConversionError, zipfile.BadZipFile, KeyError, ET.ParseError, ValueError, OSError,
                subprocess.TimeoutExpired) as exc:
            reason = str(exc).replace(str(path), path.name) or type(exc).__name__
            if isinstance(exc, zipfile.BadZipFile):
                reason = "not a valid Office Open XML file (password-protected or legacy format?)"
            elif isinstance(exc, KeyError):
                reason = f"missing part in the file: {exc}"
            report["skipped"].append({"source": rel, "reason": f"could not convert: {reason}"})
            continue
        body = sanitize(text) if sanitize else text
        if sanitize and _markers(body) != _markers(text):
            notes = notes + ["the sanitizer changed page markers; page citations may be wrong"]
        stamp = iso()
        write_text_atomic(markdown_path, f"{_header(path.name, digest, stamp, converter, rank)}\n\n# {path.name}\n\n"
                                         f"{body.strip()}\n")
        entries[source_id] = {
            "id": source_id, "file": path.name, "relative_path": rel, "sha256": digest, "kind": KINDS[ext],
            "converter": converter, "pages": pages, "rank": rank, "ingested_at": stamp,
            "markdown": f"{prefix}/{source_id}.md",
        }
        report["converted"].append({"id": source_id, "source": rel})
        report["limitations"] += [{"source": rel, "detail": note} for note in notes]
    for source_id, entry in entries.items():
        if source_id in claimed:
            entry.pop("missing", None)
        else:
            entry["missing"] = True
            report["missing"].append({"id": source_id, "source": entry["relative_path"]})
    write_json_atomic(index_path, {"schema_version": SCHEMA_VERSION, "sources": [entries[i] for i in sorted(entries)]})
    for key in ("converted", "unchanged", "missing"):
        report[key].sort(key=lambda item: item["id"])
    report["skipped"].sort(key=lambda item: (item["source"], item["reason"]))
    report["limitations"].sort(key=lambda item: (item["source"], item["detail"]))
    return report


def project_sanitizer(root: Path | None = None):
    """The deployment's data rules (rule 25): documents allowed only after sanitization get sanitized here;
    a denied policy refuses the ingest. Template mode (no project profile) converts without sanitizing."""
    from scripts import profile as profile_mod, sanitize
    try:
        data = profile_mod.load(root or Path(__file__).resolve().parents[1])
    except HarnessError:
        return None
    policy = (data.get("ai_policy") or {}).get("documents", "unconfirmed")
    if policy in {"denied", "unconfirmed"} or not (data.get("ai_policy") or {}).get("confirmed"):
        raise HarnessError(f"The client's AI policy for documents is {policy!r}; materials are not converted for roles (rule 25)")
    rules = sanitize.rules_from_profile(data)
    return (lambda text: sanitize.sanitize(text, rules)) if policy == "sanitized_only" else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--input", action="append", required=True, type=Path, help="File or folder (repeatable)")
    parser.add_argument("--out", required=True, type=Path, help="Output folder, normally docs/source")
    parser.add_argument("--hierarchy", type=Path, help="JSON object: file name or glob -> rank (1 = most authoritative)")
    parser.add_argument("--refresh", action="store_true", help="Re-scan: re-convert sources whose sha256 changed")
    args = parser.parse_args(argv)
    try:
        hierarchy = None
        if args.hierarchy:
            if not args.hierarchy.is_file():
                raise HarnessError(f"hierarchy file not found: {args.hierarchy}")
            hierarchy = read_json(args.hierarchy)
        report = ingest(args.input, args.out, hierarchy, args.refresh, project_sanitizer())
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
