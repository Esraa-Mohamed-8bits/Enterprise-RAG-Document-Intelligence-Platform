"""Structure-aware recursive chunking.

The cleaned blocks are joined into one document text (blocks separated by a blank
line). Every chunk is an exact slice of that text, so ``chunk.text ==
document_text[char_start:char_end]`` and highlights in the citation viewer are exact.

Algorithm:
1. Group consecutive blocks by ``section_path``; chunks never cross a section.
2. Split each section into *units*: sentences (paragraph boundaries preserved);
   a sentence longer than the budget is split into word windows, and a "word"
   longer than the budget (e.g. a base64 blob) into character windows.
3. Pack units greedily up to ``max_tokens`` (measured with the embedding model's
   tokenizer on the exact chunk text). Each new chunk starts with the trailing
   units of the previous one, up to ``overlap_tokens``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

from app.ingestion.types import Block
from app.ports.embeddings import TokenCounter

BLOCK_SEPARATOR = "\n\n"
_SENTENCE_END = re.compile(r"(?<=[.!?])[\"')\]]*\s+(?=[\"'(\[]?[A-Z0-9])|\n+")
_WORD = re.compile(r"\S+")


@dataclass(frozen=True, slots=True)
class TextChunk:
    index: int
    text: str
    char_start: int
    char_end: int
    token_count: int
    page_start: int | None
    page_end: int | None
    section_path: tuple[str, ...]
    block_indices: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class _Unit:
    start: int
    end: int
    tokens: int
    page: int | None
    block: int


@dataclass(frozen=True, slots=True)
class ChunkingResult:
    text: str
    chunks: list[TextChunk]


def _spans(text: str, pattern: re.Pattern[str]) -> Iterator[tuple[int, int]]:
    """Split ``text`` on ``pattern`` into non-empty (start, end) spans, trimmed of whitespace."""
    position = 0
    for match in pattern.finditer(text):
        yield from _trim(text, position, match.start())
        position = match.end()
    yield from _trim(text, position, len(text))


def _trim(text: str, start: int, end: int) -> Iterator[tuple[int, int]]:
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    if end > start:
        yield start, end


class Chunker:
    def __init__(self, counter: TokenCounter, *, max_tokens: int, overlap_tokens: int) -> None:
        if overlap_tokens >= max_tokens:
            raise ValueError("overlap_tokens must be smaller than max_tokens")
        self.counter = counter
        self.max_tokens = max_tokens
        self.overlap_tokens = overlap_tokens

    # -- units ---------------------------------------------------------------------

    def _split_oversized(self, text: str, start: int, end: int) -> Iterator[tuple[int, int]]:
        """Word windows (or character windows for giant words) that fit the budget."""
        words = [(start + m.start(), start + m.end()) for m in _WORD.finditer(text[start:end])]
        window: list[tuple[int, int]] = []
        for w_start, w_end in words:
            if self.counter.count(text[w_start:w_end]) > self.max_tokens:
                if window:
                    yield window[0][0], window[-1][1]
                    window = []
                yield from self._char_windows(text, w_start, w_end)
                continue
            candidate = [*window, (w_start, w_end)]
            if self.counter.count(text[candidate[0][0] : candidate[-1][1]]) > self.max_tokens:
                yield window[0][0], window[-1][1]
                window = [(w_start, w_end)]
            else:
                window = candidate
        if window:
            yield window[0][0], window[-1][1]

    def _char_windows(self, text: str, start: int, end: int) -> Iterator[tuple[int, int]]:
        position = start
        while position < end:
            low, high = position + 1, end
            while low < high:  # largest prefix that fits
                mid = (low + high + 1) // 2
                if self.counter.count(text[position:mid]) <= self.max_tokens:
                    low = mid
                else:
                    high = mid - 1
            yield position, low
            position = low

    def _units(self, text: str, start: int, end: int, page: int | None, block: int) -> list[_Unit]:
        units: list[_Unit] = []
        for s_start, s_end in _spans(text[start:end], _SENTENCE_END):
            a, b = start + s_start, start + s_end
            tokens = self.counter.count(text[a:b])
            if tokens <= self.max_tokens:
                units.append(_Unit(a, b, tokens, page, block))
            else:
                for w_start, w_end in self._split_oversized(text, a, b):
                    units.append(
                        _Unit(w_start, w_end, self.counter.count(text[w_start:w_end]), page, block)
                    )
        return units

    # -- packing -------------------------------------------------------------------

    def _pack(self, text: str, units: list[_Unit]) -> Iterator[list[_Unit]]:
        current: list[_Unit] = []
        for unit in units:
            candidate = [*current, unit]
            if (
                current
                and self.counter.count(text[candidate[0].start : unit.end]) > self.max_tokens
            ):
                yield current
                overlap = self._overlap(text, current)
                current = [*overlap, unit]
                # The overlap plus a large unit may not fit; drop overlap until it does.
                while (
                    len(current) > 1
                    and self.counter.count(text[current[0].start : unit.end]) > self.max_tokens
                ):
                    current = current[1:]
            else:
                current = candidate
        if current:
            yield current

    def _overlap(self, text: str, units: list[_Unit]) -> list[_Unit]:
        if self.overlap_tokens == 0:
            return []
        carried: list[_Unit] = []
        for unit in reversed(units[1:]):  # never carry the whole previous chunk
            candidate = [unit, *carried]
            if (
                self.counter.count(text[candidate[0].start : candidate[-1].end])
                > self.overlap_tokens
            ):
                break
            carried = candidate
        return carried

    # -- public ----------------------------------------------------------------------

    def chunk(self, blocks: list[Block]) -> ChunkingResult:
        text, offsets = join_blocks(blocks)

        chunks: list[TextChunk] = []
        section_units: list[_Unit] = []
        section: tuple[str, ...] | None = None

        def flush() -> None:
            for group in self._pack(text, section_units):
                start, end = group[0].start, group[-1].end
                pages = [u.page for u in group if u.page is not None]
                chunks.append(
                    TextChunk(
                        index=len(chunks),
                        text=text[start:end],
                        char_start=start,
                        char_end=end,
                        token_count=self.counter.count(text[start:end]),
                        page_start=min(pages) if pages else None,
                        page_end=max(pages) if pages else None,
                        section_path=section or (),
                        block_indices=tuple(sorted({u.block for u in group})),
                    )
                )

        for block_index, (block, (b_start, b_end)) in enumerate(zip(blocks, offsets, strict=True)):
            if block.section_path != section:
                flush()
                section_units = []
                section = block.section_path
            section_units.extend(self._units(text, b_start, b_end, block.page, block_index))
        flush()
        return ChunkingResult(text=text, chunks=chunks)


def join_blocks(blocks: list[Block]) -> tuple[str, list[tuple[int, int]]]:
    """The document text (blocks separated by a blank line) and each block's span in it."""
    parts: list[str] = []
    offsets: list[tuple[int, int]] = []
    position = 0
    for block in blocks:
        if parts:
            parts.append(BLOCK_SEPARATOR)
            position += len(BLOCK_SEPARATOR)
        parts.append(block.text)
        offsets.append((position, position + len(block.text)))
        position += len(block.text)
    return "".join(parts), offsets


