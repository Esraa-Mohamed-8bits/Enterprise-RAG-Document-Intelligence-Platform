from __future__ import annotations

import uuid
from decimal import Decimal

import pytest

from app.answering.intelligence import strict_schema
from app.core.errors import InvalidInputError
from app.domain.retrieval import Chunk, RetrieverKind, ScoredChunk
from app.llm.pricing import cost_usd
from app.ports.llm import LLMUsage
from app.retrieval.fusion import reciprocal_rank_fusion, weighted_fusion
from app.retrieval.hydrate import HydratedChunk
from app.retrieval.pipeline import RetrievalConfig, rerank_text
from tests.conftest import make_settings

IDS = [uuid.UUID(int=i) for i in range(1, 6)]


def _hits(ids: list[uuid.UUID], scores: list[float] | None = None) -> list[ScoredChunk]:
    scores = scores or [1.0 / (i + 1) for i in range(len(ids))]
    return [
        ScoredChunk(
            Chunk(chunk_id=cid, document_id=cid, document_version=1, org_id=cid, workspace_id=cid,
                  restricted=False, chunk_index=0, text=""),
            score, RetrieverKind.DENSE, rank + 1,
        )
        for rank, (cid, score) in enumerate(zip(ids, scores, strict=True))
    ]  # fmt: skip


def test_rrf_matches_hand_computed_values() -> None:
    a, b, c = IDS[:3]
    fused = dict(reciprocal_rank_fusion([_hits([a, b, c]), _hits([b, c])], k=60))
    assert fused[a] == pytest.approx(1 / 61)
    assert fused[b] == pytest.approx(1 / 62 + 1 / 61)
    assert fused[c] == pytest.approx(1 / 63 + 1 / 62)
    assert [cid for cid, _ in reciprocal_rank_fusion([_hits([a, b, c]), _hits([b, c])], k=60)] == [
        b,
        c,
        a,
    ]


def test_rrf_ties_are_deterministic() -> None:
    a, b = IDS[:2]
    first = reciprocal_rank_fusion([_hits([a]), _hits([b])])
    second = reciprocal_rank_fusion([_hits([b]), _hits([a])])
    assert first == second


def test_weighted_fusion() -> None:
    a, b, c = IDS[:3]
    dense = _hits([a, b], [0.9, 0.5])  # normalised: a=1, b=0
    sparse = _hits([c, b], [12.0, 4.0])  # normalised: c=1, b=0
    fused = dict(weighted_fusion(dense, sparse, dense_weight=0.7))
    assert fused == pytest.approx({a: 0.7, b: 0.0, c: 0.3})
    single = dict(weighted_fusion(_hits([a]), [], dense_weight=0.5))
    assert single == {a: 0.5}


def test_cost_calculation() -> None:
    usage = LLMUsage(
        input_tokens=5400,
        output_tokens=900,
        cache_read_input_tokens=800,
        cache_creation_input_tokens=0,
    )
    # (5400*4 + 800*0.20 + 900*20) / 1e6, the example in docs/10-costs-and-infrastructure.md
    assert cost_usd("claude-opus-5-5", usage) == Decimal("0.039760")
    write = LLMUsage(input_tokens=0, output_tokens=0, cache_creation_input_tokens=1_000_000)
    assert cost_usd("claude-opus-5-5", write) == Decimal("5.000000")  # 1.25 x input price
    assert cost_usd("fake-llm", usage) is None


def test_strict_schema_normalisation() -> None:
    schema = {
        "type": "object",
        "properties": {
            "party": {"type": "string", "description": "Counterparty"},
            "amount": {"type": "number"},
            "currency": {"type": "string", "enum": ["EUR", "USD"]},
            "dates": {"type": "array", "items": {"type": "string"}},
            "address": {"type": "object", "properties": {"city": {"type": "string"}}},
        },
    }
    strict = strict_schema(schema)
    assert strict["additionalProperties"] is False and strict["required"] == list(
        schema["properties"]
    )
    props = strict["properties"]
    assert props["party"] == {"type": ["string", "null"], "description": "Counterparty"}
    assert props["currency"]["enum"] == ["EUR", "USD", None]
    assert props["dates"] == {"type": ["array", "null"], "items": {"type": "string"}}
    assert props["address"]["additionalProperties"] is False


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "object", "properties": {}},
        {"type": "object", "properties": {"x": {"type": "date"}}},
        {"type": "object", "properties": {f"f{i}": {"type": "string"} for i in range(60)}},
        {
            "type": "object",
            "properties": {
                "a": {
                    "type": "object",
                    "properties": {
                        "b": {
                            "type": "object",
                            "properties": {
                                "c": {
                                    "type": "object",
                                    "properties": {
                                        "d": {
                                            "type": "object",
                                            "properties": {
                                                "e": {
                                                    "type": "object",
                                                    "properties": {"f": {"type": "string"}},
                                                }
                                            },
                                        }
                                    },
                                }
                            },
                        }
                    },
                }
            },
        },
    ],
)
def test_strict_schema_rejects_unsupported(schema: dict[str, object]) -> None:
    with pytest.raises(InvalidInputError):
        strict_schema(schema)


def test_retrieval_config_from_settings() -> None:
    config = RetrievalConfig.from_settings(make_settings(rerank_top_k=5), strategy="bm25")
    assert config.top_k == 5 and config.strategy == "bm25" and config.rerank_candidates == 20


def _hydrated(title: str, section: tuple[str, ...]) -> HydratedChunk:
    return HydratedChunk(
        chunk_id=IDS[0],
        document_id=IDS[1],
        document_version=1,
        workspace_id=IDS[2],
        document_title=title,
        original_filename=title,
        mime_type="text/markdown",
        chunk_index=0,
        text="The monthly fee is 22,750 EUR.",
        page_start=None,
        page_end=None,
        section_path=section,
        char_start=0,
        char_end=30,
        content_hash=b"x",
        ocr_confidence=None,
        injection_flags=(),
        token_count=8,
    )


def test_rerank_text_carries_document_context() -> None:
    sectioned = _hydrated("contract-nx-2024-004.md", ("Supply Agreement NX-2024-004", "Fees"))
    assert (
        rerank_text(sectioned)
        == "contract-nx-2024-004.md: Supply Agreement NX-2024-004 > Fees\nThe monthly fee is 22,750 EUR."
    )
    assert rerank_text(_hydrated("notes.txt", ())) == "notes.txt\nThe monthly fee is 22,750 EUR."
