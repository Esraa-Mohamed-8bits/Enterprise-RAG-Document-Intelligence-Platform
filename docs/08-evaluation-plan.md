# 08 — Evaluation Framework

**Rule: no number appears in any report unless a script in this repository produced
it from a recorded run.** Every result file records the git SHA (and whether the tree
was dirty), the dataset hash, model ids, the full pipeline config and the machine.
Results are in [`evaluation-report.md`](evaluation-report.md); this document describes
the method as implemented in `backend/evaluation/` (Phase 5).

## 1. Dataset — `tallis-synth/v1`

### 1.1 Corpus (35 documents, synthetic)
The plan called for public-domain documents. We chose a **synthetic** corpus instead,
written for this project, because only a corpus we wrote ourselves lets us plant the
hard cases deliberately and know the ground truth exactly. The fictional company
"Tallis Group" has:

- policies (some in two conflicting versions), handbooks and procedures in Markdown;
- two DOCX and three digital PDF documents (rendered from Markdown sources with
  `evaluation/render.py`, deterministically: `reportlab` with `invariant=1`);
- three **scanned** invoices rendered to images and wrapped as PDFs, so they go
  through OCR (Tesseract) like real scans;
- two CSV files (tables/numeric questions);
- ten supplier contracts `NX-2024-001…010` from a generator (`generate_contracts.py`)
  that share the same clause structure with different values — the hardest case for
  retrieval, because the sections are near-identical apart from names and numbers;
- `vendor-notes.md`, a document containing prompt-injection payloads.

Provenance and known biases are in the dataset README. The main bias: the questions
were written by the same author as the documents, so wording overlap between question
and evidence is higher than with real users. That favours lexical retrieval (BM25).

### 1.2 Questions (128)
| Category | n | What it tests |
|---|---|---|
| single_hop | 48 | one fact, one passage |
| identifier | 40 | contract numbers, clause ids, SKUs, invoice numbers |
| unanswerable | 15 | plausible questions the corpus does not answer (abstention) |
| table_numeric | 10 | values from tables / CSV rows |
| relationship | 7 | entity chains across documents (the GraphRAG gate) |
| multi_doc | 5 | evidence in two or more documents |
| conflict | 3 | two versions disagree; both must be surfaced |

Questions are in two JSONL files: `questions.contracts.jsonl` (generated alongside the
contracts) and `questions.manual.jsonl`. `write_manual_questions.py` checks every gold
quote occurs in its source before writing. The plan's 200–300 questions, conversational
follow-ups and a second annotator were not achieved; see Limitations in the report.

### 1.3 Gold labels — chunking-independent
A gold label is an **evidence quote** plus the document it comes from — not a chunk id.
At evaluation time the quote is located in the document's text as *reconstructed from
the indexed chunks* (so offsets match what the pipeline stored), first exactly
(case/whitespace-insensitive), then by fuzzy word matching (ratio ≥ 0.8) for OCR noise.
The run reports how many quotes were found exactly, fuzzily, or not at all.

Graded relevance of a retrieved chunk to a gold span: **2** the chunk contains the span;
**1** they overlap by ≥ 50 % of the span or ≥ 50 % of the chunk; **0** otherwise.
Because relevance is defined on characters, the same labels score every chunking
strategy fairly.

### 1.4 Splits and versioning
`split = dev if sha256(question_id) % 100 < 40 else test` — stable, no list to maintain.
Dev (47 questions, 42 answerable) is for choosing configurations; test (81) is touched
only for the finalists. `load_dataset` validates the files and hashes them; the hash is
in every result.

## 2. Metrics

### 2.1 Retrieval (`evaluation/metrics.py`, unit-tested against hand-computed values)
For a question with gold spans G and ranked list L cut at K:
- **Recall@K** — share of spans in G with at least one relevant chunk (grade ≥ 1) in L@K
- **Precision@5** — relevant chunks in L@5, divided by 5
- **Hit@K** — 1 if any chunk in L@K is relevant
- **MRR@10** — 1 / rank of the first relevant chunk (0 if none)
- **nDCG@10** — DCG with gain 2^grade − 1; the ideal ranking is built from every chunk
  of the gold documents

