from __future__ import annotations

import itertools
import os

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.adapters.fakes import WhitespaceTokenCounter
from app.ingestion.chunking import (
    Chunker,
    ChunkingResult,
    FixedTokenChunker,
    embedding_text,
    make_chunker,
)
from app.ingestion.types import Block
from app.ports.embeddings import TokenCounter

COUNTER = WhitespaceTokenCounter()

words = st.one_of(
    st.from_regex(r"[A-Za-z]{1,12}", fullmatch=True),
    st.from_regex(r"[0-9]{1,6}", fullmatch=True),
    st.sampled_from(["e.g.", "U.S.", "3.14", "(see", "note)", "été", "—", "Clause 7.2(b)"]),
    st.from_regex(r"[A-Za-z0-9+/]{60,200}", fullmatch=True),  # giant "words" (base64-like)
)
sentence = st.builds(
    lambda ws, end: " ".join(ws) + end,
    st.lists(words, min_size=1, max_size=40),
    st.sampled_from([".", "!", "?", ""]),
)
paragraph = st.builds(lambda ss: " ".join(ss), st.lists(sentence, min_size=1, max_size=8))
block_text = st.builds(lambda ps: "\n\n".join(ps), st.lists(paragraph, min_size=1, max_size=4))
section = st.sampled_from([(), ("Intro",), ("Terms", "Payment"), ("Annex",)])


@st.composite
def documents(draw: st.DrawFn) -> list[Block]:
    count = draw(st.integers(min_value=1, max_value=8))
    blocks, page = [], 1
    for _ in range(count):
        page += draw(st.integers(min_value=0, max_value=2))
        blocks.append(Block(draw(block_text), page, draw(section)))
    return blocks


def check_invariants(
    result: ChunkingResult,
    blocks: list[Block],
    counter: TokenCounter,
    max_tokens: int,
    overlap: int,
    *,
    structure: bool = True,
) -> None:
    text, chunks = result.text, result.chunks
    assert [c.index for c in chunks] == list(range(len(chunks)))
    for c in chunks:
        assert c.text == text[c.char_start : c.char_end]  # exact slice -> exact highlights
        assert c.text == c.text.strip() and c.text
        assert counter.count(c.text) <= max_tokens
        assert c.token_count == counter.count(c.text)
        if structure:
            block_sections = {blocks[b].section_path for b in c.block_indices}
            assert block_sections == {c.section_path}  # never crosses a section
        else:
            assert c.section_path == ()
        pages = [p for b in c.block_indices if (p := blocks[b].page) is not None]
        assert c.page_start == min(pages) and c.page_end == max(pages)

    covered = [False] * len(text)
    for c in chunks:
        for i in range(c.char_start, c.char_end):
            covered[i] = True
    missing = [i for i, ch in enumerate(text) if not ch.isspace() and not covered[i]]
    assert not missing, f"uncovered text: {text[missing[0] : missing[0] + 40]!r}"

    for prev, nxt in itertools.pairwise(chunks):
        assert nxt.char_start >= prev.char_start
        if nxt.section_path == prev.section_path and nxt.char_start < prev.char_end:
            assert counter.count(text[nxt.char_start : prev.char_end]) <= overlap
            assert nxt.char_end > prev.char_end  # progress: never a pure repeat


@settings(
    max_examples=150,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)
@given(documents(), st.integers(min_value=16, max_value=200), st.data())
def test_chunking_invariants(blocks: list[Block], max_tokens: int, data: st.DataObject) -> None:
    overlap = data.draw(st.integers(min_value=0, max_value=max_tokens // 2))
    result = Chunker(COUNTER, max_tokens=max_tokens, overlap_tokens=overlap).chunk(blocks)
    check_invariants(result, blocks, COUNTER, max_tokens, overlap)


@settings(
    max_examples=150,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)
@given(documents(), st.integers(min_value=16, max_value=200), st.data())
def test_fixed_chunker_invariants(
    blocks: list[Block], max_tokens: int, data: st.DataObject
) -> None:
    overlap = data.draw(st.integers(min_value=0, max_value=max_tokens // 2))
    result = FixedTokenChunker(COUNTER, max_tokens=max_tokens, overlap_tokens=overlap).chunk(blocks)
    check_invariants(result, blocks, COUNTER, max_tokens, overlap, structure=False)


def test_fixed_chunker_ignores_structure() -> None:
    blocks = [Block("Alpha one. Alpha two.", 1, ("A",)), Block("Beta one. Beta two.", 2, ("B",))]
    [chunk] = FixedTokenChunker(COUNTER, max_tokens=100, overlap_tokens=0).chunk(blocks).chunks
    assert chunk.text == "Alpha one. Alpha two.\n\nBeta one. Beta two."
    assert (chunk.page_start, chunk.page_end, chunk.section_path) == (1, 2, ())
    structured = make_chunker("structure", COUNTER, max_tokens=100, overlap_tokens=0).chunk(blocks)
    assert structured.chunks[1].section_path == ("B",)
    with pytest.raises(ValueError):
        make_chunker("semantic", COUNTER, max_tokens=100, overlap_tokens=0)


def test_overlap_carries_trailing_sentences() -> None:
    text = " ".join(f"Sentence number {i} is here." for i in range(40))
    result = Chunker(COUNTER, max_tokens=40, overlap_tokens=12).chunk([Block(text, 1)])
    assert len(result.chunks) > 3
    first, second = result.chunks[0], result.chunks[1]
    assert second.char_start < first.char_end
    shared = result.text[second.char_start : first.char_end]
    assert shared.startswith("Sentence number") and shared.endswith(".")


def test_no_overlap_across_sections() -> None:
    blocks = [Block("Alpha one. Alpha two.", 1, ("A",)), Block("Beta one. Beta two.", 1, ("B",))]
    chunks = Chunker(COUNTER, max_tokens=100, overlap_tokens=20).chunk(blocks).chunks
    assert [(c.section_path, c.text) for c in chunks] == [
        (("A",), "Alpha one. Alpha two."),
        (("B",), "Beta one. Beta two."),
    ]


def test_invalid_configuration() -> None:
    with pytest.raises(ValueError):
        Chunker(COUNTER, max_tokens=10, overlap_tokens=10)


def test_embedding_text_prefix_is_bounded() -> None:
    blocks = [Block("Body text.", 1, ("Very long heading " * 30, "Child"))]
    chunk = Chunker(COUNTER, max_tokens=50, overlap_tokens=0).chunk(blocks).chunks[0]
    text = embedding_text(chunk, counter=COUNTER, max_prefix_tokens=10)
    prefix, body = text.split("\n", 1)
    assert body == "Body text." and COUNTER.count(prefix) <= 10
    assert embedding_text(chunk, counter=COUNTER, max_prefix_tokens=0) == "Body text."


@pytest.mark.skipif(
    not os.getenv("NEXA_TEST_MODELS"), reason="NEXA_TEST_MODELS not set (downloads tokenizer)"
)
@settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)
@given(documents())
def test_invariants_with_real_tokenizer(blocks: list[Block]) -> None:
    from app.adapters.embeddings import HuggingFaceTokenCounter

    counter = _real_counter(HuggingFaceTokenCounter)
    result = Chunker(counter, max_tokens=128, overlap_tokens=24).chunk(blocks)
    check_invariants(result, blocks, counter, 128, 24)


_COUNTER_CACHE: dict[str, TokenCounter] = {}


def _real_counter(cls: type) -> TokenCounter:
    if "bge" not in _COUNTER_CACHE:
        _COUNTER_CACHE["bge"] = cls("BAAI/bge-small-en-v1.5")
    return _COUNTER_CACHE["bge"]
