# Ingestion throughput benchmark

Produced by `backend/scripts/bench_ingest.py` (run from `backend/`):

```bash
python -m scripts.bench_ingest --pages 100 --ocr-pages 5 --repeats 3
```

The benchmark measures the CPU-bound part of ingestion with the real components. It
covers extraction (pypdf, and Tesseract for scans), cleaning, chunking with the BGE
tokenizer, and dense + BM25 encoding with fastembed. It runs in a single process.
Storage, database and Qdrant writes are excluded because they depend on the deployment.
The input is synthetic: generated digital PDFs (~330 words per page) and image-only PDF
pages with 5 lines of text. The script prints the table below.

## Run 1 — 2026-11-30, development container

| | |
|---|---|
| Machine | Intel Xeon @ 2.10 GHz (cloud VM), 4 logical CPUs, Python 3.13.18 |
| Libraries | fastembed 0.9.1, onnxruntime 1.32.0, pypdf 7.2.0, pytesseract 0.3.13 (Tesseract 5.3.4) |
| Settings | BAAI/bge-small-en-v1.5, BM25, chunk 448/64 tokens, OCR 300 dpi, median of 3 runs |

| Input | Pages | Chunks | Extract s | Chunk s | Embed s | Pages/min |
|---|---|---|---|---|---|---|
| Digital PDF (~330 words/page) | 100 | 95 | 0.25 | 2.28 | 9.43 | 500 |
| Scanned PDF (OCR) | 5 | 1 | 3.92 | 0.00 | 0.02 | 76 |

**Reading the numbers**
- NFR-5 (≥ 200 pages/min per CPU worker for digital PDFs) is met on this machine for this
  synthetic input. Real documents with denser text produce more chunks per page and
  will be slower. Re-measure on the target instance type.
- About 80 % of digital-PDF time is embedding and about 20 % is chunking. The chunker
  calls the tokenizer repeatedly while packing, so it can be optimised later if needed.
- OCR costs about 0.8 s per page at 300 dpi. Scanned-heavy workloads need more workers
  or a dedicated OCR queue.
