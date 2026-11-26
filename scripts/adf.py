"""Atlassian Document Format (ADF) to Markdown, without a model (rule 51).

Jira Cloud returns descriptions and comments as ADF trees. Scripts convert them to Markdown before
anything reaches the database or a role. Unknown nodes keep their text content; media nodes become
attachment placeholders so a reader knows something was there.
"""
from __future__ import annotations

from datetime import datetime, timezone


def to_markdown(node, mentions: str = "keep") -> str:
    """Convert an ADF document (dict), a plain string or None to Markdown text."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node.strip()
    text = _block(node, mentions, 0).strip("\n")
    return "\n".join(line.rstrip() for line in text.splitlines()).strip()


def _children(node: dict, mentions: str, depth: int) -> list[str]:
    return [_block(child, mentions, depth) for child in node.get("content", []) or []]


def _inline(node: dict, mentions: str) -> str:
    kind = node.get("type")
    attrs = node.get("attrs") or {}
    if kind == "text":
        return _marks(node.get("text", ""), node.get("marks") or [])
    if kind == "hardBreak":
        return "\n"
    if kind == "mention":
        name = (attrs.get("text") or "@user").lstrip("@")
        return "@user" if mentions == "mask" else f"@{name}"
    if kind == "emoji":
        return attrs.get("text") or attrs.get("shortName") or ""
    if kind in {"inlineCard", "blockCard", "embedCard"}:
        url = attrs.get("url") or ""
        return f"<{url}>" if url else ""
    if kind == "status":
        return f"[{attrs.get('text', '')}]"
    if kind == "date":
        try:
            moment = datetime.fromtimestamp(int(attrs.get("timestamp", 0)) / 1000, tz=timezone.utc)
            return moment.strftime("%Y-%m-%d")
        except (TypeError, ValueError):
            return ""
    if kind == "placeholder":
        return attrs.get("text", "")
    if kind in {"media", "mediaInline"}:
        label = attrs.get("alt") or attrs.get("__fileName") or attrs.get("id") or "file"
        return f"[attachment: {label}]"
    return "".join(_inline(child, mentions) for child in node.get("content", []) or [])


def _marks(text: str, marks: list[dict]) -> str:
    if not text:
        return text
    link = None
    for mark in marks:
        kind = mark.get("type")
        if kind == "code":
            text = f"`{text}`"
        elif kind == "strong":
            text = f"**{text}**"
        elif kind == "em":
            text = f"*{text}*"
        elif kind == "strike":
            text = f"~~{text}~~"
        elif kind == "link":
            link = (mark.get("attrs") or {}).get("href")
    return f"[{text}]({link})" if link else text


def _paragraph(node: dict, mentions: str) -> str:
    return "".join(_inline(child, mentions) for child in node.get("content", []) or [])


def _list(node: dict, mentions: str, depth: int, ordered: bool) -> str:
    lines = []
    start = int((node.get("attrs") or {}).get("order", 1) or 1)
    for index, item in enumerate(node.get("content", []) or []):
        marker = f"{start + index}." if ordered else "-"
        body = "\n".join(part for part in _children(item, mentions, depth + 1) if part.strip()).strip("\n")
        first, *rest = body.splitlines() or [""]
        lines.append("  " * depth + f"{marker} {first.strip()}")
        for line in rest:
            lines.append(line if line.startswith("  " * (depth + 1)) else "  " * (depth + 1) + line.strip())
    return "\n".join(lines)


def _table(node: dict, mentions: str) -> str:
    rows = []
    header_done = False
    for row in node.get("content", []) or []:
        cells = []
        header = False
        for cell in row.get("content", []) or []:
            header = header or cell.get("type") == "tableHeader"
            text = " ".join(part.strip() for part in _children(cell, mentions, 0) if part.strip())
            cells.append(text.replace("|", "\\|").replace("\n", " "))
        rows.append("| " + " | ".join(cells) + " |")
        if not header_done:
            rows.append("| " + " | ".join("---" for _ in cells) + " |")
            header_done = True
    return "\n".join(rows)


def _block(node: dict, mentions: str, depth: int) -> str:
    kind = node.get("type")
    attrs = node.get("attrs") or {}
    if kind == "doc":
        return "\n\n".join(part for part in _children(node, mentions, depth) if part.strip())
    if kind == "paragraph":
        return _paragraph(node, mentions)
    if kind == "heading":
        return "#" * min(int(attrs.get("level", 2) or 2), 6) + " " + _paragraph(node, mentions)
    if kind == "bulletList":
        return _list(node, mentions, depth, ordered=False)
    if kind == "orderedList":
        return _list(node, mentions, depth, ordered=True)
    if kind == "taskList":
        items = []
        for item in node.get("content", []) or []:
            mark = "x" if (item.get("attrs") or {}).get("state") == "DONE" else " "
            items.append("  " * depth + f"- [{mark}] " + _paragraph(item, mentions))
        return "\n".join(items)
    if kind == "codeBlock":
        language = attrs.get("language") or ""
        return f"```{language}\n" + "".join(c.get("text", "") for c in node.get("content", []) or []) + "\n```"
    if kind == "blockquote":
        inner = "\n\n".join(part for part in _children(node, mentions, depth) if part.strip())
        return "\n".join("> " + line for line in inner.splitlines())
    if kind == "rule":
        return "---"
    if kind == "table":
        return _table(node, mentions)
    if kind == "panel":
        inner = "\n\n".join(part for part in _children(node, mentions, depth) if part.strip())
        label = (attrs.get("panelType") or "info").upper()
        return "\n".join(f"> **{label}:** " + line if i == 0 else "> " + line for i, line in enumerate(inner.splitlines()))
    if kind in {"expand", "nestedExpand"}:
        inner = "\n\n".join(part for part in _children(node, mentions, depth) if part.strip())
        title = attrs.get("title") or "Details"
        return f"**{title}**\n\n{inner}"
    if kind in {"mediaSingle", "mediaGroup"}:
        return " ".join(_inline(child, mentions) for child in node.get("content", []) or [])
    if kind in {"listItem", "tableCell", "tableHeader", "layoutSection", "layoutColumn", "extension", "bodiedExtension"}:
        return "\n\n".join(part for part in _children(node, mentions, depth) if part.strip())
    if node.get("content"):
        return "\n\n".join(part for part in _children(node, mentions, depth) if part.strip()) if _has_blocks(node) \
            else _paragraph(node, mentions)
    return _inline(node, mentions)


def _has_blocks(node: dict) -> bool:
    return any((child.get("type") or "") in {"paragraph", "heading", "bulletList", "orderedList", "table", "codeBlock"}
               for child in node.get("content", []) or [])


def plain_length(node) -> int:
    """Characters of Markdown text, for size reports."""
    return len(to_markdown(node))