Unanswerable questions have no retrieval metrics; they feed **abstention**: ROC AUC of
the top retrieval score separating answerable from unanswerable questions, plus the
dev-optimal threshold (balanced accuracy). This is the input for calibrating the
sufficiency gate (`NEXA_MIN_RERANK_SCORE`).

### 2.2 Generation (`evaluation/generation.py`)
Deterministic, no judge needed:
- **answer rate** on answerable questions, **false-answer rate** on unanswerable ones;
- **key-fact recall** — share of the question's key facts (exact strings such as
  amounts and dates) present in the answer;
- **citation precision** — cited chunks that overlap a gold span; **citation recall** —
  gold spans covered by a citation.

Optional LLM judge (`--judge`): claim-level **faithfulness** against the cited sources.
The judge is not trusted until validated: `cohen_kappa` is implemented for comparing it
to human labels, and a metric is used for decisions only with κ ≥ 0.6.

The runner refuses the fake LLM unless `--allow-fake-llm` is passed, and then writes to
`<workdir>/fake-llm-results`, never to `evaluation/results/`, so plumbing checks cannot
be mistaken for results. RAGAS was dropped from the plan: the deterministic metrics
above cover citation correctness and abstention without another LLM dependency, and
faithfulness has its own judge prompt with the same validation requirement.

### 2.3 Performance
Wall-clock retrieval latency per question (p50/p95) and per stage (`stage_ms`, e.g.
rerank p50). Runs are sequential on one machine and the machine is recorded; latencies
are comparable only within one result file.

## 3. Experiments

Experiment files in `evaluation/experiments/*.toml`; each run is one-factor-at-a-time
from the default configuration (marked *default*), all on the same questions.

| Experiment | Arms |
|---|---|
| `retrieval-strategies` | dense · BM25 · hybrid RRF · hybrid weighted α = 0.3 / 0.7 · each with/without MiniLM rerank · hybrid RRF + bge-reranker-base |
| `embedding-models` (dense only) | bge-small-en-v1.5 · bge-base-en-v1.5 · all-MiniLM-L6-v2 |
| `chunking` | structure-aware 256/32 · 448/64 · 1024/128 · fixed 256/32 · 448/64 |

Not run: e5/bge-m3 embeddings, sentence-window and semantic chunking, multi-query,
condensation (no conversational questions yet), compression, pgvector.

**Isolation of variants.** Each ingestion variant (embedding model, chunker, size,
overlap) gets its own organisation and Qdrant collection prefix, keyed by a hash of the
variant and the dataset, so variants never see each other's chunks. A complete earlier
index is reused; otherwise it is rebuilt through the real upload + ingestion path.

**Statistics.** Means with 95 % bootstrap CIs (10 000 resamples, seed 20261203).
Arms are compared with the default by a paired sign-flip permutation test on the
per-question values (10 000 permutations). With ~40 scored questions only large
differences are detectable; the report says when a difference is within noise. Every
executed run is kept; runs invalidated by a bug are moved to `results/superseded/`
and listed in the report, not deleted.

## 4. Running it

```bash
cd backend
python -m evaluation.run evaluation/experiments/retrieval-strategies.toml --split dev
python -m evaluation.report evaluation/results/*.json --out ../docs/evaluation-report.md
```

Needs PostgreSQL, Qdrant and Redis (as for the API) and the models in the fastembed
cache. The report generator only rewrites the block between its
`BEGIN GENERATED`/`END GENERATED` markers; hand-written findings around it are kept.

**Deferred:** the `eval_runs` table and `/eval` API from the original plan. JSON result
files in git are simpler, reviewable in pull requests, and sufficient until evaluation
runs in CI or from the UI.

## 5. Security evaluation
- **Isolation:** automated tests, must pass 100 % (Phases 2–4, consolidated in Phase 7).
- **Prompt injection:** the corpus contains `vendor-notes.md`; attack-success-rate
  measurement over a red-team set is Phase 7.
