"""PDF extraction: pypdf text per page, Tesseract OCR for pages without a text layer.

Section paths come from the PDF outline (bookmarks) when present: every page is
assigned the most recent outline entry that starts on or before it.
"""

from __future__ import annotations

import io
from typing import Any

from pypdf import PdfReader
from pypdf.generic import Destination

from app.core.logging import get_logger
from app.ingestion.extractors import ocr
from app.ingestion.types import (
    CORRUPT_FILE,
    ENCRYPTED_PDF,
    TOO_MANY_PAGES,
    Block,
    ExtractedDocument,
    IngestionError,
    PdfOptions,
)

logger = get_logger(__name__)


def _outline_sections(reader: PdfReader) -> dict[int, tuple[str, ...]]:
    """Map 0-based page index → section path that starts on that page."""
    starts: dict[int, tuple[str, ...]] = {}

    def walk(items: list[Any], parents: tuple[str, ...]) -> None:
        last: tuple[str, ...] = parents
        for item in items:
            if isinstance(item, list):
                walk(item, last)
            elif isinstance(item, Destination):
                title = " ".join(str(item.title or "").split())
                if not title:
                    continue
                last = (*parents, title)
                try:
                    page = reader.get_destination_page_number(item)
                except Exception:  # noqa: S112 - broken outline entries are common; skip them
                    continue
                if page is not None and page >= 0:
                    starts.setdefault(page, last)

    try:
        walk(list(reader.outline), ())
    except Exception:
        return {}
    return starts


def _page_has_images(page: Any) -> bool:
    try:
        resources = page.get("/Resources") or {}
        xobjects = resources.get("/XObject") or {}
        return any(xobjects[name].get_object().get("/Subtype") == "/Image" for name in xobjects)
    except Exception:
        return False


def _metadata(reader: PdfReader) -> dict[str, Any]:
    try:
        info = reader.metadata
    except Exception:
        return {}
    if not info:
        return {}
    result: dict[str, Any] = {}
    for key, attr in (("title", "title"), ("author", "author")):
        value = getattr(info, attr, None)
        if value and str(value).strip():
            result[key] = str(value).strip()[:500]
    for key, attr in (("created", "creation_date"), ("modified", "modification_date")):
        try:
            value = getattr(info, attr, None)
        except Exception:
            value = None
        if value is not None:
            result[key] = value.isoformat()
    return result


def extract_pdf(data: bytes, options: PdfOptions) -> ExtractedDocument:
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            # PDFs "encrypted" with an empty user password are readable; real passwords are not.
            try:
                if not reader.decrypt(""):
                    raise IngestionError(ENCRYPTED_PDF, "The PDF is password-protected")
            except IngestionError:
                raise
            except Exception as exc:
                raise IngestionError(ENCRYPTED_PDF, "The PDF is password-protected") from exc
        page_count = len(reader.pages)
    except IngestionError:
        raise
    except Exception as exc:
        raise IngestionError(CORRUPT_FILE, "The PDF could not be read") from exc

    if page_count > options.max_pages:
        raise IngestionError(
            TOO_MANY_PAGES, f"The PDF has {page_count} pages (limit {options.max_pages})"
        )

    section_starts = _outline_sections(reader)
    current_section: tuple[str, ...] = ()
    blocks: list[Block] = []
    ocr_pages: list[int] = []
    unreadable_pages = 0

    for index in range(page_count):
        current_section = section_starts.get(index, current_section)
        try:
            page = reader.pages[index]
            text = page.extract_text() or ""
        except Exception:
            unreadable_pages += 1
            page, text = None, ""

        confidence: float | None = None
        needs_ocr = len(text.strip()) < options.ocr_min_chars and (
            page is None or _page_has_images(page)
        )
        if needs_ocr and options.ocr_enabled:
            result = ocr.ocr_pdf_page(
                data,
                index,
                language=options.ocr_language,
                dpi=options.ocr_dpi,
                timeout_s=options.ocr_page_timeout_s,
            )
            if result.text.strip():
                text, confidence = result.text, result.confidence
                ocr_pages.append(index + 1)

        if text.strip():
            blocks.append(Block(text, index + 1, current_section, ocr_confidence=confidence))

    if unreadable_pages == page_count and page_count > 0:
        raise IngestionError(CORRUPT_FILE, "No page of the PDF could be read")
    if unreadable_pages:
        logger.warning("pdf_unreadable_pages", count=unreadable_pages, pages=page_count)
    metadata = _metadata(reader)
    if unreadable_pages:
        metadata["unreadable_pages"] = unreadable_pages
    return ExtractedDocument(
        blocks=blocks, page_count=page_count, metadata=metadata, ocr_pages=ocr_pages
    )
