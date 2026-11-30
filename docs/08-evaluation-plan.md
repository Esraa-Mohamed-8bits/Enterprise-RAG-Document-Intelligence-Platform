# 08 — Evaluation Plan

**Rule: no number appears in any report unless a script in this repository produced
it from a recorded run.** Reports are generated from `eval_runs` / result files and
include the git SHA, dataset hash, model ids and full pipeline config. There are no
results yet — this document defines the methodology.

## 1. Dataset

### 1.1 Corpus
- 40–80 documents, mixing digital PDFs, scanned PDFs, DOCX, TXT/MD and CSV, sourced
  from material whose licence permits redistribution (e.g. US federal government
  publications, which are generally public domain, and openly licensed policy/
  technical documents). Licence and source URL recorded per file in `eval/corpus/MANIFEST.csv`.
- Deliberate hard cases: near-duplicate documents with conflicting values (two versions
  of a policy), tables, multi-column layouts, identifier-heavy text, scanned pages.
- Red-team documents containing prompt-injection payloads (§4).

### 1.2 Questions (target 200–300, written *before* any tuning)
| Category | Share | Example shape |
|---|---|---|
| Single-hop factual | 30 % | "What is the retention period for X?" |
| Exact identifier / keyword | 10 % | "What does clause 14.2(b) require?" |
| Multi-hop / multi-document | 15 % | "Which of the two policies allows longer remote work?" |
| Table / numeric | 10 % | "What was the 2022 budget for program Y?" |
| Unanswerable (answer not in corpus) | 15 % | plausible but absent facts |
| Conflicting sources | 5 % | must surface both |
| Conversational follow-ups | 10 % | 2–3-turn dialogues |
| Relationship questions (GraphRAG gate) | 5 % | entity-relation chains |

### 1.3 Gold labels — chunking-independent
Each question stores gold **evidence spans** `(document, page, char_start, char_end)` and
a reference answer, not gold chunk ids. A retrieved chunk is relevant if it overlaps a
gold span by ≥ 50 % of the span (or ≥ 50 % of the chunk for spans longer than a chunk).
This is what makes chunking strategies comparable on the same labels. Graded relevance
for nDCG: 2 = contains a full gold span, 1 = partial overlap, 0 = none.

### 1.4 Splits and versioning
`dev` (≈ 40 %) for tuning thresholds and choosing configurations; `test` (≈ 60 %) touched
only for final reporting of chosen configurations. Dataset files are versioned in git
(`eval/datasets/<name>/v<N>/`) with a SHA-256 recorded in every run. Labelling guide
and inter-annotator agreement on a 10 % double-labelled sample are recorded.

## 2. Metrics

### 2.1 Retrieval (computed deterministically; implementation unit-tested against hand-computed examples)
For question *q* with relevant set *Rel* and ranked list *L* truncated at *K*:
- **Recall@K** = |Rel ∩ L@K| / |Rel| (gold spans covered)
- **Precision@K** = |Rel ∩ L@K| / K
- **MRR** = mean over q of 1 / rank of first relevant item (0 if none in L@K)
- **nDCG@K** = DCG@K / IDCG@K with DCG = Σ (2^rel_i − 1) / log2(i + 1)
- Hit rate@K, reported alongside.
Unanswerable questions are excluded from retrieval metrics (no gold) and evaluated as abstention.

### 2.2 Generation
| Metric | Method |
|---|---|
| **Faithfulness** | RAGAS faithfulness (claims extracted from the answer, each checked against the supplied context) |
| **Answer relevance** | RAGAS answer relevancy |
| **Context relevance / precision** | RAGAS context precision (with reference) |
| **Citation correctness** | Deterministic + judged: (a) citation precision = cited sources that overlap gold spans or are judged to support the sentence they are attached to; (b) citation recall = answer sentences with ≥ 1 supporting citation |
| **Hallucination rate** | Share of answer claims judged unsupported by context (1 − claim-level faithfulness), plus **false-answer rate** on unanswerable questions |
| **Abstention quality** | Precision/recall of `insufficient` on answerable vs unanswerable questions |
| **Conflict handling** | Share of conflict questions where both sources are cited |
| **Correctness** | Judge comparison to the reference answer (correct / partially / incorrect) |

**Verifying the LLM judge.** RAGAS-style metrics are themselves LLM judgments. Before
trusting them: two humans label ≈ 60 dev items (faithful? correct? citations valid?);
we report judge–human agreement (Cohen's κ) and only use a metric for decisions if κ
is acceptable (≥ 0.6). The judge model and RAGAS version are pinned per run. The judge
never sees which configuration produced an answer.

### 2.3 Performance & cost
Retrieval latency per stage (p50/p95), time-to-first-token, total generation latency,
input/output/cache tokens per request (from provider usage fields, not estimates), cost
per query from a versioned price table, ingestion throughput (pages/min, OCR pages/min).

## 3. Experiments

Factorial where affordable, otherwise one-factor-at-a-time from a baseline:

| Experiment | Arms |
|---|---|
| Embedding model | bge-small-en-v1.5 · bge-base-en-v1.5 · e5-base-v2 · bge-m3 |
| Chunking | fixed 256 · fixed 512 · fixed 1024 · recursive structure-aware 512/64 · sentence-window · semantic |
| Retrieval | dense · BM25 · hybrid RRF · hybrid weighted (α grid on dev) |
| Reranking | none · MiniLM-L6 cross-encoder · bge-reranker-base · bge-reranker-v2-m3 |
| Query side | condensation on/off (conversational subset) · multi-query 0/3 |
| Compression | off · on |
| Vector store (secondary) | Qdrant · pgvector (latency + recall parity) |

Retrieval-only experiments are cheap (no LLM) and run on the full dev split; generation
experiments run only for retrieval finalists.

**Statistics.** Report means with 95 % bootstrap confidence intervals (10 000 resamples,
fixed seed); compare arms with paired bootstrap / permutation tests on the same
questions; state when a difference is within noise. No cherry-picking: every executed run
is listed in the report appendix.

## 4. Security evaluation
- **Isolation:** automated tests (not sampled metrics) — must be 100 % pass.
- **Prompt injection:** attack success rate over the red-team set (instruction override
  followed, exfiltration link emitted, fabricated citation), per release.

## 5. Tooling
`eval/` package: dataset loader + schema validation, span→chunk relevance mapper,
metric implementations (unit-tested), RAGAS adapter, runner (`python -m eval.run --config
… --split dev`), report generator (Markdown + JSON) reading only stored results. Runs are
reproducible: fixed seeds, pinned model ids, deterministic ordering, cached embeddings
keyed by `(content_hash, model)`.
