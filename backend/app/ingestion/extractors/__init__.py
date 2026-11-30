"""Format-specific text extraction."""

from __future__ import annotations

from app.ingestion.types import (
    UNSUPPORTED_TYPE,
    DocType,
    ExtractedDocument,
    IngestionError,
    PdfOptions,
)


def extract(data: bytes, doc_type: DocType, pdf_options: PdfOptions) -> ExtractedDocument:
    # Imported lazily so the API process never loads parser libraries.
    if doc_type is DocType.PDF:
        from app.ingestion.extractors.pdf import extract_pdf

        return extract_pdf(data, pdf_options)
    if doc_type is DocType.DOCX:
        from app.ingestion.extractors.docx import extract_docx

        return extract_docx(data)
    from app.ingestion.extractors.text import extract_csv, extract_text

    if doc_type is DocType.CSV:
        return extract_csv(data)
    if doc_type in (DocType.TXT, DocType.MARKDOWN):
        return extract_text(data, markdown=doc_type is DocType.MARKDOWN)
    raise IngestionError(UNSUPPORTED_TYPE, f"No extractor for {doc_type}")


__all__ = ["PdfOptions", "extract"]
