from __future__ import annotations

import json

from hypothesis import given, settings
from hypothesis import strategies as st

from app.answering.streaming import JsonFieldStreamer

texts = st.text(alphabet=st.characters(codec="utf-8", exclude_categories=["Cs"]), max_size=300)


def _split(s: str, cuts: list[int]) -> list[str]:
    points = sorted({c % (len(s) + 1) for c in cuts})
    parts, last = [], 0
    for p in points:
        parts.append(s[last:p])
        last = p
    parts.append(s[last:])
    return parts


@settings(max_examples=300, deadline=None)
@given(texts, texts, st.lists(st.integers(min_value=0, max_value=5000), max_size=40), st.booleans())
def test_extracts_field_across_arbitrary_chunk_boundaries(
    answer: str, other: str, cuts: list[int], ascii_only: bool
) -> None:
    payload = json.dumps(
        {"status": "answered", "meta": {"answer_markdown": "decoy", "list": ["x", {"y": other}]},
         "answer_markdown": answer, "evidence": [{"quote": other}]},
        ensure_ascii=ascii_only,
    )  # fmt: skip
    streamer = JsonFieldStreamer("answer_markdown")
    out = "".join(streamer.feed(part) for part in _split(payload, cuts))
    assert out == answer
    assert streamer.done


def test_pretty_printed_and_escapes() -> None:
    payload = '{\n  "status" : "answered",\n  "answer_markdown" : "Line 1\\nQuote: \\"x\\" \\u00e9 \\ud83d\\ude00 [S1]"\n}'
    streamer = JsonFieldStreamer("answer_markdown")
    out = "".join(streamer.feed(c) for c in payload)  # one character at a time
    assert out == 'Line 1\nQuote: "x" é \U0001f600 [S1]'


def test_value_mentioning_the_key_is_not_confused() -> None:
    payload = json.dumps({"status": '"answer_markdown": "no"', "answer_markdown": "yes"})
    assert JsonFieldStreamer("answer_markdown").feed(payload) == "yes"


def test_non_string_field_yields_nothing() -> None:
    assert JsonFieldStreamer("answer_markdown").feed('{"answer_markdown": 5}') == ""
