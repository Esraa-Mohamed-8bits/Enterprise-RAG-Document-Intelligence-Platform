"""Text normalisation. Cleaning never changes which page a block belongs to."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import replace

from app.ingestion.types import Block, BlockKind

# Invisible characters used to hide text from humans while models still read it:
# zero-width chars, bidi controls, word joiners, BOM and Unicode "tag" characters.
_INVISIBLE = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\U000e0000-\U000e007f]"
)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_HYPHENATED = re.compile(r"([a-z])-\n([a-z])")
_SPACES = re.compile(r"[ \t\u00a0]+")
_BLANK_LINES = re.compile(r"\n\s*\n\s*(\n\s*)+")
_DIGITS = re.compile(r"\d+")

MIN_PAGES_FOR_BOILERPLATE = 3


def remove_invisible(text: str) -> tuple[str, int]:
    cleaned, count = _INVISIBLE.subn("", text)
    return cleaned, count


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = _CONTROL.sub("", text)
    text = _HYPHENATED.sub(r"\1\2", text)
    lines = [_SPACES.sub(" ", line).strip() for line in text.split("\n")]
    text = "\n".join(lines)
    return _BLANK_LINES.sub("\n\n", text).strip()


def _key(line: str) -> str:
    return _DIGITS.sub("#", line.strip())  # "Page 3 of 9" == "Page 4 of 9"


def _lines(text: str) -> list[str]:
    return [line for line in text.split("\n") if line.strip()]


def _boilerplate(blocks: list[Block]) -> set[str]:
    """Running headers/footers: the first or last line of most pages.

    Only applies to paginated input with one block per page (PDFs) and only to pages
    with at least three lines, so short pages never lose their body text.
    """
    pages = [b.page for b in blocks]
    if None in pages or len(set(pages)) != len(pages) or len(pages) < MIN_PAGES_FOR_BOILERPLATE:
        return set()
    counts: Counter[str] = Counter()
    eligible = 0
    for block in blocks:
        lines = _lines(block.text)
        if len(lines) < 3:
            continue
        eligible += 1
        counts.update({_key(lines[0]), _key(lines[-1])})
    if eligible < MIN_PAGES_FOR_BOILERPLATE:
        return set()
    return {line for line, n in counts.items() if n > eligible * 0.5 and len(line) < 200}


def _strip_edges(text: str, boilerplate: set[str]) -> str:
    lines = text.split("\n")
    content = [i for i, line in enumerate(lines) if line.strip()]
    if len(content) < 3:
        return text
    first, last = content[0], content[-1]
    drop = {i for i in (first, last) if _key(lines[i]) in boilerplate}
    return "\n".join(line for i, line in enumerate(lines) if i not in drop)


def clean_blocks(blocks: list[Block]) -> tuple[list[Block], dict[int, int]]:
    """Normalise blocks and drop running headers/footers.

    Returns the cleaned blocks and, per output block index, how many invisible
    characters were removed (a prompt-injection signal).
    """
    boilerplate = _boilerplate(blocks)
    cleaned: list[Block] = []
    hidden: dict[int, int] = {}
    for block in blocks:
        text, invisible = remove_invisible(block.text)
        if boilerplate and block.kind is not BlockKind.TABLE:
            text = _strip_edges(text, boilerplate)
        text = normalise(text)
        if not text:
            continue
        if invisible:
            hidden[len(cleaned)] = invisible
        cleaned.append(
            replace(block, text=text, section_path=tuple(normalise(s) for s in block.section_path))
        )
    return cleaned, hidden
