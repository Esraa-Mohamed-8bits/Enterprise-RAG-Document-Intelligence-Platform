# Evaluation Report — Phase 5

Retrieval evaluation of NexaDocs on the synthetic `tallis-synth/v1` dataset (35
documents, 128 questions; method in [08-evaluation-plan.md](08-evaluation-plan.md)).
Every number in this report comes from a result file in `backend/evaluation/results/`.
The tables between the `GENERATED` markers are written by `python -m evaluation.report`;
the text around them is hand-written and only quotes those files.

**Scope.** Retrieval only. Answer generation was **not** evaluated: no Anthropic API
key was available in the build environment, and the runner refuses to report fake-LLM
output. The generation metrics (`evaluation/generation.py`) are implemented and tested
but have no results yet.

## Summary

| Decision | Outcome | Evidence |
|---|---|---|
| Retrieval default | **Keep hybrid RRF + MiniLM-L-6 reranking** | Best or tied on every headline metric on the test split; the only cheap configuration whose top score separates unanswerable questions (AUC 0.852 test) |
| Reranker context | **Fixed a bug**: the cross-encoder now sees document title + section path | Pre-fix reranking *lowered* Recall@5 from 0.957 (hybrid RRF) to 0.763; after the fix 0.933 (dev) |
| bge-reranker-base | Not the default | Not significantly better on retrieval (test ΔRecall@5 +0.014, p = 0.49), ~6× slower on CPU (rerank p50 1 200 ms vs 197 ms). Better abstention signal (AUC 0.921 vs 0.852 test): revisit with GPU inference |
| Embedding model | **Keep bge-small-en-v1.5** | bge-base: same Recall@5, higher MRR@10 (+0.068) but not significant (p = 0.17) at 1.5× dense-search latency. all-MiniLM-L6-v2 is clearly worse (Recall@5 −0.271, p < 0.001) |
| Chunking | **Keep structure-aware 448/64; experiment inconclusive** | The corpus has no document longer than 140 words, so chunk size changes nothing (see Findings) |
| Sufficiency gate | **Stays off** (`NEXA_MIN_RERANK_SCORE` unset) | The best threshold moves from 3.36 (dev) to 4.23 (test) with only 5 / 10 unanswerable questions; not calibratable yet |
| GraphRAG | **Not built** | Relationship questions are the weakest category (Recall@5 0.33 on test) but n = 3 test / 4 dev; too few to justify or to measure a new module. Requires a larger relationship set first |

## Findings

### 1. The evaluation found a reranking bug
The first run of `retrieval-strategies` (kept at
`results/superseded/retrieval-strategies-dev-20261203T133119Z.json`) showed that adding
the cross-encoder **hurt** retrieval: hybrid RRF alone had Recall@5 0.957 and MRR@10
0.976, the default with MiniLM reranking 0.763 and 0.731, and bge-reranker-base did no
better (0.743 / 0.694). Reranking should not do that.

Of the 16 dev questions where the reranked default did worse than hybrid RRF alone, 12
were about the ten generated contracts, whose clauses are worded identically apart from names and numbers. The embedder sees
each chunk with its document title and section path (`embedding_text`), but the
reranker was given the bare chunk text — so for "What is the monthly fee in contract
NX-2024-004?" the fee clauses of all ten contracts looked the same to it, and it
reordered them arbitrarily. The fix (`rerank_text` in `app/retrieval/pipeline.py`, unit
test `test_rerank_text_carries_document_context`) gives the cross-encoder
`"<title>: <section path>\n<text>"`. After the fix the default reaches Recall@5 0.933 and
MRR@10 0.980 on dev. This is the most useful outcome of the phase: unit tests covered
the reranker's mechanics but could not have caught a relevance regression.

