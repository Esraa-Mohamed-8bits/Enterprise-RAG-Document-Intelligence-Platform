"""Cheap upload validation that runs in the API process.

Only structural checks happen here (extension allowlist, magic bytes, archive
limits, text decodability). Full parsing of untrusted files happens in workers,
which run with time and memory limits.
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass
from pathlib import PurePath

from app.ingestion.types import ARCHIVE_TOO_LARGE, CORRUPT_FILE, UNSUPPORTED_TYPE, DocType

EXTENSIONS: dict[str, DocType] = {
    ".pdf": DocType.PDF,
    ".docx": DocType.DOCX,
    ".txt": DocType.TXT,
    ".text": DocType.TXT,
    ".md": DocType.MARKDOWN,
    ".markdown": DocType.MARKDOWN,
    ".csv": DocType.CSV,
}
MAX_ZIP_ENTRIES = 10_000
_TEXT_TYPES = {DocType.TXT, DocType.MARKDOWN, DocType.CSV}


class UploadRejectedError(Exception):
    def __init__(self, code: str, message: str, *, unsupported: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.unsupported = unsupported  # -> 415 instead of 422


@dataclass(frozen=True, slots=True)
class SniffResult:
    doc_type: DocType
    mime_type: str


def safe_display_name(filename: str | None) -> str:
    """Basename only, control characters removed, bounded length (display use only)."""
    name = PurePath((filename or "").replace("\\", "/")).name
    name = "".join(ch for ch in name if ch.isprintable()).strip()
    return name[:255] or "untitled"


def decode_text(data: bytes) -> str:
    """UTF-8 (BOM tolerated), falling back to Windows-1252 for legacy exports."""
    if b"\x00" in data:
        raise UnicodeDecodeError("nul", data, 0, 1, "NUL byte in text file")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252")  # raises on the few undefined bytes


def _check_docx(path: str, *, max_uncompressed: int, max_ratio: int) -> None:
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            names = {i.filename for i in infos}
    except (zipfile.BadZipFile, OSError) as exc:
        raise UploadRejectedError(CORRUPT_FILE, "The DOCX file is not a valid archive") from exc
    if "[Content_Types].xml" not in names or "word/document.xml" not in names:
        raise UploadRejectedError(
            UNSUPPORTED_TYPE, "The file is not a Word document", unsupported=True
        )
    total = sum(i.file_size for i in infos)
    compressed = max(1, sum(i.compress_size for i in infos))
    if len(infos) > MAX_ZIP_ENTRIES or total > max_uncompressed or total / compressed > max_ratio:
        raise UploadRejectedError(ARCHIVE_TOO_LARGE, "The document expands to an unsafe size")


def sniff(
    path: str,
    filename: str,
    *,
    docx_max_uncompressed_bytes: int,
    docx_max_ratio: int,
) -> SniffResult:
    """Determine the document type from content, and require it to match the extension."""
    ext = PurePath(filename.lower()).suffix
    claimed = EXTENSIONS.get(ext)
    if claimed is None:
        raise UploadRejectedError(
            UNSUPPORTED_TYPE,
            f"Unsupported file type '{ext or '(none)'}'. Allowed: {', '.join(sorted(EXTENSIONS))}",
            unsupported=True,
        )
    with open(path, "rb") as fh:
        head = fh.read(8192)
    if not head:
        raise UploadRejectedError(CORRUPT_FILE, "The file is empty")

    detected: DocType | None
    if b"%PDF-" in head[:1024]:
        detected = DocType.PDF
    elif head.startswith(b"PK\x03\x04"):
        detected = DocType.DOCX
    else:
        detected = claimed if claimed in _TEXT_TYPES else None

    if detected is None or detected != claimed:
        raise UploadRejectedError(
            UNSUPPORTED_TYPE, "The file content does not match its extension", unsupported=True
        )

    if detected is DocType.DOCX:
        _check_docx(path, max_uncompressed=docx_max_uncompressed_bytes, max_ratio=docx_max_ratio)
    elif detected in _TEXT_TYPES:
        try:
            with open(path, "rb") as fh:
                decode_text(fh.read())
        except UnicodeDecodeError as exc:
            raise UploadRejectedError(CORRUPT_FILE, "The text file is not valid text") from exc
    return SniffResult(detected, detected.mime_type)
