"""Ingestion throughput benchmark (single process, CPU).

Measures the CPU-bound part of the pipeline with the real components:
extraction (pypdf / Tesseract OCR), cleaning, chunking with the embedding model's
tokenizer, and dense + BM25 encoding with fastembed. Storage, database and index
writes are excluded (they are I/O and depend on the deployment).

    python -m scripts.bench_ingest --pages 100 --ocr-pages 5

Prints a Markdown report. Numbers are only meaningful for the machine they were
measured on; the report includes CPU and library versions for that reason.
"""

from __future__ import annotations

import argparse
import io
import os
import platform
import random
import statistics
import time
from importlib.metadata import version

from pypdf import PdfReader, PdfWriter

from app.adapters.embeddings import FastEmbedDense, FastEmbedSparse, HuggingFaceTokenCounter
from app.ingestion.chunking import Chunker, embedding_text
from app.ingestion.clean import clean_blocks
from app.ingestion.extractors import extract
from app.ingestion.types import DocType, PdfOptions

VOCAB = [
    "agreement",
    "supplier",
    "invoice",
    "payment",
    "delivery",
    "termination",
    "notice",
    "period",
    "liability",
    "warranty",
    "confidential",
    "information",
    "data",
    "processing",
    "retention",
    "security",
    "incident",
    "employee",
    "policy",
    "travel",
    "expense",
    "approval",
    "budget",
    "quarter",
    "revenue",
    "forecast",
    "risk",
    "compliance",
    "audit",
    "regulator",
    "contract",
    "clause",
    "obligation",
    "party",
    "schedule",
    "service",
    "level",
    "availability",
    "support",
    "maintenance",
    "renewal",
    "fee",
    "currency",
]


def _page_text(rng: random.Random, words: int = 330) -> str:
    lines, line = [], []
    for i in range(words):
        line.append(rng.choice(VOCAB))
        if len(line) == 11:
            lines.append(" ".join(line) + ("." if i % 3 == 0 else ""))
            line = []
    return "\n".join(lines)


def _make_pdf(pages: int, seed: int) -> bytes:
    from tests.docgen import text_pdf

    rng = random.Random(seed)
    return text_pdf([_page_text(rng) for _ in range(pages)])


def _make_scanned(pages: int) -> bytes:
    from tests.docgen import scanned_pdf

    writer = PdfWriter()
    for p in range(pages):
        data = scanned_pdf(
            [
                f"INVOICE 2024-{100 + p}",
                "Supplier: Example Industrial Ltd",
                "Total due: 4,250 EUR",
                "Payment terms: 30 days net",
                "Reference: purchase order 88713",
            ]
        )
        writer.add_page(PdfReader(io.BytesIO(data)).pages[0])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def run(
    data: bytes,
    options: PdfOptions,
    chunker: Chunker,
    counter: HuggingFaceTokenCounter,
    dense: FastEmbedDense,
    sparse: FastEmbedSparse,
) -> dict[str, float]:
    t0 = time.perf_counter()
    extracted = extract(data, DocType.PDF, options)
    t1 = time.perf_counter()
    blocks, _ = clean_blocks(extracted.blocks)
    chunks = chunker.chunk(blocks).chunks
    t2 = time.perf_counter()
    texts = [embedding_text(c, counter=counter, max_prefix_tokens=48) for c in chunks]
    for i in range(0, len(texts), 32):
        dense.embed_documents(texts[i : i + 32])
        sparse.encode_documents(texts[i : i + 32])
    t3 = time.perf_counter()
    return {
        "extract": t1 - t0,
        "chunk": t2 - t1,
        "embed": t3 - t2,
        "total": t3 - t0,
        "chunks": len(chunks),
        "pages": extracted.page_count or 0,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pages", type=int, default=100)
    parser.add_argument("--ocr-pages", type=int, default=5)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()

    model = "BAAI/bge-small-en-v1.5"
    dense, sparse, counter = (
        FastEmbedDense(model),
        FastEmbedSparse(),
        HuggingFaceTokenCounter(model),
    )
    dense.embed_documents(["warm up"])
    sparse.encode_documents(["warm up"])
    chunker = Chunker(counter, max_tokens=448, overlap_tokens=64)
    digital = PdfOptions(
        max_pages=5000,
        ocr_enabled=True,
        ocr_language="eng",
        ocr_dpi=300,
        ocr_min_chars=25,
        ocr_page_timeout_s=60,
    )

    pdf = _make_pdf(args.pages, seed=7)
    runs = [run(pdf, digital, chunker, counter, dense, sparse) for _ in range(args.repeats)]
    scans = _make_scanned(args.ocr_pages)
    ocr_runs = [run(scans, digital, chunker, counter, dense, sparse) for _ in range(args.repeats)]

    def summary(rs: list[dict[str, float]]) -> tuple[float, dict[str, float]]:
        median_total = statistics.median(r["total"] for r in rs)
        pages = rs[0]["pages"]
        stages = {k: statistics.median(r[k] for r in rs) for k in ("extract", "chunk", "embed")}
        return pages / median_total * 60, stages

    rate, stages = summary(runs)
    ocr_rate, ocr_stages = summary(ocr_runs)
    print(
        f"| Machine | {platform.processor() or platform.machine()}, {os.cpu_count()} logical CPUs, Python {platform.python_version()} |"
    )
    print(
        f"| Libraries | fastembed {version('fastembed')}, onnxruntime {version('onnxruntime')}, pypdf {version('pypdf')}, tesseract via pytesseract {version('pytesseract')} |"
    )
    print(
        f"| Settings | {model}, BM25, chunk 448/64 tokens, OCR 300 dpi, median of {args.repeats} runs |"
    )
    print()
    print("| Input | Pages | Chunks | Extract s | Chunk s | Embed s | Pages/min |")
    print("|---|---|---|---|---|---|---|")
    print(
        f"| Digital PDF (~330 words/page) | {runs[0]['pages']} | {runs[0]['chunks']} | {stages['extract']:.2f} | {stages['chunk']:.2f} | {stages['embed']:.2f} | {rate:.0f} |"
    )
    print(
        f"| Scanned PDF (OCR) | {ocr_runs[0]['pages']} | {ocr_runs[0]['chunks']} | {ocr_stages['extract']:.2f} | {ocr_stages['chunk']:.2f} | {ocr_stages['embed']:.2f} | {ocr_rate:.0f} |"
    )


if __name__ == "__main__":
    main()