### 2. Retrieval strategies are close on this corpus
On the test split (71 scored questions) every configuration has Recall@5 between 0.937
and 0.965 and none differs significantly from the default on Recall@5. The default has
the highest MRR@10 among the CPU-cheap options. **Dense-only ranks worse** on both splits
(test ΔMRR@10 −0.095, p = 0.004; ΔnDCG@10 −0.072, p = 0.001): it finds the evidence but
ranks it lower, mostly on identifier questions where exact tokens matter (test MRR@10
0.708 vs 1.000 for the default). BM25 alone is
statistically tied with the default — expected, because questions and documents were
written by the same author and share vocabulary (a known bias of this dataset). On real
user queries we expect the dense side of the hybrid to matter more; this dataset cannot
show it.

### 3. Abstention needs the reranker
For a sufficiency gate the top retrieval score must separate answerable from
unanswerable questions. Without reranking the score is useless: single-retriever runs
fuse one ranked list, so the top score is always 1/61 (AUC exactly 0.5), and hybrid
fusion scores reach only AUC 0.64 (test). The MiniLM logit gives AUC 0.819 (dev) /
0.852 (test); bge-reranker-base 0.976 / 0.921. But the balanced-accuracy-optimal
threshold is unstable between splits (MiniLM 3.36 → 4.23; bge 0.60 → −0.97), and it
rests on 5 and 10 unanswerable questions. The gate therefore stays off; abstention is
left to the model's `insufficient` status and the citation validator.

### 4. Chunking: inconclusive by construction
The three structure-aware sizes give identical retrieval metrics because they produce
identical chunks (164 for all three): every section, and every document (largest 140
words, whole corpus 2 923 words), is below 256 tokens. The fixed-window chunker
therefore emits one chunk per document (35 chunks); its higher Recall@5 (+0.038,
p = 0.26) just means "the whole document was retrieved", and it doubles rerank latency
because each candidate is a whole document. **No chunking conclusion can be drawn from
this dataset.** A v2 dataset needs long documents (policies and contracts of several
thousand words) before this experiment means anything.

### 5. Category results and the GraphRAG gate
Identifier, single-hop, table/numeric and conflict questions are near ceiling (Recall@5
0.88–1.00 on test for every finalist). The weak categories are **relationship**
(0.33 for the default on test, 0.30 dev) and **multi_doc** (0.67 test). Both need
evidence from several documents in the top 5, which a per-question top-5 rarely holds
for 3+ hops. bge-reranker-base does somewhat better (0.50 / 0.83), as does BM25 on
relationship (0.67) — so part of the gap is ranking, not missing graph structure. With
seven relationship questions in total, no decision to build GraphRAG (or to reject it
permanently) is defensible; the plan's ship criterion (significant improvement on
relationship questions) cannot be tested at this n.

## Limitations
- **Small, synthetic, single-author dataset.** 128 questions (47 dev / 81 test), 35
  short documents. Question wording overlaps the evidence more than real queries would,
  which favours BM25. Confidence intervals are wide; only large effects are detectable.
- **Ceiling effects.** Recall@5 above 0.93 for most arms leaves little room to separate
  them.
- **No generation results.** Faithfulness, citation correctness and false-answer rate
  need a live LLM; the judge is implemented but unvalidated against human labels.
- **One annotator**, no inter-annotator agreement; no conversational questions, so
  follow-up condensation and multi-query were not evaluated.
- **Latency** is single-machine CPU (4 vCPU), measured sequentially, and comparable only
  within one result file.
- **Recorded git SHA.** The runs before this report recorded the SHA at the *end* of the
  run; runs that spanned a commit show the later SHA. The application code is identical
  across `f497bc0`..`a611bb0`, so the attributions hold; the runner now records
  provenance at the start.

## Next steps
1. Dataset v2: long documents, ≥ 30 relationship and multi-document questions, ≥ 30
   unanswerable questions, conversational follow-ups, a second annotator.
2. Re-run chunking and calibrate the sufficiency gate on v2.
3. Run `evaluation.generation` with a live model; validate the judge (κ ≥ 0.6) on ~60
   human-labelled answers before using faithfulness for decisions.
