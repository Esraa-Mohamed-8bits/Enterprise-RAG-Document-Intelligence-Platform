# tallis-synth v1 — synthetic enterprise evaluation corpus

**Provenance.** Every document and question was written for this project about a
fictional company ("Tallis Group"). No real organisation, person or document is
represented, and the material is distributed under the repository's MIT licence.
Because the corpus is synthetic and small, results measured on it show the
*relative* behaviour of pipeline configurations. They are not a claim about
performance on real customer documents.

## Contents

- `documents/` — 35 sources. Files ending in `.docx.md`, `.pdf.md` and `.scan.txt`
  are rendered deterministically by `evaluation/render.py` into DOCX, digital PDF
  (`---page---` marks page breaks, `#`/`##` headings become the PDF outline) and
  image-only "scanned" PDF (OCR is required to read them).
- `questions.manual.jsonl` — 98 hand-written questions (`write_manual_questions.py`
  checks that every gold quote occurs verbatim in its source).
- `questions.contracts.jsonl` — 30 templated questions over the 10 generated supply
  agreements (`generate_contracts.py`).

## Question format

```json
{"id": "t01", "question": "...", "category": "single_hop",
 "gold": [{"doc": "travel-policy.md", "quote": "exact sentence from the document"}],
 "key_facts": ["220 EUR"]}
```

Gold labels are **evidence quotes**, not chunk ids, so every chunking strategy is
judged against the same labels. At evaluation time each quote is located in the
indexed text of its document, exactly where possible and otherwise by fuzzy word
matching (needed for OCR'd scans). The number of fuzzy and unlocatable quotes is
reported with every run.

Categories: `single_hop`, `identifier`, `table_numeric`, `multi_doc`, `conflict`,
`relationship` (multi-hop across documents) and `unanswerable` (no gold; excluded from
retrieval metrics, used for abstention).

## Splits

Splits are derived from the question id, not chosen by hand. If
`sha256(id) mod 100 < 40` the question is in `dev`, otherwise in `test`. Configuration
choices are made on `dev`; `test` is reported only for the final comparison.

## Known biases

- Contract questions are templated, so their wording is regular.
- Each document is short, so most fit in one or two chunks at the default size, which
  favours large chunks less than long real documents would.
- The questions were written by the same author as the documents, so vocabulary
  overlaps more than it would for real users. This favours keyword (BM25) retrieval.