class FixedTokenChunker(Chunker):
    """Baseline for the chunking experiments: fixed token windows over the whole
    document, ignoring sections, paragraphs and sentences (word boundaries only).
    Chunks carry no section path, so they also get no heading prefix when embedded."""

    def chunk(self, blocks: list[Block]) -> ChunkingResult:
        text, offsets = join_blocks(blocks)
        block_pages = [
            (start, end, b.page, i)
            for i, (b, (start, end)) in enumerate(zip(blocks, offsets, strict=True))
        ]
        units: list[_Unit] = []
        for start, end, page, index in block_pages:
            for m in _WORD.finditer(text, start, end):
                w_start, w_end = m.start(), m.end()
                if self.counter.count(text[w_start:w_end]) > self.max_tokens:
                    units += [
                        _Unit(a, b, self.counter.count(text[a:b]), page, index)
                        for a, b in self._char_windows(text, w_start, w_end)
                    ]
                else:
                    units.append(_Unit(w_start, w_end, 0, page, index))
        chunks: list[TextChunk] = []
        for group in self._pack(text, units):
            start, end = group[0].start, group[-1].end
            pages = [u.page for u in group if u.page is not None]
            chunks.append(
                TextChunk(
                    index=len(chunks),
                    text=text[start:end],
                    char_start=start,
                    char_end=end,
                    token_count=self.counter.count(text[start:end]),
                    page_start=min(pages) if pages else None,
                    page_end=max(pages) if pages else None,
                    section_path=(),
                    block_indices=tuple(sorted({u.block for u in group})),
                )
            )
        return ChunkingResult(text=text, chunks=chunks)


def make_chunker(
    strategy: str, counter: TokenCounter, *, max_tokens: int, overlap_tokens: int
) -> Chunker:
    if strategy == "fixed":
        return FixedTokenChunker(counter, max_tokens=max_tokens, overlap_tokens=overlap_tokens)
    if strategy == "structure":
        return Chunker(counter, max_tokens=max_tokens, overlap_tokens=overlap_tokens)
    raise ValueError(f"Unknown chunking strategy: {strategy}")


def embedding_text(chunk: TextChunk, *, counter: TokenCounter, max_prefix_tokens: int) -> str:
    """Text sent to the embedder: the heading path gives context the chunk itself may lack."""
    if not chunk.section_path or max_prefix_tokens == 0:
        return chunk.text
    prefix = " > ".join(chunk.section_path)
    while prefix and counter.count(prefix) > max_prefix_tokens:
        prefix = prefix[: int(len(prefix) * 0.8)].rstrip()
    return f"{prefix}\n{chunk.text}" if prefix else chunk.text