4. Re-test bge-reranker-base with GPU inference (Phase 8 infrastructure).

## Results

<!-- BEGIN GENERATED: python -m evaluation.report -->

### chunking — `dev` split

Chunking strategy and size with the default retrieval (bge-small, hybrid RRF, MiniLM reranking). 1024-token chunks exceed bge-small's 512-token input and are truncated when embedded.

- Result file: `chunking-dev-20261203T133720Z.json`
- Dataset: tallis-synth v1 (hash `a9ad5853d15ff81b`), 47 questions, 42 answerable
- Code: git `84d96854c9` (uncommitted changes); run 2026-12-03T13:37:20Z
- Machine: Intel(R) Xeon(R) Processor @ 2.10GHz, 4 CPUs, Python 3.13.18; fastembed 0.9.1, onnxruntime 1.32.0, qdrant-client 1.20.0, pypdf 7.2.0, pytesseract 0.3.13

| Run | Recall@1 | Recall@5 | Recall@10 | MRR@10 | nDCG@10 | p50 latency |
|---|---|---|---|---|---|---|
| structure-448/64 (default) | 0.906 | 0.933 [0.860, 0.988] | 0.957 | 0.980 [0.940, 1.000] | 0.952 [0.902, 0.991] | 231 ms |
| structure-256/32 | 0.906 | 0.933 [0.860, 0.988] | 0.957 | 0.980 [0.940, 1.000] | 0.952 [0.902, 0.991] | 220 ms |
| structure-1024/128 | 0.906 | 0.933 [0.860, 0.988] | 0.957 | 0.980 [0.940, 1.000] | 0.952 [0.902, 0.991] | 216 ms |
| fixed-256/32 | 0.913 | 0.971 [0.919, 1.000] | 0.988 | 0.967 [0.913, 1.000] | 0.970 [0.924, 0.998] | 453 ms |
| fixed-448/64 | 0.913 | 0.971 [0.919, 1.000] | 0.988 | 0.967 [0.913, 1.000] | 0.970 [0.924, 0.998] | 441 ms |

Means with 95 % bootstrap intervals in brackets.

Paired differences against **structure-448/64 (default)** (same questions; 95 % bootstrap interval; two-sided sign-flip permutation p-value; `*` = p < 0.05, uncorrected for multiple comparisons):

| Run | Δ Recall@5 | Δ MRR@10 | Δ nDCG@10 |
|---|---|---|---|
| structure-256/32 | +0.000 [+0.000, +0.000], p=1.000 | +0.000 [+0.000, +0.000], p=1.000 | +0.000 [+0.000, +0.000], p=1.000 |
| structure-1024/128 | +0.000 [+0.000, +0.000], p=1.000 | +0.000 [+0.000, +0.000], p=1.000 | +0.000 [+0.000, +0.000], p=1.000 |
| fixed-256/32 | +0.038 [+0.000, +0.086], p=0.255 | -0.013 [-0.038, +0.000], p=0.493 | +0.018 [-0.010, +0.050], p=0.379 |
| fixed-448/64 | +0.038 [+0.000, +0.086], p=0.255 | -0.013 [-0.038, +0.000], p=0.493 | +0.018 [-0.010, +0.050], p=0.379 |

Per category for **structure-448/64 (default)** (small n: read as indicative only):

| Category | n | Recall@5 | MRR@10 | nDCG@10 |
|---|---|---|---|---|
| identifier | 17 | 1.000 | 1.000 | 1.000 |
| multi_doc | 2 | 1.000 | 1.000 | 1.000 |
| relationship | 4 | 0.300 | 0.792 | 0.497 |
| single_hop | 17 | 1.000 | 1.000 | 1.000 |
| table_numeric | 2 | 1.000 | 1.000 | 1.000 |

Gold evidence located in the indexed text: 52 exactly, 0 by fuzzy matching, 0 not found (excluded).

