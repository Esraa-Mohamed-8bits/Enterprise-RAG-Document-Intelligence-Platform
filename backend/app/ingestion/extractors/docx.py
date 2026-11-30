"""DOCX extraction with python-docx: paragraphs and tables in body order, headings → sections."""

from __future__ import annotations

import io
import re
from typing import Any

import docx
from docx.table import Table
from docx.text.paragraph import Paragraph

from app.ingestion.types import CORRUPT_FILE, Block, BlockKind, ExtractedDocument, IngestionError

_HEADING_STYLE = re.compile(r"^(?:heading\s*(\d)|title)$", re.IGNORECASE)


def _heading_level(paragraph: Paragraph) -> int | None:
    style = paragraph.style.name if paragraph.style is not None else ""
    match = _HEADING_STYLE.match(style or "")
    if not match:
        return None
    return int(match.group(1)) if match.group(1) else 0


def _table_markdown(table: Table) -> str:
    rows: list[list[str]] = []
    for row in table.rows:
        cells: list[str] = []
        for cell in row.cells:
            value = " ".join(cell.text.split()).replace("|", "\\|")
            if not cells or cells[-1] != value:  # merged cells repeat; keep one copy
                cells.append(value)
        rows.append(cells)
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    lines = ["| " + " | ".join(rows[0]) + " |", "|" + " --- |" * width]
    lines += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(lines)


def extract_docx(data: bytes) -> ExtractedDocument:
    try:
        document = docx.Document(io.BytesIO(data))
    except Exception as exc:  # python-docx raises many types for malformed packages
        raise IngestionError(CORRUPT_FILE, "The Word document could not be read") from exc

    blocks: list[Block] = []
    sections: list[tuple[int, str]] = []
    for item in document.iter_inner_content():
        if isinstance(item, Paragraph):
            text = item.text.strip()
            if not text:
                continue
            level = _heading_level(item)
            if level is not None:
                sections = [(lvl, t) for lvl, t in sections if lvl < level] + [(level, text)]
                blocks.append(Block(text, None, tuple(t for _, t in sections), BlockKind.HEADING))
            else:
                blocks.append(Block(text, None, tuple(t for _, t in sections)))
        elif isinstance(item, Table):
            markdown = _table_markdown(item)
            if markdown:
                blocks.append(Block(markdown, None, tuple(t for _, t in sections), BlockKind.TABLE))

    props = document.core_properties
    metadata: dict[str, Any] = {
        k: v
        for k, v in {
            "title": props.title or None,
            "author": props.author or None,
            "created": props.created.isoformat() if props.created else None,
            "modified": props.modified.isoformat() if props.modified else None,
        }.items()
        if v
    }
    return ExtractedDocument(blocks=blocks, page_count=None, metadata=metadata)
