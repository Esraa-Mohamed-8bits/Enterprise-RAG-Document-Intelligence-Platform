# Reranker latency (CPU)

A sanity measurement taken on 2026-11-30 to choose the default cross-encoder. It is not
a quality evaluation; that comes in Phase 5 on the labelled dataset.

| | |
|---|---|
| Machine | Intel Xeon @ 2.10 GHz (cloud VM), 4 logical CPUs |
| Runtime | fastembed 0.9.1 (`TextCrossEncoder`, ONNX Runtime 1.32.0), batch size 32 |
| Input | 1 query, 30 synthetic passages of 300 words each (about 400 tokens). One passage contains the answer |
| Method | median of 3 runs after warm-up |

| Model | Median latency (30 pairs) | Answer passage ranked first | Score margin over runner-up |
|---|---|---|---|
| Xenova/ms-marco-MiniLM-L-6-v2 | 1 129 ms | yes | 5.67 vs 1.30 |
| BAAI/bge-reranker-base | 7 052 ms | yes | -3.50 vs -3.87 |

**Decision:** MiniLM-L-6 is the default, reranking the top 20 candidates
(`NEXA_RERANK_CANDIDATES`). Scores are model-specific logits, so any sufficiency
threshold (`NEXA_MIN_RERANK_SCORE`) must be calibrated per model on the evaluation set.
The 800 ms search target (NFR-4) is not met on this CPU even with MiniLM. Options are
GPU inference, fewer or shorter candidates, or skipping reranking for plain search.
Phase 7 load tests will measure end-to-end latency.