Separating answerable from unanswerable questions by the top retrieval score (the signal a sufficiency gate would use; rerank logit when reranking, fused score otherwise):

| Run | AUC | Best threshold | Balanced accuracy | n (ans / unans) |
|---|---|---|---|---|
| structure-448/64 (default) | 0.819 | 3.361 | 0.752 | 42 / 5 |
| structure-256/32 | 0.814 | 7.357 | 0.750 | 42 / 5 |
| structure-1024/128 | 0.814 | 7.357 | 0.750 | 42 / 5 |
| fixed-256/32 | 0.810 | 3.335 | 0.817 | 42 / 5 |
| fixed-448/64 | 0.810 | 3.335 | 0.817 | 42 / 5 |

### embedding-models — `dev` split

Embedding model comparison with dense-only retrieval (no BM25, no reranking) to isolate the model; structure-aware 448/64 chunks.

- Result file: `embedding-models-dev-20261203T133321Z.json`
- Dataset: tallis-synth v1 (hash `a9ad5853d15ff81b`), 47 questions, 42 answerable
- Code: git `dca1f4e8f6` (uncommitted changes); run 2026-12-03T13:33:21Z
- Machine: Intel(R) Xeon(R) Processor @ 2.10GHz, 4 CPUs, Python 3.13.18; fastembed 0.9.1, onnxruntime 1.32.0, qdrant-client 1.20.0, pypdf 7.2.0, pytesseract 0.3.13

| Run | Recall@1 | Recall@5 | Recall@10 | MRR@10 | nDCG@10 | p50 latency |
|---|---|---|---|---|---|---|
| bge-small-en-v1.5 (default) | 0.675 | 0.969 [0.919, 1.000] | 0.969 | 0.845 [0.762, 0.921] | 0.865 [0.794, 0.928] | 21 ms |
| bge-base-en-v1.5 | 0.787 | 0.969 [0.919, 1.000] | 0.969 | 0.913 [0.844, 0.972] | 0.912 [0.849, 0.967] | 32 ms |
| all-MiniLM-L6-v2 | 0.532 | 0.698 [0.560, 0.829] | 0.889 | 0.663 [0.538, 0.783] | 0.701 [0.595, 0.802] | 16 ms |

Means with 95 % bootstrap intervals in brackets.

Paired differences against **bge-small-en-v1.5 (default)** (same questions; 95 % bootstrap interval; two-sided sign-flip permutation p-value; `*` = p < 0.05, uncorrected for multiple comparisons):

| Run | Δ Recall@5 | Δ MRR@10 | Δ nDCG@10 |
|---|---|---|---|
| bge-base-en-v1.5 | +0.000 [-0.036, +0.036], p=1.000 | +0.068 [-0.021, +0.161], p=0.166 | +0.047 [-0.019, +0.114], p=0.176 |
| all-MiniLM-L6-v2 | -0.271 [-0.405, -0.147], p=0.000 * | -0.183 [-0.296, -0.070], p=0.004 * | -0.164 [-0.256, -0.075], p=0.001 * |

Per category for **bge-small-en-v1.5 (default)** (small n: read as indicative only):

| Category | n | Recall@5 | MRR@10 | nDCG@10 |
|---|---|---|---|---|
| identifier | 17 | 1.000 | 0.691 | 0.770 |
| multi_doc | 2 | 1.000 | 1.000 | 1.000 |
| relationship | 4 | 0.675 | 0.812 | 0.652 |
| single_hop | 17 | 1.000 | 0.971 | 0.978 |
| table_numeric | 2 | 1.000 | 1.000 | 1.000 |

Gold evidence located in the indexed text: 52 exactly, 0 by fuzzy matching, 0 not found (excluded).

Separating answerable from unanswerable questions by the top retrieval score (the signal a sufficiency gate would use; rerank logit when reranking, fused score otherwise):

