"""OCR for scanned PDF pages: pypdfium2 rasterisation + Tesseract."""

from __future__ import annotations

from dataclasses import dataclass

import pypdfium2 as pdfium
import pytesseract

from app.ingestion.types import OCR_UNAVAILABLE, IngestionError


@dataclass(frozen=True, slots=True)
class OcrResult:
    text: str
    confidence: float | None  # mean word confidence 0..1, None if no words


def tesseract_available() -> bool:
    try:
        pytesseract.get_tesseract_version()
    except (pytesseract.TesseractNotFoundError, OSError):
        return False
    return True


def ocr_pdf_page(
    data: bytes, page_index: int, *, language: str, dpi: int, timeout_s: int
) -> OcrResult:
    pdf = pdfium.PdfDocument(data)
    try:
        bitmap = pdf[page_index].render(scale=dpi / 72)
        image = bitmap.to_pil()
    finally:
        pdf.close()
    return ocr_image(image, language=language, timeout_s=timeout_s)


def ocr_image(image: object, *, language: str, timeout_s: int) -> OcrResult:
    try:
        data = pytesseract.image_to_data(
            image, lang=language, timeout=timeout_s, output_type=pytesseract.Output.DICT
        )
    except pytesseract.TesseractNotFoundError as exc:
        raise IngestionError(
            OCR_UNAVAILABLE, "OCR engine is not installed", retryable=False
        ) from exc
    except RuntimeError as exc:  # pytesseract raises RuntimeError on timeout
        raise IngestionError("timeout", "OCR timed out on a page") from exc

    lines: dict[tuple[int, int, int], list[str]] = {}
    confidences: list[float] = []
    for i, word in enumerate(data["text"]):
        word = (word or "").strip()
        conf = float(data["conf"][i])
        if not word or conf < 0:
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        lines.setdefault(key, []).append(word)
        confidences.append(conf / 100)

    paragraphs: dict[tuple[int, int], list[str]] = {}
    for (block, par, _line), words in sorted(lines.items()):
        paragraphs.setdefault((block, par), []).append(" ".join(words))
    text = "\n\n".join("\n".join(par_lines) for par_lines in paragraphs.values())
    confidence = round(sum(confidences) / len(confidences), 4) if confidences else None
    return OcrResult(text=text, confidence=confidence)
