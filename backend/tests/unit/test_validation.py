from __future__ import annotations

from pathlib import Path

import pytest

from app.ingestion.types import DocType
from app.ingestion.validation import UploadRejectedError, safe_display_name, sniff
from tests.docgen import docx_bytes, docx_zip_bomb, text_pdf

LIMITS = {"docx_max_uncompressed_bytes": 200 * 1024 * 1024, "docx_max_ratio": 100}


def _write(tmp_path: Path, name: str, data: bytes) -> str:
    path = tmp_path / name
    path.write_bytes(data)
    return str(path)


@pytest.mark.parametrize(
    ("name", "data", "expected"),
    [
        ("report.pdf", text_pdf(["hello"]), DocType.PDF),
        ("Report.PDF", text_pdf(["hello"]), DocType.PDF),
        ("handbook.docx", docx_bytes([("p", "hello")]), DocType.DOCX),
        ("notes.txt", b"plain text\n", DocType.TXT),
        ("readme.md", "# Title\n\nCaf\u00e9".encode(), DocType.MARKDOWN),
        ("data.csv", b"a,b\n1,2\n", DocType.CSV),
        ("legacy.txt", "na\u00efve r\u00e9sum\u00e9".encode("cp1252"), DocType.TXT),
        ("bom.txt", b"\xef\xbb\xbfwith BOM", DocType.TXT),
    ],
)
def test_accepts_supported_types(tmp_path: Path, name: str, data: bytes, expected: DocType) -> None:
    result = sniff(_write(tmp_path, name, data), name, **LIMITS)
    assert result.doc_type is expected
    assert result.mime_type == expected.mime_type


@pytest.mark.parametrize(
    ("name", "data", "code", "unsupported"),
    [
        ("malware.exe", b"MZ\x90\x00", "unsupported_type", True),
        ("noext", b"hello", "unsupported_type", True),
        ("fake.pdf", b"just text pretending", "unsupported_type", True),  # extension lies
        ("fake.txt", text_pdf(["x"]), "unsupported_type", True),  # PDF renamed to .txt
        ("fake.docx", text_pdf(["x"]), "unsupported_type", True),
        ("binary.txt", b"abc\x00def", "corrupt_file", False),
        ("empty.pdf", b"", "corrupt_file", False),
        ("broken.docx", b"PK\x03\x04garbage", "corrupt_file", False),
        ("other.docx", b"", "corrupt_file", False),
    ],
)
def test_rejects_bad_uploads(
    tmp_path: Path, name: str, data: bytes, code: str, unsupported: bool
) -> None:
    with pytest.raises(UploadRejectedError) as exc:
        sniff(_write(tmp_path, name, data), name, **LIMITS)
    assert exc.value.code == code
    assert exc.value.unsupported is unsupported


def test_zip_that_is_not_a_word_document(tmp_path: Path) -> None:
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("hello.txt", "hi")
    with pytest.raises(UploadRejectedError) as exc:
        sniff(_write(tmp_path, "x.docx", buffer.getvalue()), "x.docx", **LIMITS)
    assert exc.value.code == "unsupported_type"


def test_docx_zip_bomb_rejected(tmp_path: Path) -> None:
    bomb = docx_zip_bomb(uncompressed_mb=250)
    assert len(bomb) < 2 * 1024 * 1024  # tiny on disk ...
    with pytest.raises(UploadRejectedError) as exc:  # ... huge when expanded
        sniff(_write(tmp_path, "bomb.docx", bomb), "bomb.docx", **LIMITS)
    assert exc.value.code == "archive_too_large"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\x\\report.pdf", "report.pdf"),
        ("bad\x00name\n.pdf", "badname.pdf"),
        ("", "untitled"),
        (None, "untitled"),
        ("a" * 400 + ".pdf", "a" * 255),
    ],
)
def test_safe_display_name(raw: str | None, expected: str) -> None:
    assert safe_display_name(raw) == expected
