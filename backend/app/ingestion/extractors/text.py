"""Plain text, Markdown and CSV extraction."""

from __future__ import annotations

import csv
import io
import re

from app.ingestion.types import CORRUPT_FILE, Block, BlockKind, ExtractedDocument, IngestionError
from app.ingestion.validation import decode_text

PSEUDO_PAGE_CHARS = 3000
CSV_ROWS_PER_PAGE = 100
_MD_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


def _decode(data: bytes) -> str:
    try:
        return decode_text(data)
    except UnicodeDecodeError as exc:
        raise IngestionError(CORRUPT_FILE, "The text file is not valid text") from exc


def extract_text(data: bytes, *, markdown: bool) -> ExtractedDocument:
    text = _decode(data).replace("\r\n", "\n").replace("\r", "\n")
    blocks: list[Block] = []
    sections: list[tuple[int, str]] = []  # (level, title) stack
    consumed = 0

    for raw_paragraph in re.split(r"\n\s*\n", text):
        paragraph = raw_paragraph.strip("\n")
        page = consumed // PSEUDO_PAGE_CHARS + 1
        consumed += len(raw_paragraph) + 2
        if not paragraph.strip():
            continue
        heading = _MD_HEADING.match(paragraph.strip()) if markdown else None
        if heading and "\n" not in paragraph.strip():
            level, title = len(heading.group(1)), heading.group(2).strip()
            sections = [(lvl, t) for lvl, t in sections if lvl < level] + [(level, title)]
            blocks.append(Block(title, page, tuple(t for _, t in sections), BlockKind.HEADING))
            continue
        blocks.append(Block(paragraph, page, tuple(t for _, t in sections)))

    pages = max((b.page or 1 for b in blocks), default=0)
    return ExtractedDocument(blocks=blocks, page_count=pages or None)


def extract_csv(data: bytes) -> ExtractedDocument:
    text = _decode(data)
    sample = text[:8192]
    try:
        dialect: type[csv.Dialect] | csv.Dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    try:
        header = next(reader)
    except StopIteration:
        return ExtractedDocument(blocks=[], page_count=None)
    except csv.Error as exc:
        raise IngestionError(CORRUPT_FILE, "The CSV file could not be parsed") from exc

    header = [h.strip() or f"column_{i + 1}" for i, h in enumerate(header)]
    blocks: list[Block] = []
    try:
        for row_number, row in enumerate(reader, start=1):
            if not any(cell.strip() for cell in row):
                continue
            # Each row is self-describing (column names repeated), so any chunk of rows
            # can be understood without the header row.
            cells = [
                f"{header[i] if i < len(header) else f'column_{i + 1}'}: {value.strip()}"
                for i, value in enumerate(row)
                if value.strip()
            ]
            page = (row_number - 1) // CSV_ROWS_PER_PAGE + 1
            blocks.append(Block("; ".join(cells), page, (), BlockKind.ROW))
    except csv.Error as exc:
        raise IngestionError(CORRUPT_FILE, "The CSV file could not be parsed") from exc

    pages = max((b.page or 1 for b in blocks), default=0)
    return ExtractedDocument(
        blocks=blocks, page_count=pages or None, metadata={"columns": header, "rows": len(blocks)}
    )
