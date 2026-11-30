from __future__ import annotations

import pytest

from app.ingestion.extractors import extract
from app.ingestion.extractors.ocr import tesseract_available
from app.ingestion.types import BlockKind, DocType, IngestionError, PdfOptions
from tests.docgen import corrupt_pdf, docx_bytes, encrypted_pdf, scanned_pdf, text_pdf

OPTIONS = PdfOptions(
    max_pages=50,
    ocr_enabled=True,
    ocr_language="eng",
    ocr_dpi=300,
    ocr_min_chars=25,
    ocr_page_timeout_s=60,
)
needs_tesseract = pytest.mark.skipif(not tesseract_available(), reason="tesseract not installed")


def test_pdf_pages_outline_and_metadata() -> None:
    data = text_pdf(
        [
            "Introduction\nThe agreement starts on 1 May.",
            "Termination\nNinety days notice.",
            "More terms.",
        ],
        outline=[("Introduction", 0), ("Termination", 1)],
        title="Supplier Agreement",
    )
    doc = extract(data, DocType.PDF, OPTIONS)
    assert doc.page_count == 3
    assert [b.page for b in doc.blocks] == [1, 2, 3]
    # Pages inherit the most recent outline entry.
    assert [b.section_path for b in doc.blocks] == [
        ("Introduction",),
        ("Termination",),
        ("Termination",),
    ]
    assert "Ninety days notice" in doc.blocks[1].text
    assert doc.metadata["title"] == "Supplier Agreement" and doc.metadata["author"] == "Test Author"
    assert doc.ocr_pages == []


def test_pdf_page_limit() -> None:
    options = (
        PdfOptions(**{**OPTIONS.__dict__, "max_pages": 2}) if hasattr(OPTIONS, "__dict__") else None
    )
    options = PdfOptions(
        max_pages=2,
        ocr_enabled=False,
        ocr_language="eng",
        ocr_dpi=72,
        ocr_min_chars=0,
        ocr_page_timeout_s=5,
    )
    with pytest.raises(IngestionError) as exc:
        extract(text_pdf(["a", "b", "c"]), DocType.PDF, options)
    assert exc.value.code == "too_many_pages"


def test_encrypted_pdf() -> None:
    with pytest.raises(IngestionError) as exc:
        extract(encrypted_pdf(), DocType.PDF, OPTIONS)
    assert exc.value.code == "encrypted_pdf" and not exc.value.retryable


def test_corrupt_pdf() -> None:
    with pytest.raises(IngestionError) as exc:
        extract(corrupt_pdf(), DocType.PDF, OPTIONS)
    assert exc.value.code == "corrupt_file"


@needs_tesseract
def test_scanned_pdf_is_ocrd() -> None:
    doc = extract(
        scanned_pdf(["INVOICE 2024-117", "Total amount due: 4,250 EUR"]), DocType.PDF, OPTIONS
    )
    assert doc.ocr_pages == [1]
    text = doc.blocks[0].text
    assert "INVOICE 2024-117" in text and "4,250 EUR" in text
    assert doc.blocks[0].ocr_confidence is not None and doc.blocks[0].ocr_confidence > 0.7


def test_scanned_pdf_without_ocr_has_no_text() -> None:
    options = PdfOptions(
        max_pages=5,
        ocr_enabled=False,
        ocr_language="eng",
        ocr_dpi=72,
        ocr_min_chars=25,
        ocr_page_timeout_s=5,
    )
    doc = extract(scanned_pdf(["INVOICE"]), DocType.PDF, options)
    assert doc.blocks == []


def test_docx_headings_and_tables() -> None:
    data = docx_bytes(
        [
            ("title", "Handbook"),
            ("h1", "Leave"),
            ("p", "25 days of annual leave."),
            ("h2", "Sick"),
            ("p", "Note after 3 days."),
            ("h1", "Travel"),
        ],
        table=[["Item", "Limit"], ["Hotel", "150 EUR"]],
    )
    doc = extract(data, DocType.DOCX, OPTIONS)
    paragraphs = [b for b in doc.blocks if b.kind is BlockKind.PARAGRAPH]
    assert paragraphs[0].section_path == ("Handbook", "Leave")
    assert paragraphs[1].section_path == ("Handbook", "Leave", "Sick")
    table = next(b for b in doc.blocks if b.kind is BlockKind.TABLE)
    assert table.section_path == ("Handbook", "Travel")
    assert "| Hotel | 150 EUR |" in table.text
    assert all(b.page is None for b in doc.blocks)
    assert doc.metadata["author"] == "Docx Author"


def test_corrupt_docx() -> None:
    with pytest.raises(IngestionError) as exc:
        extract(b"PK\x03\x04not really a zip", DocType.DOCX, OPTIONS)
    assert exc.value.code == "corrupt_file"


def test_markdown_sections_and_pseudo_pages() -> None:
    body = (
        "# Policy\n\nIntro text.\n\n## Scope\n\n"
        + ("Applies to everyone. " * 200)
        + "\n\n## Exceptions\n\nNone."
    )
    doc = extract(body.encode(), DocType.MARKDOWN, OPTIONS)
    headings = [b for b in doc.blocks if b.kind is BlockKind.HEADING]
    assert [h.section_path for h in headings] == [
        ("Policy",),
        ("Policy", "Scope"),
        ("Policy", "Exceptions"),
    ]
    assert doc.blocks[-1].text == "None." and doc.blocks[-1].page == 2  # beyond 3 000 chars
    assert doc.page_count == 2


def test_plain_text_does_not_parse_markdown() -> None:
    doc = extract(b"# not a heading\n\ntext", DocType.TXT, OPTIONS)
    assert all(b.kind is BlockKind.PARAGRAPH for b in doc.blocks)


def test_csv_rows_are_self_describing() -> None:
    rows = "region;revenue;year\n" + "\n".join(f"EMEA;{i}00;2024" for i in range(1, 151))
    doc = extract(rows.encode(), DocType.CSV, OPTIONS)
    assert doc.blocks[0].text == "region: EMEA; revenue: 100; year: 2024"
    assert doc.blocks[0].kind is BlockKind.ROW
    assert doc.blocks[99].page == 1 and doc.blocks[100].page == 2
    assert doc.metadata == {"columns": ["region", "revenue", "year"], "rows": 150}


def test_empty_csv() -> None:
    assert extract(b"", DocType.CSV, OPTIONS).blocks == []