| Run | AUC | Best threshold | Balanced accuracy | n (ans / unans) |
|---|---|---|---|---|
| bge-small-en-v1.5 (default) | 0.500 | 0.01639 | 0.500 | 42 / 5 |
| bge-base-en-v1.5 | 0.500 | 0.01639 | 0.500 | 42 / 5 |
| all-MiniLM-L6-v2 | 0.500 | 0.01639 | 0.500 | 42 / 5 |

### finalists — `test` split

Held-out test split: the default and the arms that were competitive on dev (chosen from retrieval-strategies-dev). Dense and BM25 alone are kept as reference points.

- Result file: `finalists-test-20261203T133923Z.json`
- Dataset: tallis-synth v1 (hash `a9ad5853d15ff81b`), 81 questions, 71 answerable
- Code: git `a611bb06ef`; run 2026-12-03T13:39:23Z
- Machine: Intel(R) Xeon(R) Processor @ 2.10GHz, 4 CPUs, Python 3.13.18; fastembed 0.9.1, onnxruntime 1.32.0, qdrant-client 1.20.0, pypdf 7.2.0, pytesseract 0.3.13

| Run | Recall@1 | Recall@5 | Recall@10 | MRR@10 | nDCG@10 | p50 latency |
|---|---|---|---|---|---|---|
| hybrid-rrf+minilm (default) | 0.908 | 0.951 [0.901, 0.986] | 0.965 | 0.957 [0.909, 0.993] | 0.950 [0.903, 0.986] | 228 ms |
| dense | 0.761 | 0.937 [0.880, 0.979] | 0.965 | 0.863 [0.793, 0.925] | 0.878 [0.821, 0.930] | 19 ms |
| bm25 | 0.880 | 0.951 [0.901, 0.986] | 0.958 | 0.950 [0.901, 0.987] | 0.939 [0.891, 0.979] | 11 ms |
| hybrid-rrf | 0.831 | 0.951 [0.901, 0.986] | 0.972 | 0.920 [0.865, 0.966] | 0.924 [0.878, 0.963] | 25 ms |
| hybrid-weighted-0.7 | 0.859 | 0.951 [0.901, 0.986] | 0.965 | 0.936 [0.885, 0.979] | 0.934 [0.887, 0.973] | 22 ms |
| hybrid-rrf+bge-reranker-base | 0.894 | 0.965 [0.930, 0.993] | 0.972 | 0.968 [0.932, 0.993] | 0.954 [0.918, 0.984] | 1239 ms |

Means with 95 % bootstrap intervals in brackets.

Paired differences against **hybrid-rrf+minilm (default)** (same questions; 95 % bootstrap interval; two-sided sign-flip permutation p-value; `*` = p < 0.05, uncorrected for multiple comparisons):

| Run | Δ Recall@5 | Δ MRR@10 | Δ nDCG@10 |
|---|---|---|---|
| dense | -0.014 [-0.042, +0.000], p=1.000 | -0.095 [-0.156, -0.038], p=0.004 * | -0.072 [-0.118, -0.030], p=0.001 * |
| bm25 | +0.000 [-0.042, +0.042], p=1.000 | -0.007 [-0.055, +0.038], p=0.748 | -0.010 [-0.051, +0.026], p=0.631 |
| hybrid-rrf | +0.000 [+0.000, +0.000], p=1.000 | -0.037 [-0.079, +0.001], p=0.115 | -0.026 [-0.057, +0.002], p=0.094 |
| hybrid-weighted-0.7 | +0.000 [+0.000, +0.000], p=1.000 | -0.021 [-0.049, +0.007], p=0.377 | -0.016 [-0.038, +0.003], p=0.128 |
| hybrid-rrf+bge-reranker-base | +0.014 [+0.000, +0.035], p=0.491 | +0.010 [-0.023, +0.049], p=0.655 | +0.005 [-0.018, +0.031], p=0.740 |

