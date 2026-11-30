"""Shared ingestion types."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class DocType(StrEnum):
    PDF = "pdf"
    DOCX = "docx"
    TXT = "txt"
    MARKDOWN = "md"
    CSV = "csv"

    @property
    def mime_type(self) -> str:
        return _MIME[self]


_MIME = {
    DocType.PDF: "application/pdf",
    DocType.DOCX: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    DocType.TXT: "text/plain",
    DocType.MARKDOWN: "text/markdown",
    DocType.CSV: "text/csv",
}
MIME_TO_TYPE = {mime: t for t, mime in _MIME.items()}


class BlockKind(StrEnum):
    PARAGRAPH = "paragraph"
    HEADING = "heading"
    TABLE = "table"
    ROW = "row"


@dataclass(frozen=True, slots=True)
class Block:
    """A contiguous piece of extracted text with its location in the source document.

    ``page`` is 1-based. PDFs use real pages; TXT/MD use pseudo-pages of ~3 000
    characters and CSV pseudo-pages of 100 rows; DOCX has no fixed pagination
    (``None``), so citations rely on ``section_path`` instead.
    """

    text: str
    page: int | None
    section_path: tuple[str, ...] = ()
    kind: BlockKind = BlockKind.PARAGRAPH
    ocr_confidence: float | None = None


@dataclass(slots=True)
class ExtractedDocument:
    blocks: list[Block]
    page_count: int | None
    metadata: dict[str, Any] = field(default_factory=dict)
    ocr_pages: list[int] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class PdfOptions:
    max_pages: int
    ocr_enabled: bool
    ocr_language: str
    ocr_dpi: int
    ocr_min_chars: int
    ocr_page_timeout_s: int


class IngestionError(Exception):
    """A classified ingestion failure.

    ``code`` is stable and user-visible; ``retryable`` failures (infrastructure)
    are retried with backoff, permanent ones (bad input) are not.
    """

    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


# Stable, user-visible error codes.
CORRUPT_FILE = "corrupt_file"
ENCRYPTED_PDF = "encrypted_pdf"
NO_TEXT = "no_text"
TOO_MANY_PAGES = "too_many_pages"
UNSUPPORTED_TYPE = "unsupported_type"
ARCHIVE_TOO_LARGE = "archive_too_large"
TIMEOUT = "timeout"
OCR_UNAVAILABLE = "ocr_unavailable"
