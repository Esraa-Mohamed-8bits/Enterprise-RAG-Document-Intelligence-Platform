"""Deterministic rendering of dataset sources into the files that are uploaded.

*.md / *.txt / *.csv  copied as-is
*.docx.md             -> DOCX (``#`` headings become Word headings, ``|`` tables become tables)
*.pdf.md              -> digital PDF (``---page---`` = page break, headings = PDF outline)
*.scan.txt            -> image-only PDF (a "scan": OCR is needed to read it)
"""

from __future__ import annotations

import io
import shutil
import textwrap
from pathlib import Path

from evaluation.dataset import Dataset, rendered_name

PAGE_BREAK = "---page---"


def render_corpus(dataset: Dataset, out_dir: Path) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    files: dict[str, Path] = {}
    for source in dataset.sources:
        name = rendered_name(source.name)
        target = out_dir / name
        text = source.read_text()
        if source.name.endswith(".docx.md"):
            target.write_bytes(_docx(text))
        elif source.name.endswith(".pdf.md"):
            target.write_bytes(_pdf(text))
        elif source.name.endswith(".scan.txt"):
            target.write_bytes(_scan(text))
        else:
            shutil.copyfile(source, target)
        files[name] = target
    return files


def _docx(markdown: str) -> bytes:
    import docx

    document = docx.Document()
    lines = markdown.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        if line.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(set(c) <= {"-", " "} for c in cells):
                    rows.append(cells)
                i += 1
            table = document.add_table(rows=len(rows), cols=len(rows[0]))
            for r, row in enumerate(rows):
                for c, value in enumerate(row):
                    table.cell(r, c).text = value
            continue
        if line.startswith("## "):
            document.add_heading(line[3:], level=2)
        elif line.startswith("# "):
            document.add_heading(line[2:], level=1)
        elif line.strip():
            document.add_paragraph(line)
        i += 1
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _pdf(markdown: str) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4, invariant=1)  # invariant: byte-identical output
    pages = markdown.split(PAGE_BREAK)
    bookmark = 0
    for page in pages:
        y = 800
        for raw in page.strip().splitlines():
            line = raw.rstrip()
            if line.startswith("#"):
                title = line.lstrip("#").strip()
                key = f"b{bookmark}"
                bookmark += 1
                pdf.bookmarkPage(key, top=y + 16)
                pdf.addOutlineEntry(title, key, level=0 if line.startswith("# ") else 1)
                pdf.setFont("Helvetica-Bold", 13)
                pdf.drawString(50, y, title)
                pdf.setFont("Helvetica", 10)
                y -= 22
                continue
            if not line.strip():
                y -= 8
                continue
            for wrapped in textwrap.wrap(line, width=95, break_on_hyphens=False):
                pdf.drawString(50, y, wrapped)
                y -= 14
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def _scan(text: str) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (1700, 2200), "white")
    draw = ImageDraw.Draw(image)
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 42)
    except OSError:
        font = ImageFont.load_default(size=42)
    y = 160
    for line in text.strip().splitlines():
        draw.text((120, y), line, fill="black", font=font)
        y += 78
    buffer = io.BytesIO()
    image.save(buffer, format="PDF", resolution=200)
    return buffer.getvalue()