Per category for **hybrid-rrf+minilm (default)** (small n: read as indicative only):

| Category | n | Recall@5 | MRR@10 | nDCG@10 |
|---|---|---|---|---|
| conflict | 3 | 1.000 | 1.000 | 0.959 |
| identifier | 23 | 1.000 | 1.000 | 1.000 |
| multi_doc | 3 | 0.667 | 0.704 | 0.701 |
| relationship | 3 | 0.333 | 0.283 | 0.276 |
| single_hop | 31 | 0.984 | 1.000 | 0.988 |
| table_numeric | 8 | 1.000 | 1.000 | 1.000 |

Gold evidence located in the indexed text: 81 exactly, 0 by fuzzy matching, 0 not found (excluded).

Separating answerable from unanswerable questions by the top retrieval score (the signal a sufficiency gate would use; rerank logit when reranking, fused score otherwise):

| Run | AUC | Best threshold | Balanced accuracy | n (ans / unans) |
|---|---|---|---|---|
| hybrid-rrf+minilm (default) | 0.852 | 4.226 | 0.830 | 71 / 10 |
| dense | 0.500 | 0.01639 | 0.500 | 71 / 10 |
| bm25 | 0.500 | 0.01639 | 0.500 | 71 / 10 |
| hybrid-rrf | 0.640 | 0.03279 | 0.651 | 71 / 10 |
| hybrid-weighted-0.7 | 0.630 | 0.9836 | 0.644 | 71 / 10 |
| hybrid-rrf+bge-reranker-base | 0.921 | -0.9719 | 0.936 | 71 / 10 |

### retrieval-strategies — `dev` split

Dense vs BM25 vs hybrid fusion, with and without cross-encoder reranking (bge-small, structure-aware 448/64 chunks).

- Result file: `retrieval-strategies-dev-20261203T133546Z.json`
- Dataset: tallis-synth v1 (hash `a9ad5853d15ff81b`), 47 questions, 42 answerable
- Code: git `84d96854c9`; run 2026-12-03T13:35:46Z
- Machine: Intel(R) Xeon(R) Processor @ 2.10GHz, 4 CPUs, Python 3.13.18; fastembed 0.9.1, onnxruntime 1.32.0, qdrant-client 1.20.0, pypdf 7.2.0, pytesseract 0.3.13

| Run | Recall@1 | Recall@5 | Recall@10 | MRR@10 | nDCG@10 | p50 latency |
|---|---|---|---|---|---|---|
| hybrid-rrf+minilm (default) | 0.906 | 0.933 [0.860, 0.988] | 0.957 | 0.980 [0.940, 1.000] | 0.952 [0.902, 0.991] | 210 ms |
| dense | 0.675 | 0.969 [0.919, 1.000] | 0.969 | 0.845 [0.762, 0.921] | 0.865 [0.794, 0.928] | 19 ms |
| bm25 | 0.913 | 0.941 [0.879, 0.988] | 0.941 | 0.988 [0.964, 1.000] | 0.950 [0.898, 0.991] | 10 ms |
| hybrid-rrf | 0.870 | 0.957 [0.902, 1.000] | 0.957 | 0.976 [0.940, 1.000] | 0.942 [0.894, 0.981] | 27 ms |
| hybrid-weighted-0.3 | 0.917 | 0.941 [0.879, 0.988] | 0.957 | 1.000 [1.000, 1.000] | 0.958 [0.913, 0.991] | 24 ms |
| hybrid-weighted-0.7 | 0.894 | 0.969 [0.919, 1.000] | 0.969 | 0.988 [0.964, 1.000] | 0.963 [0.918, 0.996] | 26 ms |
| dense+minilm | 0.906 | 0.933 [0.860, 0.988] | 0.969 | 0.980 [0.940, 1.000] | 0.957 [0.908, 0.996] | 219 ms |
| hybrid-rrf+bge-reranker-base | 0.906 | 0.957 [0.902, 1.000] | 0.957 | 0.988 [0.964, 1.000] | 0.958 [0.908, 0.997] | 1153 ms |

