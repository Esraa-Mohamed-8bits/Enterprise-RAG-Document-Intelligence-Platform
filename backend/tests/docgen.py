"""Programmatic test documents (no binary fixtures in the repository)."""

from __future__ import annotations

import io
import zipfile

from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas


def text_pdf(
    pages: list[str], *, outline: list[tuple[str, int]] | None = None, title: str | None = None
) -> bytes:
    """A digital PDF, text drawn line by line. ``outline`` = [(title, page_index)]."""
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    if title:
        pdf.setTitle(title)
        pdf.setAuthor("Test Author")
    for i, text in enumerate(pages):
        y = 800
        for line in text.split("\n"):
            pdf.drawString(50, y, line)
            y -= 16
        if outline:
            for j, (name, page_index) in enumerate(outline):
                if page_index == i:
                    key = f"o{j}"
                    pdf.bookmarkPage(key)
                    pdf.addOutlineEntry(name, key, level=0)
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def scanned_pdf(lines: list[str]) -> bytes:
    """An image-only PDF page (no text layer), like a scan."""
    image = Image.new("RGB", (1700, 2200), "white")
    draw = ImageDraw.Draw(image)
    font = _font(44)
    y = 150
    for line in lines:
        draw.text((120, y), line, fill="black", font=font)
        y += 80
    buffer = io.BytesIO()
    image.save(buffer, format="PDF", resolution=200)
    return buffer.getvalue()


def encrypted_pdf(password: str = "s3cret") -> bytes:  # noqa: S107 - test fixture
    reader = PdfReader(io.BytesIO(text_pdf(["Confidential board minutes."])))
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    writer.encrypt(user_password=password, owner_password=password + "-owner")
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def corrupt_pdf() -> bytes:
    data = text_pdf(["Some text that will be cut off."])
    return b"%PDF-1.4\n" + data[200:260]  # valid header, garbage body


def docx_bytes(parts: list[tuple[str, str]], *, table: list[list[str]] | None = None) -> bytes:
    """``parts`` = [(kind, text)] with kind in {"title", "h1", "h2", "p"}."""
    import docx

    document = docx.Document()
    document.core_properties.author = "Docx Author"
    for kind, text in parts:
        if kind == "title":
            document.add_heading(text, level=0)
        elif kind == "h1":
            document.add_heading(text, level=1)
        elif kind == "h2":
            document.add_heading(text, level=2)
        else:
            document.add_paragraph(text)
    if table:
        t = document.add_table(rows=len(table), cols=len(table[0]))
        for r, row in enumerate(table):
            for c, value in enumerate(row):
                t.cell(r, c).text = value
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def docx_zip_bomb(uncompressed_mb: int = 300) -> bytes:
    """A DOCX-shaped archive whose content expands to an unsafe size."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        with archive.open("word/document.xml", "w") as handle:
            chunk = b"\0" * (1024 * 1024)
            for _ in range(uncompressed_mb):
                handle.write(chunk)
    return buffer.getvalue()