Means with 95 % bootstrap intervals in brackets.

Paired differences against **hybrid-rrf+minilm (default)** (same questions; 95 % bootstrap interval; two-sided sign-flip permutation p-value; `*` = p < 0.05, uncorrected for multiple comparisons):

| Run | Δ Recall@5 | Δ MRR@10 | Δ nDCG@10 |
|---|---|---|---|
| dense | +0.036 [+0.000, +0.095], p=0.491 | -0.135 [-0.228, -0.046], p=0.006 * | -0.087 [-0.155, -0.023], p=0.012 * |
| bm25 | +0.008 [-0.048, +0.071], p=1.000 | +0.008 [-0.036, +0.060], p=1.000 | -0.002 [-0.030, +0.028], p=1.000 |
| hybrid-rrf | +0.024 [+0.000, +0.071], p=1.000 | -0.004 [-0.048, +0.048], p=1.000 | -0.010 [-0.044, +0.022], p=0.623 |
| hybrid-weighted-0.3 | +0.008 [-0.048, +0.071], p=1.000 | +0.020 [+0.000, +0.060], p=1.000 | +0.006 [-0.013, +0.031], p=1.000 |
| hybrid-weighted-0.7 | +0.036 [+0.000, +0.095], p=0.491 | +0.008 [-0.036, +0.060], p=1.000 | +0.011 [-0.018, +0.043], p=0.491 |
| dense+minilm | +0.000 [+0.000, +0.000], p=1.000 | +0.000 [+0.000, +0.000], p=1.000 | +0.005 [+0.000, +0.016], p=1.000 |
| hybrid-rrf+bge-reranker-base | +0.024 [+0.000, +0.071], p=1.000 | +0.008 [-0.036, +0.060], p=1.000 | +0.005 [-0.016, +0.032], p=1.000 |

Per category for **hybrid-rrf+minilm (default)** (small n: read as indicative only):

| Category | n | Recall@5 | MRR@10 | nDCG@10 |
|---|---|---|---|---|
| identifier | 17 | 1.000 | 1.000 | 1.000 |
| multi_doc | 2 | 1.000 | 1.000 | 1.000 |
| relationship | 4 | 0.300 | 0.792 | 0.497 |
| single_hop | 17 | 1.000 | 1.000 | 1.000 |
| table_numeric | 2 | 1.000 | 1.000 | 1.000 |

Gold evidence located in the indexed text: 52 exactly, 0 by fuzzy matching, 0 not found (excluded).

Separating answerable from unanswerable questions by the top retrieval score (the signal a sufficiency gate would use; rerank logit when reranking, fused score otherwise):

| Run | AUC | Best threshold | Balanced accuracy | n (ans / unans) |
|---|---|---|---|---|
| hybrid-rrf+minilm (default) | 0.819 | 3.361 | 0.752 | 42 / 5 |
| dense | 0.500 | 0.01639 | 0.500 | 42 / 5 |
| bm25 | 0.500 | 0.01639 | 0.500 | 42 / 5 |
| hybrid-rrf | 0.369 | 0.03125 | 0.500 | 42 / 5 |
| hybrid-weighted-0.3 | 0.369 | 0.9004 | 0.500 | 42 / 5 |
| hybrid-weighted-0.7 | 0.369 | 0.9027 | 0.500 | 42 / 5 |
| dense+minilm | 0.819 | 3.361 | 0.752 | 42 / 5 |
| hybrid-rrf+bge-reranker-base | 0.976 | 0.5997 | 0.976 | 42 / 5 |

<!-- END GENERATED -->

### Superseded runs
| File | Reason |
|---|---|
| `superseded/retrieval-strategies-dev-20261203T133119Z.json` | Run before the reranker-context fix; kept as the evidence for Finding 1 |
